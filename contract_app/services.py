"""Transactional Finance actions. All writers serialize before deterministic row locks.

The modest pilot intentionally trades write throughput for simple cross-agreement
invariants. PostgreSQL is required for concurrent operation (AC05–11).
"""
from datetime import date
import json
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from .access import require_role, has_role, visible_agreements
from .domain_errors import DomainError, Conflict, Unavailable
from .models import (Agreement, AgreementDocument, AuditEvent, Document, DomainLock,
                     ReplacementEdge, SourceCitation, StableTerm, Supplier, TermRevision)
from .schemas import validate_envelope, Scope


def lock_domain():
    # Seeded in the initial migration; get_or_create also supports test databases.
    DomainLock.objects.get_or_create(id=1)
    DomainLock.objects.select_for_update().get(id=1)


def audit(actor, action, obj, **references):
    return AuditEvent.objects.create(actor_identifier=str(actor.pk), action=action,
        object_id=str(obj.pk), revision=getattr(obj, 'revision', None), references=references)


def _begin(actor):
    lock_domain()
    require_role(actor, 'reviewer')  # Check freshly loaded group membership at commit path.


_INTERNAL_REVISION = object()


def _expected_counter(value):
    if type(value) is not int or not 1 <= value <= 2147483647:
        raise DomainError('Expected revision must be an explicit positive integer.')
    return value


def _agreement(pk, expected=_INTERNAL_REVISION):
    if expected is not _INTERNAL_REVISION:
        _expected_counter(expected)
    obj = Agreement.objects.select_for_update().get(pk=pk)
    if expected is not _INTERNAL_REVISION and obj.revision != expected:
        raise Conflict('Agreement changed; compare the saved revision before resubmitting.')
    return obj


def _touch(obj):
    obj.revision += 1
    obj.content_revision += 1
    obj.save()


def _reason(reason):
    if not isinstance(reason, str) or not reason.strip():
        raise DomainError('A substantive reason is required.')


def _date(value):
    return date.fromisoformat(value) if isinstance(value, str) else value


def _metadata_ready(a):
    return bool(a.supplier_id and a.title.strip() and a.kind and a.effective_from and
        (a.effective_to or a.open_ended_confirmed) and
        (a.kind != 'amendment' or (a.parent_id and a.relationship_status == 'confirmed')))


@transaction.atomic
def create_agreement(actor, title, kind):
    _begin(actor)
    if not isinstance(title, str) or not title.strip() or len(title) > 256:
        raise DomainError('A title of 1–256 characters is required.')
    if kind not in {'master','amendment','price_schedule','promotion','rebate','other'}:
        raise DomainError('Unsupported agreement kind.')
    a = Agreement.objects.create(title=title.strip(), kind=kind)
    audit(actor, 'agreement.created', a)
    return a


@transaction.atomic
def update_agreement(actor, agreement_id, expected_revision, **fields):
    _begin(actor)
    a = _agreement(agreement_id, expected_revision)
    allowed = {'title','kind','effective_from','effective_to','open_ended_confirmed','language','commercial_model','governing_law','notice_metadata'}
    if set(fields) - allowed:
        raise DomainError('Unsupported metadata field.')
    for key, value in fields.items():
        if key == 'open_ended_confirmed' and type(value) is not bool:
            raise DomainError('Open-ended confirmation must be a boolean.')
        if key in {'title','kind','language','commercial_model','governing_law'} and not isinstance(value,str):
            raise DomainError('Text metadata must be a string.')
        if key == 'notice_metadata' and not isinstance(value,dict):
            raise DomainError('Notice metadata must be an object.')
        if key == 'title' and len(value) > 256:
            raise DomainError('Title must not exceed 256 characters.')
        setattr(a, key, _date(value) if key in {'effective_from','effective_to'} else value)
    if not a.title.strip() or a.kind not in {'master','amendment','price_schedule','promotion','rebate','other'}:
        raise DomainError('Title and supported kind are required.')
    if a.effective_to and (not a.effective_from or a.effective_to <= a.effective_from):
        raise DomainError('End must follow start.')
    if a.kind == 'amendment' and (not a.parent_id or a.relationship_status != 'confirmed') and StableTerm.objects.filter(agreement=a, published_revision__isnull=False).exists():
        raise Conflict('Confirm the parent before classifying an agreement with published terms as an amendment.')
    _touch(a)
    audit(actor, 'agreement.metadata', a)
    return a


def _document_supplier_check(document, supplier_id, exclude=None):
    others = AgreementDocument.objects.filter(document=document, agreement__supplier__isnull=False)
    if exclude:
        others = others.exclude(agreement_id=exclude)
    if supplier_id and others.exclude(agreement__supplier_id=supplier_id).exists():
        raise Conflict('Retained document belongs to a different confirmed supplier.')


