"""Persistent bounded jobs, request idempotency and lease fencing (AC28)."""
from datetime import timedelta
from hashlib import sha256
import json
import uuid
from pathlib import PurePosixPath

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from .models import Job


SAFE_JOB_CODES = frozenset("""
pdf_structure_unsupported pdf_structure_limit pdf_revision_limit
preview_timeout preview_resource_limit preview_render_failed preview_output_invalid preview_integrity attachments_unreviewed
attempts_exhausted budget_configuration_invalid budget_limit dependency_unavailable
evidence_integrity_failure evidence_unavailable extraction_authorization_lost
extraction_dependency_unavailable extraction_disabled extraction_failed extraction_reconciliation_required
extraction_source_changed extraction_source_unavailable file_size_limit
idempotency_conflict import_failed input_limit_exceeded invalid_extraction_job
invalid_extraction_output invalid_idempotency_key invalid_lease invalid_locator
invalid_payload invalid_selected_content inventory_byte_limit inventory_depth_limit
inventory_limit_exceeded inventory_unavailable lease_lost local_ocr_dependency_unavailable
local_parse_incomplete local_parse_timeout local_parsed_source_invalid local_parser_failed
local_parser_output_invalid local_text_limit page_limit parse_dependency_unavailable
parse_failed parser_failed parser_job_scope_mismatch parser_source_changed
parser_source_hash_mismatch parser_timeout queue_limit request_rate_limit
reservation_already_exists root_unavailable scope_already_running selection_review_required
sensitive_content_review_required source_enumeration_incomplete source_segment_mismatch source_total_mismatch
symlink_root token_limit_missing
unapproved_processing_account unapproved_processing_region unknown_job unknown_root
unsafe_scope unsupported_format worker_error
source_unavailable_or_symlink empty_document source_segment_limit
""".split())


class JobError(ValueError):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


def _lock():
    from .services import lock_domain
    lock_domain()


def _payload(kind, payload):
    if not isinstance(payload, dict):
        raise JobError('invalid_payload', 400)
    allowed = {'import': {'root_id', 'scope'}, 'extract': {'agreement_id', 'document_ids'}, 'parse': {'document_id'}}
    required = {'import': {'root_id'}, 'extract': {'agreement_id', 'document_ids'}, 'parse': {'document_id'}}
    if kind not in allowed or set(payload) - allowed[kind] or required[kind] - set(payload):
        raise JobError('invalid_payload', 400)
    result = dict(payload)
    if kind == 'import':
        result.setdefault('scope', '.')
        if not isinstance(result['root_id'], str) or not result['root_id'] or not isinstance(result['scope'], str):
            raise JobError('invalid_payload', 400)
        scope = PurePosixPath(result['scope'])
        if not result['scope'] or scope.is_absolute() or '..' in scope.parts or '\\' in result['scope'] or '\x00' in result['scope']:
            raise JobError('invalid_payload', 400)
        result['scope'] = str(scope)
    def canonical_uuid(value):
        if not isinstance(value, str):
            raise JobError('invalid_payload', 400)
        try:
            return str(uuid.UUID(value))
        except (ValueError, TypeError, AttributeError):
            raise JobError('invalid_payload', 400) from None
    if kind == 'parse':
        result['document_id'] = canonical_uuid(result['document_id'])
    if kind == 'extract':
        values = result['document_ids']
        if not isinstance(values, list) or not values or len(values) > 1000:
            raise JobError('invalid_payload', 400)
        result['agreement_id'] = canonical_uuid(result['agreement_id'])
        # This schema declares document_ids a selected set. Canonicalize before
        # computing both request identity and the active scope uniqueness key.
        result['document_ids'] = sorted({canonical_uuid(value) for value in values})
        if len(result['document_ids']) > 20:
            raise JobError('invalid_payload', 400)
    return result


@transaction.atomic
def enqueue(actor, endpoint, key, kind, payload):
    from .access import require_job_role
    if not isinstance(key, str) or not key or len(key) > 256:
        raise JobError('invalid_idempotency_key', 400)
    payload = _payload(kind, payload)
    canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False)
    digest = sha256(canonical.encode()).hexdigest()
    _lock()
    require_job_role(actor, kind)
    existing = Job.objects.select_for_update().filter(actor=actor, endpoint=endpoint, idempotency_key=key).first()
    if existing:
        if existing.request_hash != digest or existing.kind != kind:
            raise JobError('idempotency_conflict')
        return existing
    from .health import evidence_ready
    if not evidence_ready():
        raise JobError('evidence_unavailable', 503)
    if Job.objects.filter(status__in=['pending', 'running', 'retry']).count() >= 100:
        raise JobError('queue_limit', 429)
    limit = 5 if kind == 'extract' else 10
    if Job.objects.filter(actor=actor, kind=kind, created_at__gte=timezone.now() - timedelta(hours=1)).count() >= limit:
        raise JobError('request_rate_limit', 429)
    scope_key = digest
    if Job.objects.filter(kind=kind, scope_key=scope_key, status__in=['pending', 'running', 'retry']).exists():
        raise JobError('scope_already_running')
    return Job.objects.create(actor=actor, endpoint=endpoint, idempotency_key=key, kind=kind,
                              payload=payload, request_hash=digest, scope_key=scope_key)


