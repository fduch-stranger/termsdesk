"""Read-only HTML projections of already authorized/sanitized dictionaries."""
from datetime import date, timedelta
from urllib.parse import urlencode

from dateutil.relativedelta import relativedelta

STATES = (
    ('incomplete', 'Details incomplete', 'Confirm the supplier and the dates before approving terms.'),
    ('pending', 'In review', 'Terms are being captured or changed. Finance users see the last published version, if any.'),
    ('reviewed', 'Published', 'Approved and published. Read any conditions and unclear clauses before applying a term.'),
    ('archived', 'Archived', 'Kept for reference; not shown in current searches.'),
    ('other', 'Other', 'Review state is not recognized. Ask Finance to check this record.'),
)
STATUS_KEYS = {'unresolved metadata': 'incomplete', 'review required': 'pending', 'review pending': 'pending', 'validated': 'reviewed', 'archived': 'archived'}
COUNTERS = {'candidates': 'Files found', 'imported': 'Imported', 'deduplicated': 'Duplicates', 'failed': 'File issues', 'rows': 'Rows', 'observed': 'Observed', 'inactive': 'Inactive', 'unmatched': 'Unmatched', 'mapped': 'Mapped', 'proposals': 'Draft proposals'}
# Same labels as datedCategories in app.js (asserted by tests/test_workflow_ux.py).
CATEGORY_LABELS = {'payment': 'Payment terms', 'prices': 'Prices & discounts', 'rebates': 'Rebate', 'promotions': 'Promotion',
                   'funding': 'Supplier funding', 'consignment': 'Commission (consignment)', 'returns': 'Returns',
                   'obligations': 'Other obligations', 'renewal': 'Contract period & notice', 'other': 'Other clause'}
# Workflow stages keyed by STATES keys; archived/other sit beside the strip.
STAGES = (
    (1, None, 'Contract received', 'Administrator, then contract controller', 'The contract file is imported unchanged and linked to an agreement.'),
    (2, 'incomplete', 'Set up agreement', 'Contract controller', 'Supplier, dates and type, and for an amendment the agreement it changes.'),
    (3, 'pending', 'Capture and approve terms', 'Contract controller', 'Each trading term with its quote and page, checked against the contract and approved.'),
    (4, 'reviewed', 'Published to Finance', 'Finance users', 'Finance users look up the approved terms, with their conditions and contract page.'),
)
OFF_STRIP = ('archived', 'other')
KIND_LABELS = {'master': 'Master agreement', 'amendment': 'Amendment', 'price_schedule': 'Price schedule', 'promotion': 'Promotion',
               'rebate': 'Rebate agreement', 'other': 'Other document'}
TERM_STATUS_LABELS = {'draft': 'Draft', 'validated': 'Approved', 'rejected': 'Rejected'}
ORIGIN_LABELS = {'manual': 'Entered by a contract controller', 'ai': 'Proposed by extraction'}


def agreement(record, reviewer=False):
    row = dict(record)
    key = STATUS_KEYS.get(record.get('status'), 'other')
    _, label, explanation = next(state for state in STATES if state[0] == key)
    if key == 'other':
        explanation += ' Recorded state: ' + str(record.get('status', 'Not reported'))
    url = '/agreements/' + str(record['id']) + '/'
    actions = {
        'incomplete': ('Check agreement details', '#agreement-details'),
        'pending': ('Continue review', '#review-queue') if reviewer else ('View published version', '#dated-terms'),
        'reviewed': ('Find dated terms', '#dated-terms'),
        'archived': ('Open retained record', ''),
        'other': ('Open agreement', ''),
    }
    action, fragment = actions[key]
    reasons = []
    if key == 'incomplete': reasons.append('Agreement details are incomplete')
    if record.get('review_pending'): reasons.append('Changes waiting for approval')
    if record.get('source_warnings'): reasons.append('The contract file needs checking')
    if record.get('unresolved_warnings'): reasons.append('Some clauses are unclear: check them')
    stage = next((s for s in STAGES if s[1] == key), None)
    row.update(state_key=key, state_label=label, state_explanation=explanation,
               stage_label=stage[2] if stage else None, stage_number=stage[0] if stage else None,
               kind_label=KIND_LABELS.get(record.get('kind'), str(record.get('kind') or '').replace('_', ' ').capitalize()),
               url=url, action_label=action, action_url=url + fragment, attention_reasons=reasons,
               source_warning_labels=[warning.replace('_', ' ') if isinstance(warning, str) else warning for warning in record.get('source_warnings', [])])
    return row


