import json
from datetime import date
from uuid import uuid4

import pytest

from contract_app import finance, models
from contract_app.ai import bedrock
from contract_app.finance import graph, order_facts, prompts, retrieval
from tests.test_domain import actors, complete, publish, setup_agreement


@pytest.mark.django_db
def test_existing_citation_cannot_justify_an_unsupported_penalty(actors, monkeypatch):
    agreement, _, env = setup_agreement(actors["reviewer"])
    publish(actors["reviewer"], agreement, env)
    complete(actors["reviewer"], agreement)
    exchange = models.FinanceExchange.objects.create(
        owner=actors["reader"], thread=uuid4(), supplier=agreement.supplier, as_of=date(2026, 12, 7),
        question="Is there a penalty if the invoice is paid late?",
    )

    class ContradictoryModel:
        def complete(self, system, messages, trace, name, tools=None):
            if name == "select_tool":
                return {"content": [{"toolUse": {"name": "get_applicable_terms", "input": {"category": "other"}}}]}
            if name == "generate":
                return {"content": [{"text": '{"choice":2}'}]}
            return {"content": [{"text": "INSUFFICIENT"}]}

    def unexpected_search(*args):
        pytest.fail("A failed support check must end the selected retrieval path.")

    monkeypatch.setattr(retrieval, "semantic_search", unexpected_search)
    finance.ask(exchange, client=ContradictoryModel())
    assert exchange.trace["workflow"] == "langgraph-v1"
    assert exchange.trace["tool"] == "get_applicable_terms"
    assert exchange.trace["support_verified"] is False
    assert exchange.status == "review"
    assert "Yes, there is a penalty" not in exchange.answer
    assert exchange.sources == []


def test_estimated_cost_includes_generation_embedding_and_reranking():
    usage = {"generate": {"inputTokens": 1000, "outputTokens": 1000}, "embedding_tokens": 1000}
    assert bedrock.estimated_cost_usd(usage, rerank_units=1) == pytest.approx(0.00159)


@pytest.mark.django_db
def test_rerank_failure_keeps_eligible_candidates_and_cached_vectors():
    from botocore.exceptions import ClientError

    class SearchModel:
        queries = []
        def embed(self, text, trace):
            self.queries.append(text)
            return [1.0, 0.0] if "payment" in text else [0.0, 1.0]
        def rerank(self, query, passages):
            raise ClientError({"Error": {"Code": "ThrottlingException"}}, "Rerank")

    passages = [{"id": "p", "category": "payment", "quote": "45 days"},
                {"id": "r", "category": "returns", "quote": "unopened goods only"}]
    model = SearchModel()
    trace = {"stages_ms": {}, "usage": {"embedding_tokens": 0}}
    for _ in range(2):
        result = retrieval.semantic_search(model, "payment", passages, trace, True)
        assert [p["id"] for p in result] == ["p", "r"]
        assert trace["fallback"] == "rerank:ThrottlingException"
    assert model.queries == ["payment", "payment\n45 days", "returns\nunopened goods only", "payment"]


@pytest.mark.django_db
def test_memory_clear_is_scoped_to_owner(actors):
    from django.test import Client
    supplier = models.Supplier.objects.create(legal_entity="DEMO", vendor_account="01", display_name="Test")
    for actor in (actors["reader"], actors["reviewer"]):
        models.FinanceExchange.objects.create(owner=actor, thread=uuid4(), supplier=supplier,
                                              as_of=date(2027, 7, 15), question="Payment?")
        models.FinancePreference.objects.create(owner=actor, language="Danish")
    client = Client()
    client.force_login(actors["reader"])
    assert client.post("/ask/memory/", {"action": "clear"}).status_code == 302
    assert list(models.FinanceExchange.objects.values_list("owner_id", flat=True)) == [actors["reviewer"].pk]
    assert list(models.FinancePreference.objects.values_list("owner_id", flat=True)) == [actors["reviewer"].pk]


@pytest.mark.django_db
def test_reader_cannot_open_another_workspaces_published_agreement_or_source(actors):
    from django.test import Client
    reviewer = actors["reviewer"]
    other = models.Supplier.objects.create(legal_entity="Olsen Retail A/S", vendor_account="CED",
                                           display_name="External Cedar")
    local, _, local_env = setup_agreement(reviewer)
    foreign, doc, foreign_env = setup_agreement(reviewer, 2, other)
    for agreement, envelope in ((local, local_env), (foreign, foreign_env)):
        publish(reviewer, agreement, envelope)
        complete(reviewer, agreement)
    client = Client()
    client.force_login(actors["reader"])
    listed = client.get("/api/v1/agreements")
    assert listed.status_code == 200 and str(local.pk).encode() in listed.content
    assert str(foreign.pk).encode() not in listed.content
    for url in (f"/agreements/{foreign.pk}/", f"/api/v1/documents/{doc.pk}/content",
                f"/api/v1/suppliers/{other.pk}/terms"):
        response = client.get(url)
        assert response.status_code == 404 and b"External Cedar" not in response.content
    assert client.get(f"/api/v1/suppliers/{local.supplier_id}/terms").status_code == 200


