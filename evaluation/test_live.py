"""Opt-in live evaluation. Only writes synthetic results, in an isolated pytest database."""
from decimal import Decimal
import json
import os
from pathlib import Path
from time import sleep
from unittest.mock import patch

import pytest
from django.db import transaction
from django.test import Client

from contract_app import models
from samples import fixtures
from contract_app.ai import bedrock
from contract_app.finance import retrieval
from samples.corpus import PACK, ROOT, indexed_document, load_corpus, publish_amendment, upload
from tests.test_domain import actors


def question(client, text, supplier=None, day="2027-07-15"):
    payload = {"question": text, "as_of": day}
    if supplier:
        payload["supplier"] = str(supplier.pk)
    attempts = []
    for attempt in range(3):
        sleep(float(os.environ.get("COURSE_EVAL_INTERVAL", "7")))
        response = client.post("/api/v1/finance/questions", payload, content_type="application/json")
        assert response.status_code in (200, 503), (response.status_code, response.content[:200])
        data = response.json()
        if response.status_code == 503:
            trace = models.FinanceExchange.objects.get(pk=data["request_id"]).trace
            if trace.get("error") in {"ThrottlingException", "ServiceUnavailableException"} and attempt < 2:
                attempts.append(trace)
                sleep(20 * (attempt + 1))
                continue
        data["transient_attempts"] = attempts
        return data


def result(case, response, citations):
    request = response.get("request_id")
    trace = models.FinanceExchange.objects.get(pk=request).trace if request else {}
    return {"case": case["id"], "expected": case["expect"], "status": response["status"],
            "answer": response["answer"], "expected_sources": case["sources"],
            "sources": [citations[row["id"]] for row in response["sources"]],
            "packed": [citations[key] for key in trace.get("packed", [])], "trace": trace,
            "transient_attempts": response["transient_attempts"]}


def run_case(case, reviewer, reader, actor, corpus):
    docs, agreements, _, citations = corpus
    cid = case["id"]
    document = docs["CED-M"]
    supplier = agreements["ELM-M" if cid in {"02", "17"} else "CED-M"].supplier
    if cid in {"09", "14"}:
        prior = question(reader, "When does Jensen pay Carl Lund Textiles ApS?", supplier)
    if cid in {"11", "12", "13", "14"}:
        publish_amendment(actor, corpus)
    if cid == "15":
        before = (models.KnowledgeChunk.objects.filter(document=document).count(), models.ClauseEmbedding.objects.count())
        repeated = upload(reviewer, ROOT / "samples/CED-M.pdf")
        after = (models.KnowledgeChunk.objects.filter(document=document).count(), models.ClauseEmbedding.objects.count())
        ready = models.KnowledgeFile.objects.get(pk=document.pk).status == "ready"
        return {"case": cid, "passed": repeated["duplicate"] and ready and before == after, "before": before, "after": after}
    if cid == "16":
        before = list(document.knowledge_chunks.order_by("position").values_list("embedding_id", flat=True))
        response = reviewer.post(f"/api/v1/documents/{document.pk}/knowledge/", {"category": "agreement", "tags": "settlement"})
        assert response.status_code == 302
        from datetime import date
        visible = retrieval.published_evidence(actor, supplier, date(2027, 7, 15), label="settlement")
        after = list(document.knowledge_chunks.order_by("position").values_list("embedding_id", flat=True))
        return {"case": cid, "passed": before == after and bool(visible), "matching_citations": len(visible)}
    if cid == "17":
        response = reviewer.post(f"/api/v1/documents/{docs['ELM-M'].pk}/knowledge/", {"action": "archive"})
        assert response.status_code == 302
    day = {"11": "2027-06-30", "12": "2027-07-01"}.get(cid, "2027-07-15")
    if cid == "20":
        # Fault injection at the eligibility lookup shared by both Finance tools. The real model still routes the request.
        with patch.object(retrieval, "published_evidence", side_effect=TimeoutError()):
            response = question(reader, case["ask"], supplier)
    else:
        response = question(reader, case["ask"], None if cid in {"08", "09", "14"} else supplier, day)
    row = result(case, response, citations)
    if cid in {"09", "14"}:
        row["prior"] = result({"id": "prior", "expect": "45 days", "sources": ["CED-M/1"]}, prior, citations)
    return row