@transaction.atomic
def claim(worker_id=None, *, lease_seconds=300, now=None):
    now = now or timezone.now()
    if not 1 <= lease_seconds <= 3600:
        raise JobError('invalid_lease', 400)
    _lock()
    eligible = Q(status__in=['pending', 'retry']) | Q(status='running', lease_expires_at__lte=now)
    job = Job.objects.select_for_update().filter(eligible).order_by('created_at', 'id').first()
    if not job:
        return None
    if job.attempts >= 3:
        job.status = 'failed'
        job.error_code = 'attempts_exhausted'
        job.finished_at = now
        job.save()
        return None
    job.status = 'running'
    job.attempts += 1
    job.fencing_token += 1
    job.worker_id = worker_id or str(uuid.uuid4())
    job.lease_expires_at = now + timedelta(seconds=lease_seconds)
    if job.kind == 'import':
        from django.conf import settings
        from pypdf import __version__ as parser_version
        from .models import AuditEvent
        if job.attempts == 1:
            job.result = {'validation_policy': settings.PDF_IMPORT_POLICY, 'parser_version': parser_version}
        elif not isinstance(job.result, dict) or job.result.get('validation_policy') not in {'legacy-pdf-v1', 'pdf-static-signature-v1', 'pdf-isolated-pages-v1'} or job.result.get('parser_version') != parser_version:
            # Reclaims preserve the first admission identity. Missing provenance or
            # a parser upgrade needs a new deliberate job, never a silent switch.
            job.status = 'failed'
            job.error_code = 'parser_failed'
            job.finished_at = now
            job.save()
            return None
        AuditEvent.objects.create(actor_identifier='import-worker', action='import.claimed', object_id=str(job.id),
            references={**job.result, 'attempt': job.attempts, 'fencing_token': job.fencing_token})
    job.save()
    return job


def check_fence(job_id, token):
    job = Job.objects.select_for_update().get(pk=job_id)
    if job.status != 'running' or job.fencing_token != token or not job.lease_expires_at or job.lease_expires_at <= timezone.now():
        raise JobError('lease_lost')
    return job


@transaction.atomic
def finish(job_id, token, result):
    job = check_fence(job_id, token)
    job.status = 'succeeded'
    job.result = result
    job.error_code = ''
    job.finished_at = timezone.now()
    job.save(update_fields=['status', 'result', 'error_code', 'finished_at'])
    return job


@transaction.atomic
def fail(job_id, token, code, *, retry=False):
    job = check_fence(job_id, token)
    job.status = 'retry' if retry and job.attempts < 3 else 'failed'
    # Callers pass stable codes; never persist dependency exception text.
    job.error_code = code if code in SAFE_JOB_CODES else 'worker_error'
    job.finished_at = timezone.now() if job.status == 'failed' else None
    job.save(update_fields=['status', 'error_code', 'finished_at'])
    return job


@transaction.atomic
def renew(job_id, token, lease_seconds=300):
    job = check_fence(job_id, token)
    if not 1 <= lease_seconds <= 3600:
        raise JobError('invalid_lease', 400)
    job.lease_expires_at = timezone.now() + timedelta(seconds=lease_seconds)
    job.save(update_fields=['lease_expires_at'])
    return job


def run_once(worker_id=None):
    job = claim(worker_id)
    if job is None:
        return False
    try:
        from .health import evidence_ready
        if not evidence_ready(write=job.kind in ('import', 'parse')):
            raise JobError('evidence_unavailable', 503)
        if job.kind == 'import':
            from .ingestion import import_root
            import_root(job.payload['root_id'], scope=job.payload.get('scope', '.'), job_id=job.id, token=job.fencing_token)
        elif job.kind == 'parse':
            from .parsing import parse_document
            parse_document(job.payload['document_id'], job_id=job.id, token=job.fencing_token)
        elif job.kind == 'extract':
            from .extraction import extract_proposals
            extract_proposals(job.id, job.fencing_token)
        else:
            raise JobError('unknown_job', 400)
    except Exception as exc:
        try:
            fail(job.id, job.fencing_token, getattr(exc, 'code', 'worker_error'))
        except JobError:
            pass  # stale workers must discard output and cannot change new owner state
    return True
