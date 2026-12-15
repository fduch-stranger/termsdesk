"""Live semantic routing regressions. Use COURSE_EVAL=live with the course AWS profile."""
from decimal import Decimal
import os
from time import sleep

from botocore.exceptions import ClientError

import pytest

from contract_app.ai.bedrock import Bedrock, error_code
from contract_app.finance import order_facts, returns_rule
from tests.test_domain import actors as actors

pytestmark = pytest.mark.skipif(os.environ.get("COURSE_EVAL") != "live", reason="Uses billable Bedrock inference")


def facts(kind, text):
    for attempt in range(3):
        sleep(float(os.environ.get("COURSE_EVAL_INTERVAL", "4")))
        try:
            return order_facts.extract(Bedrock(), kind, text, None, {"usage": {}, "stages_ms": {}})
        except ClientError as error:
            if error_code(error) not in {"ThrottlingException", "ServiceUnavailableException"} or attempt == 2:
                raise
            sleep(20 * (attempt + 1))


@pytest.mark.parametrize("text,expected", [
    ("This is an EDI order.", "edi"),
    ("We're asking about EDI purchases.", "edi"),
    ("We placed the order via EDI. The supplier confirmed by email.", "edi"),
    ("We placed the order via email and the supplier confirmed via EDI.", "email"),
    ("Our order was placed through EDI, then acknowledged by email.", "edi"),
    ("Order channel: EDI. Confirmation: email.", "edi"),
    ("I emailed the order and got an EDI acknowledgement.", "email"),
    ("We only have an email order confirmation.", None),
    ("An EDI order confirmation arrived.", None),
    ("They confirmed the order through EDI.", None),
    ("The supplier sent the invoice via email.", None),
    ("We requested confirmation. They sent it by email.", None),
    ("I asked for a receipt. It was sent through EDI.", None),
    ("The order was not placed via EDI.", None),
    ("We may have ordered via EDI or email.", None),
    ("We ordered via EDI and we ordered by email.", None),
    ("Did we place the order via EDI?", None),
    ("I think we ordered by email.", None),
    ("The previous order was placed via EDI. This one was confirmed by email.", None),
    ("It was placed through EDI and confirmed by email.", "edi"),
])
def test_live_placement(text, expected):
    result = facts("placement_rebate", text + " What rebate should I book?")
    assert result.get("placement", "unknown") == (expected or "unknown")


@pytest.mark.parametrize("text,expected", [
    ("What rebate applies to EDI orders?", "edi"),
    ("Our purchases are submitted electronically via EDI. Which rebate applies?", "edi"),
    ("The supplier acknowledged the purchase electronically via EDI. What rebate applies?", None),
    ("Last time we used EDI. This time we only have an email acknowledgement. What rebate applies?", None),
    ("We cannot tell if this order went by email or EDI. What rebate applies?", None),
    ("The order was emailed; the supplier acknowledged it via EDI. Which rebate applies?", "email"),
])
def test_channel_paraphrases(text, expected):
    assert facts("placement_rebate", text).get("placement") == expected


@pytest.mark.parametrize("text", [
    "The invoice is DKK 999.", "The minimum is DKK 1,000.", "The order is about DKK 1,000.",
    "The order is DKK 999 or 1,001.", "The previous order was DKK 999.", "Our order is EUR 999.",
    "Our order is not DKK 999.", "Our order is -999 DKK.", "Our order is DKK 999,50.", "Our order is DKK 999%.",
])
def test_live_uncertain_freight(text):
    result = facts("freight_charge", text + " What is the delivery charge?")
    assert result.get("total_dkk", "unknown") == "unknown"


@pytest.mark.parametrize("text,amount", [
    ("Our order came to nine hundred and ninety-nine Danish kroner. What will carriage cost?", "999"),
    ("The merchandise order totals one thousand DKK. Will shipping be free?", "1000"),
    ("Freight on a DKK 1,001 order?", "1001"),
])
def test_live_exact_freight(text, amount):
    value = facts("freight_charge", text).get("total_dkk")
    assert value not in (None, "unknown") and Decimal(value) == Decimal(amount)


@pytest.mark.parametrize("question,outcome", [
    ("Can we return opened personalized stock?", "personalized_excluded"),
    ("Can we return unopened standard stock with written approval?", "permitted"),
    ("Can we return unopened standard stock with verbal approval?", "written_approval_needed"),
    ("Can we return unopened standard stock?", "conditions_unknown"),
    ("Can we return unopened stock with written approval?", "conditions_unknown"),
    ("Our standard stock is opened and we have written approval. Can we return it?", "conditions_unknown"),
    ("The standard stock is unopened and we do not have written approval. Can we return it?", "conditions_unknown"),
    ("The standard stock is unopened and we might get written approval. Can we return it?", "conditions_unknown"),
    ("The standard stock is unopened and our other order has written approval. Can we return it?", "conditions_unknown"),
    ("If the standard stock is unopened and we have written approval, can we return it?", "conditions_unknown"),
    ("The standard stock is unopened and the personalized stock is opened. Can we return it?", "conditions_unknown"),
])
def test_live_stock(question, outcome):
    assert returns_rule.eligibility(facts("stock_return", question)) == outcome