@pytest.mark.django_db
def test_workspace_memory_clear_preserves_other_workspace_and_fresh_thread_clarifies(actors, settings):
    from django.test import Client
    client = Client()
    reader = actors["reader"]
    client.force_login(reader)
    for workspace in ("Olsen Retail A/S", "Jensen Retail A/S"):
        settings.FINANCE_WORKSPACE = workspace
        supplier = models.Supplier.objects.create(legal_entity=workspace, vendor_account="01", display_name="Test")
        models.FinanceExchange.objects.create(owner=reader, supplier=supplier, thread=uuid4(),
                                              as_of=date(2027, 7, 15), question="Payment?")
        assert client.post("/ask/memory/", {"action": "preference", "language": "Danish"}).status_code == 302
    response = client.post("/api/v1/finance/questions", {"question": "When is payment due?", "as_of": "2027-07-15"},
                           content_type="application/json")
    assert response.json()["status"] == "clarification" and not response.json()["sources"]
    assert client.post("/ask/memory/", {"action": "clear"}).status_code == 302
    assert list(models.FinancePreference.objects.values_list("workspace", flat=True)) == ["Olsen Retail A/S"]
    assert list(models.FinanceExchange.objects.values_list("supplier__legal_entity", flat=True)) == ["Olsen Retail A/S"]


def test_tool_planning_can_recover_from_a_provider_model_error():
    from botocore.exceptions import ClientError
    trace = {}

    class RecoveringModel:
        def complete(self, system, messages, trace, name, tools=None):
            if name == "select_tool":
                raise ClientError({"Error": {"Code": "ModelErrorException"}}, "Converse")
            return {"content": [{"text": '{"name":"get_applicable_terms","input":{"category":"payment"}}'}]}

    call = prompts.route_question(RecoveringModel(), {"question": "When is payment due?"}, trace)
    assert call["input"]["category"] == "payment" and trace["route_fallback"] == "ModelErrorException"


@pytest.mark.django_db
def test_outside_workspace_question_stops_before_any_model_or_document_lookup(actors):
    agreement, _, _ = setup_agreement(actors["reviewer"])
    models.Supplier.objects.create(legal_entity="Olsen Retail A/S", vendor_account="01", display_name="External")
    exchange = models.FinanceExchange.objects.create(owner=actors["reader"], supplier=agreement.supplier,
                      thread=uuid4(), as_of=date(2027, 7, 15), question="What agreement does Olsen Retail A/S have?")
    finance.ask(exchange, client=object())
    assert exchange.status == "review" and exchange.sources == [] and exchange.trace["scope"] == "outside_workspace"
    assert not exchange.trace.get("tool") and exchange.trace["estimated_usd"] == 0


@pytest.mark.django_db
def test_long_history_is_trimmed_to_leave_space_for_evidence(actors, monkeypatch):
    agreement, _, env = setup_agreement(actors["reviewer"])
    publish(actors["reviewer"], agreement, env)
    complete(actors["reviewer"], agreement)
    shared = dict(owner=actors["reader"], supplier=agreement.supplier, thread=uuid4(), as_of=date(2027, 7, 15))
    for _ in range(8):
        models.FinanceExchange.objects.create(**shared, question="word " * 200, answer="prior " * 300, status="answered")
    exchange = models.FinanceExchange.objects.create(**shared, question="What is the wording?")
    class CheckingModel:
        def complete(self, system, messages, trace, name, tools=None):
            if name == "select_tool":
                assert len(messages[0]["content"][0]["text"].encode()) < prompts.INPUT_BUDGET
                return {"content": [{"toolUse": {"name": "get_applicable_terms", "input": {"category": "other"}}}]}
            if name == "generate":
                context = json.loads(messages[0]["content"][0]["text"])
                assert context["options"]["1"] == "Full clause"
                return {"content": [{"text": '{"choice":1}'}]}
            assert name == "verify_support"
            return {"content": [{"text": "SUPPORTED"}]}
    finance.ask(exchange, client=CheckingModel())
    assert exchange.status == "answered" and 0 < exchange.trace["history_turns"] < 6
    assert exchange.trace["context_bytes"] <= prompts.INPUT_BUDGET and exchange.trace["packed"]


