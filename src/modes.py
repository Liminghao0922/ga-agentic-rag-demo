"""Application-side retrieval and a like-for-like GA/Preview service comparison.

The application baseline and versioned service modes share one trace shape:

``gaApp``        GA API ``2026-04-01``. The application plans the query, builds the
                 OData filter, sends explicit intents, and generates the answer.

``previewOnly``  GA API ``2026-10-01``. Azure AI Search plans and answers from
                 messages, with optional shared direct-retrieval context.
                 The legacy mode ID is preserved.

``previewService`` Preview API ``2026-11-01-preview``, same service-side pipeline,
                   with optional request-local query hint overrides.

Both runners return the same normalized trace so the two comparison panels render
through identical code.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable

from .app import (
    ANSWER_SYSTEM_PROMPT,
    build_answer_context,
    build_retrieve_payload,
    compose_answer,
    extract_references,
)
from .clients import AzureCallError, TokenMeter, build_chat_fn, build_retrieve_fn
from .config import PREVIEW_API_VERSION, SEARCH_API_VERSION, AppConfig
from .preview_client import SERVICE_API_VERSION, get_instructions, run_preview
from .query_planner import plan_query

MODES: dict[str, dict[str, str]] = {
    "gaApp": {
        "id": "gaApp",
        "label": "Search GA API + Application",
        "apiVersion": SEARCH_API_VERSION,
        "planning": "application",
        "answering": "application",
        "summary": "The application plans queries and builds filters; Search retrieves; the application writes the answer.",
    },
    "previewOnly": {
        "id": "previewOnly",
        "label": "Search Service GA (2026-10-01)",
        "apiVersion": SERVICE_API_VERSION,
        "planning": "service",
        "answering": "service",
        "summary": "GA service planning and answers with shared direct/raw retrieval controls. Optional filterAddOn; no query hints.",
    },
    "previewService": {
        "id": "previewService",
        "label": "Search Service Preview (2026-11-01-preview)",
        "apiVersion": PREVIEW_API_VERSION,
        "planning": "service",
        "answering": "service",
        "summary": "Same KB, question, direct/raw controls and budgets as GA, plus optional Preview queryHintOverrides.",
    },
}


def _publisher_counts(references: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ref in references:
        name = (ref.get("sourceData") or {}).get("publisher") or "(unknown)"
        counts[name] = counts.get(name, 0) + 1
    return dict(sorted(counts.items()))


def _empty_search_cost() -> dict[str, Any]:
    return {
        "planningInputTokens": 0,
        "planningOutputTokens": 0,
        "reasoningTokens": 0,
        "synthesisTokens": 0,
        "subtotal": 0,
        "planningMs": 0,
        "synthesisMs": 0,
    }


def _search_cost(totals: dict[str, Any]) -> dict[str, Any]:
    """Normalize service activity totals, including reasoning in the subtotal.

    parse_activity's own totalTokens omits reasoning tokens; they are billed, so
    the comparison counts them here and shows them as a separate line.
    """
    planning_in = totals.get("planningInputTokens") or 0
    planning_out = totals.get("planningOutputTokens") or 0
    reasoning = totals.get("reasoningTokens") or 0
    synthesis = totals.get("synthesisTokens") or 0
    return {
        "planningInputTokens": planning_in,
        "planningOutputTokens": planning_out,
        "reasoningTokens": reasoning,
        "synthesisTokens": synthesis,
        "subtotal": planning_in + planning_out + reasoning + synthesis,
        "planningMs": totals.get("planningMs") or 0,
        "synthesisMs": totals.get("synthesisMs") or 0,
    }


def _combine_cost(search: dict[str, Any], application: dict[str, Any]) -> dict[str, Any]:
    return {
        "search": search,
        "application": application,
        "totalTokens": (search.get("subtotal") or 0) + (application.get("subtotal") or 0),
    }


def _chat_fns(config: AppConfig, meter):
    """Return (planner_chat, answer_chat); either may be None when unconfigured."""
    planner_chat = None
    answer_chat = None
    if config.aoai_endpoint:
        planner_deployment = config.effective_planner_deployment()
        if planner_deployment:
            planner_chat = build_chat_fn(config, planner_deployment, meter, "queryPlanning")
        if config.answer_deployment:
            answer_chat = build_chat_fn(config, config.answer_deployment, meter, "answerGeneration")
    return planner_chat, answer_chat


def _extractive_fallback(references: list[dict[str, Any]]) -> str:
    if not references:
        return "No documents matched the plan, so no answer can be grounded."
    lines = []
    for ref in references[:3]:
        data = ref.get("sourceData", {})
        lines.append(
            f"- {data.get('title', '(untitled)')} "
            f"({data.get('publisher', 'unknown')}, {data.get('category', '-')}) "
            f"[{ref.get('docKey', '?')}]"
        )
    return "Top grounded sources:\n" + "\n".join(lines)


def _app_planned_run(
    user_query: str,
    config: AppConfig,
    *,
    retrieve: Callable[[dict[str, Any]], dict[str, Any]],
    api_version: str,
    plan_override: dict[str, Any] | None,
    payload_builder: Callable[[Any, list[str] | None], dict[str, Any]],
) -> dict[str, Any]:
    """Shared application-side pipeline. Currently used by gaApp."""
    from .app import _plan_from_override

    meter = TokenMeter()
    planner_chat, answer_chat = _chat_fns(config, meter)
    if plan_override:
        plan = _plan_from_override(plan_override, None, config.filter_field)
    else:
        plan = plan_query(user_query, config.filter_field, config.planner_mode, chat=planner_chat)

    rounds: list[dict[str, Any]] = []
    payload = payload_builder(plan, None)
    result = retrieve(payload)
    references = extract_references(result)
    rounds.append(
        {
            "label": "initial",
            "reason": "Plan supplied manually by the operator."
            if plan_override
            else "Intents produced by the application planner.",
            "payload": payload,
            "searches": _searches_from_activity(result.get("activity") or [], plan.intents),
            "referenceCount": len(references),
        }
    )

    retried = False
    if not plan_override and plan.excluded_entities and len(references) < config.min_results:
        retried = True
        broader = dataclasses.replace(plan, intents=[f"{plan.topic} related information"])
        payload = payload_builder(broader, None)
        result = retrieve(payload)
        references = extract_references(result)
        rounds.append(
            {
                "label": "re-search",
                "reason": (
                    f"Only {rounds[0]['referenceCount']} reference(s) returned, below "
                    f"MIN_RESULTS={config.min_results}. Retried with a broader intent "
                    "while keeping the exclusion filter."
                ),
                "payload": payload,
                "searches": _searches_from_activity(result.get("activity") or [], broader.intents),
                "referenceCount": len(references),
            }
        )

    answer = compose_answer(user_query, references, chat_fn=answer_chat) if answer_chat else None
    context = build_answer_context(references)

    return {
        "apiVersion": api_version,
        "planning": {
            "by": "application",
            "planner": plan.planner,
            "queries": list(plan.intents),
            "filter": plan.filter_expression,
            "topic": plan.topic,
            "exclusions": list(plan.excluded_entities),
            "timeRange": plan.time_range,
            "sources": list(plan.sources),
            "rounds": rounds,
            "replanned": retried,
            "exposesRationale": True,
        },
        "references": references,
        "publishers": _publisher_counts(references),
        "answer": {
            "text": answer if answer else _extractive_fallback(references),
            "by": "application",
            "usedLlm": answer is not None,
            "systemPrompt": ANSWER_SYSTEM_PROMPT,
            "context": context,
            "contextChars": len(context),
        },
        "cost": _combine_cost(_empty_search_cost(), meter.totals()),
    }


def _searches_from_activity(
    activity: list[dict[str, Any]], fallback_queries: list[str]
) -> list[dict[str, Any]]:
    searches = [
        {
            "search": (a.get("searchIndexArguments") or {}).get("search"),
            "filter": (a.get("searchIndexArguments") or {}).get("filter"),
            "count": a.get("count"),
            "elapsedMs": a.get("elapsedMs"),
            "warning": a.get("warning"),
        }
        for a in activity
        if a.get("type") == "searchIndex"
    ]
    if searches:
        return searches
    # Mock backend and some responses omit activity; fall back to the intents sent.
    return [{"search": q, "filter": None, "count": None, "elapsedMs": None} for q in fallback_queries]


def run_ga_app(user_query: str, config: AppConfig, plan_override: dict[str, Any] | None = None) -> dict[str, Any]:
    retrieve = build_retrieve_fn(config)

    def builder(plan, _unused):
        return build_retrieve_payload(
            plan, config.knowledge_source, config.max_runtime_seconds, config.max_output_tokens
        )

    trace = _app_planned_run(
        user_query,
        config,
        retrieve=retrieve,
        api_version=SEARCH_API_VERSION,
        plan_override=plan_override,
        payload_builder=builder,
    )
    trace["mode"] = MODES["gaApp"]
    return trace


def run_preview_only(
    user_query: str,
    config: AppConfig,
    plan_override: dict[str, Any] | None = None,
    *,
    api_version: str = SERVICE_API_VERSION,
) -> dict[str, Any]:
    """Service planning with identical controls for both versioned modes."""
    if plan_override is not None:
        raise ValueError("Plan overrides are only supported by gaApp.")
    result = run_preview(
        user_query,
        config,
        filter_expression=config.service_filter or None,
        output_mode=config.preview_output_mode,
        reasoning_effort=config.preview_reasoning_effort,
        api_version=api_version,
    )
    plan = result["plan"]

    # Instructions live on the knowledge base, not the request, so read them back
    # to record what was actually in effect for this run. Needs the same role as
    # introspection; degrade rather than fail the whole comparison.
    instructions: dict[str, Any] = {"available": False}
    try:
        current = get_instructions(config, api_version)
        instructions = {
            "available": True,
            "name": current.get("name"),
            "model": current.get("model"),
            "retrievalInstructions": current.get("retrievalInstructions"),
            "answerInstructions": current.get("answerInstructions"),
        }
    except (AzureCallError, ValueError) as exc:
        instructions["reason"] = str(exc)

    rounds = [
        {
            "label": f"round {i + 1}",
            "reason": (
                f"Service query planning: {r['planning']['inputTokens']} in / "
                f"{r['planning']['outputTokens']} out tokens."
                if r.get("planning")
                else "Searches reported without a planning step."
            ),
            "payload": result["payload"] if i == 0 else None,
            "searches": r["searches"],
            "referenceCount": None,
        }
        for i, r in enumerate(plan["rounds"])
    ]

    references = result["references"]
    searches = [s for r in plan["rounds"] for s in r["searches"]]
    hints = config.preview_query_hints if api_version == PREVIEW_API_VERSION else None
    hint_configuration = (
        "unsupported" if api_version != PREVIEW_API_VERSION else
        "sourceDefaults" if hints is None else
        "requestOverride" if any(hints.values()) else
        "disabled"
    )
    hint_generated = any(
        (s.get("queryHintProcessing") or {}).get(key)
        for s in searches for key in ("generatedFilter", "generatedBoost")
    )
    observations: list[str] = []
    if not searches:
        observations.append(
            "No searchIndex queries were reported. Inspect the answer and activity; "
            "an empty result is not proof of successful exclusion."
        )
    if hint_configuration == "sourceDefaults":
        observations.append(
            "No request-time query hints were sent. Only stored source hints, if configured, "
            "can apply. Select Service API > Preview publisher hints to configure the demo."
        )
    if hint_configuration == "requestOverride" and not hint_generated:
        observations.append(
            "Query hint overrides were sent, but no generated filter or boost was "
            "reported. Hint effectiveness is unconfirmed."
        )
    return {
        "mode": MODES["previewService" if api_version == PREVIEW_API_VERSION else "previewOnly"],
        "apiVersion": api_version,
        "knowledgeBase": config.preview_knowledge_base,
        "knowledgeSource": config.knowledge_source,
        "request": result["payload"],
        "activity": (result.get("raw") or {}).get("activity") or [],
        "planning": {
            "by": "service",
            "planner": "service (modelQueryPlanning)",
            "queryMode": config.service_query_mode,
            "queries": plan["generatedQueries"],
            "filter": config.service_filter or None,
            "queryHints": hints,
            "hintConfiguration": hint_configuration,
            "observations": observations,
            "generatedFilters": [
                s["queryHintProcessing"]["generatedFilter"]
                for s in searches
                if (s.get("queryHintProcessing") or {}).get("generatedFilter")
            ],
            "topic": None,
            "exclusions": [],
            "timeRange": None,
            "sources": [],
            "rounds": rounds,
            "replanned": plan["replanned"],
            "reasoningEffort": result["reasoningEffort"],
            "outputMode": result["outputMode"],
            "instructions": instructions,
            # The service returns the queries it produced but no structured
            # decomposition, so topic/exclusions have no counterpart here.
            "exposesRationale": False,
        },
        "references": references,
        "publishers": _publisher_counts(references),
        "answer": {
            "text": result["answer"] or "(the service returned no answer text)",
            "by": "service",
            "usedLlm": True,
            "systemPrompt": None,
            "context": None,
            "contextChars": None,
            "synthesized": result["answerIsSynthesized"],
        },
        # Preview-only runs no application models, so the application side is empty.
        "cost": _combine_cost(_search_cost(plan["totals"]), TokenMeter().totals()),
    }


def run_preview_service(
    user_query: str, config: AppConfig, plan_override: dict[str, Any] | None = None
) -> dict[str, Any]:
    return run_preview_only(
        user_query, config, plan_override, api_version=PREVIEW_API_VERSION
    )


RUNNERS: dict[str, Callable[..., dict[str, Any]]] = {
    "gaApp": run_ga_app,
    "previewOnly": run_preview_only,
    "previewService": run_preview_service,
}


def run_mode(
    mode_id: str,
    user_query: str,
    config: AppConfig,
    plan_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    runner = RUNNERS.get(mode_id)
    if runner is None:
        raise ValueError(f"Unknown mode '{mode_id}'. Expected one of {', '.join(RUNNERS)}.")
    if mode_id != "gaApp":
        if config.mock_search:
            raise ValueError("The service-side mode needs a real service; turn off mock mode.")
        if not config.preview_knowledge_base:
            raise ValueError("Set a service-side knowledge base name to use this mode.")
    trace = runner(user_query, config, plan_override)
    trace["query"] = user_query
    return trace
