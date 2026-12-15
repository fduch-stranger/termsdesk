"""Same-origin UI and API. All content mutations use the reviewed service layer."""
import hashlib
import json
import io
import os
import stat
import re
import uuid
from datetime import date, timedelta
from functools import wraps
from pathlib import Path
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView
from django.core.exceptions import ObjectDoesNotExist, ValidationError, RequestDataTooBig
from django.db import transaction, connection
from django.http import JsonResponse, FileResponse, HttpResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from . import models, services, access, presentation
from .domain_errors import DomainError, Forbidden


def api(fn):
    @wraps(fn)
    def wrapped(request,*args,**kwargs):
        cid=str(uuid.uuid4())
        try:
            return fn(request,*args,**kwargs)
        except RequestDataTooBig:
            return JsonResponse({'code':'payload_too_large','message':'Request exceeds size limit; shorten explanations and use compact JSON.','field_errors':{},'correlation_id':cid},status=400)
        except DomainError as e:
            return JsonResponse({'code':e.code,'message':str(e),'field_errors':e.field_errors,'correlation_id':cid},status=e.status)
        except (ValueError,TypeError,ValidationError,KeyError) as e:
            return JsonResponse({'code':getattr(e,'code','validation_error'),'message':'Check the submitted fields.','field_errors':{'input':str(e)},'correlation_id':cid},status=getattr(e,'status',400))
        except ObjectDoesNotExist:
            return JsonResponse({'code':'not_found','message':'Record unavailable.','field_errors':{},'correlation_id':cid},status=404)
    return wrapped


def body(request):
    if request.content_type != 'application/json': raise ValueError('Expected JSON')
    if int(request.META.get('CONTENT_LENGTH') or 0)>2_000_000 or len(request.body)>2_000_000:
        error=DomainError('Request exceeds size limit; shorten explanations and use compact JSON.')
        error.code='payload_too_large'
        raise error
    value=json.loads(request.body)
    if not isinstance(value,dict): raise ValueError('Expected object')
    return value


def content_access(request):
    if not access.can_read_content(request.user): raise Forbidden('A reviewer or reader role is required.')


def agreement_dict(actor,a):
    return services.agreement_record(actor,a)


def archive_filter(qs, request):
    """Default register is active; archived evidence requires an explicit filter."""
    mode = request.GET.get('archive', 'active')
    if mode not in {'active', 'archived', 'all'}:
        raise ValueError('Archive must be active, archived or all.')
    return qs if mode == 'all' else qs.filter(archived_at__isnull=(mode == 'active'))


def supplier_filter(qs, request):
    value = request.GET.get('supplier_id', '')
    if not value:
        return qs
    supplier_id = str(uuid.UUID(value))
    field = 'supplier_id' if access.has_role(request.user, 'reviewer') else 'completeness_snapshot__agreement__supplier_id'
    return qs.filter(**{field: supplier_id})


def reader_supplier_ids(actor):
    return {snapshot['agreement']['supplier_id'] for snapshot in access.visible_agreements(actor).filter(archived_at__isnull=True).values_list('completeness_snapshot', flat=True) if snapshot['agreement'].get('supplier_id')}


from .jobs import SAFE_JOB_CODES


def operational_job(job):
    """Never expose paths, prompts, payloads or arbitrary result strings to operators."""
    raw = job.result if isinstance(job.result, dict) else {}
    result = {key: value for key, value in raw.items() if key in {'candidates','imported','deduplicated','failed','rows','observed','inactive','unmatched','mapped','proposals'} and type(value) is int and value >= 0}
    if raw.get('validation_policy') in {'legacy-pdf-v1', 'pdf-static-signature-v1'}:
        result['validation_policy'] = raw['validation_policy']
    if isinstance(raw.get('parser_version'), str) and len(raw['parser_version']) <= 32 and re.fullmatch(r'[0-9]+(?:[.][0-9]+){1,3}', raw['parser_version']):
        result['parser_version'] = raw['parser_version']
    if type(raw.get('complete')) is bool:
        result['complete'] = raw['complete']
    for key in ('extraction_run_id',):
        try:
            result[key] = str(uuid.UUID(raw[key]))
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
    if isinstance(raw.get('document_ids'), list):
        document_ids = []
        for value in raw['document_ids']:
            try:
                document_ids.append(str(uuid.UUID(value)))
            except (ValueError, TypeError, AttributeError):
                pass
        result['document_ids'] = document_ids
    if isinstance(raw.get('failures'), list):
        result['failures'] = [{'code': entry.get('code') if entry.get('code') in SAFE_JOB_CODES else 'worker_error'} for entry in raw['failures'] if isinstance(entry, dict)]
    return {'id': str(job.pk), 'kind': job.kind, 'status': job.status,
            'error_code': job.error_code if job.error_code in SAFE_JOB_CODES else ('worker_error' if job.error_code else ''), 'result': result}


def paginated(qs,request,serialize):
    limit=min(max(int(request.GET.get('limit',50)),1),200)
    if request.GET.get('cursor'): qs=qs.filter(id__gt=uuid.UUID(request.GET['cursor']))
    rows=list(qs.order_by('id')[:limit+1])
    return JsonResponse({'items':[serialize(x) for x in rows[:limit]],'next_cursor':str(rows[limit-1].id) if len(rows)>limit else None})


class ThrottledLoginView(LoginView):
    template_name='contracts/login.html'
    def get_form(self,form_class=None):
        form=super().get_form(form_class);form.label_suffix='';return form  # labels without colons, as elsewhere
    def post(self,request,*args,**kwargs):
        key=hashlib.sha256((request.POST.get('username','').casefold()+'|'+request.META.get('REMOTE_ADDR','')).encode()).hexdigest()
        with transaction.atomic():
            models.LoginThrottle.objects.get_or_create(key=key)
            entry=models.LoginThrottle.objects.select_for_update().get(key=key)
            if entry.window_start < timezone.now()-timedelta(minutes=15): entry.failures=0;entry.window_start=timezone.now()
            if entry.failures>=5:
                r=HttpResponse('Too many sign-in attempts. Try again in 15 minutes.',status=429);r['Retry-After']='900';return r
            entry.failures+=1;entry.save()
        response=super().post(request,*args,**kwargs)
        if response.status_code==302: models.LoginThrottle.objects.filter(key=key).update(failures=0)
        return response