@pytest.mark.django_db
def test_paraphrases_through_finance(actors, tmp_path, settings):
    from django.test import Client
    from contract_app import models
    from samples import fixtures
    from samples.demo_documents import pdf
    from evaluation.test_live import question
    from samples.corpus import attach_transactions, indexed_document, load_corpus, publish_amendment

    settings.EVIDENCE_ROOT = tmp_path
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    reviewer = Client()
    reviewer.force_login(actors["reviewer"])
    corpus = load_corpus(actors["reviewer"], reviewer)
    publish_amendment(actors["reviewer"], corpus)
    supplier = corpus[1]["CED-M"].supplier
    # File a fee under "other" in a separate schedule. The payment clause only gives a deadline.
    fee = "Overdue invoices accrue interest at 1% per month on the unpaid balance."
    path = tmp_path / "Settlement schedule.pdf"
    path.write_bytes(pdf([["Settlement schedule", fee]]))
    doc = indexed_document(reviewer, path)
    actor = actors["reviewer"]
    schedule = fixtures.agreement(actor, "Settlement schedule", "master", supplier, doc,
                                  effective_from="2027-08-01", open_ended_confirmed=True)
    ref = fixtures.cite(actor, doc, None, fee)
    fixtures.term(actor, schedule, {"category": "other", "label": "Settlement", "source_wording": fee,
                  "exact_text": fee, "attributes": [], "rationale": "Separate settlement clause"}, ref, "2027-08-01")
    fixtures.complete(actor, schedule, doc)
    corpus[3][ref] = "SCHEDULE/1"
    lookup, search = "get_applicable_terms", "search_clauses"
    cases = [
        ("How long did accounts payable have to settle a bill?", "2027-06-30", lookup, "CED-M/1", "45"),
        ("How long do we have to settle the supplier's bill now?", "2027-07-01", lookup, "CED-A/1", "30"),
        ("We emailed the purchase order. What discount do we earn?", "2027-07-01", lookup, "CED-M/2", "no rebate"),
        ("Find the exact wording about getting permission to send sealed goods back.", "2027-07-01", search, "CED-M/3", "written"),
        ("Locate the sentence that tells us which day starts the payment clock.", "2027-06-30", search, "CED-M/1", "invoice"),
        ("Which clause spells out whether overdue balances attract interest?", "2027-07-01", search, None, ""),
        ("Which clause spells out whether overdue balances attract interest?", "2027-08-01", search, "SCHEDULE/1", "1%"),
        ("Find the procedure for disputing a delivery surcharge.", "2027-07-01", search, None, ""),
    ]
    failures = []
    for text, day, route, citation, fact in cases:
        reader = Client()
        reader.force_login(actors["reader"])
        result = question(reader, text, supplier, day)
        trace = models.FinanceExchange.objects.get(pk=result["request_id"]).trace
        refs = {corpus[3][source["id"]] for source in result["sources"]}
        expected = {citation} if citation else set()
        if (trace.get("tool") != route or result["status"] != ("answered" if citation else "review")
                or refs != expected or fact not in result["answer"].lower()):
            failures.append((text, trace.get("tool"), result["status"], refs, result["answer"]))
    transaction_ids = attach_transactions(actor, reviewer, corpus[1]["CED-M"])
    reader = Client()
    reader.force_login(actors["reader"])
    invoice = question(reader, "Could you reconcile July invoice CL-0701 against our receiving and purchasing records "
                       "and tell accounts payable the settlement amount and date?", supplier)
    trace = models.FinanceExchange.objects.get(pk=invoice["request_id"]).trace
    assert trace.get("tool") == "match_invoice" and invoice["status"] == "answered", invoice
    assert "DKK 2,000.00" in invoice["answer"] and "31 July 2027" in invoice["answer"]
    assert {s["document"] for s in invoice["sources"]} == transaction_ids | {str(corpus[0]["CED-A"].pk)}
    assert not failures, failures


