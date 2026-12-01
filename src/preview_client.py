"""Service-side GA and Preview retrieval using the same KB and request budgets.

The GA API can perform query planning and answer synthesis inside Azure AI
Search. Sending ``messages`` hands the question and optional non-interactive
context to the service, which uses the KB's LLM to write its search queries.

What the service response exposes, and what it does not:

- **Exposed**: the queries the planner produced (``searchIndexArguments.search``),
  the filter applied, per-search hit counts and latency, token counts for
  planning and synthesis, reasoning tokens, and the synthesized answer.
- **Not exposed**: the planner's intermediate reasoning — there is no structured
  "topic" or "exclusions" object. Only the resulting queries are visible, so a
  comparison against an application-side planner can match on generated queries
  but not on the decomposition rationale.

Requires a knowledge base created with a ``models`` block, and the search
service's managed identity holding 'Cognitive Services User' on that resource.
"""

from __future__ import annotations

from typing import Any

import requests

from .clients import AzureCallError, _diagnose, _get, _post, search_headers
from .config import PREVIEW_API_VERSION, SERVICE_API_VERSION, AppConfig

TIMEOUT = 70

# 'minimal' is rejected with messages input: the service replies
# "Messages input not supported when 'minimal' reasoning effort is requested."
MESSAGE_COMPATIBLE_EFFORTS = ("low", "medium")
OUTPUT_MODES = ("answerSynthesis", "extractiveData")
DIRECT_RETRIEVAL_CONTEXT = (
    "This is a non-interactive retrieval comparison, not a conversation. "
    "Search the attached indexed articles before answering; do not ask clarification questions. "
    "Interpret a broad request as a request for relevant articles in this index, "
    "not a request for a public-web survey. "
    "Use the topic and exclusions in the user request. Do not invent companies, date ranges or locations. "
    "When language, time range or region is unspecified, search all available indexed content "
    "without adding those restrictions. "
    "Issue at least one topical search against the attached knowledge source, even if the request is broad. "
    "Then summarize retrieved evidence with citations, or explicitly report no matching evidence. "
    "Never answer from memory."
)


def build_preview_payload(
    question: str,
    config: AppConfig,
    *,
    filter_expression: str | None = None,
    output_mode: str = "answerSynthesis",
    reasoning_effort: str = "medium",
    intents: list[str] | None = None,
    api_version: str = SERVICE_API_VERSION,
) -> dict[str, Any]:
    """Build a service-side retrieve body.

    Intents skip model-driven planning only with minimal reasoning effort.
    Preview hints are request-local, never written to the shared source.
    """
    if api_version not in (SERVICE_API_VERSION, PREVIEW_API_VERSION):
        raise ValueError(f"Unsupported service API version: {api_version}")
    if config.max_runtime_seconds < 10:
        raise ValueError("Service-side maxRuntimeSeconds must be at least 10.")
    source_params: dict[str, Any] = {
        "knowledgeSourceName": config.knowledge_source,
        "kind": "searchIndex",
        "includeReferences": True,
        "includeReferenceSourceData": True,
    }
    if config.service_query_mode == "direct":
        source_params.update({"alwaysQuerySource": True, "failOnError": True})
    if filter_expression:
        source_params["filterAddOn"] = filter_expression
    if api_version == PREVIEW_API_VERSION and config.preview_query_hints is not None:
        source_params["queryHintOverrides"] = config.preview_query_hints

    # The Preview endpoint still requires the legacy budget property.
    output_size_key = (
        "maxOutputSizeInTokens" if api_version == SERVICE_API_VERSION else "maxOutputSize"
    )
    payload: dict[str, Any] = {
        "knowledgeSourceParams": [source_params],
        "includeActivity": True,
        "outputMode": output_mode,
        "retrievalReasoningEffort": {"kind": reasoning_effort},
        "maxRuntimeInSeconds": config.max_runtime_seconds,
        output_size_key: config.max_output_tokens,
        "maxOutputDocuments": 20,
    }
    if intents:
        payload["intents"] = [{"type": "semantic", "search": value} for value in intents]
    else:
        messages = [
            {"role": "user", "content": [{"type": "text", "text": question}]}
        ]
        if config.service_query_mode == "direct":
            messages.insert(0, {
                "role": "assistant",
                "content": [{"type": "text", "text": DIRECT_RETRIEVAL_CONTEXT}],
            })
        payload["messages"] = messages
    return payload