@pytest.mark.django_db
def test_missing_evidence_with_unknown_model_reference_yields_review(actors, monkeypatch):
    agreement, _, env = setup_agreement(actors["reviewer"])
    publish(actors["reviewer"], agreement, env)
    complete(actors["reviewer"], agreement)
    exchange = models.FinanceExchange.objects.create(owner=actors["reader"], thread=uuid4(), supplier=agreement.supplier,
                      as_of=date(2027, 7, 15), question="Is there a penalty?")
    class UncertainModel:
        def complete(self, system, messages, trace, name, tools=None):
            if name == "select_tool":
                return {"content": [{"toolUse": {"name": "search_clauses", "input": {"query": "penalty"}}}]}
            return {"content": [{"text": '{"status":"review","answer":"No specific penalty","sources":["missing"]}'}]}
    monkeypatch.setattr(retrieval, "semantic_search", lambda client, query, passages, trace, rerank: passages)
    finance.ask(exchange, client=UncertainModel())
    assert exchange.status == "review" and not exchange.sources


@pytest.mark.parametrize("answer, refs", [
    ("  ", ["S1"]), (42, ["S1"]), ("45 days.", "S1"),
    ("45 days.", [1]), ("45 days.", []), ("45 days.", ["S2"]),
])
def test_unusable_answer_draft_goes_to_review(answer, refs):
    from types import SimpleNamespace
    runtime = SimpleNamespace(context=graph.QuestionRun())
    state = {"draft": {"status": "answered", "answer": answer, "sources": refs},
             "sources": {"S1": {"id": "payment"}}, "call": {"name": "get_applicable_terms"}}
    outcome = graph.validate_citations(state, runtime)
    assert outcome["status"] == "review" and outcome["citations"] == []
    assert runtime.context.trace["rejected_output"] == "invalid_evidence"


@pytest.mark.django_db
def test_empty_clause_search_finishes_without_a_second_lookup(actors, monkeypatch):
    from django.test import Client

    agreement, _, env = setup_agreement(actors["reviewer"])
    publish(actors["reviewer"], agreement, env)
    complete(actors["reviewer"], agreement)
    calls = []

    class SearchModel:
        def complete(self, system, messages, trace, name, tools=None):
            calls.append(name)
            return {"content": [{"toolUse": {"name": "search_clauses", "input": {"query": "late fee"}}}]}

    def empty_search(client, query, passages, trace, rerank):
        calls.append(query)
        assert passages
        return []

    monkeypatch.setattr(bedrock, "Bedrock", SearchModel)
    monkeypatch.setattr(retrieval, "semantic_search", empty_search)
    reader = Client()
    reader.force_login(actors["reader"])
    payload = {"question": "What fee applies?", "as_of": "2027-07-15", "supplier": str(agreement.supplier_id)}
    result = reader.post("/api/v1/finance/questions", payload, content_type="application/json").json()
    assert result["status"] == "review" and result["sources"] == []
    assert calls == ["select_tool", "late fee"]
    saved = models.FinanceExchange.objects.get(pk=result["request_id"])
    assert saved.trace["tool"] == "search_clauses" and saved.answer == result["answer"]


def test_clause_choice_preserves_both_outcomes_and_cannot_supply_new_wording():
    from types import SimpleNamespace

    quote = "Web orders receive a 3% discount. Telephone orders receive no discount."
    options = graph.clause_options({"quote": quote}, {"evidence": {"S1": {"quote": quote}}})
    state = {"sources": {"S1": {"quote": quote}}, "context": {"options": options}}

    class Formatter:
        def complete(self, system, messages, trace, name):
            assert name == "generate" and system == prompts.CLAUSE_CHOICE
            return {"content": [{"text": json.dumps({"choice": self.choice, "answer": "Invented fee."})}]}

    model = Formatter()
    runtime = SimpleNamespace(context=graph.QuestionRun(client=model))
    for model.choice, expected in ((1, quote), (2, "Yes. " + quote), (3, "No. " + quote),
                                   ("5", "Telephone orders receive no discount.\n\nPublished wording: " + quote)):
        assert graph.compose(state, runtime)["draft"] == {"status": "answered", "answer": expected, "sources": ["S1"]}
    model.choice = 0
    draft = graph.compose(state, runtime)["draft"]
    assert draft["status"] == "review" and draft["sources"] == []
    model.choice = "Invented fee."
    with pytest.raises(prompts.ModelOutputError, match="invalid_clause_choice"):
        graph.compose(state, runtime)


