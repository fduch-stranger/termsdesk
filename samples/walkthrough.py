"""Seed the fictional Finance desk on a clean course or local installation."""
import json

from django.conf import settings
from django.db import transaction

from contract_app import models, services
from samples import fixtures
from samples.corpus import ROOT, indexed_document, load_corpus, publish_amendment


def publish_demo_clause(reviewer, client, code, clause, fields):
    supplier, _ = models.Supplier.objects.get_or_create(legal_entity=settings.FINANCE_WORKSPACE,
        vendor_account=clause["supplier"], defaults={"display_name": clause["supplier"]})
    title = f"{clause['supplier']} {code}"
    if models.Agreement.objects.filter(supplier=supplier, title=title).exists():
        return
    document = indexed_document(client, ROOT / "samples" / f"{code}.pdf")
    start = "2027-01-01"
    agreement = fixtures.agreement(reviewer, title, "master", supplier, document,
                                   effective_from=start, open_ended_confirmed=True)
    quote = clause["quote"]
    citation = fixtures.cite(reviewer, document, None, quote)
    value = {"category": clause["category"], "source_wording": quote, "conditions": clause["conditions"], **fields}
    fixtures.term(reviewer, agreement, value, citation, start)
    fixtures.complete(reviewer, agreement, document)


def prepare_conditional_clauses(reviewer, client):
    clauses = json.loads((ROOT / "samples/condition-cases.json").read_text())["clauses"]
    publish_demo_clause(reviewer, client, "HT-F", clauses["Freight"], {
        "label": "Delivery charges", "exact_text": clauses["Freight"]["quote"],
        "attributes": [], "rationale": "Order-value freight schedule"})
    publish_demo_clause(reviewer, client, "WP-R", clauses["Returns"], {
        "eligibility": clauses["Returns"]["quote"], "authorisation": "approved in writing",
        "return_window": None, "fees": None, "transport_responsibility": None})


def prepare_purchase_records(reviewer, client):
    supplier = models.Supplier.objects.get(legal_entity=settings.FINANCE_WORKSPACE, vendor_account="Carl Lund Textiles ApS")
    root = ROOT / "samples/transactions"
    for folder, suffix, start in ((root, "", "2027-06-28"), (root / "august", " · August 2027", "2027-08-09"),
                                  (root / "september", " · September 2027", "2027-09-01")):
        title = f"{supplier.display_name} purchasing records{suffix}"
        if models.Agreement.objects.filter(supplier=supplier, title=title).exists():
            continue
        paths = sorted(folder.glob("*.pdf"))
        docs = [indexed_document(client, path) for path in paths]
        record = fixtures.agreement(reviewer, title, "other", supplier, docs[0],
                                    effective_from=start, open_ended_confirmed=True)
        for doc in docs[1:]:
            record.refresh_from_db()
            services.attach_document(reviewer, record.pk, doc.pk, "supporting", record.revision)
        for doc in docs:
            if doc.coverage_missing:
                record.refresh_from_db()
                services.manual_coverage(reviewer, record.pk, doc.pk, doc.sha256, list(doc.coverage_missing),
                                         record.revision, "Synthetic walkthrough: reviewed the purchasing record.")
        record.refresh_from_db()
        services.confirm_completeness(reviewer, record.pk, record.revision)


@transaction.atomic
def seed_walkthrough(reviewer, client):
    corpus = load_corpus(reviewer, client)
    publish_amendment(reviewer, corpus)
    prepare_conditional_clauses(reviewer, client)
    prepare_purchase_records(reviewer, client)