@api
@require_http_methods(['GET','POST'])
def agreements(request):
    if request.method=='POST':
        p=body(request);a=services.create_agreement(actor=request.user,title=p['title'],kind=p['kind']);return JsonResponse(agreement_dict(request.user,a),status=201)
    content_access(request)
    qs=supplier_filter(archive_filter(access.visible_agreements(request.user),request),request)
    if request.GET.get('q'):
        # Reader search operates on confirmed snapshot title rather than unpublished metadata.
        if access.has_role(request.user,'reviewer'): qs=qs.filter(title__icontains=request.GET['q'])
        else: qs=qs.filter(completeness_snapshot__agreement__title__icontains=request.GET['q'])
    return paginated(qs,request,lambda a:agreement_dict(request.user,a))


@api
@require_http_methods(['GET','PATCH'])
def agreement_api(request,agreement_id):
    if request.method=='PATCH':
        p=body(request);expected=p.pop('expected_revision');supplier=p.pop('supplier_id',None)
        # One "Save details" form: the supplier and the metadata are saved together or not at all.
        with transaction.atomic():
            if supplier:
                expected=services.assign_supplier(actor=request.user,agreement_id=agreement_id,supplier_id=supplier,expected_revision=expected).revision
            a=services.update_agreement(actor=request.user,agreement_id=agreement_id,expected_revision=expected,**p)
        return JsonResponse(agreement_dict(request.user,a))
    content_access(request);a=access.visible_agreements(request.user).get(pk=agreement_id);return JsonResponse(agreement_dict(request.user,a))


@api
@require_http_methods(['GET','POST'])
def agreement_action(request,agreement_id,action):
    if action=='terms' and request.method=='GET': return dated(request,agreement_id)
    if request.method!='POST': return JsonResponse({'code':'method_not_allowed'},status=405)
    access.require_role(request.user,'reviewer')
    p=body(request)
    actions={'documents':services.attach_document,'supplier':services.assign_supplier,'parent':services.confirm_parent,'confirm-completeness':services.confirm_completeness,'archive':services.archive_agreement,'coverage/manual':services.manual_coverage}
    if action=='terms':
        envelope=p.pop('envelope',None)
        if envelope is None:
            envelope={k:p.pop(k) for k in ('schema_version','typed_value','citations','effective_from','effective_to','scope')}
        t=services.create_term(actor=request.user,agreement_id=agreement_id,envelope=envelope,**p)
        return JsonResponse({'id':str(t.id),'stable_term_id':str(t.stable_term_id),'revision':t.revision,'status':t.status},status=201)
    if action not in actions: return JsonResponse({'code':'not_found'},status=404)
    result=actions[action](actor=request.user,agreement_id=agreement_id,**p)
    return JsonResponse({'id':str(getattr(result,'id',agreement_id)),'revision':getattr(result,'revision',None),'ok':True})


@api
@require_http_methods(['GET'])
def dated(request,agreement_id):
    content_access(request)
    if len(request.GET.getlist('item')) > 1:
        raise ValueError('Supply item only once.')
    as_of=date.fromisoformat(request.GET.get('as_of',date.today().isoformat()))
    return JsonResponse(services.dated_terms(actor=request.user,agreement_id=agreement_id,as_of=as_of,include_archived=request.GET.get('archive') in {'archived','all'},**{k:request.GET[k] for k in ('item','store','channel') if k in request.GET}))


@api
@require_http_methods(['POST'])
def stable_term_retract(request, stable_term_id):
    access.require_role(request.user, 'reviewer')
    stable = services.retract_term(actor=request.user, stable_term_id=stable_term_id, **body(request))
    return JsonResponse({'id': str(stable.pk), 'status': 'retracted'})


@api
@require_http_methods(['PATCH','POST'])
def term_action(request,revision_id,action='edit'):
    access.require_role(request.user,'reviewer');p=body(request)
    mapping={'edit':services.edit_term,'validate':services.validate_term,'reject':services.reject_term,'retract':services.retract_term}
    if action not in mapping:return JsonResponse({'code':'not_found'},status=404)
    if action=='retract':
        rev=models.TermRevision.objects.get(pk=revision_id)
        t=services.retract_term(actor=request.user,stable_term_id=rev.stable_term_id,**p)
    else:
        t=mapping[action](actor=request.user,revision_id=revision_id,**p)
    return JsonResponse({'id':str(t.id),'revision':getattr(t,'revision',None),'status':getattr(t,'status','retracted')})


@api
@require_http_methods(['GET'])
def term_editor_state(request, revision_id):
    access.require_role(request.user, 'reviewer')
    from django.db.models import F
    original = models.TermRevision.objects.get(pk=revision_id)
    # One statement reads the current revision and publication pointer together.
    latest = models.TermRevision.objects.select_related('stable_term').get(
        stable_term_id=original.stable_term_id, revision=F('stable_term__revision'))
    return JsonResponse({'id': str(latest.pk), 'revision': latest.revision,
        'status': latest.status, 'envelope': latest.envelope(),
        'current_head': str(latest.stable_term.published_revision_id) if latest.stable_term.published_revision_id else None})


@api
@require_http_methods(['POST'])
def citations(request):
    access.require_role(request.user,'reviewer');p=body(request)
    c=services.create_citation(actor=request.user,**p)
    return JsonResponse({'id':str(c.id)},status=201)


@api
@require_http_methods(['POST'])
def replacement(request,edge_id=None):
    access.require_role(request.user,'reviewer');p=body(request)
    edge=services.revoke_replacement(actor=request.user,edge_id=edge_id,**p) if edge_id else services.confirm_replacement(actor=request.user,**p)
    return JsonResponse({'id':str(edge.id),'revision':edge.revision,'status':edge.status})


