"""Fresh-upload checks for the same August transaction printed in different layouts."""
from io import BytesIO
import os

from django.test import Client
from PIL import Image
import pytest

from contract_app import knowledge, models, services
from evaluation.test_live import question
from samples.corpus import attach_transactions, indexed_document, load_corpus, publish_amendment
from samples.demo_documents import pdf
from tests.test_domain import actors as actors

pytestmark = pytest.mark.skipif(os.environ.get("COURSE_EVAL") != "live", reason="Uses billable Bedrock inference")


def purchase_files(folder, variant):
    common = ["Supplier: Carl Lund Textiles ApS", "Buyer: Jensen Retail A/S"]
    invoice = ["Supplier invoice", "Invoice number: CL-0812", "Invoice date: 12 August 2027",
               "Receiving reference: GR-270812-02", "PO number: JR-271812", *common]
    order = ["Purchase order", "Customer PO number: JR-271812", *common, "Issue date: 9 August 2027", "PO line: 10"]
    prices = ["Account: JR-TX-014", "Currency: DKK", "SKU: LT-SGE", "Quantity: 12", "Unit price: 180.00",
              "Net line value: 2160.00", "Net subtotal: 2160.00", "VAT 25%: 540.00", "Total including VAT: DKK 2700.00"]
    accepted = {"unreadable": "[unreadable]", "shortage": "11"}.get(variant, "12")
    receipt = ["Receiving report", "Goods receipt number: GR-270812-02", "Receipt date: 12 August 2027",
               *common, "PO number: JR-271812", "PO line: 10", "Product code: LT-SGE",
               "Units ordered: 12", "Units received: 12", f"Units accepted: {accepted}",
               "Units short: " + ("1" if variant == "shortage" else "0"), "Posting status: Posted"]
    invoice_prices = [line.replace("540.00", "500.00") for line in prices] if variant == "vat" else prices
    for name, lines in [("billing", invoice + invoice_prices), ("purchasing", order + prices), ("warehouse", receipt)]:
        path = folder / (name + ".pdf")
        raw = pdf([lines])
        if (variant == "scan" and name == "billing") or (variant == "unreadable" and name == "warehouse"):
            output = BytesIO()
            with Image.open(BytesIO(knowledge.page_image(raw, 1))) as image:
                image.convert("RGB").save(output, "PDF", resolution=150.0)
            raw = output.getvalue()
        path.write_bytes(raw)
        yield path


def attach_purchase(actor, master, doc):
    master.refresh_from_db()
    services.attach_document(actor, master.pk, doc.pk, "supporting", master.revision)
    if doc.coverage_missing:
        master.refresh_from_db()
        services.manual_coverage(actor, master.pk, doc.pk, doc.sha256, list(doc.coverage_missing), master.revision,
                                 "Course evaluation: source reviewed.")


@pytest.mark.django_db
@pytest.mark.parametrize("variant", ["rearranged", "scan", "shortage", "unreadable", "vat"])
def test_changed_layouts(actors, tmp_path, settings, variant):
    settings.EVIDENCE_ROOT = tmp_path
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    actor = actors["reviewer"]
    controller = Client()
    controller.force_login(actor)
    corpus = load_corpus(actor, controller)
    publish_amendment(actor, corpus)
    master = corpus[1]["CED-M"]
    ids = []
    readings = []
    for path in purchase_files(tmp_path, variant):
        doc = indexed_document(controller, path)
        ids.append(str(doc.pk))
        reading = models.KnowledgeFile.objects.get(pk=doc.pk).purchase_record
        readings.append((path.name, reading.get("status"), reading.get("fields")))
        attach_purchase(actor, master, doc)
    master.refresh_from_db()
    services.confirm_completeness(actor, master.pk, master.revision)
    reader = Client()
    reader.force_login(actors["reader"])
    result = question(reader, "Match invoice CL-0812 to its purchasing records. How much should we pay and when?",
                      master.supplier, "2027-09-04")
    assert models.FinanceExchange.objects.get(pk=result["request_id"]).trace["tool"] == "match_invoice"
    refs = [source["document"] for source in result["sources"]]
    if variant in ("rearranged", "scan"):
        assert result["status"] == "answered", (result, readings)
        assert "DKK 2,700.00" in result["answer"] and "11 September 2027" in result["answer"]
        assert refs == [*ids, str(corpus[0]["CED-A"].pk)]
    else:
        assert result["status"] == "review" and "Pay DKK" not in result["answer"], result
        if variant == "shortage":
            assert "11 accepted" in result["answer"] and refs == [ids[0], ids[2]]
        elif variant == "vat":
            assert "VAT" in result["answer"] and refs == [ids[0]]
            assert "500.00" in result["sources"][0]["quote"]
            original = reader.get(f"/api/v1/documents/{ids[0]}/content")
            assert original.status_code == 200
            assert b"".join(original.streaming_content) == (tmp_path / "billing.pdf").read_bytes()
        else:
            receipt = models.KnowledgeFile.objects.get(pk=ids[2]).purchase_record
            assert receipt.get("kind") == "Goods receipt" and receipt["status"] == "review", readings
            assert "GR-270812-02" in result["answer"], result
    assert all(reader.get(source["url"]).status_code == 200 for source in result["sources"])


@pytest.mark.django_db
def test_july_with_competing_invoices(actors, tmp_path, settings):
    settings.EVIDENCE_ROOT = tmp_path
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    actor = actors["reviewer"]
    controller = Client()
    controller.force_login(actor)
    corpus = load_corpus(actor, controller)
    publish_amendment(actor, corpus)
    master = corpus[1]["CED-M"]
    originals = attach_transactions(actor, controller, master) | {str(corpus[0]["CED-A"].pk)}
    for reference, receipt, duplicate in [
        ("CL-0814", "GR-270814-01", False),
        ("CL-0815", "GR-270701-04", True),
    ]:
        path = tmp_path / f"{reference}-invoice.pdf"
        path.write_bytes(pdf([[
            "Supplier invoice", f"Invoice number: {reference}", "Invoice date: 15 August 2027",
            "Supplier: Carl Lund Textiles ApS", "Buyer: Jensen Retail A/S",
            "Account: JR-TX-014", "PO number: JR-271701", f"Goods receipt: {receipt}",
            "Currency: DKK", "SKU: LT-OAT", "Quantity: 8", "Unit price: 200.00",
            "Subtotal: 1600.00", "VAT: [unreadable]", "Total including VAT: DKK 2000.00",
        ]]))
        document = indexed_document(controller, path)
        reading = document.knowledge.purchase_record
        assert reading["status"] == "review" and reading["fields"]["receipt"] == receipt
        attach_purchase(actor, master, document)
        master.refresh_from_db()
        services.confirm_completeness(actor, master.pk, master.revision)
        reader = Client()
        reader.force_login(actors["reader"])
        result = question(reader, "Match July invoice CL-0701. How much should we pay and when?",
                          master.supplier, "2027-09-04")
        assert models.FinanceExchange.objects.get(pk=result["request_id"]).trace["tool"] == "match_invoice"
        if duplicate:
            assert result["status"] == "review" and "same goods receipt" in result["answer"]
            assert "Pay DKK" not in result["answer"]
        else:
            assert result["status"] == "answered" and "Pay DKK 2,000.00" in result["answer"]
            assert "31 July 2027" in result["answer"]
            assert {s["document"] for s in result["sources"]} == originals