@transaction.atomic
def assign_supplier(actor, agreement_id, supplier_id, expected_revision):
    _begin(actor)
    a = _agreement(agreement_id, expected_revision)
    supplier = Supplier.objects.get(pk=supplier_id)
    if a.supplier_id == supplier.pk:
        return a
    if a.parent_id or Agreement.objects.filter(parent=a).exists() or a.completeness_snapshot or TermRevision.objects.filter(agreement=a,status='validated').exists():
        raise Conflict('Supplier reassignment requires a separately reviewed correction workflow.')
    for doc in Document.objects.select_for_update().filter(agreementdocument__agreement=a).order_by('id'):
        _document_supplier_check(doc, supplier.pk, a.pk)
    a.supplier = supplier
    _touch(a)
    audit(actor,'agreement.supplier',a,supplier_id=str(supplier.pk))
    return a


@transaction.atomic
def attach_document(actor, agreement_id, document_id, relationship, expected_revision):
    _begin(actor)
    a = _agreement(agreement_id, expected_revision)
    doc = Document.objects.select_for_update().get(pk=document_id)
    _document_supplier_check(doc, a.supplier_id)
    if doc.import_state not in {'imported','parsed','extracted'}:
        raise DomainError('Only retained accepted evidence can be attached.')
    link, created = AgreementDocument.objects.get_or_create(agreement=a,document=doc,
        defaults={'relationship':relationship,'confirmation_actor':actor})
    if created:
        _touch(a)
        audit(actor,'agreement.document_attached',a,document_id=str(doc.pk))
    return link


@transaction.atomic
def confirm_parent(actor, agreement_id, parent_id, expected_revision, effective_from):
    _begin(actor)
    a = _agreement(agreement_id, expected_revision)
    parent = _agreement(parent_id)
    if not a.supplier_id or a.supplier_id != parent.supplier_id:
        raise Conflict('Parent and child require the same confirmed supplier.')
    cursor = parent
    seen = {a.pk}
    while cursor:
        if cursor.pk in seen:
            raise Conflict('Parent relationship would create a cycle.')
        seen.add(cursor.pk)
        cursor = cursor.parent
    previous_parent_id = a.parent_id
    a.parent = parent
    a.relationship_status = 'confirmed'
    a.effective_from = _date(effective_from)
    if not a.effective_from or (a.effective_to and a.effective_to <= a.effective_from):
        raise DomainError('An evidenced effective start before the end is required.')
    _touch(a)
    _touch(parent)
    if previous_parent_id and previous_parent_id != parent.pk:
        _touch(_agreement(previous_parent_id))
    audit(actor,'agreement.parent_confirmed',a,parent_id=str(parent.pk))
    return a


def _envelope(payload, agreement, publish=False, confirm_absence=False):
    try:
        result = validate_envelope(payload,publish=publish,confirm_absence=confirm_absence)
    except ValueError as exc:
        raise DomainError(str(exc)) from exc
    ids = [str(x['citation_id']) for x in result['citations']]
    citations = list(SourceCitation.objects.filter(id__in=ids))
    docs = set(AgreementDocument.objects.filter(agreement=agreement).values_list('document_id',flat=True))
    if len(citations) != len(ids) or any(c.document_id not in docs or c.document_hash != c.document.sha256 for c in citations):
        raise DomainError('Every citation must resolve to retained evidence attached to this agreement.')
    return result


def _new_revision(actor, stable, env, origin='manual', previous=None):
    stable.revision += 1
    stable.save(update_fields=['revision'])
    return TermRevision.objects.create(stable_term=stable,agreement=stable.agreement,
        category=env['typed_value']['category'],schema_version=env['schema_version'],typed_value=env['typed_value'],
        effective_from=_date(env['effective_from']),effective_to=_date(env['effective_to']),scope=env['scope'],
        source_citations=env['citations'],revision=stable.revision,origin=origin,previous_revision=previous)


@transaction.atomic
def create_term(actor, agreement_id, envelope, expected_revision, origin='manual'):
    _begin(actor)
    if origin != 'manual':
        raise DomainError('Extraction proposals require the fenced worker publication path.')
    a = _agreement(agreement_id,expected_revision)
    env = _envelope(envelope,a)
    stable = StableTerm.objects.create(agreement=a,created_by=actor)
    rev = _new_revision(actor,stable,env)
    _touch(a)
    audit(actor,'term.created',rev)
    return rev


@transaction.atomic
def create_ai_term(actor, agreement_id, envelope, expected_revision):
    """Store a reviewer-visible draft with its AI origin. Publication requires a separate approval."""
    from .ai_extraction import enabled
    if not enabled():
        raise DomainError('Bedrock extraction is disabled.')
    _begin(actor)
    a = _agreement(agreement_id,expected_revision)
    env = _envelope(envelope,a)
    stable = StableTerm.objects.create(agreement=a,created_by=actor)
    rev = _new_revision(actor,stable,env,origin='ai')
    _touch(a)
    audit(actor,'term.proposed_by_ai',rev)
    return rev


