"""Selected-content extraction and fenced draft publication (AC09/16–18/28).

The model supplies source records, never workflow status, identities or a publication
head. All runtime clients/approvals are injected; the default gateway is disabled.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
import re
import stat

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import Field
from typing import Annotated, Literal

from .access import require_role, has_role
from .domain_errors import Forbidden
from .integrations import IntegrationError, selected_payload
from .jobs import JobError, check_fence, fail, finish
from .models import Agreement, AgreementDocument, AuditEvent, Document, ExtractionRun, ExtractionSelection, ExtractionDispatch, SourceCitation, StableTerm
from .schemas import Text, UUID, PositiveInt, TermEnvelope, many, model, tagged, validate_envelope
from .services import _begin, _agreement, _envelope, _new_revision, _touch, lock_domain

Hash = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
Locator = tagged(
    model('ExtractionPdfPage',kind=Literal['pdf_page'],page=PositiveInt),
    model('ExtractionRenderedPage',kind=Literal['rendered_page'],page=PositiveInt),
    model('ExtractionParagraph',kind=Literal['docx_paragraph'],paragraph=PositiveInt),
)
Citation = model('ExtractionCitation',citation_id=UUID,document_hash=Hash,locator=Locator,exact_supporting_text=Text)
Coverage = model('ExtractionCoverage',document_hash=Hash,locator=Locator,status=Literal['covered','unresolved'],reason=Text)
Output = model('ExtractionOutput',schema_version=Literal['0.2'],citations=many(Citation,0,1000),proposals=many(TermEnvelope,0,1000),coverage=many(Coverage,1,300))
PROMPT_VERSION = 'selected-commercial-proposals-v1'
SAFE_ERRORS = frozenset(('extraction_disabled extraction_dependency_unavailable unapproved_processing_region unapproved_processing_account token_limit_missing invalid_selected_content selection_review_required invalid_locator sensitive_content_review_required input_limit_exceeded budget_configuration_invalid budget_limit extraction_failed invalid_extraction_output extraction_source_changed extraction_source_unavailable extraction_authorization_lost invalid_extraction_job extraction_reconciliation_required reservation_already_exists').split())


def extraction_output_schema():
    """Trusted output contract for an approved gateway's system prompt."""
    return Output.model_json_schema()


def _segment_key(document_hash, locator):
    return document_hash, json.dumps(locator,sort_keys=True,separators=(',',':'))


def _local_segment(locator):
    return 'paragraph:'+str(locator['paragraph']) if locator['kind']=='docx_paragraph' else 'page:'+str(locator['page'])


