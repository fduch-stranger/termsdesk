"""Reviewer operations shared by the fictional course datasets."""
from copy import deepcopy

from contract_app import services as s
from contract_app.ai_extraction import segments


def agreement(actor, title, kind, supplier, document, **meta):
    a = s.create_agreement(actor, title, kind)
    a = s.assign_supplier(actor, a.pk, supplier.pk, a.revision)
    if meta:
        a = s.update_agreement(actor, a.pk, a.revision, **meta)
    s.attach_document(actor, a.pk, document.pk, 'primary', a.revision)
    a.refresh_from_db()
    return a


def cite(actor, document, _page, text):
    """Cite `text` on the page that contains it (clauses move between pages as the contracts change)."""
    wanted = ' '.join(text.split())
    for locator, page_text in segments(document):
        if wanted in ' '.join(page_text.split()):
            return str(s.create_citation(actor, document.pk, locator, text).pk)
    raise ValueError(f'Fixture citation missing from {document.original_filename}: {text}')


def envelope(typed_value, citation, effective_from, effective_to=None):
    tv = deepcopy(typed_value)
    tv.setdefault('conditions', []); tv.setdefault('exclusions', [])
    unresolved = tv.setdefault('unresolved_fields', [])
    for key, value in tv.items():
        if value is None:
            unresolved.append({'path': '/typed_value/' + key, 'reason': 'not_applicable' if key == 'other_label' else 'absent',
                               'source_note': 'Not stated in the synthetic source'})
    if effective_to is None:
        unresolved.append({'path': '/effective_to', 'reason': 'not_applicable', 'source_note': 'No end date stated'})
    return {'schema_version': '0.2', 'typed_value': tv, 'effective_from': effective_from, 'effective_to': effective_to,
            'scope': {k: {'kind': 'all'} for k in ('items', 'stores', 'channels')}, 'citations': [{'citation_id': citation}]}


def term(actor, a, typed_value, citation, effective_from, effective_to=None, publish=True):
    a.refresh_from_db()
    rev = s.create_term(actor, a.pk, envelope(typed_value, citation, effective_from, effective_to), a.revision)
    return s.validate_term(actor, rev.pk, rev.revision, None, confirm_absence=True) if publish else rev


def complete(actor, a, document):
    a.refresh_from_db()
    document.refresh_from_db()
    if document.coverage_missing:
        a = s.manual_coverage(actor, a.pk, document.pk, document.sha256, list(document.coverage_missing), a.revision,
                              'Synthetic demo: every page read')
    a.refresh_from_db()
    s.confirm_completeness(actor, a.pk, a.revision)


def payment(net, rule, wording, discount=None, days=None):
    return {'category': 'payment', 'source_wording': wording, 'net_days': net, 'due_rule': rule, 'currency': 'DKK',
            'early_discount_rate': discount, 'early_discount_days': days, 'instalments': None, 'prepayment_conditions': None}
