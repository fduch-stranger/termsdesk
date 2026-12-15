from datetime import date
from types import SimpleNamespace

from django.test import Client
import pytest

from contract_app import knowledge, models
from contract_app.ai import bedrock
from contract_app.finance import three_way
from samples.corpus import load_corpus, publish_amendment
from samples.walkthrough import prepare_purchase_records
from tests.test_domain import actors as actors

SUPPLIER = SimpleNamespace(legal_entity="Jensen Retail A/S", display_name="Carl Lund Textiles ApS")
AS_OF = date(2027, 7, 1)
QUESTION = "Match invoice CL-0701 against purchase order JR-271701 and goods receipt GR-270701-04. How much should we pay and when?"


def inputs():
    common = {"date": "1 July 2027", "supplier": SUPPLIER.display_name, "buyer": SUPPLIER.legal_entity, "sku": "LT-OAT"}
    amounts = {"account": "JR-TX-014", "currency": "DKK", "quantity": "8", "unit_price": "200.00",
               "line_net": "1,600.00", "subtotal": "1,600.00", "vat_rate": "25", "vat": "400.00", "total": "2,000.00"}
    records = [
        ("Invoice", {**amounts, "reference": "CL-0701", "po": "JR-271701", "receipt": "GR-270701-04"}),
        ("Purchase order", {**amounts, "reference": "JR-271701", "line": "10"}),
        ("Goods receipt", {"reference": "GR-270701-04", "line": "10", "po": "JR-271701", "ordered": "8",
                           "received": "8", "accepted": "8", "short": "0", "status": "Posted"}),
    ]
    result = []
    for kind, fields in records:
        fields = {**common, **fields}
        result.append(three_way.Record(None, {"kind": kind, "fields": fields, "status": "verified",
                                              "evidence": {k: [f"{k}: {v}"] for k, v in fields.items()}}))
    return result


@pytest.mark.parametrize("record,field,value", [
    (0, "quantity", "9"), (0, "unit_price", "201.00"), (1, "sku", "LT-BLUE"),
    (2, "accepted", "7"), (2, "short", "1"), (2, "line", "20"),
    (0, "vat", "0.00"), (1, "total", "2,100.00"), (0, "currency", "USD"),
    (0, "buyer", "Olsen Retail A/S"), (2, "status", "Draft"), (0, "subtotal", ""),
])
def test_hold_on_mismatch(record, field, value):
    docs = inputs()
    docs[record].fields[field] = value
    with pytest.raises(three_way.NeedsReview):
        three_way.reconcile(*docs, SUPPLIER, AS_OF)


def test_values_are_calculated_from_source_records():
    invoice, po, receipt = inputs()
    for doc in (invoice, po):
        doc.fields.update(quantity="2", unit_price="10.00", line_net="20.00", subtotal="20.00", vat="5.00", total="25.00")
    receipt.fields.update(ordered="2", received="2", accepted="2")
    assert three_way.reconcile(invoice, po, receipt, SUPPLIER, AS_OF)[1:] == (2, "LT-OAT", 10, 20, 5, 25)


@pytest.fixture
def finance_match(actors, tmp_path, settings, monkeypatch):
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    settings.EVIDENCE_ROOT = tmp_path

    class Encoder:
        def embed(self, text, trace):
            return [0.0] * 256

    class InvoiceRouter:
        def complete(self, system, messages, trace, name, tools):
            assert name == "select_tool"
            return {"content": [{"toolUse": {"name": "match_invoice", "input": {}}}]}

    monkeypatch.setattr(bedrock, "Bedrock", InvoiceRouter)
    sample_readings = {doc.reference: doc.reading for doc in inputs()}
    monkeypatch.setattr(knowledge, "purchase_fields", lambda document, *_: next(
        (reading for ref, reading in sample_readings.items() if document.original_filename.startswith(ref)), {}))
    monkeypatch.setattr(knowledge, "Bedrock", Encoder)
    reviewer = actors["reviewer"]
    controller = Client()
    controller.force_login(reviewer)
    corpus = load_corpus(reviewer, controller)
    publish_amendment(reviewer, corpus)
    master = corpus[1]["CED-M"]
    prepare_purchase_records(reviewer, controller)
    reader = Client()
    reader.force_login(actors["reader"])

    def ask(text=QUESTION, as_of="2027-07-15", supplier=master.supplier_id):
        response = reader.post("/api/v1/finance/questions", {"supplier": str(supplier), "question": text,
                               "as_of": as_of}, content_type="application/json")
        assert response.status_code == 200
        return response.json()

    return reader, ask, corpus[0]["CED-A"]


