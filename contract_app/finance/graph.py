"""One synchronous graph per Finance question. Django owns access and publication."""
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from time import perf_counter
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID

from django.conf import settings
from django.shortcuts import get_object_or_404
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from .. import models
from ..ai import bedrock
from . import freight_rule, order_facts, prompts, rebate_rule, retrieval, returns_rule, three_way, verification

logger = logging.getLogger("finance.trace")


# CloudWatch carries operational measurements and source IDs. Business inputs
# such as order totals belong in the owner-scoped exchange only.
LOG_TRACE_FIELDS = (
    "id", "workflow", "prompt", "model", "fact_model", "embedding_model", "rerank_model",
    "tool", "rerank", "rerank_units", "candidates", "packed", "indexed_matches",
    "context_bytes", "history_turns", "answer_method", "clause_choice",
    "support_method", "support_verified", "rejected_output", "scope",
    "stages_ms", "elapsed_ms", "usage", "estimated_usd", "error", "fallback", "route_fallback",
)


class AnswerDraft(BaseModel):
    """Shape of a proposed answer. The graph checks citations and their meaning separately."""

    model_config = ConfigDict(strict=True)

    status: Literal["answered", "review"]
    answer: Annotated[str, StringConstraints(pattern=r"\S")]
    sources: list[str]


class State(TypedDict, total=False):
    question: dict
    call: dict
    selected: list
    context: dict
    sources: dict
    draft: dict
    status: str
    answer: str
    citations: list
    placement_reply: bool
    freight_reply: bool
    decision: rebate_rule.PlacementRebate | freight_rule.FreightCharge | returns_rule.StockReturn | None


@dataclass
class QuestionRun:
    owner: Any = None
    thread: UUID | str | None = None
    supplier_id: str | None = None
    as_of: str = ""
    text: str = ""
    label: str = ""
    exchange: models.FinanceExchange | None = None
    client: Any = None
    rerank: bool | None = None
    trace: dict = field(default_factory=dict)


def review(reason):
    return {"status": "review", "answer": reason, "citations": []}


def resolve_supplier(state: State, runtime: Runtime[QuestionRun]):
    run = runtime.context
    if run.exchange is None:
        suppliers = retrieval.published_suppliers()
        supplier_id = run.supplier_id
        if not supplier_id:
            supplier_id = models.FinanceExchange.objects.filter(
                owner=run.owner, thread=run.thread, supplier__in=suppliers,
            ).order_by("-created_at").values_list("supplier_id", flat=True).first()
            if supplier_id is None:
                return {"status": "clarification", "answer": "Which supplier do you mean? Choose a supplier to continue."}
        supplier = get_object_or_404(suppliers, pk=supplier_id)
        run.exchange = models.FinanceExchange.objects.create(
            owner=run.owner, thread=run.thread, supplier=supplier, question=run.text, as_of=date.fromisoformat(run.as_of),
        )
    run.trace["id"] = str(run.exchange.pk)
    return {}