def test_optional_sentence_choices_leave_room_for_the_entire_clause():
    quote = "A " + "material " * 720 + "condition applies. Another outcome applies elsewhere."
    passage = {"quote": quote}
    context = {"history": [], "evidence": {"S1": passage}}
    context["options"] = graph.clause_options(passage, context)
    assert set(context["options"]) == {"0", "1", "2", "3"}
    assert prompts.json_size(context) + len(prompts.CLAUSE_CHOICE) <= prompts.INPUT_BUDGET


@pytest.mark.django_db
def test_conditional_replacement_reaches_finance_as_conflicting_evidence(actors):
    from contract_app import services

    reviewer = actors["reviewer"]
    old, _, original = setup_agreement(reviewer)
    new, _, amendment = setup_agreement(reviewer, 2, old.supplier)
    original["typed_value"]["conditions"] = ["Only on orders placed in writing"]
    before = publish(reviewer, old, original)
    after = publish(reviewer, new, amendment)
    services.confirm_replacement(reviewer, before.stable_term_id, after.stable_term_id,
                                 "2026-01-01", None, original["scope"], before.revision, after.revision)
    complete(reviewer, old)
    complete(reviewer, new)
    evidence = retrieval.published_evidence(actors["reader"], old.supplier, date(2026, 2, 1))
    expected = {env["citations"][0]["citation_id"] for env in (original, amendment)}
    assert {p["id"] for p in evidence if p["conflict"]} == expected


@pytest.mark.parametrize("call", [
    {"name": "other", "input": {}},
    {"name": "get_applicable_terms", "input": {"category": "invoices"}},
    {"name": "search_clauses", "input": {"query": "   "}},
    {"name": "search_clauses", "input": {"query": "payment", "supplier": "someone else"}},
    {"name": "match_invoice", "input": {"amount_due": "12"}},
])
def test_unusable_model_routes_are_rejected(call):
    with pytest.raises(prompts.ModelOutputError):
        prompts.validate_call(call)


def test_invented_fact_evidence_is_treated_as_missing():
    class Model:
        def complete(self, *args):
            event = {"document": "purchase_order", "order_reference": "order_in_question",
                     "assertion": "stated", "channel": "edi", "quote": "We ordered through EDI."}
            return {"content": [{"toolUse": {"name": "record_result", "input": {"events": [event]}}}]}

    facts = order_facts.extract(Model(), "placement_rebate", "We only have the confirmation.", None, {})
    assert facts == {}


def test_real_excerpt_about_confirmation_cannot_certify_placement():
    class Model:
        def complete(self, system, messages, trace, name, tools):
            if name == "extract_facts":
                event = {"document": "purchase_order", "order_reference": "order_in_question",
                         "assertion": "stated", "channel": "edi", "quote": "confirmed via EDI"}
                return {"content": [{"toolUse": {"name": "record_result", "input": {"events": [event]}}}]}
            assert name == "confirm_facts"
            return {"content": [{"toolUse": {"name": "record_result", "input": {"context": "unknown", "supported": False}}}]}

    facts = order_facts.extract(Model(), "placement_rebate", "Only confirmed via EDI.", None, {})
    assert facts == {}


def test_fact_stages_are_priced_at_the_configured_model_rate():
    usage = {"extract_facts": {"inputTokens": 1000, "outputTokens": 1000}, "embedding_tokens": 0}
    assert bedrock.estimated_cost_usd(usage, rerank_units=0) == pytest.approx(0.00525)
    assert bedrock.estimated_cost_usd(usage, 0, "eu.amazon.nova-2-lite-v1:0") == pytest.approx(0.004026)


def test_malformed_tool_arguments_are_replanned_before_retrieval():
    class Router:
        def complete(self, system, messages, trace, name, tools=None):
            if name == "select_tool":
                return {"content": [{"toolUse": {"name": "get_applicable_terms", "input": {"category": "return"}}}]}
            assert name == "select_tool_json"
            return {"content": [{"text": '{"name":"get_applicable_terms","input":{"category":"returns"}}'}]}

    trace = {}
    call = prompts.route_question(Router(), {"question": "And what about returns?"}, trace)
    assert call["input"] == {"category": "returns"}
    assert trace["route_fallback"] == "invalid_tool_input"


def test_scope_echo_on_a_follow_up_cannot_change_retrieval_scope():
    scope = {"workspace": "Jensen Retail A/S", "supplier": "Carl Lund Textiles ApS", "date": "2027-07-15"}
    call = {"name": "get_applicable_terms", "input": {**scope, "category": "returns"}}
    assert prompts.validate_call(call, scope)["input"] == {"category": "returns"}
    call["input"]["workspace"] = "Olsen Retail A/S"
    with pytest.raises(prompts.ModelOutputError):
        prompts.validate_call(call, scope)
