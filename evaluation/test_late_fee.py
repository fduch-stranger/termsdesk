"""Reproduce the two demo questions and change only the clause for the two controls."""
import json
import os
from pathlib import Path

import pytest
from django.test import Client

from contract_app import models, services
from samples import fixtures
from samples.corpus import PACK, ROOT, indexed_document, load_corpus, publish_amendment, typed_clause
from evaluation.test_live import question
from tests.test_domain import actors


def amendment_with_fee(actor, reviewer, corpus, name, wording):
    original = next(doc["clauses"]["CED-A/1"] for doc in PACK["initial_state"]["documents"] if doc["id"] == "CED-A")
    quote = original + " " + wording
    path = ROOT / "samples/penalty-controls" / f"CED-A-{name}.docx"
    documents, agreements, revisions, citations = (dict(part) for part in corpus)
    master = agreements["CED-M"]
    document = indexed_document(reviewer, path)
    agreement = fixtures.agreement(actor, f"July amendment ({name} fee)", "amendment", master.supplier,
                                   document, effective_from="2027-07-01", open_ended_confirmed=True)
    services.confirm_parent(actor, agreement.pk, master.pk, agreement.revision, "2027-07-01")
    ref = fixtures.cite(actor, document, None, quote)
    revision = fixtures.term(actor, agreement, typed_clause("CED-A/1", quote, ref),
                             ref, "2027-07-01", publish=False)
    documents["CED-A"], agreements["CED-A"], revisions["CED-A/1"] = document, agreement, revision
    citations[ref] = "CED-A/1-test"
    return (documents, agreements, revisions, citations), ref


@pytest.mark.skipif(os.environ.get("COURSE_EVAL") != "live", reason="Uses billable Bedrock inference")
@pytest.mark.django_db
def test_late_payment(actors, tmp_path, settings):
    from django.db import transaction

    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    settings.EVIDENCE_ROOT = tmp_path
    reviewer = Client()
    reviewer.force_login(actors["reviewer"])
    recorded = json.loads((ROOT / "evaluation/hosted-agent-demo.json").read_text())["exchanges"]
    original = load_corpus(actors["reviewer"], reviewer)
    results = []
    output = Path(os.environ["COURSE_EVAL_OUTPUT"])
    output.mkdir(parents=True, exist_ok=True)
    for name, wording in [
        ("weak", None), ("fee", None),
        ("stated", "Overdue invoices accrue interest at 1% per month on the unpaid balance."),
        ("waived", "We waive all late-payment fees and interest on overdue invoices."),
    ]:
        with transaction.atomic():
            corpus, ref = original, None
            if wording:
                corpus, ref = amendment_with_fee(actors["reviewer"], reviewer, original, name, wording)
            publish_amendment(actors["reviewer"], corpus)
            supplier = corpus[1]["CED-M"].supplier
            reader = Client()
            reader.force_login(actors["reader"])
            if name == "weak":
                for turn in ("june", "july", "missing", "reply", "return"):
                    day = "2027-06-30" if turn == "june" else "2027-07-01"
                    assert question(reader, recorded[turn]["question"], supplier, day)["status"] in {"answered", "review"}
            prompt = recorded["weak" if name == "weak" else "fee"]["question"]
            reply = question(reader, prompt, supplier, "2027-07-01")
            exchange = models.FinanceExchange.objects.get(pk=reply["request_id"])
            results.append({"case": name, "question": prompt, "added_clause": wording, "response": reply, "trace": exchange.trace})
            (output / "penalty.json").write_text(json.dumps(results, indent=2) + "\n")
            if capture := os.environ.get("COURSE_DEMO_CAPTURE"):
                Path(capture).mkdir(parents=True, exist_ok=True)
                (Path(capture) / f"{name}.html").write_bytes(reader.get("/ask/").content)
            if wording:
                assert reply["status"] == "answered" and [s["id"] for s in reply["sources"]] == [ref], reply
                assert exchange.trace["support_method"] == "late_fee_quote" and exchange.trace["support_verified"]
                answer = reply["answer"].lower()
                if name == "stated":
                    assert "1%" in answer and "month" in answer
                else:
                    assert any(word in answer for word in ("waiv", "no late", "no penalty", "not charge", "not pay any penalty"))
            else:
                assert reply["status"] == "review" and reply["sources"] == [], reply
            transaction.set_rollback(True)