def prepare_question(state: State, runtime: Runtime[QuestionRun]):
    run = runtime.context
    exchange = run.exchange
    previous = models.FinanceExchange.objects.filter(
        owner=exchange.owner, thread=exchange.thread, supplier=exchange.supplier, status__in=["answered", "review"],
    ).order_by("-created_at").values("question", "answer", "as_of", "trace__awaiting_order_placement", "trace__awaiting_order_total")[:6]
    previous = list(previous)
    pending = None
    if previous and previous[0]["as_of"] == exchange.as_of:
        if previous[0]["trace__awaiting_order_placement"]:
            pending = "placement_rebate"
        elif previous[0]["trace__awaiting_order_total"]:
            pending = "freight_charge"
    history = [{"question": row["question"], "answer": row["answer"], "date": str(row["as_of"])}
               for row in reversed(previous)]
    question = {"question": exchange.question, "workspace": settings.FINANCE_WORKSPACE,
                "supplier": exchange.supplier.display_name, "date": str(exchange.as_of), "history": history, "pending": pending}
    while history and prompts.json_size(question) + prompts.json_size(prompts.TOOLS) + len(prompts.ROUTE) > prompts.INPUT_BUDGET:
        history.pop(0)
    names = models.Supplier.objects.exclude(legal_entity=settings.FINANCE_WORKSPACE).values_list("legal_entity", flat=True).distinct()
    if any(name and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", exchange.question, re.I) for name in names):
        run.trace["scope"] = "outside_workspace"
        return review("This assistant can only answer about agreements in the selected workspace.")
    return {"question": question}


def select_tool(state: State, runtime: Runtime[QuestionRun]):
    run = runtime.context
    if run.client is None:
        run.client = bedrock.Bedrock()
    call = prompts.route_question(run.client, state["question"], run.trace)
    kind = call["input"].get("transaction")
    pending = state["question"]["pending"]
    if call["name"] == "get_applicable_terms" and call["input"].get("category") == "rebates":
        kind = "placement_rebate"
    run.trace["tool"] = call["name"]
    return {"call": call, "placement_reply": pending == kind == "placement_rebate",
            "freight_reply": pending == kind == "freight_charge"}


def match_invoice(state: State, runtime: Runtime[QuestionRun]):
    run = runtime.context
    with bedrock.stage(run.trace, "three_way_match"):
        result = three_way.run(run.exchange, run.label)
    run.trace.update(answer_method="three_way_match", support_verified=result["status"] == "answered",
                     packed=[s["id"] for s in result["citations"]])
    return result


def published_passages(run):
    exchange = run.exchange
    with bedrock.stage(run.trace, "published_lookup"):
        return retrieval.published_evidence(exchange.owner, exchange.supplier, exchange.as_of, run.label)


PUBLISHED_RULES = {
    "placement_rebate": rebate_rule.published_rule,
    "freight_charge": freight_rule.published_rule,
    "stock_return": returns_rule.published_rule,
}


def get_applicable_terms(state: State, runtime: Runtime[QuestionRun]):
    passages = published_passages(runtime.context)
    category = state["call"]["input"].get("category")
    if category not in prompts.CATEGORIES:
        raise prompts.ModelOutputError("invalid_category")
    selected = [p for p in passages if p["category"] == category]
    decision = None
    kind = state["call"]["input"].get("transaction")
    # A general lookup can land on the same conditional rebate as a transaction lookup.
    # Both require placement evidence before selecting an individual rate.
    if category == "rebates":
        kind = "placement_rebate"
    if kind and (rule := PUBLISHED_RULES[kind](passages)) is not None:
        run = runtime.context
        question = state["question"]
        facts = order_facts.extract(run.client, kind, question["question"], question["pending"], run.trace)
        decision = rule.apply(facts)
    return {"selected": selected, "decision": decision}


def search_clauses(state: State, runtime: Runtime[QuestionRun]):
    run = runtime.context
    passages = published_passages(run)
    query = state["call"]["input"].get("query")
    if not isinstance(query, str) or not 1 <= len(query) <= 2000:
        raise prompts.ModelOutputError("invalid_query")
    return {"selected": retrieval.semantic_search(run.client, query, passages, run.trace, run.rerank)}


# IDs are serialized as JSON object keys for the model. Sentence choices follow the four fixed choices.
INSUFFICIENT, FULL_CLAUSE, CONFIRM, DENY = "0", "1", "2", "3"


def clause_options(passage, context):
    """Offer a framing choice while keeping every fact and qualification in the published quote."""
    options = {INSUFFICIENT: "Insufficient evidence", FULL_CLAUSE: "Full clause",
               CONFIRM: "Yes, followed by full clause", DENY: "No, followed by full clause"}
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", passage["quote"])
    if len(sentences) > 1:
        excerpts = {str(index): sentence for index, sentence in enumerate(sentences, start=len(options))}
        # Optional openings must never displace the clause they are meant to introduce.
        smallest_context = {**context, "history": [], "options": {**options, **excerpts}}
        if prompts.json_size(smallest_context) + len(prompts.CLAUSE_CHOICE) <= prompts.INPUT_BUDGET:
            options.update(excerpts)
    return options


def format_clause_answer(choice, options, quote, ref):
    if choice == INSUFFICIENT:
        return {"status": "review", "answer": "The cited clauses do not establish an answer. Request a contract review.",
                "sources": []}
    answer = quote
    if choice in (CONFIRM, DENY):
        answer = ("Yes. " if choice == CONFIRM else "No. ") + quote
    elif choice != FULL_CLAUSE and not quote.startswith(options[choice]):
        answer = f"{options[choice]}\n\nPublished wording: {quote}"
    return {"status": "answered", "answer": answer, "sources": [ref]}


def pack_evidence(state: State, runtime: Runtime[QuestionRun]):
    run = runtime.context
    if not state["selected"]:
        return review("No supporting published clause was found for this question and date. Request a contract review.")
    with bedrock.stage(run.trace, "context"):
        language = models.FinancePreference.objects.filter(owner=run.exchange.owner, workspace=settings.FINANCE_WORKSPACE).values_list("language", flat=True).first()
        context = {**state["question"], "history": list(state["question"]["history"]), "language": language or "English", "evidence": {}}
        instruction = prompts.ANSWER
        sources = {}
        for passage in state["selected"]:
            ref = f"S{len(sources) + 1}"
            context["evidence"][ref] = {k: passage[k] for k in ("category", "quote", "conditions", "conditional", "conflict")}
            if (state["call"]["name"] == "get_applicable_terms" and len(state["selected"]) == 1
                    and context["language"] == "English" and not passage["conflict"]
                    and all(c.casefold() in passage["quote"].casefold() for c in passage["conditions"])):
                context["options"] = clause_options(passage, context)
                instruction = prompts.CLAUSE_CHOICE
            while context["history"] and prompts.json_size(context) + len(instruction) > prompts.INPUT_BUDGET:
                context["history"].pop(0)
            if prompts.json_size(context) + len(instruction) > prompts.INPUT_BUDGET:
                del context["evidence"][ref]
                continue
            sources[ref] = passage
        run.trace.update(context_bytes=prompts.json_size(context) + len(instruction), history_turns=len(context["history"]),
                         packed=[p["id"] for p in sources.values()])
    if not sources:
        return review("The relevant clauses exceed the evidence budget. Narrow the question or request review.")
    return {"context": context, "sources": sources}


def compose(state: State, runtime: Runtime[QuestionRun]):
    run = runtime.context
    context = state["context"]
    decision = state.get("decision")
    if decision:
        for ref, passage in state["sources"].items():
            if passage["category"] != decision.category or passage["quote"] != decision.quote:
                continue
            if isinstance(decision, freight_rule.FreightCharge):
                missing = decision.total is None
                run.trace.update(answer_method="freight_threshold", awaiting_order_total=missing,
                                 order_total_dkk=None if missing else str(decision.total))
            elif isinstance(decision, returns_rule.StockReturn):
                missing = False
                run.trace.update(answer_method="stock_return", return_outcome=decision.outcome)
            else:
                missing = decision.channel is None
                run.trace.update(answer_method="order_placement_rebate", awaiting_order_placement=missing,
                                 order_placement_channel=decision.channel or "unknown")
                if missing and not state["call"]["input"].get("transaction"):
                    # The policy itself is known. Give both branches and invite the reader to specify the order.
                    return {"draft": {"status": "answered", "answer": decision.reply(context["language"]), "sources": [ref]}}
            return {"draft": {"status": "review" if missing else "answered",
                              "answer": decision.reply(context["language"]), "sources": [ref]}}
        return {"draft": {"status": "review", "answer": "No supporting clause was retrieved. Request a contract review.", "sources": []}}
    options = context.get("options")
    instruction = prompts.CLAUSE_CHOICE if options else prompts.ANSWER
    result = run.client.complete(instruction, [prompts.message(context)], run.trace, "generate")
    raw = "".join(block.get("text", "") for block in result["content"]).strip()
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, flags=re.DOTALL | re.I)
    try:
        draft = json.loads(match.group(1) if match else raw)
    except ValueError as exc:
        raise prompts.ModelOutputError("invalid_answer_json") from exc
    if options:
        choice = str(draft.get("choice")) if isinstance(draft, dict) else ""
        if choice not in options:
            raise prompts.ModelOutputError("invalid_clause_choice")
        ref, passage = next(iter(state["sources"].items()))
        run.trace["answer_method"] = "published_clause"
        run.trace["clause_choice"] = int(choice)
        draft = format_clause_answer(choice, options, passage["quote"], ref)
    return {"draft": draft}