def _decode(response, clean):
    try:
        blocks=response['output']['message']['content']
        if not isinstance(blocks,list) or len(blocks)!=1 or set(blocks[0])!={'text'}:
            raise ValueError('one JSON text block required')
        text=blocks[0]['text']
        if not isinstance(text,str) or len(text.encode('utf-8'))>2_000_000:
            raise ValueError('output size')
        def unique(pairs):
            result={}
            for key,value in pairs:
                if key in result: raise ValueError('duplicate JSON key')
                result[key]=value
            return result
        raw=json.loads(text,object_pairs_hook=unique,parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite JSON')))
        output=Output.model_validate(raw).model_dump(mode='json')
        sources={_segment_key(s['document_hash'],s['locator']):s for s in clean}
        coverage={}
        for item in output['coverage']:
            key=_segment_key(item['document_hash'],item['locator'])
            if key not in sources or key in coverage: raise ValueError('coverage outside selection or duplicate')
            coverage[key]=item
        if set(coverage)!=set(sources): raise ValueError('missing selected coverage')
        citations={}
        for citation in output['citations']:
            key=_segment_key(citation['document_hash'],citation['locator'])
            if citation['citation_id'] in citations or key not in sources: raise ValueError('citation outside selected evidence')
            source=sources[key]
            source_text=source['text']+'\n'+'\n'.join('\t'.join(row) for row in source['table'] or [])
            if citation['exact_supporting_text'] not in source_text: raise ValueError('citation quote not in selected evidence')
            citations[citation['citation_id']]=citation
        referenced=set()
        for proposal in output['proposals']:
            validate_envelope(proposal)
            refs={r['citation_id'] for r in proposal['citations']}
            if not refs<=set(citations): raise ValueError('unknown model citation')
            referenced.update(refs)
        if referenced != set(citations): raise ValueError('unused model citation')
        return output
    except (KeyError,TypeError,ValueError,IndexError):
        raise IntegrationError('invalid_extraction_output') from None


def _replace_citation_ids(value, mapping):
    if isinstance(value,dict):
        return {k:(mapping[v] if k=='citation_id' else _replace_citation_ids(v,mapping)) for k,v in value.items()}
    if isinstance(value,list): return [_replace_citation_ids(v,mapping) for v in value]
    return value


def _sources(job, agreement, document_ids, segments):
    if not isinstance(document_ids,list) or not document_ids or len(document_ids)>20 or len(set(document_ids))!=len(document_ids):
        raise IntegrationError('invalid_extraction_job')
    documents=list(Document.objects.select_for_update().filter(id__in=document_ids).order_by('id'))
    linked=set(str(x) for x in AgreementDocument.objects.filter(agreement=agreement).values_list('document_id',flat=True))
    if agreement.archived_at or len(documents)!=len(document_ids) or not set(document_ids)<=linked or any(not d.parse_complete or not d.segments for d in documents):
        raise IntegrationError('extraction_source_unavailable')
    clean=selected_payload(segments)
    by_hash={d.sha256:d for d in documents}
    keys=set()
    for segment in clean:
        key=_segment_key(segment['document_hash'],segment['locator'])
        doc=by_hash.get(segment['document_hash'])
        if key in keys or doc is None or _local_segment(segment['locator']) not in doc.segments:
            raise IntegrationError('extraction_source_unavailable')
        keys.add(key)
    if {s['document_hash'] for s in clean}!=set(by_hash):
        raise IntegrationError('extraction_source_unavailable')
    return documents,clean


def _verify_blobs(documents):
    # A restored/corrupted key is untrusted. Single-component digest names plus a
    # no-follow directory FD prevent traversal and intermediate blob symlinks.
    if any(not isinstance(doc.sha256,str) or not re.fullmatch(r'[0-9a-f]{64}',doc.sha256)
           or doc.local_blob_key!=doc.sha256 for doc in documents):
        raise IntegrationError('extraction_source_unavailable')
    root_fd=None
    try:
        root_fd=os.open(settings.EVIDENCE_ROOT,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        for doc in documents:
            fd=os.open(doc.sha256,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=root_fd)
            with os.fdopen(fd,'rb') as source:
                info=os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size!=doc.byte_size:
                    raise ValueError('invalid retained blob')
                digest=sha256()
                while chunk:=source.read(1024*1024): digest.update(chunk)
                if digest.hexdigest()!=doc.sha256: raise ValueError('retained hash mismatch')
    except (OSError,ValueError):
        raise IntegrationError('extraction_source_unavailable') from None
    finally:
        if root_fd is not None: os.close(root_fd)


def extract_proposals(job_id, token, *, gateway=None, segments=None, versions=None):
    """Run one approved request; atomically add AI drafts under the current lease.

    segments are explicitly human-reviewed selected text/tables from retained local
    parsing. They cannot be sourced from browser job payloads or generated by a model.
    No pre-existing term is updated, even on re-extraction of the same evidence.
    """
    run=None
    document_ids=[]
    started_document_ids=[]
    try:
        with transaction.atomic():
            lock_domain(); job=check_fence(job_id,token)
            if job.kind!='extract' or set(job.payload)!={'agreement_id','document_ids'}:
                raise IntegrationError('invalid_extraction_job')
            try: require_role(job.actor,'administrator')
            except Forbidden: raise IntegrationError('extraction_authorization_lost') from None
            if ExtractionDispatch.objects.filter(job=job).exists():
                raise IntegrationError('extraction_reconciliation_required')
            document_ids=[str(x) for x in job.payload['document_ids']]
            agreement=Agreement.objects.select_for_update().get(pk=job.payload['agreement_id'])
            snapshot_revision=agreement.content_revision
            approval=getattr(gateway,'approval',None)
            # Create an attributable visible run even when approval/selection is absent.
            run=ExtractionRun.objects.create(job=job,document_ids=document_ids,status='running',
                request_id=f'extract:{job.id}',versions={
                    'schema':'0.2','prompt':PROMPT_VERSION,'implementation':'extraction-v1',
                    'model_id':getattr(approval,'model_id',''),'region':getattr(approval,'region',''),
                    'approval_reference':getattr(approval,'approval_reference',''),
                    'source_revision':(versions or {}).get('source_revision','unspecified')})
        # Runtime construction is out of the DB transaction, after validating ownership.
        if gateway is None:
            from .integrations import gateway_from_settings
            gateway=gateway_from_settings()
        approval=getattr(gateway,'approval',None)
        if not getattr(approval,'enabled',False): raise IntegrationError('extraction_disabled')
        gateway.output_contract=extraction_output_schema()
        selection,reviewed_segments=load_reviewed_selection(job)
        if segments is not None and segments!=reviewed_segments:
            raise IntegrationError('selection_review_required')
        segments=reviewed_segments
        run.versions={**run.versions,'selection_id':str(selection.id),'selection_reviewer':str(selection.reviewer_id),'selection_reviewed_at':selection.reviewed_at.isoformat()}
        run.versions={**run.versions,'model_id':approval.model_id,'region':approval.region,'approval_reference':approval.approval_reference}
        run.save(update_fields=['versions'])
        with transaction.atomic():
            lock_domain(); job=check_fence(job_id,token)
            agreement=Agreement.objects.select_for_update().get(pk=agreement.pk)
            documents,clean=_sources(job,agreement,document_ids,segments)
            captured={str(d.id):(d.sha256,d.parse_version) for d in documents}
            run.content_hashes=[d.sha256 for d in documents]
            run.versions={**run.versions,'parsers':{str(d.id):d.parse_version for d in documents}}
            run.coverage={'selected_count':len(clean),'input_hash':sha256(json.dumps(clean,sort_keys=True).encode()).hexdigest()}
            run.save(update_fields=['content_hashes','versions','coverage'])
            Document.objects.filter(id__in=document_ids).update(extraction_state='extraction_pending')
            started_document_ids=list(document_ids)
        _verify_blobs(documents)
        invalid_output=False
        def validate_output(response, returned_sources):
            nonlocal invalid_output
            # Gateway cannot silently alter the selected source set.
            if returned_sources!=clean:
                invalid_output=True
                raise IntegrationError('invalid_extraction_output')
            try: return _decode(response,clean)
            except IntegrationError:
                invalid_output=True
                raise
        dispatch_error=None
        def authorize_dispatch():
            nonlocal dispatch_error
            try:
                return _grant_dispatch(job_id,token,run,selection,snapshot_revision,segments)
            except (IntegrationError,JobError) as exc:
                dispatch_error=exc
                raise
        try:
            output=gateway.extract(segments,request_id=run.request_id,validate_output=validate_output,authorize_dispatch=authorize_dispatch)
        except IntegrationError:
            if dispatch_error is not None: raise dispatch_error
            if invalid_output: raise IntegrationError('invalid_extraction_output') from None
            raise
        if not ExtractionDispatch.objects.filter(run=run).exists():
            raise IntegrationError('extraction_authorization_lost')
        # Defend also against an injected gateway returning an unvalidated object.
        output=_decode({'output':{'message':{'content':[{'text':json.dumps(output)}]}}},clean)
        with transaction.atomic():
            lock_domain(); job=check_fence(job_id,token)
            try: require_role(job.actor,'administrator')
            except Forbidden: raise IntegrationError('extraction_authorization_lost') from None
            agreement=Agreement.objects.select_for_update().get(pk=agreement.pk)
            if agreement.content_revision!=snapshot_revision:
                raise IntegrationError('extraction_source_changed')
            if selection is not None:
                current_selection,_=load_reviewed_selection(job)
                if current_selection.id!=selection.id: raise IntegrationError('selection_review_required')
            documents,_=_sources(job,agreement,document_ids,segments)
            if captured!={str(d.id):(d.sha256,d.parse_version) for d in documents}:
                raise IntegrationError('extraction_source_changed')
            by_hash={d.sha256:d for d in documents}
            mapping={}
            for citation in output['citations']:
                created=SourceCitation.objects.create(document=by_hash[citation['document_hash']],document_hash=citation['document_hash'],locator=citation['locator'],exact_supporting_text=citation['exact_supporting_text'])
                mapping[citation['citation_id']]=str(created.id)
            drafts=[]
            for proposal in output['proposals']:
                env=_envelope(_replace_citation_ids(proposal,mapping),agreement)
                stable=StableTerm.objects.create(agreement=agreement,created_by=job.actor)
                rev=_new_revision(job.actor,stable,env,origin='ai')
                rev.extraction_run=run; rev.save(update_fields=['extraction_run'])
                drafts.append(str(rev.id))
                AuditEvent.objects.create(actor_identifier='extraction-worker:'+job.worker_id,action='term.proposed',object_id=str(rev.id),revision=rev.revision,references={'job_id':str(job.id),'extraction_run_id':str(run.id),'requested_by':str(job.actor_id)})
            coverage_by_hash={h:[] for h in by_hash}
            for item in output['coverage']: coverage_by_hash[item['document_hash']].append(item)
            for doc in documents:
                # Processing an excerpt cannot close coverage for the omitted page.
                from .parsing import get_parsed_segments
                parsed={s['segment_id']:s['text'] for s in get_parsed_segments(doc)}
                selected={_local_segment(s['locator']):s['text'] for s in clean if s['document_hash']==doc.sha256}
                covered={_local_segment(x['locator']) for x in coverage_by_hash[doc.sha256]
                    if x['status']=='covered' and selected.get(_local_segment(x['locator']))==parsed.get(_local_segment(x['locator']))}
                unresolved={_local_segment(x['locator']) for x in coverage_by_hash[doc.sha256] if x['status']=='unresolved'}
                doc.coverage_missing=sorted((set(doc.coverage_missing)-covered)|unresolved)
                doc.extraction_state='extracted'
                doc.save(update_fields=['coverage_missing','extraction_state'])
            # Shared evidence coverage is content for every linked agreement.
            # New drafts/coverage never imply a Finance completeness confirmation.
            affected=AgreementDocument.objects.filter(document_id__in=document_ids).values_list('agreement_id',flat=True)
            for affected_agreement in Agreement.objects.select_for_update().filter(id__in=affected).order_by('id'):
                _touch(affected_agreement)
            run.status='proposed'; run.finished_at=timezone.now()
            run.coverage={**run.coverage,'segments':output['coverage'],'proposal_count':len(drafts),'unresolved_segments':sum(x['status']=='unresolved' for x in output['coverage'])}
            run.save(update_fields=['status','finished_at','coverage'])
            AuditEvent.objects.create(actor_identifier='extraction-worker:'+job.worker_id,action='extraction.proposed',object_id=str(run.id),references={'job_id':str(job.id),'proposal_count':len(drafts),'requested_by':str(job.actor_id)})
            finish(job.id,token,{'extraction_run_id':str(run.id),'proposals':len(drafts),'status':'drafts_proposed'})
            ExtractionDispatch.objects.filter(run=run).update(status='published',finished_at=timezone.now())
        return run
    except Exception as exc:
        code=exc.code if isinstance(exc,IntegrationError) and exc.code in SAFE_ERRORS else 'extraction_failed'
        stale=isinstance(exc,JobError) and exc.code=='lease_lost'
        if run is not None:
            ExtractionDispatch.objects.filter(run=run).exclude(status='published').update(status='reconciliation_required',finished_at=timezone.now())
            # This attempt's own diagnostic record may finish after losing the lease;
            # it may not modify documents, newer runs, agreement or job state.
            ExtractionRun.objects.filter(pk=run.pk).update(status='superseded' if stale else 'failed',error_code='lease_lost' if stale else code,finished_at=timezone.now())
        if not stale:
            try:
                with transaction.atomic():
                    lock_domain(); check_fence(job_id,token)
                    Document.objects.filter(id__in=started_document_ids).update(extraction_state='failed')
                    fail(job_id,token,code)
            except JobError:
                pass
        if stale: raise
        raise IntegrationError(code) from None


def _source_version(document):
    return {'document_hash':document.sha256,'parser_version':document.parse_version,
            'parsed_text_hash':sha256(document.parsed_text.encode('utf-8')).hexdigest()}


@transaction.atomic
def review_selection(actor, agreement_id, segments, expected_revision, review_note, confirm_export=False):
    """Finance confirms exact locally parsed excerpts after viewing retained evidence.

    Input segments omit human_reviewed; only this authorized action sets it. Redact
    by selecting a smaller exact excerpt, never by silently inventing source words.
    Table layout still requires visual confirmation; the parser does not infer it.
    """
    _begin(actor)
    agreement=_agreement(agreement_id,expected_revision)
    if confirm_export is not True or not isinstance(review_note,str) or not review_note.strip() or len(review_note)>20000:
        raise IntegrationError('selection_review_required')
    if not isinstance(segments,list) or not segments or len(segments)>300:
        raise IntegrationError('invalid_selected_content')
    normalized=[]
    for segment in segments:
        if not isinstance(segment,dict) or set(segment)!={'document_hash','locator','text','table'}:
            raise IntegrationError('invalid_selected_content')
        normalized.append({**segment,'human_reviewed':True})
    clean=selected_payload(normalized)
    hashes={s['document_hash'] for s in clean}
    documents=list(Document.objects.select_for_update().filter(sha256__in=hashes).order_by('id'))
    document_ids=[str(d.id) for d in documents]
    _sources(None,agreement,document_ids,normalized)
    _verify_blobs(documents)
    from .parsing import get_parsed_segments
    parsed={}
    for doc in documents:
        try:
            parsed[doc.sha256]={s['segment_id']:s['text'] for s in get_parsed_segments(doc)}
        except Exception:
            raise IntegrationError('extraction_source_unavailable') from None
    for segment in clean:
        text=parsed.get(segment['document_hash'],{}).get(_local_segment(segment['locator']))
        if not isinstance(text,str) or not text.strip(): raise IntegrationError('selection_review_required')
        if segment['text'] and segment['text'] not in text: raise IntegrationError('invalid_selected_content')
        cells=[cell for row in segment['table'] or [] for cell in row if cell.strip()]
        if any(cell not in text for cell in cells) or not segment['text'].strip() and not cells:
            raise IntegrationError('invalid_selected_content')
    selection=ExtractionSelection.objects.create(agreement=agreement,content_revision=agreement.content_revision,
        document_ids=document_ids,source_versions={str(d.id):_source_version(d) for d in documents},
        segments=normalized,reviewer=actor,review_note=review_note.strip())
    AuditEvent.objects.create(actor_identifier=str(actor.pk),action='extraction.selection_reviewed',object_id=str(selection.id),
        references={'agreement_id':str(agreement.id),'document_ids':document_ids,'content_revision':agreement.content_revision,'segment_count':len(normalized)})
    return selection


@transaction.atomic
def load_reviewed_selection(job):
    """Resolve current Finance authority independently of browser job payloads."""
    lock_domain()
    agreement=Agreement.objects.select_for_update().get(pk=job.payload['agreement_id'])
    requested=sorted(str(x) for x in job.payload['document_ids'])
    selection=None
    for candidate in ExtractionSelection.objects.filter(agreement=agreement,content_revision=agreement.content_revision,revoked_at__isnull=True).select_related('reviewer').order_by('-reviewed_at','-id'):
        if sorted(candidate.document_ids)==requested:
            selection=candidate
            break
    if selection is None or not has_role(selection.reviewer,'reviewer'):
        raise IntegrationError('selection_review_required')
    documents,_=_sources(job,agreement,requested,selection.segments)
    if selection.source_versions!={str(d.id):_source_version(d) for d in documents}:
        raise IntegrationError('selection_review_required')
    return selection,selection.segments


@transaction.atomic
def _grant_dispatch(job_id, token, run, selection, content_revision, segments):
    """Commit final one-shot send authority after budget reservation, before network.

    The domain lock orders this grant against role/selection revocation, source
    replacement, agreement edits and lease reassignment. A revocation committed
    first denies sending. A later revocation cannot retract an already granted
    in-flight disclosure; it still prevents publication and future grants. The
    transaction ends before network I/O, preserving durable budget reservations.
    """
    lock_domain()
    job=check_fence(job_id,token)
    try: require_role(job.actor,'administrator')
    except Forbidden: raise IntegrationError('extraction_authorization_lost') from None
    if ExtractionDispatch.objects.filter(job=job).exists():
        raise IntegrationError('extraction_reconciliation_required')
    agreement=Agreement.objects.select_for_update().get(pk=job.payload['agreement_id'])
    if agreement.content_revision!=content_revision:
        raise IntegrationError('extraction_source_changed')
    current,reviewed=load_reviewed_selection(job)
    if current.id!=selection.id or reviewed!=segments:
        raise IntegrationError('selection_review_required')
    documents,clean=_sources(job,agreement,current.document_ids,reviewed)
    _verify_blobs(documents)
    # Hashing large retained sources can consume time; recheck lease immediately
    # before committing the grant, after all authority/source work is complete.
    check_fence(job_id,token)
    grant=ExtractionDispatch.objects.create(job=job,run=run,selection=current,request_id=run.request_id,authority={
        'fencing_token':token,'worker_id':job.worker_id,'requesting_actor':str(job.actor_id),
        'reviewer':str(current.reviewer_id),'agreement_content_revision':content_revision,
        'source_versions':current.source_versions,
        'input_hash':sha256(json.dumps(clean,sort_keys=True).encode()).hexdigest(),
        'ordering':'revocations-before-grant-deny; committed-grant-is-in-flight'})
    AuditEvent.objects.create(actor_identifier='extraction-worker:'+job.worker_id,action='extraction.dispatch_authorized',
        object_id=str(grant.id),references={'job_id':str(job.id),'selection_id':str(current.id),'request_id':run.request_id})
    return str(grant.id)