@transaction.atomic
def edit_term(actor, revision_id, envelope, expected_revision):
    _begin(actor)
    _expected_counter(expected_revision)
    prior = TermRevision.objects.get(pk=revision_id)
    stable = StableTerm.objects.select_for_update().get(pk=prior.stable_term_id)
    if prior.revision != expected_revision or stable.revision != expected_revision:
        raise Conflict('Term changed; compare the current revision.')
    env = _envelope(envelope,prior.agreement)
    rev = _new_revision(actor,stable,env,previous=prior)
    _touch(_agreement(prior.agreement_id))
    audit(actor,'term.edited',rev,previous_revision_id=str(prior.pk))
    return rev


def _validated_scope(value):
    """Replacement scopes use the same strict selectors as commercial envelopes."""
    try:
        scope = Scope.model_validate(value).model_dump(mode='json')
    except ValueError as exc:
        raise DomainError('Replacement scope must contain valid item/store/channel selectors.') from exc
    for selector in scope.values():
        if selector['kind'] == 'listed':
            keys = [json.dumps(item, sort_keys=True, separators=(',', ':')) for item in selector['values']]
            if len(keys) != len(set(keys)):
                raise DomainError('Replacement scope cannot contain duplicate selectors.')
    if scope['items']['kind'] == 'listed':
        for item in scope['items']['values']:
            if (item['identifier_type'] == 'other') != (item['other_label'] is not None):
                raise DomainError('An other item identifier requires its explicit label only for that identifier type.')
    return scope


def _scope_contains(outer, inner):
    if outer is None or inner is None:
        return False
    for key in ('items','stores','channels'):
        a,b = outer[key],inner[key]
        if a['kind'] == 'all':
            continue
        if b['kind'] == 'all':
            return False
        if any(value not in a['values'] for value in b['values']):
            return False
    return True


def _interval_contains(outer_start,outer_end,inner_start,inner_end):
    return bool(outer_start and inner_start and inner_start >= outer_start and
        (outer_end is None or (inner_end is not None and inner_end <= outer_end)) and
        (inner_end is None or inner_end > inner_start))


def _edge_valid(edge, pred, succ):
    return pred.category == succ.category and pred.agreement.supplier_id is not None and pred.agreement.supplier_id == succ.agreement.supplier_id and all(
        _interval_contains(r.effective_from,r.effective_to,edge.effective_from,edge.effective_to) and _scope_contains(r.scope,edge.scope) for r in (pred,succ))


@transaction.atomic
def validate_term(actor, revision_id, expected_revision, expected_published_revision_id, confirm_absence=False):
    _begin(actor)
    _expected_counter(expected_revision)
    rev = TermRevision.objects.select_for_update().get(pk=revision_id)
    stable = StableTerm.objects.select_for_update().get(pk=rev.stable_term_id)
    if rev.status != 'draft' or rev.revision != expected_revision or stable.revision != expected_revision or str(stable.published_revision_id) != str(expected_published_revision_id):
        raise Conflict('Publication head changed or this is not the current draft.')
    if not _metadata_ready(rev.agreement):
        raise DomainError('Confirm supplier, dates and amendment metadata before publication.')
    from .health import evidence_ready
    if not evidence_ready():
        raise DomainError('Retained evidence storage is unavailable; publication is disabled.')
    _envelope(rev.envelope(),rev.agreement,publish=True,confirm_absence=confirm_absence)
    edges = list(ReplacementEdge.objects.select_for_update().filter(status='confirmed').filter(
        Q(predecessor=stable) | Q(successor=stable)).order_by('id'))
    for edge in edges:
        pred = rev if edge.predecessor_id == stable.pk else edge.predecessor.published_revision
        succ = rev if edge.successor_id == stable.pk else edge.successor.published_revision
        old = stable.published_revision
        # Existing precedence approval cannot silently authorize changed applicability.
        if not _edge_valid(edge,pred,succ) or old and (old.category,old.effective_from,old.effective_to,old.scope,old.typed_value.get('conditions'),old.typed_value.get('exclusions')) != (rev.category,rev.effective_from,rev.effective_to,rev.scope,rev.typed_value.get('conditions'),rev.typed_value.get('exclusions')):
            raise Conflict('Revoke affected replacement edges before changing endpoint applicability.')
        edge.checked_predecessor_revision = pred
        edge.checked_successor_revision = succ
        edge.save()
    rev.status,rev.action_actor,rev.action_time = 'validated',actor,timezone.now()
    rev.save()
    stable.published_revision,stable.retracted_at = rev,None
    stable.save()
    _touch(_agreement(rev.agreement_id))
    audit(actor,'term.validated',rev,previous_published_revision_id=str(expected_published_revision_id) if expected_published_revision_id else None)
    return rev


