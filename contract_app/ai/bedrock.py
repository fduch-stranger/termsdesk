"""Bedrock inference, timing and usage for document and Finance workflows."""
import json
from contextlib import contextmanager
from time import perf_counter

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings

ANSWER_RESERVE = 700
TOP_SOURCES = 3
FACT_STAGES = {"extract_facts", "confirm_facts"}
UPSTREAM_ERRORS = (BotoCoreError, ClientError, TimeoutError)


@contextmanager
def stage(trace, name):
    start = perf_counter()
    try:
        yield
    finally:
        trace["stages_ms"][name] = round((perf_counter() - start) * 1000)


class Bedrock:
    def __init__(self):
        options = dict(region_name=settings.FINANCE_REGION,
                       config=Config(connect_timeout=5, read_timeout=35, retries={"total_max_attempts": 2}))
        self.runtime = boto3.client("bedrock-runtime", **options)
        self.agent = boto3.client("bedrock-agent-runtime", **options)

    def complete(self, system, messages, trace, name, tools=None):
        options = {"toolConfig": {"tools": tools}} if tools else {}
        model = trace["fact_model"] if name in FACT_STAGES else settings.FINANCE_CHAT_MODEL
        with stage(trace, name):
            response = self.runtime.converse(
                modelId=model, system=[{"text": system}], messages=messages,
                inferenceConfig={"maxTokens": ANSWER_RESERVE, "temperature": 0}, **options,
            )
        trace["usage"][name] = response["usage"]
        return response["output"]["message"]

    def embed(self, text, trace):
        response = self.runtime.invoke_model(
            modelId=settings.FINANCE_EMBED_MODEL,
            body=json.dumps({"inputText": text, "dimensions": 256, "normalize": True}),
        )
        result = json.load(response["body"])
        trace["usage"]["embedding_tokens"] += result["inputTextTokenCount"]
        return result["embedding"]

    def rerank(self, query, passages):
        arn = f"arn:aws:bedrock:{settings.FINANCE_REGION}::foundation-model/{settings.FINANCE_RERANK_MODEL}"
        response = self.agent.rerank(
            queries=[{"type": "TEXT", "textQuery": {"text": query}}],
            sources=[{"type": "INLINE", "inlineDocumentSource": {
                "type": "TEXT", "textDocument": {"text": p["quote"]},
            }} for p in passages],
            rerankingConfiguration={"type": "BEDROCK_RERANKING_MODEL", "bedrockRerankingConfiguration": {
                "modelConfiguration": {"modelArn": arn}, "numberOfResults": min(TOP_SOURCES, len(passages)),
            }},
        )
        return [passages[row["index"]] for row in response["results"]]


def estimated_cost_usd(usage, rerank_units, fact_model=None):
    """Frankfurt on-demand price snapshot, 2026-12-04; usage-based estimate."""
    if (settings.FINANCE_CHAT_MODEL != "eu.amazon.nova-lite-v1:0"
            or settings.FINANCE_EMBED_MODEL != "amazon.titan-embed-text-v2:0"
            or (rerank_units and settings.FINANCE_RERANK_MODEL != "amazon.rerank-v1:0")):
        return None
    # On-demand USD per 1K tokens from the Frankfurt AmazonBedrock price list.
    rates = {"eu.amazon.nova-lite-v1:0": (0.000078, 0.000312),
             "eu.amazon.nova-2-lite-v1:0": (0.000429, 0.003597),
             "eu.amazon.nova-pro-v1:0": (0.00105, 0.0042)}
    cost = usage["embedding_tokens"] * 0.0002 / 1000 + rerank_units * 0.001
    for name, tokens in usage.items():
        if isinstance(tokens, dict):
            model = (fact_model or settings.FINANCE_FACT_MODEL) if name in FACT_STAGES else settings.FINANCE_CHAT_MODEL
            if model not in rates:
                return None
            input_rate, output_rate = rates[model]
            cost += (tokens["inputTokens"] * input_rate + tokens["outputTokens"] * output_rate) / 1000
    return round(cost, 9)


def error_code(exc):
    if isinstance(exc, ClientError):
        return exc.response["Error"]["Code"]
    return type(exc).__name__
