import json
from pathlib import Path

import pytest
from django.test import Client

from contract_app import models, services
from samples import fixtures
from contract_app.ai import bedrock
from contract_app.finance import returns_rule
from tests.test_domain import actors, complete, setup_agreement


def decide(value, passages):
    rule = returns_rule.published_rule(passages)
    return rule.apply(value) if rule else None


PACK = json.loads((Path(__file__).resolve().parents[1] / "samples/condition-cases.json").read_text())
SOURCE = {**PACK["clauses"]["Returns"], "conditional": True, "conflict": False}


FACTS = {
    "standard-return": {"stock": "standard", "packaging": "unopened", "approval": "written"},
    "exception": {"stock": "personalized", "packaging": "unopened", "approval": "written"},
    "missing-approval": {"stock": "standard", "packaging": "unopened", "approval": "verbal"},
}


@pytest.mark.parametrize("case", [c for c in PACK["scenarios"] if c["clause"] == "Returns"],
                         ids=lambda case: case["id"])
def test_verify_each_return_draft(case):
    decision = decide(FACTS[case["id"]], [SOURCE])
    assert decision.permits_draft(case["supported"])
    assert not decision.permits_draft(case["unsupported"])
    for language in ("English", "Danish", "Ukrainian"):
        assert decision.permits_draft(decision.reply(language))


def test_refuse_opposite_verdict_even_after_a_matching_first_word():
    permit = decide(FACTS["standard-return"], [SOURCE])
    exclude = decide(FACTS["exception"], [SOURCE])
    assert permit.permits_draft("This return is allowed.")
    assert exclude.permits_draft("This item does not qualify.")
    assert not permit.permits_draft("Yes. No returns are permitted.")
    assert not exclude.permits_draft("No. You can return it.")


def test_policy_must_be_unique_complete_and_applicable():
    facts = FACTS["exception"]
    assert decide(facts, [SOURCE, SOURCE]) is None
    for changes in ({"conflict": True}, {"returns_restricted": True}, {"category": "other"},
                    {"conditions": ["Undamaged packaging required"]},
                    {"quote": "Returns of unopened stock require written authorization."},
                    {"quote": SOURCE["quote"] + " Outlet orders are excluded."}):
        assert decide(facts, [{**SOURCE, **changes}]) is None


@pytest.mark.django_db
def test_reader_uses_published_rule_and_cites_the_policy(actors, monkeypatch):
    reviewer = actors["reviewer"]
    agreement, document, _ = setup_agreement(reviewer)
    citation = services.create_citation(reviewer, document.pk, {"kind": "pdf_page", "page": 1}, SOURCE["quote"])
    term = {"category": "returns", "source_wording": SOURCE["quote"], "conditions": SOURCE["conditions"],
            "eligibility": SOURCE["quote"], "authorisation": "approved in writing",
            "return_window": None, "fees": None, "transport_responsibility": None}
    fixtures.term(reviewer, agreement, term, str(citation.pk), "2026-01-01")
    complete(reviewer, agreement)
    checked = []

    class Model:
        def complete(self, system, messages, trace, name, tools=None):
            if name == "select_tool":
                return {"content": [{"toolUse": {"name": "get_applicable_terms", "input": {"category": "stock_return"}}}]}
            if name == "confirm_facts":
                return {"content": [{"toolUse": {"name": "record_result", "input": {"context": "stated_item", "supported": True}}}]}
            if name == "extract_facts":
                text = json.loads(messages[0]["content"][0]["text"])["user_text"]
                case = next(c for c in PACK["scenarios"] if c["question"] == text)
                return {"content": [{"toolUse": {"name": "record_result", "input": {"evidence": text, **FACTS[case["id"]]}}}]}
            assert name == "verify_support"
            evidence, = json.loads(messages[0]["content"][0]["text"])["evidence"]
            assert evidence["quote"] == SOURCE["quote"]
            checked.append(evidence["return_decision"])
            return {"content": [{"text": "SUPPORTED"}]}

    monkeypatch.setattr(bedrock, "Bedrock", Model)
    reader = Client()
    reader.force_login(actors["reader"])
    for case in PACK["scenarios"]:
        if case["clause"] != "Returns":
            continue
        response = reader.post("/api/v1/finance/questions", {
            "supplier": str(agreement.supplier_id), "question": case["question"], "as_of": "2027-07-15",
        }, content_type="application/json")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "answered" and data["sources"][0]["id"] == str(citation.pk)
        assert models.FinanceExchange.objects.get(pk=data["request_id"]).trace["answer_method"] == "stock_return"
    assert checked == ["permitted", "personalized_excluded", "written_approval_needed"]