@transaction.atomic
def reject_term(actor, revision_id, expected_revision, reason):
    _begin(actor)
    _expected_counter(expected_revision)
    _reason(reason)
    rev = TermRevision.objects.select_for_update().get(pk=revision_id)
    if rev.status != 'draft' or rev.revision != expected_revision or rev.stable_term.revision != expected_revision:
        raise Conflict('Only the current draft can be rejected.')
    rev.status,rev.action_actor,rev.action_time,rev.rejection_reason = 'rejected',actor,timezone.now(),reason
    rev.save()
    _touch(_agreement(rev.agreement_id))
    audit(actor,'term.rejected',rev)
    return rev


@transaction.atomic
def confirm_replacement(actor, predecessor_id, successor_id, effective_from, effective_to, scope, expected_predecessor_revision, expected_successor_revision):
    _begin(actor)
    _expected_counter(expected_predecessor_revision)
    _expected_counter(expected_successor_revision)
    scope = _validated_scope(scope)
    pred = StableTerm.objects.select_for_update().get(pk=predecessor_id)
    succ = StableTerm.objects.select_for_update().get(pk=successor_id)
    if pred.pk == succ.pk or not pred.published_revision_id or not succ.published_revision_id:
        raise Conflict('Replacement requires two distinct published terms.')
    if pred.published_revision.revision != expected_predecessor_revision or succ.published_revision.revision != expected_successor_revision:
        raise Conflict('Replacement endpoint revision changed.')
    edge = ReplacementEdge(predecessor=pred,successor=succ,checked_predecessor_revision=pred.published_revision,
        checked_successor_revision=succ.published_revision,effective_from=_date(effective_from),effective_to=_date(effective_to),scope=scope,reviewer=actor)
    if not _edge_valid(edge,pred.published_revision,succ.published_revision):
        raise DomainError('Replacement interval, supplier, category and scope must match both endpoints.')
    graph = {}
    for a,b in ReplacementEdge.objects.filter(status='confirmed').values_list('predecessor_id','successor_id'):
        graph.setdefault(a,[]).append(b)
    pending,seen = [succ.pk],set()
    while pending:
        node = pending.pop()
        if node == pred.pk:
            raise Conflict('Replacement would create a cycle.')
        if node not in seen:
            seen.add(node)
            pending.extend(graph.get(node,[]))
    edge.save()
    for pk in {pred.agreement_id,succ.agreement_id}:
        _touch(_agreement(pk))
    audit(actor,'replacement.confirmed',edge)
    return edge


@transaction.atomic
def revoke_replacement(actor, edge_id, expected_revision, reason):
    _begin(actor)
    _expected_counter(expected_revision)
    _reason(reason)
    edge = ReplacementEdge.objects.select_for_update().get(pk=edge_id)
    if edge.status != 'confirmed' or edge.revision != expected_revision:
        raise Conflict('Replacement changed.')
    edge.status,edge.revocation_reason,edge.revision = 'revoked',reason,edge.revision+1
    edge.save()
    for pk in {edge.predecessor.agreement_id,edge.successor.agreement_id}:
        _touch(_agreement(pk))
    audit(actor,'replacement.revoked',edge)
    return edge


@transaction.atomic
def retract_term(actor, stable_term_id, expected_published_revision_id, reason):
    _begin(actor)
    _reason(reason)
    stable = StableTerm.objects.select_for_update().get(pk=stable_term_id)
    if not stable.published_revision_id or str(stable.published_revision_id) != str(expected_published_revision_id):
        raise Conflict('Published revision changed.')
    for edge in ReplacementEdge.objects.filter(status='confirmed'):
        if stable.pk in (edge.predecessor_id,edge.successor_id):
            revoke_replacement(actor,edge.pk,edge.revision,'Endpoint retracted: '+reason)
    old = stable.published_revision_id
    withdrawn_at = timezone.now()
    # Withdrawal is durable for every formerly published correction, including a
    # revision still retained in an older agreement completeness snapshot.
    stable.revisions.filter(status='validated',withdrawn_at__isnull=True).update(withdrawn_at=withdrawn_at)
    stable.published_revision,stable.retracted_at = None,withdrawn_at
    stable.save()
    _touch(_agreement(stable.agreement_id))
    audit(actor,'term.retracted',stable,revision_id=str(old),reason=reason)
    return stable


@transaction.atomic
def archive_agreement(actor, agreement_id, expected_revision, reason):
    _begin(actor)
    _reason(reason)
    a = _agreement(agreement_id,expected_revision)
    a.archived_at,a.archive_reason = timezone.now(),reason
    _touch(a)
    audit(actor,'agreement.archived',a,reason=reason)
    return a


