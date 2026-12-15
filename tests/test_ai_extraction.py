"""Test Bedrock draft review and citation checks with offline model responses."""
from hashlib import sha256
import json
import re

import pytest
from django.test import Client, override_settings

from contract_app import ai_extraction as ai
from samples.demo_documents import pdf
from contract_app.models import Document, TermRevision
from tests.test_domain import actors, setup_agreement  # noqa: F401


@pytest.fixture(autouse=True)
def bedrock_reply(monkeypatch):
    """Supply model outputs offline. The real reviewer path must still ground each field."""
    def reply(name, instructions, schema, content):
        pages = re.findall(r'<segment index="\d+">\n(.*?)\n</segment>', content, re.S)
        if name == 'term_proposals':
            return {'proposals': ai.clause_field_candidates(pages)}
        if name == 'missing_terms':
            clauses = [('renewal', 'Either party may end it with 6 months written notice to the end of a month.'),
                       ('obligations', 'Goods are delivered to the central warehouse within 10 working days of the order confirmation.')]
            return {'findings': [{'category': category, 'quote': quote, 'segment': 0}
                                 for category, quote in clauses if quote in pages[0]]}
        assert name == 'agreement_details'
        supplier = 'Synthetic Lighting A/S (fictional)'
        has_end = '31 May 2027' in pages[0]
        period = ('This agreement runs from 1 June 2026 to 31 May 2027.' if has_end
                  else 'Valid from 1 June 2026, no end date.')
        quotes = [('supplier', supplier), ('start_date', period), ('kind', 'Trading Terms'),
                  ('end_date' if has_end else 'no_end_date', period)]
        return {'supplier': supplier, 'kind': 'master', 'start_date': '2026-06-01', 'no_end_date': not has_end,
                'end_date': '2027-05-31' if has_end else None,
                'evidence': [{'field': field, 'quote': quote, 'segment': 0} for field, quote in quotes]}
    monkeypatch.setattr(ai, 'structured_result', reply)


def by_category(text):
    return {p['category']: p for p in ai.clause_field_candidates([text])}


def test_clause_field_patterns_read_payment_rebate_tiers_conditions_and_returns():
    found = by_category('Invoices are payable net 45 days from invoice date. A 2 % early-payment discount applies if paid within 14 days. '
                        'Below DKK 2,000,000: 0 %. DKK 2,000,000 to 3,499,999: 1.5 % retroactive. DKK 3,500,000 and above: 2.5 % retroactive. '
                        'Settlement by supplier credit note. Unsold seasonal stock is returnable up to 15 % of season purchases.')
    pay = ai._typed('payment', found['payment']['fields'])
    assert (pay['net_days'], pay['due_rule'], pay['early_discount_rate'], pay['early_discount_days']) == (45, 'From invoice date', '2', 14)
    assert found['payment']['quote'].endswith('if paid within 14 days.')
    reb = ai._typed('rebates', found['rebates']['fields'])
    assert [(t['threshold']['value'], t['rate']) for t in reb['tiers']] == [('0', '0'), ('2000000', '1.5'), ('3500000', '2.5')]
    assert reb['calculation_mode'] == 'retroactive' and reb['settlement_form'] == {'kind': 'credit_note'}
    assert found['rebates']['quote'] == 'Below DKK 2,000,000: 0 %. DKK 2,000,000 to 3,499,999: 1.5 % retroactive. DKK 3,500,000 and above: 2.5 % retroactive.'
    assert found['returns']['fields']['eligibility'].startswith('Unsold seasonal stock')
    edi = by_category('Rebate: 3 % on annual net purchases above DKK 500,000, applicable only to orders placed through EDI.')
    assert edi['rebates']['fields']['conditions'] == ['Applies only to orders placed through EDI']
    assert ai.clause_field_candidates(['Nothing commercial here.']) == []


def test_missing_rebate_keeps_only_the_printed_tiers():
    schedule = 'DKK 100,000 to 499,999: 1.5%. DKK 500,000 and above: 2.5%.'
    for prefix, expected in [('', []), ('DKK 0 to 99,999: 0%. ', [('0', '0')])]:
        proposal = by_category(prefix + schedule)['rebates']
        tiers = ai._typed('rebates', proposal['fields'])['tiers']
        assert [(t['threshold']['value'], t['rate']) for t in tiers] == expected + [
            ('100000', '1.5'), ('500000', '2.5'),
        ]
        assert proposal['quote'] == prefix + schedule


