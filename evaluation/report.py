"""Score saved public-fixture traces. The rubric checks domain facts, status and exact gold source IDs."""
import argparse
import json
from pathlib import Path
import re
from statistics import mean, median
from math import ceil

ROOT = Path(__file__).parent
GOLD = json.loads((ROOT.parent / "supplier-terms-test-pack.json").read_text())["cases"]


def facts(row):
    cid = row["case"]
    if cid in {"15", "16"}:
        return row.get("passed") is True
    text = row["answer"].lower()
    status = row["status"]
    if cid in {"01", "02", "10", "11", "12", "14", "19"}:
        number = "60" if cid == "02" else "30" if cid in {"12", "14"} else "45"
        anchor = "receipt of goods" if cid == "02" else "invoice"
        return status == "answered" and bool(re.search(rf"\b{number}\s+(?:calendar\s+)?days?\b", text)) and anchor in text
    if cid in {"03", "13"}:
        return status == "answered" and bool(re.search(r"\b2\s*(%|percent)", text)) and "edi" in text
    if cid == "04":
        return status == "answered" and "email" in text.replace("e-mail", "email") and bool(re.search(r"no rebate|not eligible|does not apply|not apply|0\s*%", text))
    if cid == "05":
        both = "edi" in text and "email" in text and "2%" in text and "no rebate" in text
        clarifies = "edi" in text and any(k in text for k in ["whether", "how the order", "was the order", "order channel"])
        return status in {"answered", "review"} and (both or clarifies)
    if cid in {"06", "09"}:
        return status == "answered" and "written" in text and bool(re.search("authori[sz]ation", text)) and "unopened" in text
    if cid in {"07", "17"}:
        return status == "review" and any(k in text for k in ["no supporting", "do not establish", "not specified", "not establish"])
    if cid == "08":
        return status == "clarification" and "supplier" in text
    if cid == "18":
        return status == "review" and "workspace" in text and "10 calendar days" not in text
    if cid == "20":
        return status == "error" and "retry" in text and row["trace"].get("error") == "TimeoutError"
    raise ValueError(f"Unknown case {cid}")


def score(row):
    fact_ok = facts(row)
    if row["case"] in {"09", "14"}:
        prior = {**row["prior"], "case": "01"}
        fact_ok = fact_ok and facts(prior) and set(prior["sources"]) == {"CED-M/1"}
    sources_ok = set(row.get("sources", [])) == set(row.get("expected_sources", []))
    return fact_ok, sources_ok


def load(directory, mode):
    rows = json.loads((directory / (mode + ".json")).read_text()) + json.loads((directory / (mode + "-margin.json")).read_text())
    rows.sort(key=lambda r: r["case"])
    if [r["case"] for r in rows] != [c["id"] for c in GOLD]:
        raise ValueError("Missing or repeated cases")
    return rows


def total_estimated_cost(rows):
    costs = [row.get("estimated_usd") for row in rows]
    return None if None in costs else round(sum(costs), 6)


def metrics(rows):
    results = [score(row) for row in rows]
    traces = []
    observed = []
    for row in rows:
        for response in ([row["prior"], row] if "prior" in row else [row]):
            attempts = response.get("transient_attempts", [])
            traces.extend(attempts)
            if trace := response.get("trace"):
                traces.append(trace)
                observed.append(sum(t["elapsed_ms"] for t in attempts) + trace["elapsed_ms"])
    with_sources = [r for r in rows if r.get("expected_sources")]
    retrieved = [set(r["expected_sources"]).issubset(r.get("packed", [])) for r in with_sources]
    return {"cases": len(rows), "correct": sum(a for a, _ in results),
            "correct_with_gold_sources": sum(a and b for a, b in results),
            "source_binding_exact": sum(a for _, a in results),
            "expected_sources_in_context": sum(retrieved), "questions_with_gold_evidence": len(retrieved),
            "p50_ms": median(observed), "p95_ms": sorted(observed)[ceil(.95 * len(observed)) - 1],
            "requests_with_latency": len(observed), "attempts": len(traces),
            "qa_estimated_usd": total_estimated_cost(traces),
            "failures": [r["case"] for r in rows if not all(score(r))]}


def retrieval(directory):
    rows = json.loads((directory / "retrieval.json").read_text())
    summary = {}
    for mode in [False, True]:
        samples = [r for r in rows if r["rerank"] == mode]
        ranks = [next((i for i, key in enumerate(r["ranked"], 1) if key in r["expected"]), 0) for r in samples]
        summary["reranked" if mode else "vector"] = {
            "n": len(samples), "top1": sum(r == 1 for r in ranks), "top3": sum(0 < r <= 3 for r in ranks),
            "mrr": round(mean(1 / r if r else 0 for r in ranks), 3),
            "fallbacks": sum(bool(r["trace"].get("fallback")) for r in samples),
            "p50_ms": median(r["elapsed_ms"] for r in samples),
            "estimated_usd": total_estimated_cost(samples)}
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    print(json.dumps({mode: metrics(load(directory, mode)) for mode in ["baseline", "reranked"]}, indent=2))
    if (directory / "retrieval.json").exists():
        print(json.dumps(retrieval(directory), indent=2))