@transaction.atomic
def create_citation(actor, document_id, locator, exact_supporting_text, bounding_box=None, rendered_artifact_hash=''):
    _begin(actor)
    doc = Document.objects.get(pk=document_id)
    if not isinstance(locator,dict):
        raise DomainError('Evidence locator must be an object.')
    kind = locator.get('kind')
    if kind not in {'pdf_page','docx_paragraph','rendered_page'}:
        raise DomainError('Unsupported evidence locator.')
    allowed_locator_keys = {'kind','paragraph'} if kind == 'docx_paragraph' else {'kind','page'}
    if set(locator) != allowed_locator_keys:
        raise DomainError('Evidence locator contains missing or unsupported fields.')
    if kind == 'pdf_page' and doc.media_type != 'application/pdf':
        raise DomainError('Original PDF page locators require a PDF document.')
    if kind in {'pdf_page','rendered_page'}:
        page = locator.get('page')
        if type(page) is not int or page < 1 or doc.page_count is None or page > doc.page_count:
            raise DomainError('Evidence page is outside the retained document.')
    elif doc.media_type != 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' or not locator.get('paragraph') or f"paragraph:{locator['paragraph']}" not in doc.segments:
        raise DomainError('A paragraph enumerated in the retained DOCX source is required.')
    if kind == 'rendered_page' and not rendered_artifact_hash:
        raise DomainError('Rendered page evidence requires its artifact hash.')
    _reason(exact_supporting_text)
    citation = SourceCitation.objects.create(document=doc,document_hash=doc.sha256,locator=locator,
        exact_supporting_text=exact_supporting_text,bounding_box=bounding_box,rendered_artifact_hash=rendered_artifact_hash)
    audit(actor,'citation.created',citation)
    return citation


@transaction.atomic
def manual_coverage(actor, agreement_id, document_id, document_hash, reviewed_segments, expected_revision, reason):
    _begin(actor)
    _reason(reason)
    a = _agreement(agreement_id,expected_revision)
    doc = Document.objects.select_for_update().get(pk=document_id)
    if not AgreementDocument.objects.filter(agreement=a,document=doc).exists() or doc.sha256 != document_hash or not doc.parse_complete:
        raise DomainError('Manual coverage requires attached complete retained source with matching hash.')
    if not reviewed_segments:
        raise DomainError('Tick each page you have read, then click Mark as read.')
    if any(segment not in doc.segments for segment in reviewed_segments):
        raise DomainError('Reviewed segments must exist in the retained source.')
    doc.coverage_missing = [segment for segment in doc.coverage_missing if segment not in reviewed_segments]
    doc.save(update_fields=['coverage_missing'])
    for linked in Agreement.objects.filter(document_links__document=doc):
        _touch(linked)
    a.refresh_from_db()
    audit(actor,'coverage.manual',a,document_id=str(doc.pk),document_hash=document_hash,reviewed_segments=reviewed_segments,reason=reason)
    return a


def _transcription(rev):
    # A reviewer's save of an AI proposal becomes a manual revision; keep where the quote came from.
    if rev.origin != 'manual':
        return 'model_quote_from_reviewed_excerpt'
    return 'model_quote_checked_by_reviewer' if TermRevision.objects.filter(stable_term_id=rev.stable_term_id, origin='ai').exists() else 'human_transcribed'


def serialize_term(rev):
    transcription = _transcription(rev)
    return {'id':str(rev.pk),'stable_term_id':str(rev.stable_term_id),'agreement_id':str(rev.agreement_id),
        'category':rev.category,'revision':rev.revision,'status':rev.status,'origin':rev.origin,**rev.envelope(),
        'evidence':[{'citation_id':str(c.pk),'document_id':str(c.document_id),'locator':c.locator,'exact_supporting_text':c.exact_supporting_text,'transcription':transcription} for c in SourceCitation.objects.filter(pk__in=[x['citation_id'] for x in rev.source_citations])]}


def _metadata_record(a):
    return {'id':str(a.pk),'title':a.title,'kind':a.kind,'supplier_id':str(a.supplier_id) if a.supplier_id else None,
        'parent_id':str(a.parent_id) if a.parent_id else None,'relationship_status':a.relationship_status,'effective_from':a.effective_from.isoformat() if a.effective_from else None,
        'effective_to':a.effective_to.isoformat() if a.effective_to else None,'language':a.language,
        'commercial_model':a.commercial_model,'governing_law':a.governing_law,'revision':a.revision}