@pytest.mark.django_db
def test_accepting_missing_rebate_saves_the_zero_band_with_its_source(actors, tmp_path):
    quote = 'Below DKK 100,000: 0%. DKK 100,000 and above: 1.5%.'
    doc = _contract_document(tmp_path, [(1, 'Rebates', [quote])], [])
    agreement, _, _ = setup_agreement(actors['reviewer'], document=doc)
    finding = {'category': 'rebates', 'document_id': str(doc.pk), 'segment': 0, 'quote': quote}
    with override_settings(EVIDENCE_ROOT=tmp_path, DEMO_AI_EXTRACTION='bedrock'):
        draft = ai.add_missing(actors['reviewer'], agreement, finding)
    assert draft.status == 'draft'
    tiers = draft.typed_value['tiers']
    assert [(t['threshold']['value'], t['rate']) for t in tiers] == [('0', '0'), ('100000', '1.5')]
    assert draft.source_citations and all(t['evidence'] == draft.source_citations for t in tiers)


def test_returns_window_is_read_not_left_for_the_bulk_button():
    found = by_category('Returns: defective goods returnable within 14 days of delivery.')
    typed = ai._typed('returns', found['returns']['fields'])
    assert typed['return_window'] == {'kind': 'relative', 'duration': {'value': 14, 'unit': 'day'}, 'anchor': 'delivery'}
    assert ai._typed('returns', {'eligibility': 'Defective goods', 'return_days': None})['return_window'] is None


@pytest.fixture
def source(tmp_path, actors):
    data = pdf([['Payment: net 30 days end of month.', 'Marketing contribution: DKK 40,000 per year for digital placement.']])
    digest = sha256(data).hexdigest(); (tmp_path / digest).write_bytes(data)
    doc = Document.objects.create(sha256=digest, media_type='application/pdf', byte_size=len(data), local_blob_key=digest,
                                  original_filename='synthetic.pdf', page_count=1, segments=['page:1'], parse_complete=True)
    agreement, _, _ = setup_agreement(actors['reviewer'], document=doc)
    return agreement, tmp_path