@pytest.mark.django_db
def test_match_reader_question_and_open_all_sources(finance_match):
    reader, ask, amendment = finance_match
    for text in (QUESTION, "Please match the July invoice.", "How much should we pay on invoice CL-0701?"):
        result = ask(text)
        assert result["status"] == "answered" and "DKK 2,000.00" in result["answer"] and "31 July 2027" in result["answer"]
        assert [s["label"] for s in result["sources"]] == ["S1", "S2", "S3", "S4"]
        for source in result["sources"]:
            assert reader.get(source["url"]).status_code == 200
        assert result["sources"][3]["document"] == str(amendment.pk)
    def held(result):
        assert result["status"] == "review" and "Pay DKK" not in result["answer"]
    held(ask(as_of="2027-06-30"))
    held(ask(supplier=models.Supplier.objects.get(vendor_account="Berg Paper A/S").pk))
    held(ask(QUESTION.replace("JR-271701", "JR-999999")))
    models.KnowledgeFile.objects.filter(document__original_filename="GR-270701-04-goods-receipt.pdf").update(status="archived")
    held(ask())


@pytest.mark.django_db
@pytest.mark.parametrize(("status", "receipt", "heading", "expected"), [
    ("review", "GR-270812-02", "GOODS RECEIPT", "answered"),
    ("verified", "GR-270701-04", "GOODS RECEIPT", "duplicate"),
    ("review", "GR-270701-04", "GOODS RECEIPT", "duplicate"),
    ("review", "GR-270812-02", "GOODS RECEIPT", "second-receipt-in-source"),
    ("review", None, "", "unknown"),
    ("review", "JR-271812", "PURCHASE ORDER", "unknown"),
])
def test_july_match_with_second_invoice(finance_match, status, receipt, heading, expected):
    _, ask, _ = finance_match
    fields = {"reference": "CL-0812", "date": "12 August 2027"}
    evidence = {}
    if receipt:
        fields["receipt"] = receipt
        evidence["receipt"] = [f"DELIVERY DATE    {heading}", f"12 August 2027    {receipt}"]
    other = models.KnowledgeFile.objects.get(document__original_filename="CL-0812-invoice.pdf")
    other.purchase_record = {"kind": "Invoice", "status": status, "fields": fields, "evidence": evidence}
    if expected == "second-receipt-in-source":
        other.markdown += "\nSecond delivery: GR-270701-04"
    other.save(update_fields=["purchase_record", "markdown"])
    for wording in (QUESTION, "Match the July invoice."):
        result = ask(wording, as_of="2027-09-04")
        if expected == "answered":
            assert result["status"] == "answered" and "Pay DKK 2,000.00" in result["answer"]
            assert "31 July 2027" in result["answer"] and len(result["sources"]) == 4
        else:
            assert result["status"] == "review" and "Pay DKK" not in result["answer"]
            assert ("same goods receipt" if expected == "duplicate" else "receipt") in result["answer"].lower()


@pytest.mark.django_db
@pytest.mark.parametrize("consistent_totals", [False, True], ids=["invalid-invoice-vat", "invoice-po-vat-difference"])
def test_vat_review_links_to_evidence(finance_match, consistent_totals):
    reader, ask, _ = finance_match
    record = models.KnowledgeFile.objects.get(document__original_filename="CL-0701-invoice.pdf")
    fields = record.purchase_record["fields"]
    fields["vat"] = "320.00"
    if consistent_totals:
        fields.update(vat_rate="20", total="1,920.00")
    for key in ("vat", "vat_rate", "total"):
        record.purchase_record["evidence"][key] = [f"{key}: {fields[key]}"]
    record.save(update_fields=["purchase_record"])
    result = ask()
    assert result["status"] == "review" and "Pay DKK" not in result["answer"]
    assert "VAT" in result["answer"] and "[S1]" in result["answer"]
    files = [models.Document.objects.get(pk=s["document"]).original_filename for s in result["sources"]]
    expected_files = ["CL-0701-invoice.pdf"]
    if consistent_totals:
        expected_files.append("JR-271701-purchase-order.pdf")
    assert files == expected_files
    assert "320.00" in result["sources"][0]["quote"]
    for source in result["sources"]:
        assert reader.get(source["url"]).status_code == 200


def test_payment_term_requires_matching_wording_anchor_and_unrestricted_scope():
    from contract_app.finance.retrieval import invoice_payment_days
    quote = "Payment is due 12 calendar days from the invoice date."
    typed = {"net_days": 12, "due_rule": "From invoice date", "source_wording": quote}
    term = {"typed_value": typed, "scope": {"items": {"kind": "all"}}}
    assert invoice_payment_days(term, quote) == 12
    for changes in ({"due_rule": "From delivery"}, {"conditions": ["On approval"]}, {"net_days": 30},
                    {"currency": "USD"}, {"early_discount_rate": "2.0"}):
        assert invoice_payment_days({**term, "typed_value": {**typed, **changes}}, quote) is None
    assert invoice_payment_days({**term, "scope": {"items": {"kind": "list"}}}, quote) is None
    assert invoice_payment_days(term, quote + " A deposit must be paid first.") is None