@pytest.mark.django_db
def test_pending_fact_and_topic_change(actors, tmp_path, settings):
    from django.test import Client
    from contract_app import models
    from evaluation.test_live import question
    from samples.corpus import load_corpus

    settings.EVIDENCE_ROOT = tmp_path
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    reviewer = Client()
    reviewer.force_login(actors["reviewer"])
    _, agreements, _, citations = load_corpus(actors["reviewer"], reviewer)
    supplier = agreements["CED-M"].supplier
    for follow_up, expected_ref, wording in [
        ("EDI", "CED-M/2", "2%"),
        ("Actually, when do we pay this supplier?", "CED-M/1", "45"),
    ]:
        reader = Client()
        reader.force_login(actors["reader"])
        missing = question(reader, "We only have an email order confirmation. Which rebate can I book?", supplier)
        assert missing.get("missing_fact") == "order_placement_channel", missing
        answer = question(reader, follow_up)
        assert answer["status"] == "answered" and wording in answer["answer"], answer
        assert [citations[s["id"]] for s in answer["sources"]] == [expected_ref]
        trace = models.FinanceExchange.objects.get(pk=answer["request_id"]).trace
        assert trace["tool"] == "get_applicable_terms"
        if follow_up == "EDI":
            assert trace.get("order_placement_channel") == "edi"


@pytest.mark.django_db
def test_tool_boundaries_through_finance(actors, tmp_path, settings):
    """Check selected tool, decision, source identity and business outcome through the Finance API."""
    from django.test import Client
    from contract_app import models
    from evaluation.test_live import question
    from samples.corpus import attach_transactions, load_corpus, publish_amendment

    settings.EVIDENCE_ROOT = tmp_path
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    actor = actors["reviewer"]
    reviewer = Client()
    reviewer.force_login(actor)
    corpus = load_corpus(actor, reviewer)
    docs, agreements, _, citations = corpus
    publish_amendment(actor, corpus)
    master = agreements["CED-M"]
    invoice_docs = attach_transactions(actor, reviewer, master) | {str(docs["CED-A"].pk)}
    berg = agreements["ELM-M"].supplier
    carl = master.supplier
    lookup, search, match = "get_applicable_terms", "search_clauses", "match_invoice"
    invoice_question = "Reconcile invoice CL-0701 against our purchasing and receiving records. What is payable?"
    cases = [
        ("berg-deadline", lookup, berg, "When is payment due under this supplier's terms?",
         "answered", ("60", "receipt of goods"), {"ELM-M/1"}),
        ("berg-payment-wording", search, berg, "Find the exact clause that says which event starts the payment clock.",
         "answered", ("60", "receipt of goods"), {"ELM-M/1"}),
        ("berg-return-wording", search, berg, "Find the wording that requires written permission to return unopened goods.",
         "review", (), set()),
        ("invoice-by-month", match, carl, "Match the July invoice to our purchase order and goods receipt. How much is due and when?",
         "answered", ("DKK 2,000.00", "31 July 2027"), invoice_docs),
        ("wrong-order", match, carl, "Match invoice CL-0701 against purchase order JR-999999 and tell me what to pay.",
         "review", ("requested purchase order differs",), set()),
        ("unknown-invoice", match, carl, "Reconcile invoice CL-9999 against our purchasing records. What amount can I pay?",
         "review", ("unique published invoice CL-9999",), set()),
        ("other-supplier-invoice", match, berg, invoice_question,
         "review", ("unique published invoice CL-0701",), set()),
        ("archived-receipt", match, carl, invoice_question,
         "review", ("unique published goods receipt",), set()),
    ]
    failures = []
    for case, route, supplier, text, status, expected_text, expected_sources in cases:
        if case == "archived-receipt":
            receipt = models.Document.objects.get(original_filename="GR-270701-04-goods-receipt.pdf")
            assert reviewer.post(f"/api/v1/documents/{receipt.pk}/knowledge/", {"action": "archive"}).status_code == 302
        reader = Client()
        reader.force_login(actors["reader"])
        result = question(reader, text, supplier)
        trace = models.FinanceExchange.objects.get(pk=result["request_id"]).trace
        refs = ({s["document"] for s in result["sources"]} if route == match else
                {citations.get(s["id"], s["id"]) for s in result["sources"]})
        if (trace.get("tool") != route or result["status"] != status or refs != expected_sources or
                any(fragment.casefold() not in result["answer"].casefold() for fragment in expected_text)):
            failures.append((case, trace.get("tool"), result["status"], refs, result["answer"]))
    assert not failures, failures