def parse_activity(activity: list[dict[str, Any]]) -> dict[str, Any]:
    """Group the flat activity list into planning rounds and cost totals.

    Each ``modelQueryPlanning`` entry starts a new round; the ``searchIndex``
    entries that follow belong to it. More than one round means the service ran
    its own re-planning loop.
    """
    rounds: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    synthesis: dict[str, Any] | None = None
    reasoning: dict[str, Any] | None = None
    orphan_searches: list[dict[str, Any]] = []

    for item in activity:
        kind = item.get("type")
        if kind == "modelQueryPlanning":
            current = {
                "planning": {
                    "id": item.get("id"),
                    "inputTokens": item.get("inputTokens"),
                    "outputTokens": item.get("outputTokens"),
                    "elapsedMs": item.get("elapsedMs"),
                    "modelName": item.get("modelName") or (item.get("model") or {}).get("modelName"),
                },
                "searches": [],
            }
            rounds.append(current)
        elif kind == "searchIndex":
            args = item.get("searchIndexArguments") or {}
            entry = {
                "id": item.get("id"),
                "search": args.get("search"),
                "filter": args.get("filter"),
                "semanticConfigurationName": args.get("semanticConfigurationName"),
                "count": item.get("count"),
                "elapsedMs": item.get("elapsedMs"),
                "knowledgeSourceName": item.get("knowledgeSourceName"),
                "warning": item.get("warning"),
                "error": item.get("error"),
                "queryHintProcessing": item.get("queryHintProcessing"),
                "queryType": args.get("queryType"),
            }
            (current["searches"] if current else orphan_searches).append(entry)
        elif kind == "modelAnswerSynthesis":
            synthesis = {
                "inputTokens": item.get("inputTokens"),
                "outputTokens": item.get("outputTokens"),
                "elapsedMs": item.get("elapsedMs"),
                "modelName": item.get("modelName") or (item.get("model") or {}).get("modelName"),
            }
        elif kind == "agenticReasoning":
            reasoning = {
                "reasoningTokens": item.get("reasoningTokens"),
                "effort": (item.get("retrievalReasoningEffort") or {}).get("kind"),
            }

    if orphan_searches:
        rounds.append({"planning": None, "searches": orphan_searches})

    planning_in = sum((r["planning"] or {}).get("inputTokens") or 0 for r in rounds)
    planning_out = sum((r["planning"] or {}).get("outputTokens") or 0 for r in rounds)
    search_ms = sum(s.get("elapsedMs") or 0 for r in rounds for s in r["searches"])
    planning_ms = sum((r["planning"] or {}).get("elapsedMs") or 0 for r in rounds)
    synthesis_tokens = ((synthesis or {}).get("inputTokens") or 0) + (
        (synthesis or {}).get("outputTokens") or 0
    )

    generated_queries = [s["search"] for r in rounds for s in r["searches"] if s.get("search")]

    return {
        "rounds": rounds,
        "roundCount": len(rounds),
        "replanned": len([r for r in rounds if r["planning"]]) > 1,
        "generatedQueries": generated_queries,
        "searchCount": len(generated_queries),
        "synthesis": synthesis,
        "reasoning": reasoning,
        "totals": {
            "planningInputTokens": planning_in,
            "planningOutputTokens": planning_out,
            "synthesisTokens": synthesis_tokens,
            "reasoningTokens": (reasoning or {}).get("reasoningTokens") or 0,
            "totalTokens": planning_in + planning_out + synthesis_tokens,
            "planningMs": planning_ms,
            "searchMs": search_ms,
            "synthesisMs": (synthesis or {}).get("elapsedMs") or 0,
        },
    }


def extract_answer(result: dict[str, Any]) -> str:
    parts: list[str] = []
    for block in result.get("response") or []:
        for content in block.get("content") or []:
            if content.get("type") == "text" and content.get("text"):
                parts.append(content["text"])
    return "\n".join(parts)


def preview_url(config: AppConfig, api_version: str = SERVICE_API_VERSION) -> str:
    if not config.preview_knowledge_base:
        raise ValueError("No service-side knowledge base is configured.")
    name = config.preview_knowledge_base.replace(chr(39), chr(39) * 2)
    return (
        f"{config.search_endpoint}/knowledgebases('{name}')"
        f"/retrieve?api-version={api_version}"
    )