@pytest.mark.skipif(os.environ.get("COURSE_EVAL") != "live", reason="Uses billable Bedrock inference")
@pytest.mark.django_db
@pytest.mark.parametrize("rerank", [False, True], ids=["baseline", "reranked"])
@pytest.mark.parametrize("margin", [False, True], ids=["ordinary", "margin"])
def test_eval(actors, tmp_path, settings, rerank, margin):
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    settings.FINANCE_RERANK = rerank
    settings.EVIDENCE_ROOT = tmp_path / "evidence"
    settings.EVIDENCE_ROOT.mkdir()
    reviewer = Client()
    reviewer.force_login(actors["reviewer"])
    corpus = load_corpus(actors["reviewer"], reviewer, margin_dir=tmp_path if margin else None)
    destination = Path(os.environ["COURSE_EVAL_OUTPUT"])
    destination.mkdir(parents=True, exist_ok=True)
    label = "reranked" if rerank else "baseline"
    rows = []
    for case in PACK["cases"]:
        if (case["id"] == "19") != margin:
            continue
        reader = Client()
        reader.force_login(actors["reader"])
        with transaction.atomic():
            rows.append(run_case(case, reviewer, reader, actors["reviewer"], corpus))
            transaction.set_rollback(True)
        path = destination / (label + ("-margin" if margin else "") + ".json")
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(rows, indent=2) + "\n")
        pending.replace(path)
        print(f'{label} case {case["id"]}: {rows[-1].get("status", rows[-1].get("passed"))}', flush=True)

    from evaluation.report import score
    failed = [row["case"] for row in rows if not all(score(row))]
    assert not failed, f"{label} cases with incorrect facts, status or citations: {failed}"


@pytest.mark.skipif(os.environ.get("COURSE_EVAL") != "live", reason="Uses billable Bedrock inference")
@pytest.mark.django_db
def test_retrieval_comparison(actors, tmp_path, settings):
    from datetime import date
    from time import perf_counter
    settings.FINANCE_WORKSPACE = "Jensen Retail A/S"
    settings.EVIDENCE_ROOT = tmp_path
    reviewer = Client()
    reviewer.force_login(actors["reviewer"])
    _, agreements, _, citations = load_corpus(actors["reviewer"], reviewer)
    model = bedrock.Bedrock()
    cases = {"01", "02", "03", "04", "05", "06", "10"}
    rows = []
    for case in PACK["cases"]:
        if case["id"] not in cases:
            continue
        supplier = agreements["ELM-M" if case["id"] == "02" else "CED-M"].supplier
        evidence = retrieval.published_evidence(actors["reader"], supplier, date(2027, 7, 15))
        for rerank in (False, True):
            if rerank:
                sleep(float(os.environ.get("COURSE_RERANK_INTERVAL", "35")))
            trace = {"stages_ms": {}, "usage": {"embedding_tokens": 0}}
            started = perf_counter()
            hits = retrieval.semantic_search(model, case["ask"], evidence, trace, rerank)
            rows.append({"case": case["id"], "rerank": rerank, "expected": case["sources"],
                         "ranked": [citations[h["id"]] for h in hits], "trace": trace,
                         "elapsed_ms": round((perf_counter() - started) * 1000),
                         "estimated_usd": bedrock.estimated_cost_usd(trace["usage"], trace.get("rerank_units", 0))})
    output = Path(os.environ["COURSE_EVAL_OUTPUT"])
    output.mkdir(parents=True, exist_ok=True)
    (output / "retrieval.json").write_text(json.dumps(rows, indent=2) + "\n")


@pytest.mark.skipif(os.environ.get("COURSE_EVAL") != "live", reason="Uses billable Bedrock inference")
@pytest.mark.django_db
def test_scanned_rebate_schedule(actors, tmp_path, settings):
    settings.EVIDENCE_ROOT = tmp_path
    settings.DEMO_AI_EXTRACTION = "bedrock"
    reviewer = actors["reviewer"]
    client = Client()
    client.force_login(reviewer)
    document = indexed_document(client, ROOT / "samples/CED-R-scan.pdf")
    supplier = models.Supplier.objects.create(legal_entity="Jensen Retail A/S", vendor_account="CL", display_name="Carl Lund Textiles ApS")
    agreement = fixtures.agreement(reviewer, "Scanned rebate schedule", "rebate", supplier, document,
                                   effective_from="2027-07-01", open_ended_confirmed=True)
    response = client.post(f"/agreements/{agreement.pk}/propose-terms/")
    assert response.status_code == 302
    draft = models.TermRevision.objects.get(agreement=agreement, category="rebates", origin="ai")
    assert draft.status == "draft"
    citation = models.SourceCitation.objects.get(pk=draft.source_citations[0]["citation_id"])
    assert citation.document_id == document.pk and citation.locator == {"kind": "pdf_page", "page": 1}
    tiers = draft.typed_value["tiers"]
    assert [(t["threshold"]["currency"], Decimal(t["threshold"]["value"]), Decimal(t["rate"])) for t in tiers] == [
        ("DKK", 0, 0), ("DKK", 100000, Decimal("1.5")), ("DKK", 500000, Decimal("2.5")),
    ]
