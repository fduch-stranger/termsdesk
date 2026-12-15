"""Explicit clause coverage decisions; callers hold the domain lock and check access."""
import json
import uuid
from django.db.models import OuterRef, Subquery, Exists
from . import models
from .domain_errors import DomainError, Conflict

REVIEW_LIMIT = 500
WARNING_LABEL = 'Unresolved clause — this warning does not replace published terms'


def fail(code, message, fields=None, conflict=False):
    error = (Conflict if conflict else DomainError)(message, fields)
    error.code = code
    raise error


def review_state(agreement, enforce=True):
    latest_id = models.TermRevision.objects.filter(stable_term_id=OuterRef('pk')).order_by('-revision').values('pk')[:1]
    terms = list(models.StableTerm.objects.filter(agreement=agreement).select_related('published_revision').annotate(latest_id=Subquery(latest_id), has_unwithdrawn=Exists(models.TermRevision.objects.filter(stable_term_id=OuterRef('pk'),status='validated',withdrawn_at__isnull=True))))
    latest = {row.pk: row for row in models.TermRevision.objects.filter(pk__in=[t.latest_id for t in terms if t.latest_id])}
    rows, anomalies = [], []
    for term in terms:
        revision, head = latest.get(term.latest_id), term.published_revision
        invalid = []
        if not revision: invalid.append('missing_revision')
        elif revision.revision != term.revision: invalid.append('counter_mismatch')
        if revision and revision.agreement_id != agreement.pk: invalid.append('latest_agreement')
        if head and (head.stable_term_id != term.pk or head.agreement_id != agreement.pk or head.status != 'validated' or head.withdrawn_at or term.retracted_at): invalid.append('invalid_head')
        if not head and term.has_unwithdrawn: invalid.append('missing_published_head')
        if revision and revision.status not in {'draft', 'rejected', 'validated'}: invalid.append('unknown_status')
        if revision and revision.status == 'validated':
            if head and head.pk != revision.pk: invalid.append('validated_latest_not_head')
            if not head and not (term.retracted_at and revision.withdrawn_at): invalid.append('missing_withdrawal')
        if invalid:
            anomalies.append({'stable_term_id': str(term.pk), 'invariants': invalid})
        elif revision.status != 'validated' or not head:
            rows.append({'term': term, 'revision': revision, 'candidate': revision.status != 'draft'})
    if agreement.revision >= 2147483647 or (agreement.completeness_snapshot is not None and agreement.completeness_revision == agreement.content_revision and any(row['candidate'] for row in rows) and agreement.content_revision >= 2147483647):
        anomalies.append({'agreement_id': str(agreement.pk), 'invariants': ['counter_exhausted']})
    if enforce and anomalies:
        fail('completeness_integrity_error', 'IT must investigate clause state before completeness can be confirmed.', {'terms': anomalies}, True)
    if enforce and len(rows) > REVIEW_LIMIT:
        fail('completeness_review_limit', 'This agreement exceeds the 500-row review limit. Ask IT to review capacity; no partial confirmation is allowed.')
    return rows, anomalies


def canonical_id(value, nullable=False):
    if nullable and value is None: return None
    if not isinstance(value, str): raise ValueError('Expected a UUID string.')
    try: parsed = str(uuid.UUID(value))
    except (ValueError, AttributeError): raise ValueError('Expected a UUID string.') from None
    if parsed != value: raise ValueError('Expected a canonical UUID string.')
    return value


def validate_decisions(agreement, rows, dispositions, warnings, actor, now):
    dispositions = [] if dispositions is None else dispositions
    warnings = [] if warnings is None else warnings
    candidates = {str(row['term'].pk): row for row in rows if row['candidate']}
    by_id = {str(row['term'].pk): row for row in rows}
    if not isinstance(dispositions, list) or len(dispositions) > REVIEW_LIMIT:
        raise DomainError('Dispositions must be an array of at most 500 entries.')
    decisions = {}
    for entry in dispositions:
        if not isinstance(entry, dict) or set(entry) != {'stable_term_id','latest_revision_id','published_revision_id','outcome','note'}:
            raise DomainError('Each disposition requires term and revision IDs, outcome and explanation only.')
        sid = canonical_id(entry['stable_term_id'])
        canonical_id(entry['latest_revision_id']); canonical_id(entry['published_revision_id'], True)
        note = entry['note']
        if entry['outcome'] not in ('discarded','unresolved') or not isinstance(note, str) or not note.strip():
            raise DomainError('Choose discarded or unresolved and provide an explanation.')
        note = note.strip()
        try:
            valid_size = len(note) <= 500 and len(note.encode('utf-8')) <= 2000 and len(json.dumps(note, ensure_ascii=False).encode('utf-8')) <= 3002
        except UnicodeEncodeError:
            valid_size = False
        if not valid_size: raise DomainError('Shorten the explanation to at most 500 characters and 2000 UTF-8 bytes.')
        if sid in decisions: raise DomainError('Each clause may have only one disposition.')
        decisions[sid] = dict(entry, note=note, confirmed_by=str(actor.pk), confirmed_at=now.isoformat())
    if set(decisions) != set(candidates):
        fail('dispositions_required', 'Explicit decisions are required for every rejected or withdrawn clause.', {'candidate_ids': sorted(candidates)})
    for sid, entry in decisions.items():
        row = candidates[sid]
        head = str(row['term'].published_revision_id) if row['term'].published_revision_id else None
        if entry['latest_revision_id'] != str(row['revision'].pk) or entry['published_revision_id'] != head:
            raise Conflict('Clause state changed; review the current revision before confirming.')
    required = {sid for sid, row in by_id.items() if not row['candidate']} | {sid for sid, entry in decisions.items() if entry['outcome'] == 'unresolved'}
    if not isinstance(warnings, list) or len(warnings) > REVIEW_LIMIT:
        raise DomainError('Approved unresolved warnings must be an array of at most 500 objects.')
    submitted = {}
    for warning in warnings:
        if not isinstance(warning, dict) or set(warning) != {'stable_term_id','citation_id','category','reason'}:
            raise DomainError('Unresolved warnings allow only term ID, citation locator, category and reason.')
        sid = canonical_id(warning['stable_term_id']); canonical_id(warning['citation_id'])
        if sid in submitted: raise DomainError('Each unresolved clause may appear only once.')
        submitted[sid] = warning
    if set(submitted) != required:
        raise DomainError('Every unresolved material clause needs an explicitly approved warning or resolution.')
    citations = {str(c.pk): c for c in models.SourceCitation.objects.filter(pk__in=[w['citation_id'] for w in warnings]).select_related('document')}
    docs = set(models.AgreementDocument.objects.filter(agreement=agreement).values_list('document_id', flat=True))
    safe = []
    for sid, warning in submitted.items():
        revision = by_id[sid]['revision']; citation = citations.get(warning['citation_id'])
        if (not citation or citation.document_id not in docs or citation.document_hash != citation.document.sha256
                or warning['citation_id'] not in {c['citation_id'] for c in revision.source_citations}
                or warning['category'] != revision.category or warning['reason'] not in {'absent','ambiguous','unreadable','not_applicable'}):
            raise DomainError('Unresolved warning must identify the reviewed clause and its retained source.')
        safe.append({'category': warning['category'], 'reason': warning['reason'], 'citation_id': str(citation.pk),
                     'document_id': str(citation.document_id), 'locator': citation.locator, 'label': WARNING_LABEL})
    return list(decisions.values()), safe
