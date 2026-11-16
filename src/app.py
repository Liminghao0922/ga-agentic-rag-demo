"""GA-only application-side orchestration for Azure AI Search Agentic RAG."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from typing import Any, Callable

import requests
from dotenv import load_dotenv

from .query_planner import (
    QueryPlan,
    azure_openai_chat,
    plan_query,
    rule_based_parse_query,
)

# Backwards-compatible alias for the deterministic planner.
parse_query = rule_based_parse_query

MAX_OVERRIDE_INTENTS = 8
MAX_OVERRIDE_INTENT_LENGTH = 400
MAX_OVERRIDE_FILTER_LENGTH = 1000


def build_retrieve_payload(
    plan: QueryPlan,
    knowledge_source_name: str,
    max_runtime_seconds: int,
    max_output_tokens: int,
) -> dict[str, Any]:
    source_params: dict[str, Any] = {
        "knowledgeSourceName": knowledge_source_name,
        "kind": "searchIndex",
        "includeReferences": True,
        "includeReferenceSourceData": True,
    }
    if plan.filter_expression:
        source_params["filterAddOn"] = plan.filter_expression

    return {
        "intents": [{"type": "semantic", "search": value} for value in plan.intents],
        "knowledgeSourceParams": [source_params],
        "includeActivity": True,
        "maxRuntimeInSeconds": max_runtime_seconds,
        "maxOutputSizeInTokens": max_output_tokens,
    }


def retrieve(
    endpoint: str,
    api_key: str,
    knowledge_base_name: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    url = (
        f"{endpoint.rstrip('/')}/knowledgebases("
        f"'{knowledge_base_name.replace(chr(39), chr(39) * 2)}')/retrieve"
        "?api-version=2026-04-01"
    )
    response = requests.post(
        url,
        headers={"Content-Type": "application/json", "api-key": api_key},
        json=payload,
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


def extract_references(result: dict[str, Any]) -> list[dict[str, Any]]:
    references = result.get("references", [])
    return references if isinstance(references, list) else []


def _plan_from_override(
    override: dict[str, Any], base: QueryPlan | None, filter_field: str
) -> QueryPlan:
    """Build a QueryPlan from user-edited values for what-if debugging.

    The filter is accepted verbatim here on purpose — overriding it is the point
    of this feature — but it is still length-capped, and it only ever reaches the
    caller's own index.
    """
    intents = [
        " ".join(str(item).split()).strip()
        for item in (override.get("intents") or [])
        if str(item).strip()
    ][:MAX_OVERRIDE_INTENTS]
    if not intents:
        raise ValueError("A plan override needs at least one intent.")
    for intent in intents:
        if len(intent) > MAX_OVERRIDE_INTENT_LENGTH:
            raise ValueError(
                f"Intent exceeds {MAX_OVERRIDE_INTENT_LENGTH} characters."
            )

    raw_filter = (override.get("filter_expression") or "").strip()
    if len(raw_filter) > MAX_OVERRIDE_FILTER_LENGTH:
        raise ValueError(
            f"Filter exceeds {MAX_OVERRIDE_FILTER_LENGTH} characters."
        )

    exclusions = [
        str(item).strip()
        for item in (override.get("excluded_entities") or [])
        if str(item).strip()
    ]
    topic = (override.get("topic") or (base.topic if base else intents[0])).strip()
    return QueryPlan(
        topic=topic,
        excluded_entity=exclusions[0] if exclusions else None,
        intents=intents,
        filter_expression=raw_filter or None,
        filter_supported=bool(raw_filter),
        excluded_entities=exclusions,
        time_range=(base.time_range if base else None),
        sources=(list(base.sources) if base else []),
        planner="manual",
    )


def run_agentic_rag(
    user_query: str,
    planner_mode: str | None = None,
    retrieve_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    *,
    settings: dict[str, Any] | None = None,
    chat_fn: Callable[..., str] | None = None,
    plan_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the full GA-only pipeline and return a trace of every step.

    ``settings`` supplies configuration explicitly (used by the web console).
    When omitted, values fall back to environment variables (used by the CLI).
    """
    if settings is None:
        load_dotenv()
        settings = {
            "knowledge_source": os.environ["KNOWLEDGE_SOURCE_NAME"],
            "filter_field": os.getenv("FILTER_FIELD", "publisher"),
            "planner_mode": os.getenv("QUERY_PLANNER", "auto"),
            "min_results": int(os.getenv("MIN_RESULTS", "3")),
            "max_runtime_seconds": int(os.getenv("MAX_RUNTIME_SECONDS", "30")),
            "max_output_tokens": int(os.getenv("MAX_OUTPUT_TOKENS", "6000")),
        }

    source_name = settings["knowledge_source"]
    filter_field = settings.get("filter_field", "publisher")
    planner_mode = planner_mode or settings.get("planner_mode", "auto")
    minimum = int(settings.get("min_results", 3))
    max_runtime = int(settings.get("max_runtime_seconds", 30))
    max_tokens = int(settings.get("max_output_tokens", 6000))

    if retrieve_fn is None:
        endpoint = os.environ["SEARCH_ENDPOINT"]
        api_key = os.environ["SEARCH_API_KEY"]
        kb_name = os.environ["KNOWLEDGE_BASE_NAME"]

        def retrieve_fn(payload: dict[str, Any]) -> dict[str, Any]:
            return retrieve(endpoint, api_key, kb_name, payload)

    if plan_override:
        plan = _plan_from_override(plan_override, None, filter_field)
    else:
        plan = plan_query(user_query, filter_field, planner_mode, chat=chat_fn)
    steps: list[dict[str, Any]] = []

    payload = build_retrieve_payload(plan, source_name, max_runtime, max_tokens)
    result = retrieve_fn(payload)
    references = extract_references(result)
    steps.append(
        {
            "stage": "initial",
            "reason": (
                "Plan supplied manually by the operator."
                if plan_override
                else "Intents produced by the query planner."
            ),
            "payload": payload,
            "referenceCount": len(references),
            "activity": result.get("activity", []),
        }
    )
    retried = False

    # Re-search is explicit application behavior, not Search-side automatic planning.
    if not plan_override and plan.excluded_entities and len(references) < minimum:
        retried = True
        broader_plan = dataclasses.replace(
            plan, intents=[f"{plan.topic} related information"]
        )
        payload = build_retrieve_payload(
            broader_plan, source_name, max_runtime, max_tokens
        )
        result = retrieve_fn(payload)
        references = extract_references(result)
        steps.append(
            {
                "stage": "re-search",
                "reason": (
                    f"Only {steps[0]['referenceCount']} reference(s) returned, below "
                    f"MIN_RESULTS={minimum}. Retried with a broader intent while "
                    "keeping the exclusion filter."
                ),
                "payload": payload,
                "referenceCount": len(references),
                "activity": result.get("activity", []),
            }
        )

    return {
        "query": user_query,
        "queryPlan": dataclasses.asdict(plan),
        "steps": steps,
        "retried": retried,
        "retrieval": result,
        "references": references,
    }