def validate_citations(state: State, runtime: Runtime[QuestionRun]):
    insufficient = "The retrieved clauses do not establish an answer. Request a contract review."
    try:
        draft = AnswerDraft.model_validate(state["draft"])
    except ValidationError as exc:
        if any(error["loc"] in ((), ("status",)) for error in exc.errors()):
            raise prompts.ModelOutputError("invalid_status") from exc
        runtime.context.trace["rejected_output"] = "invalid_evidence"
        return review(insufficient)
    if (draft.status == "review" and state["call"]["name"] == "search_clauses"
            and not (runtime.context.trace.get("awaiting_order_placement") or runtime.context.trace.get("awaiting_order_total"))):
        return review(insufficient)
    if (draft.status == "answered" and not draft.sources) or any(ref not in state["sources"] for ref in draft.sources):
        runtime.context.trace["rejected_output"] = "invalid_evidence"
        return review(insufficient)
    citations = [{"label": ref, **state["sources"][ref]} for ref in dict.fromkeys(draft.sources)]
    return {"status": draft.status, "answer": draft.answer, "citations": citations}


def verify_support(state: State, runtime: Runtime[QuestionRun]):
    run = runtime.context
    context = state["context"]
    check = {"question": run.exchange.question, "answer": state["answer"],
             "workspace": context["workspace"], "supplier": context["supplier"], "date": context["date"],
             "evidence": [context["evidence"][source["label"]] for source in state["citations"]]}
    if state.get("placement_reply") and isinstance(state.get("decision"), rebate_rule.PlacementRebate):
        check["question"] = "What rebate applies to this order? The reader replied to the order placement question: " + run.exchange.question
    if state.get("freight_reply") and isinstance(state.get("decision"), freight_rule.FreightCharge):
        check["question"] = "What is the delivery charge on an order of " + run.exchange.question + "?"
    supported = verification.supports_answer(run.client, check, run.trace, state.get("decision"))
    run.trace["support_verified"] = supported
    if not supported:
        return review("The cited clauses do not establish an answer. Request a contract review.")
    return {}