def register(records, reviewer, query, supplier_id, archive, view, limited):
    rows = [agreement(record, reviewer) for record in records]
    columns = [dict(key=key, label=label, explanation=explanation,
                    agreements=[row for row in rows if row['state_key'] == key])
               for key, label, explanation in STATES]
    for column in columns: column['count'] = len(column['agreements'])
    counts = {column['key']: column['count'] for column in columns}
    stages = [dict(number=n, label=label, actor=actor, explanation=text, count=counts[key] if key else None,
                   waiting=key in ('incomplete', 'pending') and bool(counts[key]))
              for n, key, label, actor, text in STAGES]
    beside = [column for column in columns if column['key'] in OFF_STRIP and column['count']]
    filters = {'archive': archive, 'supplier_id': supplier_id, 'q': query, 'view': view}
    def link(**changes): return '/?' + urlencode({**filters, **changes})
    return dict(agreements=rows, state_columns=columns, stages=stages, stages_beside=beside,
                attention=[row for row in rows if row['attention_reasons']],
                displayed_count=len(rows), agreements_limited=limited, view=view,
                list_url=link(view='list'), board_url=link(view='board'),
                active_url=link(archive='active'), archived_url=link(archive='archived'))


def term_status(revision):
    """Readable state (TZ workflow-ux WF06): drafts stay actionable; retraction outranks withdrawal."""
    retracted = bool(revision.stable_term.retracted_at)
    if revision.status == 'draft':
        return 'Draft (term currently retracted)' if retracted else 'Draft'
    if retracted:
        return 'Retracted'
    if revision.withdrawn_at:
        return 'Withdrawn'
    return TERM_STATUS_LABELS.get(revision.status, 'Status: ' + str(revision.status))


def refine_next(row, drafts):
    """Reviewer home: replace the generic pending reason with the concrete next step (drafts = open draft terms)."""
    if row.get('state_key') != 'pending':
        return row
    reasons = [r for r in row['attention_reasons'] if r != 'Changes waiting for approval']
    url = row['url']
    if drafts:
        reasons.insert(0, f"{drafts} draft{'' if drafts == 1 else 's'} to check and approve")
        row.update(action_label='Approve drafts', action_url=url + '#review-queue')
    else:
        reasons.insert(0, 'Terms approved; not published yet')
        row.update(action_label='Final check', action_url=url + 'completeness/')
    row['attention_reasons'] = reasons
    return row


def origin_label(latest, earlier=()):
    """Keep AI provenance visible after a reviewer saves the proposal as their own revision."""
    if latest.origin == 'manual' and any(r.origin == 'ai' for r in earlier):
        return 'Proposed by AI, checked by a contract controller'
    return ORIGIN_LABELS.get(latest.origin, 'Origin: ' + str(latest.origin))


def term_queue(terms):
    """Latest revision per stable term (highest revision regardless of status), in WF06 queue order."""
    groups = {}
    for revision in terms:
        groups.setdefault(revision.stable_term_id, []).append(revision)
    queue = []
    for revisions in groups.values():
        revisions.sort(key=lambda r: r.revision, reverse=True)
        latest, earlier = revisions[0], revisions[1:]
        wording = latest.typed_value.get('source_wording') if isinstance(latest.typed_value, dict) else None
        queue.append(dict(
            revision=latest, category_label=CATEGORY_LABELS.get(latest.category, str(latest.category).replace('_', ' ').capitalize()),
            status_label=term_status(latest), actionable_draft=latest.status == 'draft',
            source_wording=wording, origin_label=origin_label(latest, earlier),
            earlier=[dict(revision=r, status_label=term_status(r)) for r in earlier]))
    queue.sort(key=lambda e: (e['category_label'], str(getattr(e['revision'].stable_term, 'created_at', '')), str(e['revision'].stable_term_id)))
    return queue


