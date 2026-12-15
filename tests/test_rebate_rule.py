from datetime import date
import json

from django.test import Client
import pytest

from contract_app import models
from contract_app.ai import bedrock
from contract_app.finance import rebate_rule, retrieval
from tests.test_domain import actors, complete, publish, setup_agreement


def decide(value, passages):
    rule = rebate_rule.published_rule(passages)
    return rule.apply({"placement": value}) if rule else None


QUOTE = "A 3.5% rebate applies to purchases ordered through EDI. Purchases ordered by email earn no rebate."


def test_rule_uses_only_an_unambiguous_published_clause():
    passage = {"category": "rebates", "quote": QUOTE, "conflict": False, "conditions": ["Ordered through EDI"]}
    channel = "edi"
    decision = decide(channel, [passage])
    assert decision.rate == "3.5" and decision.reply() == "The EDI order earns a 3.5% rebate."
    assert not decision.permits_draft("The order earns a 2% rebate.")
    assert decide(channel, [passage, passage]) is None
    assert decide(channel, [{**passage, "conflict": True}]) is None
    assert decide(channel, [{**passage, "conditions": ["Minimum annual volume"]}]) is None
    assert decide(channel, [{**passage, "quote": QUOTE + " Excludes clearance stock."}]) is None
    unknown = decide(None, [passage])
    assert unknown.channel is None
    assert unknown.permits_draft(unknown.reply())
    assert not unknown.permits_draft("Check how it was ordered. Book 3.5% for now.")


@pytest.mark.django_db
@pytest.mark.parametrize("route_category", ["placement_rebate", "rebates"])
def test_reader_can_answer_placement_question_in_same_thread(actors, monkeypatch, route_category):
    agreement, _, env = setup_agreement(actors["reviewer"])
    publish(actors["reviewer"], agreement, env)
    complete(actors["reviewer"], agreement)
    source = {"id": "rebate-clause", "category": "rebates", "quote": QUOTE, "conflict": False,
              "conditional": True, "conditions": ["Ordered through EDI"]}
    monkeypatch.setattr(retrieval, "published_evidence", lambda *args: [source])
    verified = []

    class Model:
        def complete(self, system, messages, trace, name, tools=None):
            if name == "select_tool":
                return {"content": [{"toolUse": {"name": "get_applicable_terms", "input": {"category": route_category}}}]}
            if name == "confirm_facts":
                return {"content": [{"toolUse": {"name": "record_result", "input": {"context": "stated_item", "supported": True}}}]}
            if name == "extract_facts":
                data = json.loads(messages[0]["content"][0]["text"])
                text = data["user_text"]
                assert text != "EDI"  # A canonical reply to the pending channel question is already structured.
                event = {"document": "acknowledgement", "order_reference": "order_in_question",
                         "assertion": "stated", "channel": "email", "quote": text}
                return {"content": [{"toolUse": {"name": "record_result", "input": {"events": [event]}}}]}
            assert name == "verify_support"
            verified.append(messages)
            return {"content": [{"text": "SUPPORTED"}]}

    monkeypatch.setattr(bedrock, "Bedrock", Model)
    reader = Client()
    reader.force_login(actors["reader"])

    def ask(text, supplier=None):
        data = {"question": text, "as_of": date(2027, 7, 15).isoformat()}
        if supplier:
            data["supplier"] = str(supplier)
        response = reader.post("/api/v1/finance/questions", data, content_type="application/json")
        assert response.status_code == 200
        return response.json()

    first = ask("The supplier confirmed by email. What rebate should I book?", agreement.supplier_id)
    expected_status = "answered" if route_category == "rebates" else "review"
    assert first["status"] == expected_status and "How was the order placed" in first["answer"]
    assert first["missing_fact"] == "order_placement_channel"
    assert first["sources"][0]["id"] == "rebate-clause"
    again = ask("We only have an email confirmation.")
    assert again["status"] == expected_status and again["missing_fact"] == "order_placement_channel"
    verified.clear()
    final = ask("EDI")
    assert final["status"] == "answered" and final["answer"] == "The EDI order earns a 3.5% rebate."
    assert "missing_fact" not in final
    assert final["sources"][0]["id"] == "rebate-clause" and len(verified) == 1
    assert models.FinanceExchange.objects.get(pk=final["request_id"]).trace["order_placement_channel"] == "edi"


def test_conflicting_placement_events_cannot_select_a_channel():
    from contract_app.finance.order_facts import placement_facts

    text = "We sent it by email and submitted it through EDI."
    events = [{"document": "purchase_order", "order_reference": "order_in_question", "assertion": "stated", "channel": "email", "quote": "sent it by email"},
              {"document": "purchase_order", "order_reference": "order_in_question", "assertion": "stated", "channel": "edi", "quote": "submitted it through EDI"}]
    assert placement_facts(events, text) == {}


def test_prior_order_does_not_supply_current_placement():
    from contract_app.finance.order_facts import placement_facts

    text = "The earlier order was emailed. This one was acknowledged by EDI."
    events = [{"document": "purchase_order", "order_reference": "prior", "assertion": "stated",
               "channel": "email", "quote": "The earlier order was emailed."},
              {"document": "acknowledgement", "order_reference": "order_in_question", "assertion": "stated",
               "channel": "edi", "quote": "This one was acknowledged by EDI."}]
    assert placement_facts(events, text) == {}