@api
@require_http_methods(['GET'])
def source(request,document_id):
    content_access(request);doc=access.visible_documents(request.user).get(pk=document_id)
    if doc.validation_policy == 'pdf-isolated-pages-v1':
        services.audit(request.user,'document.original_restricted',doc)
        return JsonResponse({'code':'original_restricted','message':'This original is retained for IT access; use the derived page preview.'},status=403)
    if doc.media_type == 'application/pdf' and not settings.PDF_ORIGINAL_DOWNLOAD_ENABLED:
        return JsonResponse({'code': 'pdf_access_disabled', 'message': 'PDF access is temporarily disabled by IT; retained evidence is unchanged.'}, status=503)
    # Imported blobs have one SHA-256 basename; never accept database path traversal.
    if not re.fullmatch(r'[0-9a-f]{64}', doc.sha256) or doc.local_blob_key != doc.sha256:
        return JsonResponse({'code':'evidence_integrity','message':'Evidence integrity check failed.'},status=503)
    root_fd = None
    blob_fd = None
    try:
        root_fd = os.open(settings.EVIDENCE_ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        blob_fd = os.open(doc.local_blob_key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd)
        info = os.fstat(blob_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size != doc.byte_size or not 0 <= info.st_size <= 50 * 1024 * 1024:
            raise OSError('Invalid evidence file')
        with os.fdopen(blob_fd, 'rb') as stream:
            blob_fd = None
            data = stream.read(50 * 1024 * 1024 + 1)
        if len(data) != doc.byte_size or hashlib.sha256(data).hexdigest() != doc.sha256:
            raise OSError('Evidence hash mismatch')
    except OSError:
        return JsonResponse({'code':'evidence_integrity','message':'Retained evidence is unavailable or failed its integrity check.'},status=503)
    finally:
        if blob_fd is not None:
            os.close(blob_fd)
        if root_fd is not None:
            os.close(root_fd)
    # Stream the verified snapshot, never reopen a mutable pathname after checking.
    return FileResponse(io.BytesIO(data), content_type=doc.media_type,
        as_attachment=True, filename='source'+('.pdf' if doc.media_type=='application/pdf' else '.docx'))



@api
@require_http_methods(['GET'])
def schema_api(request):
    access.require_role(request.user,'reviewer')
    from .schemas import commercial_json_schema
    return JsonResponse(commercial_json_schema())


@api
@require_http_methods(['POST'])
def enqueue_api(request,kind,agreement_id=None):
    access.require_job_role(request.user,kind)
    from .jobs import enqueue
    p=body(request)
    if agreement_id:p['agreement_id']=str(agreement_id)
    key=request.headers.get('Idempotency-Key')
    if not key:raise ValueError('Idempotency-Key required')
    allowed={'parse':{'document_id'},'import':{'root_id','scope'},'extract':{'agreement_id','document_ids'}}
    if set(p)-allowed[kind]:raise ValueError('Unsupported fields')
    job=enqueue(actor=request.user,endpoint=request.path,key=key,kind=kind,payload=p)
    return JsonResponse({'job_id':str(job.id),'status':job.status},status=202)


@api
@require_http_methods(['GET'])
def job_api(request,job_id):
    if not access.can_import(request.user):access.require_role(request.user,'administrator')
    j=models.Job.objects.get(pk=job_id);access.require_job_role(request.user,j.kind)
    return JsonResponse(operational_job(j))






@api
def index(request):
    if request.method == 'GET' and access.has_role(request.user, 'administrator') and not access.can_read_content(request.user):
        return redirect('/jobs/')  # Administrator-only accounts have no content view (WF09).
    content_access(request)
    if request.method=='POST':
        a=services.create_agreement(actor=request.user,title=request.POST.get('title',''),kind=request.POST.get('kind','master'));return redirect('/agreements/'+str(a.id)+'/')
    qs=supplier_filter(archive_filter(access.visible_agreements(request.user),request),request)
    query=request.GET.get('q','').strip()
    if query:qs=qs.filter(**{('title__icontains' if access.has_role(request.user,'reviewer') else 'completeness_snapshot__agreement__title__icontains'):query})
    visible = archive_filter(access.visible_agreements(request.user), request)
    if query:
        visible = visible.filter(**{('title__icontains' if access.has_role(request.user, 'reviewer') else 'completeness_snapshot__agreement__title__icontains'): query})
    if access.has_role(request.user, 'reviewer'):
        supplier_ids = list(visible.filter(supplier_id__isnull=False).order_by('supplier_id').values_list('supplier_id', flat=True).distinct()[:201])
    else:
        supplier_ids = [value for value in visible.filter(completeness_snapshot__agreement__supplier_id__isnull=False).exclude(completeness_snapshot__agreement__supplier_id=None).order_by('completeness_snapshot__agreement__supplier_id').values_list('completeness_snapshot__agreement__supplier_id', flat=True).distinct()[:201] if value]
    supplier_options_limited = len(supplier_ids) > 200
    supplier_ids = supplier_ids[:200]
    selected_supplier = request.GET.get('supplier_id')
    if selected_supplier and supplier_filter(visible, request).exists():
        supplier_ids.append(str(uuid.UUID(selected_supplier)))
    suppliers = models.Supplier.objects.filter(id__in=supplier_ids).order_by('display_name', 'legal_entity', 'vendor_account')
    matches = list(qs.order_by('-created_at', '-id')[:201])
    reviewer = access.has_role(request.user, 'reviewer')
    view = 'board' if request.GET.get('view') == 'board' else 'list'
    supplier_id = str(uuid.UUID(request.GET['supplier_id'])) if request.GET.get('supplier_id') else ''
    archive = request.GET.get('archive', 'active')
    context = presentation.register([agreement_dict(request.user, a) for a in matches[:200]],
                                    reviewer, query, supplier_id, archive, view, len(matches) > 200)
    if reviewer:
        latest = {}
        for agreement_id, stable, revision, status in models.TermRevision.objects.filter(agreement_id__in=[r['id'] for r in context['agreements']]).values_list('agreement_id', 'stable_term_id', 'revision', 'status'):
            if revision > latest.get(stable, (None, 0, None))[1]:
                latest[stable] = (str(agreement_id), revision, status)
        drafts = {}
        for agreement_id, _, status in latest.values():
            drafts[agreement_id] = drafts.get(agreement_id, 0) + (status == 'draft')
        for row in context['agreements']:
            presentation.refine_next(row, drafts.get(str(row['id']), 0))
        context['attention'] = [row for row in context['agreements'] if row['attention_reasons']]
    names={str(sup.id): sup.display_name for sup in models.Supplier.objects.filter(id__in=[r.get('supplier_id') for r in context['agreements'] if r.get('supplier_id')])}
    for row in context['agreements']: row['supplier_name']=names.get(str(row.get('supplier_id')))
    # Stage 1 lives outside the agreement register: count imported files no agreement links to yet.
    unlinked = access.visible_documents(request.user).filter(agreementdocument__isnull=True).count() if reviewer and archive == 'active' else 0
    context.update(reviewer=reviewer, query=query, suppliers=suppliers, unlinked_documents=unlinked,
                   supplier_options_limited=supplier_options_limited,
                   supplier_id=supplier_id, archive=archive)
    context['coming_up'] = presentation.coming_up(_coming_up_entries(request.user, context['agreements']), date.today()) if archive == 'active' else []
    return render(request, 'contracts/index.html', context)


def _coming_up_entries(actor, rows):
    """(row, validated terms valid today) for agreements that can carry an end or renewal date."""
    entries = []
    for row in rows:
        if row.get('state_key') in ('incomplete', 'archived') or not row.get('effective_to'):
            continue
        result = services.dated_terms(actor=actor, agreement_id=row['id'], as_of=date.today())
        entries.append((row, result['unconditional'] + result['conditional_unevaluated']))
    return entries


def _demo_ai_label():
    from . import ai_extraction
    return ai_extraction.label() if ai_extraction.enabled() else ''


def supplier_agreements(actor, supplier_id):
    """Visible, non-archived agreements of one supplier (reviewers: current supplier; readers: confirmed snapshot)."""
    qs=access.visible_agreements(actor).filter(archived_at__isnull=True)
    if access.has_role(actor,'reviewer'):
        return qs.filter(supplier_id=supplier_id).order_by('title')
    return qs.filter(completeness_snapshot__agreement__supplier_id=str(supplier_id)).order_by('title')


@api
def supplier_terms_page(request):
    """Cross-agreement lookup: every applicable term of one supplier on one date."""
    content_access(request)
    reviewer=access.has_role(request.user,'reviewer')
    visible=access.visible_agreements(request.user).filter(archived_at__isnull=True)
    ids=(visible.filter(supplier_id__isnull=False).values_list('supplier_id',flat=True) if reviewer else
         [v for v in visible.values_list('completeness_snapshot__agreement__supplier_id',flat=True) if v])
    suppliers=models.Supplier.objects.filter(id__in=set(ids)).order_by('display_name')
    selected=request.GET.get('supplier_id','')
    return render(request,'contracts/supplier_terms.html',{'suppliers':suppliers,'selected':selected,
        'as_of':request.GET.get('as_of') or date.today().isoformat()})


@api
def supplier_terms_api(request,supplier_id):
    content_access(request)
    as_of=date.fromisoformat(request.GET.get('as_of',date.today().isoformat()))
    suppliers = models.Supplier.objects.all()
    if not access.has_role(request.user, 'reviewer'):
        suppliers = suppliers.filter(pk__in=reader_supplier_ids(request.user))
    supplier = suppliers.get(pk=supplier_id)
    agreements=[]
    for a in supplier_agreements(request.user,supplier_id):
        record=services.agreement_record(request.user,a)
        agreements.append({'id':str(a.pk),'title':record.get('title'),'status':record.get('status'),
                           'result':services.dated_terms(actor=request.user,agreement_id=a.pk,as_of=as_of)})
    return JsonResponse({'supplier':{'id':str(supplier.pk),'name':supplier.display_name},'as_of':as_of.isoformat(),'agreements':agreements})


def _ai_step(request, agreement_id, work, ok_message, fragment):
    """Demo AI assistants: run one step, report the outcome as a message, and go back to the page."""
    access.require_role(request.user, 'reviewer')
    from . import ai_extraction
    a = access.visible_agreements(request.user).get(pk=agreement_id)
    try:
        message = work(ai_extraction, a)
        messages.info(request, message or ok_message)
    except DomainError as error:
        messages.error(request, str(error))
    return redirect('/agreements/' + str(a.pk) + '/' + fragment)


@api
@require_http_methods(['POST'])
def suggest_details(request, agreement_id):
    def work(ai, a):
        request.session['ai_details:' + str(a.pk)] = ai.suggest_details(request.user, a)
        return None
    return _ai_step(request, agreement_id, work, 'AI filled in the details from the contract. Check each value, then click Save details.', '#agreement-details')


@api
@require_http_methods(['POST'])
def check_missing(request, agreement_id):
    def work(ai, a):
        findings = ai.find_missing(request.user, a)
        request.session['ai_missing:' + str(a.pk)] = findings
        return (f'AI found {len(findings)} clause{"s" if len(findings) != 1 else ""} that no trading term covers yet.' if findings
                else 'AI found no commercial clause that is not covered yet.')
    return _ai_step(request, agreement_id, work, '', 'completeness/#ai-missing')


@api
@require_http_methods(['POST'])
def add_missing(request, agreement_id, index):
    access.require_role(request.user, 'reviewer')
    from . import ai_extraction
    a = access.visible_agreements(request.user).get(pk=agreement_id)
    key = 'ai_missing:' + str(a.pk)
    findings = request.session.get(key) or []
    if not 0 <= index < len(findings):
        messages.error(request, 'That finding is no longer available. Run the check again.')
        return redirect('/agreements/' + str(a.pk) + '/completeness/#ai-missing')
    try:
        draft = ai_extraction.add_missing(request.user, a, findings[index])
    except DomainError as error:
        messages.error(request, str(error))
        return redirect('/agreements/' + str(a.pk) + '/completeness/#ai-missing')
    request.session[key] = findings[:index] + findings[index + 1:]
    messages.info(request, 'Draft added from the AI check. Fill in what the clause says, then approve it.')
    return redirect('/agreements/' + str(a.pk) + '/terms/' + str(draft.pk) + '/')


@api
@require_http_methods(['POST'])
def propose_terms(request,agreement_id):
    """Demo only: AI proposes draft terms from the attached sources."""
    access.require_role(request.user,'reviewer')
    from . import ai_extraction
    a=access.visible_agreements(request.user).get(pk=agreement_id)
    if a.completeness_revision is not None and a.completeness_revision==a.content_revision:
        messages.error(request,'This agreement is published. To change it, add or change a term by hand.')
        return redirect('/agreements/'+str(a.pk)+'/')
    created,dropped=ai_extraction.run(request.user,a)
    note=f' {dropped} proposal{"s" if dropped!=1 else ""} dropped because the quote was not found on the page.' if dropped else ''
    messages.info(request,(f'AI proposed {created} draft term{"s" if created!=1 else ""}. Check each one against the contract before approving it.' if created
                           else 'AI found no new clauses to propose. Add terms manually.')+note)
    return redirect('/agreements/'+str(a.pk)+'/#review-queue')


@api
def detail(request,agreement_id):
    content_access(request);a=access.visible_agreements(request.user).get(pk=agreement_id)
    reviewer=access.has_role(request.user,'reviewer')
    docs=access.agreement_documents(request.user,a)
    terms=list(models.TermRevision.objects.filter(agreement=a).select_related('stable_term').order_by('stable_term_id','-revision')) if reviewer else []
    # Attach picker (reviewers): visible documents not yet on this agreement, unlinked first; presentation only.
    attachable=[]
    if reviewer:
        linked=set(models.AgreementDocument.objects.values_list('document_id',flat=True).distinct())
        here=set(models.AgreementDocument.objects.filter(agreement=a).values_list('document_id',flat=True))
        for d in access.visible_documents(request.user).exclude(pk__in=here).order_by('-created_at')[:200]:
            attachable.append({'id':str(d.pk),'name':d.original_filename,'unlinked':d.pk not in linked})
        attachable.sort(key=lambda d:(not d['unlinked'],))
    record=presentation.agreement(agreement_dict(request.user,a), reviewer)
    docs=list(docs); queue=presentation.term_queue(terms)
    for d in docs:  # coverage form labels: 'page:1' -> 'Page 1'; unreviewed segments preselected
        d.segment_options=[(seg, seg.split(':',1)[0].capitalize()+' '+seg.split(':',1)[-1] if ':' in seg else seg, seg in (d.coverage_missing or [])) for seg in (d.segments or [])]
    return render(request,'contracts/detail.html',{'agreement':record,'documents':docs,'terms':terms,'queue':queue,'next_step':presentation.next_step(record,queue,docs,reviewer),'tracker':presentation.tracker(record,docs,reviewer),'review_first':reviewer and record.get('status') in ('unresolved metadata','review required'),'attachable':attachable,'demo_ai_label':_demo_ai_label() if reviewer else '','suggest':request.session.pop('ai_details:'+str(a.pk),None) if reviewer else None,'kind_options':presentation.KIND_LABELS,'reviewer':reviewer,'effective_last_day':(date.fromisoformat(record['effective_to'])-timedelta(days=1)).isoformat() if record.get('effective_to') else '','kind_label':presentation.KIND_LABELS.get(record.get('kind'),str(record.get('kind') or '')),'agreement_supplier_id':a.supplier_id,'suppliers':models.Supplier.objects.filter(active=True).order_by('legal_entity','vendor_account')[:200] if reviewer else [],'parents':access.visible_agreements(request.user).exclude(pk=a.id)[:200] if reviewer else [],'today':date.today().isoformat()})


@api
def document_list(request):
    content_access(request)
    reviewer=access.has_role(request.user,'reviewer')
    documents=list(access.visible_documents(request.user).select_related('knowledge').order_by('-created_at')[:200])
    # Presentation-only: which visible agreements each document is linked to (one query).
    links={}
    visible=access.visible_agreements(request.user)
    for link in models.AgreementDocument.objects.filter(document__in=documents,agreement__in=visible).select_related('agreement').order_by('agreement__title'):
        links.setdefault(link.document_id,[]).append(link.agreement)
    for d in documents: d.linked_agreements=links.get(d.id,[])
    return render(request,'contracts/documents.html',{'documents':documents,'administrator':access.has_role(request.user,'administrator'),'reviewer':reviewer})


@api
@require_http_methods(['POST'])
def start_agreement(request,document_id):
    """Reviewer convenience: create an agreement for one retained document and attach it (two existing services)."""
    access.require_role(request.user,'reviewer')
    doc=access.visible_documents(request.user).get(pk=document_id)
    title=' '.join(w[:1].upper()+w[1:] for w in Path(doc.original_filename).stem.replace('_',' ').replace('-',' ').split())[:256] or 'New agreement'
    with transaction.atomic():
        a=services.create_agreement(request.user,title,'master')
        services.attach_document(request.user,a.pk,doc.pk,'primary',a.revision)
    return redirect('/agreements/'+str(a.pk)+'/')


@api
@require_http_methods(['GET'])
def import_failures(request, job_id=None):
    access.require_role(request.user, 'reviewer')
    from django.core.paginator import Paginator
    guidance = {
        'unsupported_format': 'Request a PDF copy from the document owner; retain the original.',
        'source_unavailable_or_symlink': 'Ask IT to restore read access and provide a regular file instead of a symbolic link.',
        'empty_document': 'Ask the document owner for a non-empty document copy; retain the original.',
        'source_segment_limit': 'Ask IT to review the document segment limit before retrying.',
        'file_size_limit': 'Ask IT to review the file-size limit or obtain a smaller copy; retain the original.',
        'page_limit': 'Ask IT to review the page limit or obtain a bounded document copy; retain the original.',
        'pdf_structure_unsupported': 'Ask the document owner for a compatible PDF copy; retain the original.',
        'parser_timeout': 'Ask IT to inspect parser limits before retrying.',
        'parser_failed': 'Ask the document owner to check the file opens correctly and ask IT to inspect the parser.',
    }
    if job_id is None:
        jobs = models.Job.objects.filter(kind='import').order_by('-created_at', '-id')
        return render(request, 'contracts/import_failures.html', {
            'page': Paginator(jobs, 25).get_page(request.GET.get('page')),
        })
    job = models.Job.objects.get(pk=job_id, kind='import')
    raw = job.result if isinstance(job.result, dict) else {}
    failures = raw.get('failures', [])
    rows = []
    for entry in failures if isinstance(failures, list) else []:
        if not isinstance(entry, dict):
            continue
        raw_code = entry.get('code')
        code = raw_code if isinstance(raw_code, str) and raw_code in SAFE_JOB_CODES else 'worker_error'
        path = entry.get('relative_path')
        rows.append({'path': path if isinstance(path, str) else 'File identifier unavailable',
                     'code': code, 'guidance': guidance.get(code, 'Ask IT to investigate this failure using the job ID before retrying.')})
    return render(request, 'contracts/import_failures.html', {
        'job': job, 'page': Paginator(rows, 50).get_page(request.GET.get('page')),
    })


@api
def jobs_page(request):
    administrator=access.has_role(request.user,'administrator')
    if not administrator:access.require_job_role(request.user,'import')
    jobs=models.Job.objects.all() if administrator else models.Job.objects.filter(kind='import')
    return render(request,'contracts/jobs.html',{'administrator':administrator,'jobs':[presentation.job(operational_job(job)) for job in jobs.order_by('-created_at')[:100]]})




def editor_citations(term, documents):
    """Presentation-only (workflow-ux WF07): documents cited by the envelope and nested evidence.

    One batched query; nothing here enters the saved envelope."""
    if not term:
        return [], False, 0
    ids=set()
    def walk(value):
        if isinstance(value,dict):
            if isinstance(value.get('citation_id'),str): ids.add(value['citation_id'])
            for item in value.values(): walk(item)
        elif isinstance(value,list):
            for item in value: walk(item)
    walk(term.source_citations); walk(term.typed_value)
    valid=set()
    for value in ids:
        try: valid.add(str(uuid.UUID(value)))
        except ValueError: pass
    found=dict((str(pk),str(doc)) for pk,doc in models.SourceCitation.objects.filter(pk__in=valid).values_list('pk','document_id')) if valid else {}
    attached={str(d.pk) for d in documents}
    unattached=sum(1 for value in ids if found.get(value) not in attached)
    cited=sorted({doc for doc in found.values() if doc in attached})
    return cited, bool(ids) and unattached == 0, unattached


def citation_labels(term):
    """Presentation-only option text for evidence selectors: 'p. N: quote'. Never saved."""
    if not term:
        return {}
    ids=set()
    def walk(value):
        if isinstance(value,dict):
            if isinstance(value.get('citation_id'),str): ids.add(value['citation_id'])
            for item in value.values(): walk(item)
        elif isinstance(value,list):
            for item in value: walk(item)
    walk(term.source_citations); walk(term.typed_value)
    valid=[]
    for value in ids:
        try: valid.append(str(uuid.UUID(value)))
        except ValueError: pass
    out={}
    for c in models.SourceCitation.objects.filter(pk__in=valid):
        where=c.locator.get('page') or c.locator.get('paragraph') if isinstance(c.locator,dict) else None
        text=' '.join(str(c.exact_supporting_text).split())
        out[str(c.pk)]=(f'p. {where}: ' if where else '')+(text[:80]+'…' if len(text)>80 else text)
    return out


def approved_evidence(term):
    """Quotes of an approved term for its read-only view, in the term's own order. Presentation only."""
    if not term or term.status!='validated':
        return None
    ids=[c.get('citation_id') for c in term.source_citations or [] if isinstance(c,dict) and isinstance(c.get('citation_id'),str)]
    valid=[]
    for value in ids:
        try: valid.append(str(uuid.UUID(value)))
        except ValueError: pass
    found={str(c.pk):c for c in models.SourceCitation.objects.filter(pk__in=valid)}
    return [{'citation_id':i,'document_id':str(found[i].document_id),'locator':found[i].locator,'exact_supporting_text':found[i].exact_supporting_text}
            for i in valid if i in found]


@api
def editor(request,agreement_id,revision_id=None):
    access.require_role(request.user,'reviewer');a=models.Agreement.objects.get(pk=agreement_id)
    term=models.TermRevision.objects.get(pk=revision_id,agreement=a) if revision_id else None
    from .schemas import commercial_json_schema
    documents=access.visible_documents(request.user).filter(agreementdocument__agreement=a).distinct()
    cited_docs,resolved,unattached=editor_citations(term,documents)
    labels=citation_labels(term)
    single=[str(d.pk) for d in documents][:2] if not term else []
    return render(request,'contracts/editor.html',{'category_label':presentation.CATEGORY_LABELS.get(term.category,term.category) if term else '','agreement':agreement_dict(request.user,a),'documents':documents,'categories':presentation.CATEGORY_LABELS,'term':term,'initial_envelope':term.envelope() if term else None,'schema':commercial_json_schema(),'current_head':str(term.stable_term.published_revision_id) if term and term.stable_term.published_revision_id else None,'editor_config':{'approvedEvidence':approved_evidence(term),'agreementId':str(a.id),'agreementRevision':a.revision,'termId':str(term.id) if term else None,'termRevision':term.revision if term else None,'currentHead':str(term.stable_term.published_revision_id) if term and term.stable_term.published_revision_id else None,'citedDocuments':cited_docs,'citationsResolved':resolved,'citedUnattached':unattached,'citationLabels':labels,'singleDocument':single[0] if len(single)==1 else None}})


def live(request):return JsonResponse({'status':'alive'})
def ready(request):
    from .health import evidence_ready, jobs_ready
    if not evidence_ready() or not jobs_ready():
        return JsonResponse({'status':'unavailable'}, status=503)
    return JsonResponse({'status':'ready'})


def revision_history_record(revision):
    record=services.serialize_term(revision)
    record.update(withdrawn_at=revision.withdrawn_at.isoformat() if revision.withdrawn_at else None,action_actor_id=str(revision.action_actor_id) if revision.action_actor_id else None,
        action_time=revision.action_time.isoformat() if revision.action_time else None,
        rejection_reason=revision.rejection_reason,previous_revision_id=str(revision.previous_revision_id) if revision.previous_revision_id else None,
        is_published_head=revision.stable_term.published_revision_id==revision.pk)
    return record


def agreement_audit_events(agreement):
    from django.db.models import Q
    stable_ids=list(models.StableTerm.objects.filter(agreement=agreement).values_list('pk',flat=True))
    revision_ids=list(models.TermRevision.objects.filter(agreement=agreement).values_list('pk',flat=True))
    edge_ids=list(models.ReplacementEdge.objects.filter(Q(predecessor_id__in=stable_ids)|Q(successor_id__in=stable_ids)).values_list('pk',flat=True))
    ids={str(value) for value in [agreement.pk,*stable_ids,*revision_ids,*edge_ids]}
    return models.AuditEvent.objects.filter(object_id__in=ids)


def audit_record(event):
    return {'id':str(event.pk),'actor_identifier':event.actor_identifier,'action':event.action,
        'object_id':event.object_id,'revision':event.revision,'timestamp':event.created_at.isoformat(),
        'references':event.references,'correlation_id':str(event.correlation_id)}


@api
@require_http_methods(['GET'])
def agreement_history_api(request,agreement_id):
    access.require_role(request.user,'reviewer')
    agreement=models.Agreement.objects.get(pk=agreement_id)
    return paginated(agreement_audit_events(agreement),request,audit_record)


@api
@require_http_methods(['GET'])
def term_history_api(request,stable_term_id):
    access.require_role(request.user,'reviewer')
    term=models.StableTerm.objects.get(pk=stable_term_id)
    return paginated(term.revisions.select_related('stable_term').all(),request,revision_history_record)


@api
@require_http_methods(['GET'])
def history_page(request,agreement_id):
    access.require_role(request.user,'reviewer')
    agreement=models.Agreement.objects.get(pk=agreement_id)
    events=list(agreement_audit_events(agreement).order_by('-created_at')[:200])
    revisions=list(models.TermRevision.objects.filter(agreement=agreement).select_related('stable_term','action_actor').order_by('stable_term_id','-revision')[:200])
    # Readable names on screen; the stored audit records are unchanged and shown under Technical details.
    users={str(u.pk):u.username for u in User.objects.filter(pk__in=[e.actor_identifier for e in events if str(e.actor_identifier).isdigit()])}
    documents={str(link.document_id):link.document.original_filename for link in models.AgreementDocument.objects.filter(agreement=agreement).select_related('document')}
    suppliers={str(x.pk):x.display_name for x in models.Supplier.objects.filter(pk__in=[e.references.get('supplier_id') for e in events if isinstance(e.references,dict) and e.references.get('supplier_id')])}
    parents={str(x.pk):x.title for x in models.Agreement.objects.filter(pk__in=[e.references.get('parent_id') for e in events if isinstance(e.references,dict) and e.references.get('parent_id')])}
    for r in revisions:
        r.category_label=presentation.CATEGORY_LABELS.get(r.category,str(r.category).replace('_',' ').capitalize())
        r.status_label=presentation.TERM_STATUS_LABELS.get(r.status,str(r.status).capitalize())
        r.origin_label=presentation.ORIGIN_LABELS.get(r.origin,r.origin)
    return render(request,'contracts/history.html',{'agreement':agreement_dict(request.user,agreement),'revisions':revisions,
        'audit_rows':presentation.audit_rows(events,agreement,revisions,documents,users,suppliers,parents)})


@api
@require_http_methods(['GET','POST'])
def replacements_page(request,agreement_id):
    """Signed choice tokens bind the reviewed publication heads; POST uses services."""
    from django.core import signing
    from django.db.models import Q
    from .domain_errors import Conflict
    access.require_role(request.user,'reviewer')
    agreement=models.Agreement.objects.get(pk=agreement_id)
    salt='termsdesk.replacement-choice'
    error=None;status=200
    entered={key:request.POST.get(key,'') for key in ('predecessor','successor','effective_from','effective_to','scope','reason')}
    if request.method=='POST':
        try:
            action=request.POST.get('action')
            if action=='confirm':
                try:
                    predecessor=signing.loads(entered['predecessor'],salt=salt,max_age=3600)
                    successor=signing.loads(entered['successor'],salt=salt,max_age=3600)
                except signing.BadSignature as exc:
                    raise Conflict('The selected publication heads expired or changed. Reload and compare before confirming.') from exc
                # Both endpoints are constrained to the supplier shown on this page.
                selected=models.StableTerm.objects.filter(pk__in=[predecessor['id'],successor['id']],agreement__supplier_id=agreement.supplier_id)
                if not agreement.supplier_id or selected.count()!=2 or not selected.filter(agreement=agreement).exists():
                    raise DomainError('Choose two distinct published terms for this confirmed supplier.')
                services.confirm_replacement(request.user,predecessor['id'],successor['id'],
                    entered['effective_from'],entered['effective_to'] or None,json.loads(entered['scope']),
                    predecessor['revision'],successor['revision'])
                messages.success(request,'Replacement confirmed. Only its reviewed date and scope intersection changes precedence.')
            elif action=='revoke':
                try:
                    token=signing.loads(request.POST.get('edge',''),salt=salt,max_age=3600)
                except signing.BadSignature as exc:
                    raise Conflict('The replacement revision expired. Reload and compare before revoking.') from exc
                edge=models.ReplacementEdge.objects.select_related('predecessor__agreement','successor__agreement').get(pk=token['id'])
                if agreement.pk not in {edge.predecessor.agreement_id,edge.successor.agreement_id}:
                    raise DomainError('This replacement is not attached to the selected agreement.')
                services.revoke_replacement(request.user,edge.pk,token['revision'],entered['reason'])
                messages.success(request,'Replacement revoked; retained history remains available.')
            else:
                raise DomainError('Choose a supported replacement action.')
            return redirect(f'/agreements/{agreement.pk}/replacements/')
        except (DomainError,ValueError,KeyError,TypeError) as exc:
            status=getattr(exc,'status',400)
            error=str(exc) if isinstance(exc,DomainError) else 'Check the entered dates, scope and selected records.'
    published=models.StableTerm.objects.filter(agreement__supplier_id=agreement.supplier_id,published_revision__isnull=False).select_related('agreement','published_revision') if agreement.supplier_id else models.StableTerm.objects.none()
    choices=[]
    for term in published.order_by('agreement__title','id'):
        revision=term.published_revision
        choices.append({'token':signing.dumps({'id':str(term.pk),'revision':revision.revision},salt=salt),
            'term':term,'revision':revision,'label':f'{term.agreement.title} · {revision.category} · revision {revision.revision} · {str(term.pk)[:8]}',
            'preview':json.dumps(revision.envelope(),indent=2,ensure_ascii=False)})
    edges=[]
    for edge in models.ReplacementEdge.objects.filter(Q(predecessor__agreement=agreement)|Q(successor__agreement=agreement)).select_related('predecessor__agreement','successor__agreement').order_by('-created_at'):
        edges.append({'edge':edge,'token':signing.dumps({'id':str(edge.pk),'revision':edge.revision},salt=salt),'scope':json.dumps(edge.scope,indent=2)})
    if not entered['scope']:
        entered['scope']=json.dumps({key:{'kind':'all'} for key in ('items','stores','channels')},indent=2)
    return render(request,'contracts/replacements.html',{'agreement':agreement_dict(request.user,agreement),
        'choices':choices,'edges':edges,'entered':entered,'error':error},status=status)

@api
@require_http_methods(['GET'])
def pdf_preview(request, document_id):
    content_access(request)
    document = access.visible_documents(request.user).get(pk=document_id)
    if document.validation_policy == 'pdf-isolated-pages-v1':
        from .preview_storage import validate_manifest, PreviewIntegrityError
        from .parsing import get_parsed_segments, ParseFailure
        disabled = not (settings.PDF_PREVIEW_ENABLED and settings.PDF_ISOLATED_PREVIEW_ENABLED)
        try:
            manifest = validate_manifest(document.preview_manifest,document.sha256,document.page_count)
        except PreviewIntegrityError:
            return JsonResponse({'code':'preview_integrity','message':'Derived preview unavailable. Ask IT to restore verified evidence.'},status=503)
        try: segments = get_parsed_segments(document)
        except ParseFailure: segments = []
        return render(request,'contracts/isolated_preview.html',{'document':document,'disabled':disabled,
            'page_data':{'count':len(manifest['pages']),'base':f'/api/v1/documents/{document.pk}/preview-pages/',
                         'text':{r['segment_id']:r['text'] for r in segments}}},status=503 if disabled else 200)
    if document.media_type == 'application/pdf':
        disabled = not (settings.PDF_PREVIEW_ENABLED and settings.PDF_ORIGINAL_DOWNLOAD_ENABLED)
        return render(request, 'contracts/pdf_preview.html', {'document': document, 'pdf_disabled': disabled,
            'download_enabled': settings.PDF_ORIGINAL_DOWNLOAD_ENABLED,
            'has_external_links': document.validation_metadata.get('URI_annotations', False)}, status=503 if disabled else 200)
    from .parsing import get_parsed_segments, ParseFailure
    try: segments = get_parsed_segments(document)
    except ParseFailure: segments = []
    return render(request, 'contracts/docx_preview.html', {'document': document, 'segments': segments})


@api
@require_http_methods(['GET'])
def preview_page(request, document_id, page):
    content_access(request)
    document=access.visible_documents(request.user).get(pk=document_id)
    if document.validation_policy != 'pdf-isolated-pages-v1':
        return JsonResponse({'code':'not_found'},status=404)
    if not (settings.PDF_PREVIEW_ENABLED and settings.PDF_ISOLATED_PREVIEW_ENABLED):
        return JsonResponse({'code':'pdf_access_disabled'},status=503)
    if not re.fullmatch(r'[1-9][0-9]{0,2}',page):return JsonResponse({'code':'not_found'},status=404)
    from django.core.cache import cache
    key=f'preview-rate:{request.user.pk}:{int(timezone.now().timestamp())//60}'
    if cache.add(key,1,timeout=65):count=1
    else:
        try:count=cache.incr(key)
        except ValueError:cache.set(key,1,timeout=65);count=1
    if count>120:return JsonResponse({'code':'rate_limited'},status=429)
    from .preview_storage import verified_preview_page, PreviewIntegrityError
    try:data=verified_preview_page(document,int(page))
    except IndexError:return JsonResponse({'code':'not_found'},status=404)
    except PreviewIntegrityError:return JsonResponse({'code':'preview_integrity','message':'Derived preview unavailable. Ask IT to restore verified evidence.'},status=503)
    services.audit(request.user,'document.preview_page_viewed',document,page=int(page))
    response=HttpResponse(data,content_type='image/png')
    response['Cache-Control']='no-store';response['X-Content-Type-Options']='nosniff'
    return response


@api
@require_http_methods(['GET'])
def completeness_page(request, agreement_id):
    access.require_role(request.user, 'reviewer')
    try:
        review = services.completeness_review(request.user, agreement_id)
    except DomainError as error:
        return render(request, 'contracts/completeness.html', {'review_error': str(error), 'error_code': error.code}, status=error.status)
    for row in review['rows']:
        row['category_label'] = presentation.CATEGORY_LABELS.get(row['category'], str(row['category']).replace('_', ' ').capitalize())
        row['status_label'] = presentation.TERM_STATUS_LABELS.get(row['status'], str(row['status']).capitalize())
        for citation in row['citations']:
            locator = citation['locator'] if isinstance(citation['locator'], dict) else {}
            citation['where'] = (f"page {locator['page']}" if locator.get('page') else
                                 f"paragraph {locator['paragraph']}" if locator.get('paragraph') else 'contract')
    return render(request, 'contracts/completeness.html', {'review': review, 'demo_ai_label': _demo_ai_label(), 'agreement_id': str(agreement_id),
                                                           'ai_missing': request.session.get('ai_missing:' + str(agreement_id))})