@pytest.mark.django_db
def test_bedrock_run_creates_cited_drafts_once_and_is_reviewer_only(actors, source):
    agreement, root = source
    reviewer = Client(); reviewer.force_login(actors['reviewer'])
    with override_settings(EVIDENCE_ROOT=root, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        response = reviewer.post(f'/agreements/{agreement.pk}/propose-terms/'); assert response.status_code == 302, response.content
        drafts = TermRevision.objects.filter(agreement=agreement, origin='ai')
        assert sorted(drafts.values_list('category', flat=True)) == ['funding', 'payment']
        assert set(drafts.values_list('status', flat=True)) == {'draft'}
        payment = drafts.get(category='payment')
        assert payment.typed_value['net_days'] == 30 and payment.typed_value['source_wording'] == 'Payment: net 30 days end of month.'
        assert payment.source_citations and payment.typed_value['conditions'] == []
        reviewer.post(f'/agreements/{agreement.pk}/propose-terms/')
        assert drafts.count() == 2  # no duplicates
        assert 'Draft contract terms' in reviewer.get(f'/agreements/{agreement.pk}/').content.decode()
        reader = Client(); reader.force_login(actors['reader'])
        assert reader.post(f'/agreements/{agreement.pk}/propose-terms/').status_code in (403, 404)
    for off in ({'DEBUG': True, 'DEMO_AI_EXTRACTION': 'off'}, {'DEBUG': False, 'DEMO_AI_EXTRACTION': 'off'}):
        with override_settings(EVIDENCE_ROOT=root, **off):
            assert reviewer.post(f'/agreements/{agreement.pk}/propose-terms/').status_code == 400
            assert 'Draft contract terms' not in reviewer.get(f'/agreements/{agreement.pk}/').content.decode()


@pytest.mark.django_db
def test_reviewer_drops_ungrounded_provider_proposal(actors, source, monkeypatch):
    agreement, root = source
    answer = {'proposals': [
        {'category': 'payment', 'segment': 0, 'quote': 'Payment: net 30 days end of month.',
         'fields': {**{k: None for k in ai.FIELDS}, 'net_days': 30, 'due_rule': 'End of month', 'currency': 'DKK', 'conditions': []}},
        {'category': 'rebates', 'segment': 0, 'quote': 'A 9 % rebate applies to everything.',  # not in the source: must be dropped
         'fields': {**{k: None for k in ai.FIELDS}, 'tiers': [{'from_amount': '0', 'currency': 'DKK', 'rate': '9'}], 'conditions': []}}]}

    monkeypatch.setattr(ai, 'structured_result', lambda *args: answer)
    reviewer = Client()
    reviewer.force_login(actors['reviewer'])
    with override_settings(EVIDENCE_ROOT=root, DEMO_AI_EXTRACTION='bedrock'):
        response = reviewer.post(f'/agreements/{agreement.pk}/propose-terms/')
        assert response.status_code == 302, response.content
    drafts = TermRevision.objects.filter(agreement=agreement, origin='ai')
    assert list(drafts.values_list('category', flat=True)) == ['payment']  # hallucinated rebate dropped


@pytest.mark.django_db
def test_rebate_without_stated_calculation_mode_still_becomes_a_draft(actors, tmp_path):
    data = pdf([['Rebate: 3 % on annual net purchases above DKK 500,000,', 'applicable only to orders placed through EDI.']])
    digest = sha256(data).hexdigest(); (tmp_path / digest).write_bytes(data)
    doc = Document.objects.create(sha256=digest, media_type='application/pdf', byte_size=len(data), local_blob_key=digest,
                                  original_filename='edi.pdf', page_count=1, segments=['page:1'], parse_complete=True)
    agreement, _, _ = setup_agreement(actors['reviewer'], document=doc)
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        assert ai.run(actors['reviewer'], agreement) == (1, 0)
    rebate = TermRevision.objects.get(agreement=agreement, origin='ai')
    assert rebate.typed_value['calculation_mode'] == 'unknown'
    assert {'path': '/typed_value/calculation_mode', 'reason': 'ambiguous', 'source_note': 'Not stated; check the contract.'} in rebate.typed_value['unresolved_fields']
    assert rebate.typed_value['conditions'] == ['Applies only to orders placed through EDI']


def test_conditions_that_restate_a_field_are_dropped():
    typed = ai._typed('returns', {'eligibility': 'defective goods', 'return_days': 14, 'return_anchor': 'delivery'})
    assert ai._conditions(['Defective goods', 'defective goods.', 'Applies only to orders placed through EDI', 7, ''], typed) == \
        ['Applies only to orders placed through EDI']


@pytest.mark.django_db
def test_reader_evidence_keeps_ai_provenance_after_the_reviewer_saves(actors, source):
    from contract_app import services
    agreement, root = source
    with override_settings(EVIDENCE_ROOT=root, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        ai.run(actors['reviewer'], agreement)
    draft = TermRevision.objects.get(agreement=agreement, origin='ai', category='payment')
    saved = services.edit_term(actors['reviewer'], draft.pk, draft.envelope(), draft.revision)
    assert saved.origin == 'manual'
    assert {e['transcription'] for e in services.serialize_term(saved)['evidence']} == {'model_quote_checked_by_reviewer'}


def test_wrapped_contract_lines_rejoin_and_quotes_drop_clause_numbers():
    from io import BytesIO
    from pypdf import PdfReader
    from samples.demo_documents import contract
    data = contract({'letterhead': ('SYNTHETIC SUPPLIER ApS', 'Fiktivvej 1 · fictional company'), 'ref': 'SYN-1', 'title': 'Supply Agreement',
                     'parties': [('Retailer', ['Demo Retail A/S'])], 'intro': ['The parties agree as follows.'],
                     'clauses': [(1, 'Payment', ['Invoices are payable net 45 days from invoice date, and the supplier accepts that payment runs from the '
                                                'later of the invoice date and the delivery date. A 2 % early-payment discount applies if paid within 14 days.'])],
                     'place_date': 'Signed on 1 January 2026.', 'signatures': [('the Retailer', 'A Demo', 'Buyer')]})
    pages = PdfReader(BytesIO(data)).pages
    raw, text = pages[0].extract_text(), ai.unwrap(pages[0].extract_text())
    assert raw.count('\n') > text.count('\n') and 'SYN-1 · Page 1 of 1' in text.replace('  ', ' ')
    found = by_category(text)
    assert found['payment']['quote'].startswith('Invoices are payable net 45 days') and 'invoice date and the delivery date.' in found['payment']['quote'] and found['payment']['quote'].endswith('within 14 days.')
    assert ai.sentence('2.1 Rebate: 3 % on purchases.', 5) == 'Rebate: 3 % on purchases.'


@pytest.mark.django_db
def test_live_quotes_lose_their_clause_number(actors, tmp_path, monkeypatch):
    from samples.demo_documents import contract
    data = contract({'letterhead': ('SYNTHETIC ApS', 'fictional'), 'ref': 'SYN-2', 'title': 'Terms', 'parties': [('Retailer', ['Demo Retail A/S'])],
                     'clauses': [(2, 'Payment', ['Payment: net 30 days end of month.'])], 'place_date': 'Signed.', 'signatures': [('the Retailer', 'A', 'B')]})
    digest = sha256(data).hexdigest(); (tmp_path / digest).write_bytes(data)
    doc = Document.objects.create(sha256=digest, media_type='application/pdf', byte_size=len(data), local_blob_key=digest,
                                  original_filename='synthetic-terms.pdf', page_count=1, segments=['page:1'], parse_complete=True)
    agreement, _, _ = setup_agreement(actors['reviewer'], document=doc)
    monkeypatch.setattr(ai, 'structured_result', lambda *args: {'proposals': [{'category': 'payment', 'segment': 0, 'quote': '2.1 Payment: net 30 days end of month.',
                                                                'fields': {'net_days': 30, 'due_rule': 'end of month', 'conditions': []}}]})
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        assert ai.run(actors['reviewer'], agreement) == (1, 0)
    assert TermRevision.objects.get(agreement=agreement, origin='ai').typed_value['source_wording'] == 'Payment: net 30 days end of month.'


# ---------------------------------------------------------------- D-040 assistants

def _contract_document(tmp_path, clauses, intro, name='synthetic-assist.pdf'):
    from samples.demo_documents import contract
    data = contract({'letterhead': ('SYNTHETIC LIGHTING A/S', 'fictional'), 'ref': 'SYN-9', 'title': 'Trading Terms',
                     'parties': [('Supplier', ['Synthetic Lighting A/S (fictional)']), ('Retailer', ['Demo Retail A/S'])], 'intro': intro,
                     'clauses': clauses, 'place_date': 'Signed.', 'signatures': [('the Retailer', 'A', 'B')]})
    digest = sha256(data).hexdigest(); (tmp_path / digest).write_bytes(data)
    return Document.objects.create(sha256=digest, media_type='application/pdf', byte_size=len(data), local_blob_key=digest,
                                   original_filename=name, page_count=1, segments=['page:1'], parse_complete=True)


@pytest.mark.django_db
def test_setup_assistant_suggests_grounded_details_and_saves_nothing(actors, tmp_path):
    from contract_app import services
    from contract_app.models import Agreement, Supplier
    supplier = Supplier.objects.create(legal_entity='SYN', vendor_account='light', display_name='Synthetic Lighting A/S (fictional)')
    doc = _contract_document(tmp_path, [(1, 'Payment', ['Payment: net 30 days end of month.'])], ['Valid from 1 June 2026, no end date.'])
    agreement = services.create_agreement(actors['reviewer'], 'synthetic assist', 'master')
    services.attach_document(actors['reviewer'], agreement.pk, doc.pk, 'primary', agreement.revision)
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        found = ai.suggest_details(actors['reviewer'], Agreement.objects.get(pk=agreement.pk))
        assert (found['supplier_id'], found['effective_from'], found['last_day'], found['open_ended'], found['kind']) == (str(supplier.pk), '2026-06-01', '', True, 'master')
        assert {e['field'] for e in found['evidence']} == {'supplier', 'start_date', 'kind'} and len(found['evidence']) == 3 and all(e['where'] == 'page 1' for e in found['evidence'])
        # One quote backs both the start date and "no end date"; it is listed once. A value without a quote that is really on the page is not suggested.
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(ai, 'structured_result', lambda *args: {'supplier': supplier.display_name, 'title': 'x', 'kind': 'master', 'start_date': '2026-06-01',
                                                                          'end_date': None, 'no_end_date': False, 'evidence': [{'field': 'start_date', 'segment': 0, 'quote': 'Not on the page.'}]})
            assert ai.suggest_details(actors['reviewer'], agreement)['effective_from'] == '' and ai.suggest_details(actors['reviewer'], agreement)['supplier_id'] == ''
        # The model sometimes drops the " (fictional)" suffix or changes case; the listed supplier is still matched.
        real = ai.structured_result
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(ai, 'structured_result', lambda *args: {**real(*args), 'supplier': 'synthetic lighting a/s'})
            assert ai.suggest_details(actors['reviewer'], agreement)['supplier_id'] == str(supplier.pk)
        client = Client(); client.force_login(actors['reviewer'])
        assert client.post(f'/agreements/{agreement.pk}/suggest-details/').status_code == 302
        page = client.get(f'/agreements/{agreement.pk}/').content.decode()
        assert 'Filled in by AI from the contract.' in page and f'value="{supplier.pk}" selected' in page and 'value="2026-06-01"' in page
        assert Agreement.objects.get(pk=agreement.pk).supplier_id is None  # nothing saved until Save details
        reader = Client(); reader.force_login(actors['reader'])
        assert reader.post(f'/agreements/{agreement.pk}/suggest-details/').status_code in (403, 404)


@pytest.mark.django_db
def test_missing_check_finds_uncaptured_clauses_and_adds_a_draft(actors, tmp_path):
    from contract_app.models import TermRevision
    doc = _contract_document(tmp_path, [(1, 'Period', ['The concession starts on 1 March 2026 and is open ended. Either party may end it with 6 months written notice to the end of a month.']),
                                        (2, 'Payment', ['Payment: net 30 days end of month.']), (3, 'Confidentiality', ['Each party keeps the terms confidential.'])], [])
    agreement, _, _ = setup_agreement(actors['reviewer'], document=doc)
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        ai.run(actors['reviewer'], agreement)  # captures the payment term
        findings = ai.find_missing(actors['reviewer'], agreement)
        assert [(f['category'], f['quote']) for f in findings] == [('renewal', 'Either party may end it with 6 months written notice to the end of a month.')]
        client = Client(); client.force_login(actors['reviewer'])
        assert client.post(f'/agreements/{agreement.pk}/check-missing/').status_code == 302
        assert 'Either party may end it with 6 months written notice' in client.get(f'/agreements/{agreement.pk}/completeness/').content.decode()
        response = client.post(f'/agreements/{agreement.pk}/missing/0/add/')
        draft = TermRevision.objects.filter(agreement=agreement, category='renewal').get()
        assert response['Location'].endswith(f'/terms/{draft.pk}/') and draft.status == 'draft' and draft.origin == 'ai'
        assert draft.typed_value['notice_period'] == {'value': 6, 'unit': 'month'} and draft.typed_value['notice_anchor'] == 'To the end of a month'
        assert ai.find_missing(actors['reviewer'], agreement) == []  # now covered
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=False, DEMO_AI_EXTRACTION='off'):
        assert 'Bedrock extraction is disabled' in str(client.post(f'/agreements/{agreement.pk}/check-missing/', follow=True).content)


# ---------------------------------------------------------------- tz-verify run 1 gaps (AC-15, AC-18, AC-29, AC-31)

@pytest.mark.django_db
def test_synthetic_lock_is_optional_and_off_by_default(actors, tmp_path, monkeypatch):
    data = pdf([['Payment: net 30 days end of month.']]).replace(b'SYNTHETIC DEMO DOCUMENT', b'CONFIDENTIAL CONTRACT X')
    digest = sha256(data).hexdigest(); (tmp_path / digest).write_bytes(data)
    doc = Document.objects.create(sha256=digest, media_type='application/pdf', byte_size=len(data), local_blob_key=digest,
                                  original_filename='real-looking.pdf', page_count=1, segments=['page:1'], parse_complete=True)
    agreement, _, _ = setup_agreement(actors['reviewer'], document=doc)
    called = []
    monkeypatch.setattr(ai, 'structured_result', lambda name, instructions, schema, content: called.append(content) or {'proposals': []})
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock', AI_SYNTHETIC_ONLY=True):
        for step in (ai.run, ai.suggest_details, ai.find_missing):
            with pytest.raises(ai.DomainError, match='synthetic demo documents'):
                step(actors['reviewer'], agreement)
    assert called == []  # with the lock on, nothing reaches the provider
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        ai.run(actors['reviewer'], agreement)
    assert called and 'Payment: net 30 days end of month.' in called[0]


def test_unread_values_stay_empty_instead_of_defaults():
    rebate = ai._typed('rebates', {'tiers': [{'from_amount': '100000', 'currency': None, 'rate': '2'}]})
    assert rebate['tiers'][0]['threshold'] is None and rebate['direction'] is None
    assert ai._typed('renewal', {'notice_months': 3})['notice_anchor'] is None
    assert ai._typed('returns', {'return_days': 14})['return_window'] is None
    funding = ai._typed('funding', {'amount': '40000'})
    assert funding['value'] is None and funding['direction'] is None
    assert ai._typed('consignment', {'commission_rate': '28'})['commission_direction'] is None


@pytest.mark.django_db
def test_setup_type_needs_a_quote(actors, tmp_path, monkeypatch):
    from contract_app import services
    doc = _contract_document(tmp_path, [(1, 'Payment', ['Payment: net 30 days end of month.'])], ['Valid from 1 June 2026, no end date.'])
    agreement = services.create_agreement(actors['reviewer'], 'synthetic kind', 'master')
    services.attach_document(actors['reviewer'], agreement.pk, doc.pk, 'primary', agreement.revision)
    monkeypatch.setattr(ai, 'structured_result', lambda *args: {'supplier': None, 'title': 'x', 'kind': 'promotion', 'start_date': None,
                                                                            'end_date': None, 'no_end_date': False, 'evidence': []})
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        found = ai.suggest_details(actors['reviewer'], agreement)
    assert found['kind'] == 'master' and found['title_generated'] is True


@pytest.mark.django_db
def test_unstructured_finding_becomes_an_other_clause_draft(actors, tmp_path):
    from contract_app.models import TermRevision
    doc = _contract_document(tmp_path, [(1, 'Delivery', ['Goods are delivered to the central warehouse within 10 working days of the order confirmation.'])], [])
    agreement, _, _ = setup_agreement(actors['reviewer'], document=doc)
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        finding, = ai.find_missing(actors['reviewer'], agreement)
        assert finding['category'] == 'obligations'
        draft = ai.add_missing(actors['reviewer'], agreement, finding)
    draft = TermRevision.objects.get(pk=draft.pk)
    assert (draft.category, draft.status, draft.origin) == ('other', 'draft', 'ai')
    assert draft.typed_value['exact_text'] == draft.typed_value['source_wording'] == finding['quote'] and draft.typed_value['label'] == 'Other obligations'


# ---------------------------------------------------------------- tz-verify run 2 gaps (AC-17, AC-28, AC-29)

@pytest.mark.django_db
def test_ai_drafts_are_audited_fenced_and_stay_drafts_until_approved(actors, source):
    from contract_app import services
    from contract_app.models import AuditEvent
    agreement, root = source
    with override_settings(EVIDENCE_ROOT=root, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        ai.run(actors['reviewer'], agreement)
    drafts = list(TermRevision.objects.filter(agreement=agreement, origin='ai'))
    assert drafts and all(d.status == 'draft' for d in drafts)
    audited = set(AuditEvent.objects.filter(action='term.proposed_by_ai').values_list('object_id', flat=True))
    assert {str(d.pk) for d in drafts} <= audited or {str(d.stable_term_id) for d in drafts} <= audited
    agreement.refresh_from_db()
    with pytest.raises(ai.DomainError, match='fenced worker publication path'):
        services.create_term(actors['reviewer'], agreement.pk, drafts[0].envelope(), agreement.revision, origin='ai')
    reader = Client(); reader.force_login(actors['reader'])
    assert all(str(d.pk) not in reader.get(f'/agreements/{agreement.pk}/').content.decode() for d in drafts)


@pytest.mark.django_db
def test_setup_assistant_ignores_inactive_suppliers_and_reads_end_dates(actors, tmp_path):
    from contract_app import services
    from contract_app.models import Supplier
    Supplier.objects.create(legal_entity='SYN', vendor_account='old', display_name='Synthetic Lighting A/S (fictional)', active=False)
    doc = _contract_document(tmp_path, [(1, 'Payment', ['Payment: net 30 days end of month.'])], ['This agreement runs from 1 June 2026 to 31 May 2027.'])
    agreement = services.create_agreement(actors['reviewer'], 'synthetic dates', 'master')
    services.attach_document(actors['reviewer'], agreement.pk, doc.pk, 'primary', agreement.revision)
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        found = ai.suggest_details(actors['reviewer'], agreement)
    assert (found['supplier_id'], found['effective_from'], found['last_day'], found['open_ended']) == ('', '2026-06-01', '2027-05-31', False)


@pytest.mark.django_db
def test_setup_values_need_a_quote_that_contains_them(actors, tmp_path, monkeypatch):
    from contract_app import services
    from contract_app.models import Supplier
    supplier = Supplier.objects.create(legal_entity='SYN', vendor_account='bind', display_name='Synthetic Lighting A/S (fictional)')
    doc = _contract_document(tmp_path, [(1, 'Payment', ['Payment: net 30 days end of month.'])], ['Valid from 1 June 2026, no end date.'])
    agreement = services.create_agreement(actors['reviewer'], 'synthetic bind', 'master')
    services.attach_document(actors['reviewer'], agreement.pk, doc.pk, 'primary', agreement.revision)
    unrelated = 'Payment: net 30 days end of month.'  # verbatim on the page, but backs none of these values
    monkeypatch.setattr(ai, 'structured_result', lambda *args: {
        'supplier': supplier.display_name, 'title': 'x', 'kind': 'promotion', 'start_date': '2026-06-01', 'end_date': '2027-05-31', 'no_end_date': True,
        'evidence': [{'field': f, 'segment': 0, 'quote': unrelated} for f in ('supplier', 'start_date', 'end_date', 'no_end_date', 'kind')]})
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        found = ai.suggest_details(actors['reviewer'], agreement)
    assert (found['supplier_id'], found['effective_from'], found['last_day'], found['open_ended'], found['kind']) == ('', '', '', False, 'master')


@pytest.mark.django_db
def test_ai_skips_term_types_typed_by_hand_and_never_touches_a_published_agreement(actors, tmp_path):
    from contract_app import services
    from tests.test_domain import publish, complete
    doc = _contract_document(tmp_path, [(1, 'Payment', ['Payment: net 30 days end of month.']),
                                        (2, 'Returns', ['Returns: defective goods returnable within 14 days of delivery.'])], [])
    agreement, _, env = setup_agreement(actors['reviewer'], document=doc)
    with override_settings(EVIDENCE_ROOT=tmp_path, DEBUG=True, DEMO_AI_EXTRACTION='bedrock'):
        agreement.refresh_from_db()
        services.create_term(actors['reviewer'], agreement.pk, _hand_payment(env), agreement.revision)  # payment typed by hand
        agreement.refresh_from_db()
        ai.run(actors['reviewer'], agreement)
        categories = sorted(TermRevision.objects.filter(agreement=agreement).values_list('category', flat=True))
        assert categories.count('payment') == 1 and 'returns' in categories  # not proposed again; returns still proposed
        # A published agreement: no AI button, and a direct request changes nothing and says why.
        published, _, published_env = setup_agreement(actors['reviewer'], number=2)
        publish(actors['reviewer'], published, published_env); complete(actors['reviewer'], published)
        client = Client(); client.force_login(actors['reviewer'])
        assert 'propose-terms' not in client.get(f'/agreements/{published.pk}/').content.decode()
        before = TermRevision.objects.filter(agreement=published).count()
        response = client.post(f'/agreements/{published.pk}/propose-terms/', follow=True)
        assert 'This agreement is published' in response.content.decode()
        assert TermRevision.objects.filter(agreement=published).count() == before
        published.refresh_from_db()
        with pytest.raises(Exception, match='published'):
            ai.run(actors['reviewer'], published)

def _hand_payment(env):
    hand = json.loads(json.dumps(env))
    hand['typed_value'] = {'category': 'payment', 'source_wording': 'Net 30 days end of month', 'conditions': [], 'exclusions': [],
                           'unresolved_fields': [], 'net_days': 30, 'due_rule': 'end of month', 'currency': 'DKK',
                           'early_discount_rate': None, 'early_discount_days': None, 'instalments': None, 'prepayment_conditions': None}
    for field in ('early_discount_rate', 'early_discount_days', 'instalments', 'prepayment_conditions'):
        hand['typed_value']['unresolved_fields'].append({'path': '/typed_value/' + field, 'reason': 'absent', 'source_note': 'Not stated'})
    hand['typed_value']['unresolved_fields'] += [r for r in env['typed_value']['unresolved_fields'] if not r['path'].startswith('/typed_value/')]
    return hand