def next_step(record, queue, documents, reviewer):
    """Single next action for a reviewer from already-loaded data (TZ workflow-ux §2); None otherwise."""
    if not reviewer:
        return None
    status = record.get('status')
    url = '/agreements/' + str(record['id']) + '/'
    if status not in ('unresolved metadata', 'review required', 'validated'):
        return None
    if not documents:
        return dict(text='Next: attach the contract', href='#source-evidence', label='Attach contract')
    if status == 'unresolved metadata':
        if record.get('kind') == 'amendment' and record.get('relationship_status') != 'confirmed':
            return dict(text='Next: confirm the parent agreement', href='#agreement-details', label='Confirm parent')
        return dict(text='Next: confirm supplier, dates and type', href='#agreement-details', label='Check details', offer_ai_details=True)
    if status == 'validated':
        return dict(text='Published to Finance. Read any conditions and unclear clauses before applying a term.',
                    href='#dated-terms', label='Terms on a date')
    if not queue:
        return dict(text='Next: add the first term', href=url + 'terms/new/', label='Add term', offer_ai=True)
    drafts = [entry for entry in queue if entry['actionable_draft']]
    if drafts:
        count = len(drafts)
        return dict(text=f'Next: check and approve {count} draft' + ('s' if count != 1 else ''),
                    href=url + 'terms/' + str(drafts[0]['revision'].id) + '/', label='Start checking')
    if any(getattr(d, 'validation_policy', None) == 'pdf-isolated-pages-v1' for d in documents):
        return dict(text='Publishing is blocked: attachments inside the file are not checked yet.', href=None, label=None)
    if any(not getattr(d, 'parse_complete', False) or not getattr(d, 'segments', None) for d in documents):
        return dict(text='Publishing is blocked: a contract file was not fully read. Ask IT to check the import.', href=None, label=None)
    another = dict(secondary_href=url + 'terms/new/', secondary_label='Add another term')
    if any(getattr(d, 'coverage_missing', None) for d in documents):
        return dict(text='Next: mark the pages as read. Add any terms still missing first.', href='#record-coverage', label='Mark pages as read', **another)
    return dict(text='Next: final check, then publish to Finance.', href=url + 'completeness/', label='Final check', **another)


def tracker(record, documents, reviewer):
    """Four steps with exactly one current step; None for readers and archived/unknown records."""
    status = record.get('status')
    if not reviewer or status not in ('unresolved metadata', 'review required', 'validated'):
        return None
    done = [bool(documents), status != 'unresolved metadata', status == 'validated', status == 'validated']
    current = next((i for i, flag in enumerate(done) if not flag), len(done) - 1)
    return [dict(number=n, label=label, done=done[i], current=i == current, complete=all(done))
            for i, (n, _, label, _, _) in enumerate(STAGES)]