def agreement_record(actor, agreement):
    a = agreement
    if not visible_agreements(actor).filter(pk=a.pk).exists():
        raise Unavailable('Agreement unavailable.')
    if has_role(actor,'reviewer'):
        record = _metadata_record(a)
        record['open_ended_confirmed'] = a.open_ended_confirmed
        record['content_revision'] = a.content_revision
        record['status'] = 'archived' if a.archived_at else 'unresolved metadata' if not _metadata_ready(a) else 'validated' if a.completeness_revision == a.content_revision else 'review required'
    else:
        record = dict(a.completeness_snapshot['agreement'])
        record['status'] = 'archived' if a.archived_at else 'validated' if a.completeness_revision == a.content_revision else 'review pending'
    record['review_pending'] = a.completeness_revision != a.content_revision
    record['source_warnings'] = a.source_warnings
    record['unresolved_warnings'] = (a.completeness_snapshot or {}).get('unresolved_warnings',[])
    return record


@transaction.atomic
def confirm_completeness(actor, agreement_id, expected_revision, unresolved_warnings=None, dispositions=None):
    _begin(actor)
    a = _agreement(agreement_id,expected_revision)
    if not visible_agreements(actor).filter(pk=a.pk).exists():
        raise Unavailable('Agreement unavailable.')
    from .completeness import review_state, validate_decisions
    rows, _ = review_state(a)
    now = timezone.now()
    review_dispositions, safe_warnings = validate_decisions(a, rows, dispositions, unresolved_warnings, actor, now)
    if not _metadata_ready(a) or a.archived_at:
        raise DomainError('Confirm agreement metadata before completeness.')
    from .health import evidence_ready
    if not evidence_ready():
        raise DomainError('Retained evidence storage is unavailable; completeness publication is disabled.')
    docs = list(Document.objects.filter(agreementdocument__agreement=a))
    if any(d.validation_policy == 'pdf-isolated-pages-v1' for d in docs):
        error = DomainError('Embedded attachments are not reviewed; agreement completeness cannot be confirmed.')
        error.code = 'attachments_unreviewed'
        raise error
    if not docs or any(not d.parse_complete or d.coverage_missing for d in docs):
        raise DomainError('Complete local source and all extraction/manual coverage are required.')
    a.completeness_revision = a.content_revision
    a.completeness_snapshot = {'agreement':_metadata_record(a),'document_ids':[str(d.pk) for d in docs],
        'term_revision_ids':[str(t.published_revision_id) for t in a.stable_terms.filter(published_revision__isnull=False)],
        'unresolved_warnings':safe_warnings,'review_dispositions':review_dispositions,'confirmed_by':str(actor.pk),'confirmed_at':timezone.now().isoformat()}
    a.revision += 1
    a.save()
    audit(actor,'agreement.completeness_confirmed',a,content_revision=a.content_revision,review_dispositions=review_dispositions)
    return a


def _active(start,end,day):
    return start is not None and start <= day and (end is None or day < end)


def _matches(scope, context):
    if scope is None:
        return False
    for key,value in context.items():
        if value is None:
            continue
        selector = scope[key]
        if selector['kind'] != 'all':
            values = selector['values']
            if key == 'items':
                if not any(item['identifier'] == value for item in values):
                    return False
            elif value not in values:
                return False
    return True


def _conditional(rev):
    return rev.typed_value.get('conditions') != [] or rev.typed_value.get('exclusions') != []


def _overlap(a,b):
    for key in ('items','stores','channels'):
        x,y = a[key],b[key]
        if x['kind'] != 'all' and y['kind'] != 'all' and not any(value in y['values'] for value in x['values']):
            return False
    return True


def _confirmed_family(actor, anchor, include_archived=False):
    """Connected confirmed parent family, using each reader's approved metadata.

    Reader membership never follows a later unconfirmed/live metadata edit. Traversal
    uses a visited set even if privileged database corruption introduces a cycle.
    """
    reviewer = has_role(actor, 'reviewer')
    candidates = list(visible_agreements(actor))
    metadata = {a.pk: (_metadata_record(a) if reviewer else a.completeness_snapshot['agreement']) for a in candidates}
    supplier = metadata[anchor.pk]['supplier_id']
    candidates = [a for a in candidates if metadata[a.pk]['supplier_id'] == supplier and supplier is not None and (include_archived or not a.archived_at)]
    by_id = {str(a.pk): a for a in candidates}
    adjacency = {key: set() for key in by_id}
    for key, agreement in by_id.items():
        info = metadata[agreement.pk]
        parent = info.get('parent_id')
        if parent in by_id and info.get('relationship_status') == 'confirmed':
            adjacency[key].add(parent)
            adjacency[parent].add(key)
    seen, pending = set(), [str(anchor.pk)]
    while pending:
        key = pending.pop()
        if key not in seen:
            seen.add(key)
            pending.extend(adjacency.get(key, ()))
    return [by_id[key] for key in sorted(seen) if key in by_id] or [anchor]


ITEM_NAMESPACE_WARNING_CODE = 'item_namespace_unspecified'
ITEM_NAMESPACE_WARNING_MESSAGE = (
    'Item code search does not resolve identifier type or map other codes. '
    'Matching is exact, without zero-padding conversion. Review typed scopes, '
    'replacement relationships and cited sources before applying terms. '
    'Empty results do not prove absence.'
)