def build_answer_context(references: list[dict[str, Any]]) -> str:
    """The exact grounding text handed to the answer model."""
    return "\n\n".join(
        f"[{ref.get('id', index)}] {json.dumps(ref.get('sourceData', {}), ensure_ascii=False)}"
        for index, ref in enumerate(references, start=1)
    )


ANSWER_SYSTEM_PROMPT = "Answer only from the sources. Cite source ids such as [1]."


def compose_answer(
    user_query: str,
    references: list[dict[str, Any]],
    chat_fn: Callable[..., str] | None = None,
    system_prompt: str | None = None,
) -> str | None:
    context = build_answer_context(references)
    chat = chat_fn or azure_openai_chat
    try:
        return chat(
            [
                {"role": "system", "content": system_prompt or ANSWER_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"Question: {user_query}\n\nSources:\n{context}",
                },
            ]
        )
    except RuntimeError:
        return None


def main() -> None:
    # Windows consoles often default to cp1252, which cannot print Japanese output.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    args = sys.argv[1:]
    planner_mode: str | None = None
    if len(args) >= 2 and args[1] in {"rule", "llm", "auto"}:
        planner_mode = args[1]
        args = args[:1]
    if len(args) != 1:
        raise SystemExit('Usage: python -m src.app "your question" [rule|llm|auto]')

    user_query = args[0]
    load_dotenv()
    retrieve_fn = None
    if os.getenv("MOCK_SEARCH", "false").strip().lower() in {"1", "true", "yes"}:
        from .mock_search import mock_retrieve

        retrieve_fn = mock_retrieve

    output = run_agentic_rag(user_query, planner_mode, retrieve_fn=retrieve_fn)
    output["answer"] = compose_answer(user_query, output["references"])
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