def job(safe_record):
    """Accept only views.operational_job output; never a model or raw payload."""
    row = dict(safe_record)
    result = safe_record['result']
    status = safe_record['status']
    label, guidance = {
        'pending': ('Queued', 'Wait for processing, then refresh this page.'),
        'running': ('Processing', 'Wait for processing, then refresh this page.'),
        'retry': ('Retry scheduled', 'Wait for processing, then refresh this page.'),
        'failed': ('Failed', 'Ask IT to investigate using this job ID before retrying.'),
        'succeeded': ('Completed', 'Import finished. A contract controller captures and approves the terms next.'),
    }.get(status, ('Status unavailable', 'Ask IT to investigate using this job ID before retrying.'))
    if status == 'succeeded' and (result.get('failed', 0) > 0 or result.get('failures')):
        label = 'Completed with file issues'
        guidance = 'Ask a Finance reviewer to inspect the file issues using this job ID. After correction, request a new import deliberately.'
    if result.get('complete') is False:
        guidance += ' Enumeration is incomplete. Ask IT to investigate before relying on these results.'
    if safe_record.get('error_code') == 'extraction_reconciliation_required' or any(f.get('code') == 'extraction_reconciliation_required' for f in result.get('failures', [])):
        guidance = 'Ask IT to reconcile the previous extraction before submitting again.'
    row.update(status_label=label, guidance=guidance,
               counters=[{'label': label, 'value': result[key]} for key, label in COUNTERS.items() if type(result.get(key)) is int],
               enumeration='Complete' if result.get('complete') is True else 'Incomplete' if result.get('complete') is False else 'Not reported')
    return row


# ---------------------------------------------------------------- Coming up
# Read-only dates calculated from validated terms and confirmed agreement dates. No reminders,
# owners or dismiss state: the list is recomputed on every page load.

PERIOD_UNITS = {'day': 'days', 'week': 'weeks', 'month': 'months', 'year': 'years'}
SOON_DAYS = 120  # the 120-day step of the 180/120/90/30 reminders in the research report