def finished(state):
    return "status" in state


def build_graph():
    graph = StateGraph(State, context_schema=QuestionRun)
    for node in (resolve_supplier, prepare_question, select_tool, get_applicable_terms, search_clauses, match_invoice,
                 pack_evidence, compose, validate_citations, verify_support):
        graph.add_node(node)
    graph.add_edge(START, "resolve_supplier")
    graph.add_conditional_edges("resolve_supplier", finished, {True: END, False: "prepare_question"})
    graph.add_conditional_edges("prepare_question", finished, {True: END, False: "select_tool"})
    graph.add_conditional_edges("select_tool", lambda s: s["call"]["name"],
                                {name: name for name in ("get_applicable_terms", "search_clauses", "match_invoice")})
    graph.add_edge("match_invoice", END)
    graph.add_edge("get_applicable_terms", "pack_evidence")
    graph.add_edge("search_clauses", "pack_evidence")
    graph.add_conditional_edges("pack_evidence", finished, {True: END, False: "compose"})
    graph.add_edge("compose", "validate_citations")
    graph.add_conditional_edges("validate_citations", lambda s: s["status"], {"review": END, "answered": "verify_support"})
    graph.add_edge("verify_support", END)
    return graph.compile()


GRAPH = build_graph()


def run_question(run):
    started = perf_counter()
    if run.rerank is None:
        run.rerank = settings.FINANCE_RERANK
    trace = run.trace
    trace.update(workflow="langgraph-v1", prompt=prompts.PROMPT_VERSION, model=settings.FINANCE_CHAT_MODEL,
                 rerank=run.rerank, embedding_model=settings.FINANCE_EMBED_MODEL, rerank_model=settings.FINANCE_RERANK_MODEL,
                 stages_ms={}, usage={"embedding_tokens": 0})
    try:
        result = GRAPH.invoke({}, context=run)
    except (*bedrock.UPSTREAM_ERRORS, prompts.ModelOutputError) as exc:
        trace["error"] = str(exc) if isinstance(exc, prompts.ModelOutputError) else bedrock.error_code(exc)
        result = {"status": "error", "answer": "The answer could not be verified. Retry the request or send it for review."}
    response = {"status": result["status"], "answer": result["answer"], "sources": result.get("citations", [])}
    if trace.get("awaiting_order_placement") and response["sources"]:
        response["missing_fact"] = "order_placement_channel"
    if trace.get("awaiting_order_total") and response["status"] == "review":
        response["missing_fact"] = "order_total_dkk"
    if run.exchange is not None:
        exchange = run.exchange
        trace["elapsed_ms"] = round((perf_counter() - started) * 1000)
        trace["estimated_usd"] = bedrock.estimated_cost_usd(trace["usage"], trace.get("rerank_units", 0), trace.get("fact_model"))
        exchange.trace, exchange.status, exchange.answer, exchange.sources = trace, response["status"], response["answer"], response["sources"]
        exchange.save(update_fields=["trace", "status", "answer", "sources"])
        log_fields = {key: trace[key] for key in LOG_TRACE_FIELDS if key in trace}
        logger.info(json.dumps({"event": "finance_question", "status": exchange.status, **log_fields}, separators=(",", ":")))
        response["request_id"] = str(exchange.pk)
    return response