def _item_admission(seeds, links):
    """Return reachable stable IDs and namespace-uncertain IDs in O(V+E).

    Links are prefiltered visible (predecessor, successor, listed-item-edge) tuples.
    Independent family seeds stop incoming uncertainty. A node can be queued once
    for reachability and once for uncertainty, regardless of input edge order.
    """
    from collections import defaultdict, deque
    adjacency = defaultdict(list)
    for predecessor, successor, uncertain in links:
        adjacency[predecessor].append((successor, uncertain))
    seeds = set(seeds)
    reached, uncertain_ids = set(seeds), set()
    queue = deque(seeds)
    while queue:
        predecessor = queue.popleft()
        for successor, edge_uncertain in adjacency[predecessor]:
            changed = successor not in reached
            reached.add(successor)
            if successor not in seeds and (edge_uncertain or predecessor in uncertain_ids) and successor not in uncertain_ids:
                uncertain_ids.add(successor)
                changed = True
            if changed:
                queue.append(successor)
    return reached, uncertain_ids


def dated_terms(actor, agreement_id, as_of, item=None, store=None, channel=None, include_archived=False):
    """Resolve the confirmed agreement family at a business date.

    Confirmed replacement edges can also join separately registered agreements of
    the same supplier. Visible successor records are included and explicitly marked
    replacement-linked; hidden successors contribute negative authority only.
    """
    a = visible_agreements(actor).filter(pk=agreement_id).first()
    if a is None:
        raise Unavailable('Agreement unavailable.')
    day = _date(as_of)
    item = None if item == '' else item
    context = {'items':item,'stores':store,'channels':channel}
    result = {'query_warnings':[{'code':ITEM_NAMESPACE_WARNING_CODE,'message':ITEM_NAMESPACE_WARNING_MESSAGE}] if item is not None else [],'unconditional':[],'conditional_unevaluated':[],'conflicts':[],'pending_supersession':[],
        'unresolved_warnings':(a.completeness_snapshot or {}).get('unresolved_warnings',[]),
        'review_pending':a.completeness_revision != a.content_revision,'source_warnings':a.source_warnings}
    if a.archived_at and not include_archived:
        result['archived'] = True
        return result
    reviewer = has_role(actor,'reviewer')
    family = _confirmed_family(actor, a, include_archived)
    family_ids = {member.pk for member in family}
    result['agreement_ids'] = [str(member.pk) for member in family]
    result['review_pending'] = any(member.completeness_revision != member.content_revision for member in family)
    result['unresolved_warnings'] = [dict(warning, agreement_id=str(member.pk)) for member in family for warning in (member.completeness_snapshot or {}).get('unresolved_warnings', [])]
    result['source_warnings'] = [warning for member in family for warning in member.source_warnings]
    all_visible = list(visible_agreements(actor))
    if not include_archived:
        all_visible = [member for member in all_visible if not member.archived_at]
    ids, visible_ids = set(), set()
    for member in all_visible:
        revision_ids = list(member.stable_terms.filter(published_revision__isnull=False).values_list('published_revision_id', flat=True)) if reviewer else [__import__('uuid').UUID(x) for x in member.completeness_snapshot.get('term_revision_ids', [])]
        visible_ids.update(revision_ids)
        if member.pk in family_ids:
            ids.update(revision_ids)
    # Negative authority remains global; positive records require a visible snapshot.
    edges = list(ReplacementEdge.objects.filter(status='confirmed').select_related('successor__published_revision', 'predecessor__published_revision'))
    seeds = set(TermRevision.objects.filter(pk__in=ids).values_list('stable_term_id', flat=True))
    links, successors = [], {}
    for edge in edges:
        successor = edge.successor.published_revision
        if successor and successor.pk in visible_ids and _active(edge.effective_from, edge.effective_to, day) and _matches(edge.scope, context):
            links.append((edge.predecessor_id, edge.successor_id, item is not None and edge.scope['items']['kind'] != 'all'))
            successors[edge.successor_id] = successor.pk
    reached, path_uncertain = _item_admission(seeds, links)
    linked_revision_ids = {successors[stable_id] for stable_id in reached - seeds}
    ids.update(linked_revision_ids)
    # A rejected edit must leave the dated response identical, including the order of conflict pairs.
    rows = list(TermRevision.objects.filter(pk__in=ids, status='validated', withdrawn_at__isnull=True)
                .select_related('stable_term').order_by('stable_term_id', 'pk'))
    rows = [r for r in rows if r.stable_term.published_revision_id and not r.stable_term.retracted_at and _active(r.effective_from,r.effective_to,day) and _matches(r.scope,context)]
    remaining = []
    scoped_uncertain = set()
    for rev in rows:
        suppress = False
        matching_edges = []
        for edge in edges:
            successor = edge.successor.published_revision
            if edge.predecessor_id != rev.stable_term_id or successor is None or not _active(edge.effective_from,edge.effective_to,day) or not _matches(edge.scope,context):
                continue
            matching_edges.append(edge)
            if _conditional(successor) or _conditional(rev):
                scoped_uncertain.add(rev.pk)
                result['conflicts'].append({'kind':'conditional_replacement','predecessor_id':str(rev.stable_term_id),'scope':edge.scope})
                continue
            # Without full context only a full-scope replacement can hide a value.
            whole_scope = _scope_contains(edge.scope,rev.scope)
            fully_scoped = all((context[key] is not None and key != 'items') or edge.scope[key]['kind'] == 'all' for key in context)
            if whole_scope or fully_scoped:
                suppress = True
            else:
                scoped_uncertain.add(rev.pk)
                result['conflicts'].append({'kind':'scope_specific_replacement','predecessor_id':str(rev.stable_term_id),'scope':edge.scope})
            if successor.pk not in visible_ids:
                result['pending_supersession'].append({'predecessor_id':str(rev.stable_term_id),'scope':edge.scope,'status':'superseded-successor-pending-review'})
        if len(matching_edges) > 1:
            result['conflicts'].append({'kind':'competing_successors','predecessor_id':str(rev.stable_term_id),'count':len(matching_edges)})
        if not suppress:
            remaining.append(rev)
    # Include diagnostics from visible agreements contributing replacement terms.
    contributing_ids = {rev.agreement_id for rev in remaining} - family_ids
    for member in all_visible:
        if member.pk not in contributing_ids:
            continue
        result['source_warnings'].extend(member.source_warnings)
        result['review_pending'] |= member.completeness_revision != member.content_revision
        result['unresolved_warnings'].extend(dict(warning, agreement_id=str(member.pk))
            for warning in (member.completeness_snapshot or {}).get('unresolved_warnings', []))
    for index,rev in enumerate(remaining):
        serialized = serialize_term(rev)
        if rev.pk in linked_revision_ids and rev.agreement_id not in family_ids:
            serialized['relationship'] = 'confirmed_replacement_link'
        if rev.pk in scoped_uncertain:
            serialized['applicability_warning'] = 'Replacement applies only in the indicated scope or unresolved source conditions.'
        namespace_uncertain = item is not None and (rev.scope['items']['kind'] != 'all' or rev.stable_term_id in path_uncertain)
        if namespace_uncertain:
            serialized['applicability_warning_codes'] = [ITEM_NAMESPACE_WARNING_CODE]
            serialized['applicability_warning'] = ' '.join(filter(None, [serialized.get('applicability_warning'), ITEM_NAMESPACE_WARNING_MESSAGE]))
        result['conditional_unevaluated' if _conditional(rev) or rev.pk in scoped_uncertain or namespace_uncertain else 'unconditional'].append(serialized)
        for other in remaining[index+1:]:
            if other.category == rev.category and _overlap(other.scope,rev.scope):
                result['conflicts'].append({'kind':'overlapping_terms','stable_term_ids':[str(rev.stable_term_id),str(other.stable_term_id)]})
    if reviewer:
        result['drafts'] = [serialize_term(r) for r in TermRevision.objects.filter(agreement_id__in=family_ids,status='draft')]
    return result