def _day(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _duration(value):
    if not isinstance(value, dict) or value.get('unit') not in PERIOD_UNITS or not isinstance(value.get('value'), int) or value['value'] < 1:
        return None
    return value


def _span(duration):
    return f"{duration['value']} {duration['unit']}{'' if duration['value'] == 1 else 's'}"


def _relative(days):
    if days < 0:
        return f"{-days} day{'' if days == -1 else 's'} ago"
    if days == 0:
        return 'today'
    if days < 60:
        return f"in {days} day{'' if days == 1 else 's'}"
    return f'in about {round(days / 30.4)} months'


def coming_up(entries, today, horizon_months=12, recent_days=30):
    """Upcoming notice and end dates. entries: [(agreement row, dated-term rows valid today)]."""
    items = []
    for row, terms in entries:
        base = {'agreement': row.get('title'), 'url': row.get('url'), 'supplier': row.get('supplier_name')}
        renews = False
        for term in terms:
            value = term.get('typed_value')
            if term.get('category') != 'renewal' or not isinstance(value, dict) or value.get('auto_renewal') is not True:
                continue
            end = _day((value.get('period') or {}).get('end_exclusive')) or _day(term.get('effective_to')) or _day(row.get('effective_to'))
            if end is None:
                continue
            renews = True
            last_day = end - timedelta(days=1)
            evidence = (term.get('evidence') or [{}])[0]
            quote = {'text': evidence.get('exact_supporting_text'), 'page': (evidence.get('locator') or {}).get('page') or (evidence.get('locator') or {}).get('paragraph')}
            renewal, notice = _duration(value.get('renewal_period')), _duration(value.get('notice_period'))
            if notice:
                items.append(dict(base, date=last_day - relativedelta(**{PERIOD_UNITS[notice['unit']]: notice['value']}), kind='notice',
                                  headline='Last day to give notice, or it renews automatically',
                                  detail=f'{_span(notice)} before the term ends on {last_day.day} {last_day:%b %Y}. Calculated from the clause; check its exact wording.',
                                  quote=quote))
            items.append(dict(base, date=end, kind='renews', headline='Renews automatically' + (f' for {_span(renewal)}' if renewal else ''),
                              detail=f'Unless notice was given. The current term ends on {last_day.day} {last_day:%b %Y}.', quote=quote))
        end = _day(row.get('effective_to'))
        if end and not renews:
            items.append(dict(base, date=end - timedelta(days=1), kind='ends', headline='Agreement ends',
                              detail='No approved automatic renewal is recorded for this agreement.', quote=None))
    window = [i for i in items if today - timedelta(days=recent_days) <= i['date'] <= today + relativedelta(months=horizon_months)]
    for item in window:
        days = (item['date'] - today).days
        item.update(days=days, when=_relative(days), passed=days < 0, soon=0 <= days <= SOON_DAYS)
    return sorted(window, key=lambda i: (i['date'], str(i['agreement'])))


AUDIT_ACTIONS = {
    'agreement.created': 'Agreement created', 'agreement.metadata': 'Details saved', 'agreement.supplier': 'Supplier set',
    'agreement.document_attached': 'Contract file attached', 'agreement.parent_confirmed': 'Parent agreement confirmed',
    'agreement.archived': 'Agreement archived', 'agreement.completeness_confirmed': 'Published to Finance',
    'coverage.manual': 'Pages marked as read', 'citation.created': 'Quote added',
    'term.created': 'Term added', 'term.proposed_by_ai': 'Proposed by AI', 'term.edited': 'Term changed',
    'term.validated': 'Term approved', 'term.rejected': 'Draft rejected', 'term.retracted': 'Term withdrawn from Finance',
    'replacement.confirmed': 'Replacement confirmed', 'replacement.revoked': 'Replacement revoked',
    'document.original_restricted': 'Original file opened', 'document.preview_page_viewed': 'Contract page viewed',
}


def audit_rows(events, agreement, revisions, documents, users, suppliers, parents):
    """Readable audit lines for the history page. The stored events are shown unchanged under Technical details."""
    def category(revision):
        return CATEGORY_LABELS.get(revision.category, str(revision.category).replace('_', ' ').capitalize())
    by_revision = {str(r.pk): r for r in revisions}
    by_stable = {}
    for r in revisions:
        by_stable.setdefault(str(r.stable_term_id), r)
    def revision_number(value):
        r = by_revision.get(str(value))
        return f'revision {r.revision}' if r else 'an earlier revision'
    rows = []
    for e in events:
        refs = e.references if isinstance(e.references, dict) else {}
        oid = str(e.object_id)
        if oid == str(agreement.pk):
            what = 'Agreement'
        elif oid in by_revision:
            what = f'{category(by_revision[oid])} · revision {by_revision[oid].revision}'
        elif oid in by_stable:
            what = category(by_stable[oid])
        else:
            what = 'Replacement' if e.action.startswith('replacement.') else ''
        summary = ''
        if e.action == 'agreement.supplier':
            summary = suppliers.get(str(refs.get('supplier_id')), 'Supplier')
        elif e.action == 'agreement.document_attached':
            summary = documents.get(str(refs.get('document_id')), 'Contract file')
        elif e.action == 'agreement.parent_confirmed':
            summary = 'Changes ' + parents.get(str(refs.get('parent_id')), 'the parent agreement')
        elif e.action == 'term.edited':
            summary = 'Replaces ' + revision_number(refs.get('previous_revision_id'))
        elif e.action == 'term.validated':
            previous = refs.get('previous_published_revision_id')
            summary = 'Replaces published ' + revision_number(previous) if previous else 'First published version of this term'
        elif e.action == 'coverage.manual':
            pages = [str(s).split(':')[-1] for s in refs.get('reviewed_segments') or []]
            summary = documents.get(str(refs.get('document_id')), 'Contract file') + (': page' + ('s ' if len(pages) != 1 else ' ') + ', '.join(pages) if pages else '')
            if refs.get('reason'):
                summary += ' · ' + str(refs['reason'])
        elif e.action == 'agreement.completeness_confirmed':
            decisions = len(refs.get('review_dispositions') or [])
            summary = f'{decisions} draft decision' + ('s' if decisions != 1 else '') if decisions else 'No open drafts'
        elif e.action in ('term.retracted', 'agreement.archived') and refs.get('reason'):
            summary = 'Reason: ' + str(refs['reason'])
        rows.append(dict(event=e, action_label=AUDIT_ACTIONS.get(e.action, e.action), object_label=what, summary=summary,
                         actor_name=users.get(str(e.actor_identifier), e.actor_identifier)))
    return rows
