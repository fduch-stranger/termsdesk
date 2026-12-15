from decimal import Decimal
import json
from pathlib import Path

import pytest

from contract_app import models
from contract_app.ai import bedrock
from contract_app.finance import freight_rule, graph, retrieval
from django.test import Client
from tests.test_domain import actors, complete, publish, setup_agreement


def decide(value, passages):
    rule = freight_rule.published_rule(passages)
    return rule.apply({"total_dkk": value}) if rule else None


STUDY = Path(__file__).resolve().parents[1] / "samples/condition-cases.json"
PASSAGE = {**json.loads(STUDY.read_text())["clauses"]["Freight"], "conflict": False}


def question(total):
    return f"Our order is DKK {total}. What is the delivery charge?"


@pytest.mark.parametrize("total,fee", [
    ("999", 45), ("999.99", 45), ("1,000", 0), ("1000.01", 0), ("1,001", 0),
])
def test_order_total_selects_only_the_published_charge(total, fee):
    result = decide(total.replace(",", ""), [PASSAGE])
    assert result.charge == Decimal(fee)
    assert result.permits_draft(result.reply())
    assert result.permits_draft(f"For an order of DKK {total}, the delivery charge is DKK {fee}.")
    assert not result.permits_draft(f"The delivery charge is DKK {45 if fee == 0 else 0}.")
    assert result.verifier_evidence(PASSAGE)["calculation"]["delivery_charge"] == str(fee)


@pytest.mark.parametrize("amount", [None, "unknown", "0.001", "-999", "1e9", "NaN", "1" * 50])
def test_unusable_extracted_amount_requests_clarification(amount):
    result = decide(amount, [PASSAGE])
    assert result.total is None
    assert result.reply() == "What is the order total in DKK?"
    assert not result.permits_draft("The delivery charge is DKK 0.")


def test_threshold_and_both_charges_come_from_the_citation():
    quote = PASSAGE["quote"].replace("1,000", "700").replace("DKK 0.", "DKK 10.").replace("DKK 45.", "DKK 75.")
    source = {**PASSAGE, "quote": quote, "conditions": []}
    assert decide("699.99", [source]).charge == 75
    assert decide("700", [source]).charge == 10


def test_only_apply_the_rule_to_complete_unambiguous_scoped_evidence():
    q = "1000"
    assert decide(q, []) is None
    assert decide(q, [PASSAGE, PASSAGE]) is None
    for changes in ({"category": "payment"}, {"conflict": True}, {"freight_restricted": True},
                    {"conditions": ["Domestic deliveries only"]},
                    {"quote": PASSAGE["quote"].replace("below DKK 1,000", "below DKK 900")},
                    {"quote": PASSAGE["quote"] + " Excludes express deliveries."}):
        assert decide(q, [{**PASSAGE, **changes}]) is None


@pytest.mark.django_db
def test_reader_receives_a_cited_fee_and_can_supply_the_missing_total(actors, monkeypatch):
    agreement, _, env = setup_agreement(actors["reviewer"])
    publish(actors["reviewer"], agreement, env)
    complete(actors["reviewer"], agreement)
    source = {**PASSAGE, "id": "delivery-schedule", "conditional": True}
    monkeypatch.setattr(retrieval, "published_evidence", lambda *args: [source])
    calculations = []
    events = []
    monkeypatch.setattr(graph.logger, "info", lambda raw: events.append(json.loads(raw)))

    class Model:
        def complete(self, system, messages, trace, name, tools=None):
            if name == "select_tool":
                return {"content": [{"toolUse": {"name": "get_applicable_terms", "input": {"category": "freight_charge"}}}]}
            if name == "confirm_facts":
                return {"content": [{"toolUse": {"name": "record_result", "input": {"context": "stated_item", "supported": True}}}]}
            if name == "extract_facts":
                data = json.loads(messages[0]["content"][0]["text"])
                text = data["user_text"]
                total = next((v.replace(",", "") for v in ("999", "1,000", "1,001") if v in text), "unknown")
                if text == "DKK 999":
                    assert data["matching_follow_up"]
                return {"content": [{"toolUse": {"name": "record_result", "input": {"total_dkk": total, "amount_source": "exact_order_value_dkk", "evidence": text}}}]}
            assert name == "verify_support"
            evidence = json.loads(messages[0]["content"][0]["text"])["evidence"]
            calculations.append(evidence[0]["calculation"]["delivery_charge"])
            return {"content": [{"text": "SUPPORTED"}]}

    monkeypatch.setattr(bedrock, "Bedrock", Model)
    reader = Client()
    reader.force_login(actors["reader"])

    def ask(text, *, specify=False):
        data = {"question": text, "as_of": "2027-07-15"}
        if specify:
            data["supplier"] = str(agreement.supplier_id)
        response = reader.post("/api/v1/finance/questions", data, content_type="application/json")
        assert response.status_code == 200
        result = response.json()
        assert result["sources"][0]["id"] == "delivery-schedule"
        assert models.FinanceExchange.objects.get(pk=result["request_id"]).trace["answer_method"] == "freight_threshold"
        return result

    first = ask("What is the delivery charge?", specify=True)
    assert first["missing_fact"] == "order_total_dkk" and not calculations
    for text, fee in [("DKK 999", 45), (question("1,000"), 0), (question("1,001"), 0)]:
        answer = ask(text)
        assert answer["status"] == "answered" and answer["answer"] == f"The delivery charge is DKK {fee}."
    assert calculations == ["45", "0", "0"]
    event = events[-1]
    assert event["id"] == answer["request_id"] and event["packed"] == ["delivery-schedule"]
    assert "order_total_dkk" not in event and "question" not in event
    assert models.FinanceExchange.objects.get(pk=event["id"]).trace["order_total_dkk"] is not None