@transaction.atomic
def completeness_review(actor, agreement_id):
    """Read one coherent reviewer-only decision set under the mutation lock."""
    require_role(actor, 'reviewer')
    # A short serialized read keeps IDs/counters coherent; never seed state on GET.
    if not DomainLock.objects.select_for_update().filter(pk=1).exists():
        raise Conflict('Domain lock is missing; ask IT to inspect initialization.')
    require_role(actor, 'reviewer')
    a = _agreement(agreement_id)
    if not visible_agreements(actor).filter(pk=a.pk).exists():
        raise Unavailable('Agreement unavailable.')
    from .completeness import review_state
    rows, _ = review_state(a)
    ids = {c['citation_id'] for row in rows for c in row['revision'].source_citations}
    citations = {str(c.pk): c for c in SourceCitation.objects.filter(pk__in=ids)}
    return {'agreement': _metadata_record(a), 'rows': [{
        'stable_term_id': str(row['term'].pk), 'latest_revision_id': str(row['revision'].pk),
        'published_revision_id': str(row['term'].published_revision_id) if row['term'].published_revision_id else None,
        'category': row['revision'].category, 'status': row['revision'].status,
        'candidate': row['candidate'], 'citations': [
            {'id': str(citations[c['citation_id']].pk), 'document_id': str(citations[c['citation_id']].document_id),
             'locator': citations[c['citation_id']].locator}
            for c in row['revision'].source_citations if c['citation_id'] in citations],
    } for row in rows]}