@pytest.mark.django_db
def test_conditional_lookups_through_finance(actors, tmp_path, settings):
    from django.test import Client
    from contract_app import models
    from evaluation.test_live import question
    from samples.walkthrough import prepare_conditional_clauses

    settings.EVIDENCE_ROOT = tmp_path
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    reviewer = Client()
    reviewer.force_login(actors["reviewer"])
    prepare_conditional_clauses(actors["reviewer"], reviewer)
    cases = [
        ("HT-F.pdf", "Hansen Textile Supply ApS", "Our order is DKK 999. What is the delivery charge?",
         "freight_threshold", "The delivery charge is DKK 45."),
        ("HT-F.pdf", "Hansen Textile Supply ApS", "Our order is DKK 1,000. What is the delivery charge?",
         "freight_threshold", "The delivery charge is DKK 0."),
        ("HT-F.pdf", "Hansen Textile Supply ApS", "Our order is DKK 1,001. What is the delivery charge?",
         "freight_threshold", "The delivery charge is DKK 0."),
        ("WP-R.pdf", "West Print ApS", "The standard stock is unopened and we have written approval. Can we return it?",
         "stock_return", "Yes. You can return the unopened standard stock with written approval."),
        ("WP-R.pdf", "West Print ApS", "The personalized stock is unopened and we have written approval. Can we return it?",
         "stock_return", "No. Personalized stock is ineligible for return, even with written approval."),
    ]
    failures = []
    for filename, company, text, method, expected in cases:
        supplier = models.Supplier.objects.get(legal_entity=settings.FINANCE_WORKSPACE, display_name=company)
        citation = models.SourceCitation.objects.get(document__original_filename=filename)
        reader = Client()
        reader.force_login(actors["reader"])
        result = question(reader, text, supplier)
        trace = models.FinanceExchange.objects.get(pk=result["request_id"]).trace
        refs = [s["id"] for s in result["sources"]]
        if (trace.get("tool") != "get_applicable_terms" or trace.get("answer_method") != method or
                result["status"] != "answered" or result["answer"] != expected or refs != [str(citation.pk)]):
            failures.append((text, trace.get("tool"), trace.get("answer_method"), result["answer"], refs))
    assert not failures, failures


@pytest.mark.django_db
def test_additional_invoice_matches(actors, tmp_path, settings):
    from django.test import Client
    from contract_app import models
    from evaluation.test_live import question
    from samples.corpus import load_corpus, publish_amendment
    from samples.walkthrough import prepare_purchase_records

    settings.EVIDENCE_ROOT = tmp_path
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    actor = actors["reviewer"]
    reviewer = Client()
    reviewer.force_login(actor)
    corpus = load_corpus(actor, reviewer)
    publish_amendment(actor, corpus)
    prepare_purchase_records(actor, reviewer)
    supplier = corpus[1]["CED-M"].supplier
    for reference in ("CL-0812", "CL-0903"):
        reader = Client()
        reader.force_login(actors["reader"])
        text = f"Match invoice {reference} to the purchase order and goods receipt. How much should we pay and when?"
        result = question(reader, text, supplier, "2027-09-04")
        trace = models.FinanceExchange.objects.get(pk=result["request_id"]).trace
        filenames = [models.Document.objects.get(pk=s["document"]).original_filename for s in result["sources"]]
        print(reference, trace.get("tool"), result["status"], result["answer"], filenames, sep="\n", flush=True)
        assert trace.get("tool") == "match_invoice" and trace.get("answer_method") == "three_way_match"
        if reference == "CL-0812":
            assert result["status"] == "answered"
            assert "Pay DKK 2,700.00" in result["answer"] and "11 September 2027" in result["answer"]
            assert filenames == ["CL-0812-invoice.pdf", "JR-271812-purchase-order.pdf",
                                 "GR-270812-02-goods-receipt.pdf", "CED-A.docx"]
            for source in result["sources"]:
                assert reader.get(source["url"]).status_code == 200
        else:
            assert result["status"] == "review" and "10 units" in result["answer"] and "9 accepted" in result["answer"]
            assert filenames == ["CL-0903-invoice.pdf", "GR-270903-03-goods-receipt.pdf"]
            assert all(reader.get(source["url"]).status_code == 200 for source in result["sources"])


@pytest.mark.django_db
def test_rebate_wording_answers(actors, tmp_path, settings):
    from django.test import Client
    from evaluation.test_live import question
    from samples.corpus import load_corpus

    settings.EVIDENCE_ROOT = tmp_path
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    controller = Client()
    controller.force_login(actors["reviewer"])
    _, agreements, _, citations = load_corpus(actors["reviewer"], controller)
    for wording, claim in [
        ("We're asking about EDI purchases. What rebate should I book?", "2%"),
        ("What rebate applies to EDI orders?", "2%"),
        ("The order was emailed; the supplier acknowledged it via EDI. Which rebate applies?", "no rebate"),
        ("The supplier acknowledged the purchase electronically via EDI. What rebate should I book?", None),
    ]:
        reader = Client()
        reader.force_login(actors["reader"])
        result = question(reader, wording, agreements["CED-M"].supplier)
        if claim is None:
            assert result.get("missing_fact") == "order_placement_channel", result
        else:
            assert result["status"] == "answered" and claim in result["answer"].lower(), result
            assert not result.get("missing_fact"), result
        assert [citations[s["id"]] for s in result["sources"]] == ["CED-M/2"], result