def _kb_url(config: AppConfig, api_version: str = SERVICE_API_VERSION) -> str:
    if not config.preview_knowledge_base:
        raise ValueError("No service-side knowledge base is configured.")
    name = config.preview_knowledge_base.replace(chr(39), chr(39) * 2)
    return f"{config.search_endpoint}/knowledgebases('{name}')?api-version={api_version}"


def get_knowledge_base(
    config: AppConfig, api_version: str = SERVICE_API_VERSION
) -> dict[str, Any]:
    """Read the service-side knowledge base definition.

    Requires 'Search Service Contributor' — the same role as schema
    introspection, and separate from the retrieval role.
    """
    return _get(
        _kb_url(config, api_version),
        search_headers(config),
        operation="Reading the service-side knowledge base",
        config=config,
    )


def get_instructions(
    config: AppConfig, api_version: str = SERVICE_API_VERSION
) -> dict[str, Any]:
    kb = get_knowledge_base(config, api_version)
    return {
        "name": kb.get("name"),
        "retrievalInstructions": kb.get("retrievalInstructions"),
        "answerInstructions": kb.get("answerInstructions"),
        "outputMode": kb.get("outputMode"),
        "reasoningEffort": (kb.get("retrievalReasoningEffort") or {}).get("kind"),
        "model": ((kb.get("models") or [{}])[0].get("azureOpenAIParameters") or {}).get("deploymentId"),
    }


def set_instructions(
    config: AppConfig, retrieval: str | None, answer: str | None
) -> dict[str, Any]:
    """Write instructions onto the service-side knowledge base.

    These are knowledge base properties, not per-request parameters, so this
    mutates a shared object: every caller of this knowledge base sees the change
    until it is cleared. The UI therefore makes it an explicit action rather than
    something that happens implicitly on each run.
    """
    kb = get_knowledge_base(config)
    kb.pop("@odata.context", None)
    kb.pop("@odata.etag", None)
    kb["retrievalInstructions"] = retrieval or None
    kb["answerInstructions"] = answer or None

    try:
        response = requests.put(
            _kb_url(config),
            headers={**search_headers(config), "Prefer": "return=representation"},
            json=kb,
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        raise AzureCallError(
            "Updating the service-side knowledge base could not reach the service.",
            hint="Check the endpoint and network egress.",
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc
    if response.status_code >= 400:
        raise _diagnose(
            response, operation="Updating the service-side knowledge base", config=config
        )
    updated = response.json()
    return {
        "name": updated.get("name"),
        "retrievalInstructions": updated.get("retrievalInstructions"),
        "answerInstructions": updated.get("answerInstructions"),
    }


def run_preview(
    question: str,
    config: AppConfig,
    *,
    filter_expression: str | None = None,
    output_mode: str = "answerSynthesis",
    reasoning_effort: str = "medium",
    intents: list[str] | None = None,
    api_version: str = SERVICE_API_VERSION,
) -> dict[str, Any]:
    """Run one service-side retrieval and return the parsed result."""
    if output_mode not in OUTPUT_MODES:
        raise ValueError(f"outputMode must be one of {', '.join(OUTPUT_MODES)}")
    if intents is None and reasoning_effort not in MESSAGE_COMPATIBLE_EFFORTS:
        raise ValueError(
            "reasoningEffort 'minimal' is rejected with messages input. "
            "Use low or medium, or send application-planned intents instead."
        )

    payload = build_preview_payload(
        question,
        config,
        filter_expression=filter_expression,
        output_mode=output_mode,
        reasoning_effort=reasoning_effort,
        intents=intents,
        api_version=api_version,
    )
    result = _post(
        preview_url(config, api_version),
        search_headers(config),
        payload,
        operation=f"Service-side knowledge base retrieval ({api_version})",
        config=config,
    )

    return {
        "apiVersion": api_version,
        "question": question,
        "payload": payload,
        "outputMode": output_mode,
        "reasoningEffort": reasoning_effort,
        "filterApplied": filter_expression,
        "plannedBy": "application" if intents else "service",
        "plan": parse_activity(result.get("activity") or []),
        "references": result.get("references") or [],
        "answer": extract_answer(result),
        "answerIsSynthesized": output_mode == "answerSynthesis",
        "raw": result,
    }
