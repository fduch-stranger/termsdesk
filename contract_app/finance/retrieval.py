"""Select published evidence for the business date and rank eligible clauses."""
import hashlib
import re

from django.conf import settings

from .. import models, services
from ..ai.bedrock import TOP_SOURCES, UPSTREAM_ERRORS, error_code, stage

CANDIDATES = 12


def published_suppliers():
    ids = models.Agreement.objects.filter(
        archived_at__isnull=True, completeness_snapshot__isnull=False,
    ).values_list("completeness_snapshot__agreement__supplier_id", flat=True)
    return models.Supplier.objects.filter(
        legal_entity=settings.FINANCE_WORKSPACE, pk__in={value for value in ids if value},
    ).order_by("display_name")


def invoice_payment_days(term, quote):
    """Only apply a simple, evidenced net-days term. Other anchors or qualifications need review."""
    typed = term["typed_value"]
    days = typed.get("net_days")
    if type(days) is not int or days < 0 or (typed.get("due_rule") or "").casefold() != "from invoice date":
        return None
    if (typed.get("currency") not in (None, "DKK")
            or any(typed.get(k) is not None for k in ("early_discount_rate", "early_discount_days", "instalments", "prepayment_conditions"))
            or typed.get("conditions") or typed.get("exclusions")
            or any(v.get("kind") != "all" for v in term["scope"].values())):
        return None
    wording = " ".join(quote.split())
    pattern = (rf"(?:Effective \d{{1,2}} [A-Za-z]+ \d{{4}}, )?payment is due {days} calendar days from the invoice date\."
               r"(?: This replaces clause \d+ of the master agreement\. All other terms continue\.)?")
    if wording == " ".join(typed["source_wording"].split()) and re.fullmatch(pattern, wording, re.I):
        return days
    return None


def published_evidence(user, supplier, day, label="", *, payment_match=False):
    agreements = models.Agreement.objects.filter(
        archived_at__isnull=True, completeness_snapshot__agreement__supplier_id=str(supplier.pk),
    )
    visible_revisions = set()
    for agreement in agreements:
        visible_revisions.update(agreement.completeness_snapshot["term_revision_ids"])
    passages = {}
    for agreement in agreements:
        terms = services.dated_terms(user, agreement.pk, day)
        # Overlaps name both visible terms. A replacement warning may identify only the predecessor.
        conflicts = {key for conflict in terms["conflicts"] for key in conflict.get("stable_term_ids", [])}
        conflicts.update(conflict["predecessor_id"] for conflict in terms["conflicts"] if "predecessor_id" in conflict)
        for group in ("unconditional", "conditional_unevaluated"):
            for term in terms[group]:
                if term["id"] not in visible_revisions:
                    continue
                for item in term["evidence"]:
                    locator = item["locator"]
                    page = locator.get("page")
                    source = item["citation_id"]
                    key = (source, term["id"])
                    # The same revision can be reached from two agreements. Keep any warning seen on either path.
                    conflict = term["stable_term_id"] in conflicts or passages.get(key, {}).get("conflict", False)
                    passages[key] = {
                        "id": source, "category": term["category"], "quote": item["exact_supporting_text"],
                        "document": item["document_id"], "locator": locator,
                        "conditional": group == "conditional_unevaluated",
                        "conditions": term["typed_value"].get("conditions", []),
                        "conflict": conflict,
                        "url": f"/documents/{item['document_id']}/preview/" + (f"?page={page}" if page else ""),
                    }
                    if payment_match and term["category"] == "payment":
                        passage = passages[key]
                        if not passage["conflict"] and not passage["conditional"] and not terms["pending_supersession"]:
                            passage["invoice_days"] = invoice_payment_days(term, passage["quote"])
                    if term["category"] == "returns":
                        typed = term["typed_value"]
                        quote = " ".join(item["exact_supporting_text"].casefold().split())
                        passages[key]["returns_restricted"] = bool(
                            typed.get("exclusions") or typed.get("return_window") or typed.get("fees")
                            or any(field.get("kind") != "all" for field in term.get("scope", {}).values())
                            or quote != " ".join(typed.get("source_wording", "").casefold().split())
                            or any(value and " ".join(value.casefold().split()) not in quote
                                   for value in (typed.get("eligibility"), typed.get("authorisation")))
                        )
                    if term["category"] == "other":
                        typed = term["typed_value"]
                        complete_clause = " ".join(typed.get("exact_text", "").split())
                        passages[key]["freight_restricted"] = bool(
                            typed.get("exclusions") or typed.get("attributes")
                            or any(field.get("kind") != "all" for field in term.get("scope", {}).values())
                            or complete_clause != " ".join(typed.get("source_wording", "").split())
                            or complete_clause != " ".join(item["exact_supporting_text"].split())
                        )
    document_ids = {row["document"] for row in passages.values()}
    indexed = {str(r.pk): r for r in models.KnowledgeFile.objects.filter(document_id__in=document_ids)}
    selected = []
    for passage in passages.values():
        record = indexed.get(passage["document"])
        if record and record.status == "archived":
            continue
        if label and (not record or label not in [record.category, *record.tags]):
            continue
        selected.append(passage)
    return selected


def embedding_key(text):
    return hashlib.sha256(f"{settings.FINANCE_EMBED_MODEL}/256/{text}".encode()).hexdigest()


def cached_embedding(client, text, trace):
    key = embedding_key(text)
    cached = models.ClauseEmbedding.objects.filter(key=key).first()
    if cached is not None:
        return cached
    vector = client.embed(text, trace)
    return models.ClauseEmbedding.objects.get_or_create(key=key, defaults={"vector": vector})[0]


def indexed_clause_vectors(passages):
    """Match only already eligible citations to a containing source chunk."""
    chunks = {}
    document_ids = {p["document"] for p in passages if "document" in p}
    for chunk in models.KnowledgeChunk.objects.filter(document_id__in=document_ids).select_related("embedding"):
        text = chunk.label + "\n" + chunk.text
        if chunk.embedding_id != embedding_key(text):
            continue
        key = (str(chunk.document_id), tuple(sorted(chunk.locator.items())))
        chunks.setdefault(key, []).append(chunk)
    matched = {}
    for passage in passages:
        key = (passage.get("document"), tuple(sorted(passage.get("locator", {}).items())))
        quote = " ".join(passage["quote"].casefold().split())
        for chunk in sorted(chunks.get(key, ()), key=lambda c: len(c.text)):
            if quote and quote in chunk.text.casefold():
                matched[passage["id"]] = chunk.embedding.vector
                break
    return matched


def semantic_search(client, query, passages, trace, rerank):
    if not passages:
        return []
    with stage(trace, "vector_search"):
        question = client.embed(query, trace)
        ranked = []
        indexed = indexed_clause_vectors(passages)
        trace["indexed_matches"] = len(indexed)
        for passage in passages:
            text = passage["category"] + "\n" + passage["quote"]
            vector = indexed.get(passage["id"]) or cached_embedding(client, text, trace).vector
            score = sum(a * b for a, b in zip(question, vector, strict=True))
            ranked.append((score, passage))
        candidates = [p for _, p in sorted(ranked, key=lambda pair: -pair[0])[:CANDIDATES]]
    trace["candidates"] = [p["id"] for p in candidates]
    if rerank and len(candidates) > 1:
        with stage(trace, "reranking"):
            try:
                result = client.rerank(query, candidates)
                trace["rerank_units"] = 1  # At most twelve short source passages in this workload.
                return result
            except UPSTREAM_ERRORS as exc:
                trace["fallback"] = f"rerank:{error_code(exc)}"
    return candidates[:TOP_SOURCES]
