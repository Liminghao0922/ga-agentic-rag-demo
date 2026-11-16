"""Query planning for the GA-only Agentic RAG demo.

Two planners are available, and both run in the application:

- ``rule_based_parse_query``: deterministic regex parsing, no LLM cost.
- ``llm_parse_query``: Azure OpenAI structured extraction of topic, exclusions,
  time range, sources, and retrieval intents.

Azure AI Search ``2026-04-01`` still receives explicit ``intents`` and
``filterAddOn`` values, so no Preview-side query planning is involved.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable

import requests

MAX_INTENTS = 3
MAX_INTENT_LENGTH = 200
MAX_EXCLUSIONS = 5
MAX_EXCLUSION_LENGTH = 100
FIELD_NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

EXCLUSION_PATTERNS = (
    re.compile(r"^(?P<excluded>.+?)以外の(?P<topic>.+?)(?:を集めて|を検索して|を教えて)?$"),
    re.compile(r"^(?P<topic>.+?)以外の(?P<excluded>.+?)(?:を集めて|を検索して|を教えて)?$"),
    re.compile(r"^(?P<topic>.+?)\s+(?:except|excluding)\s+(?P<excluded>.+)$", re.I),
)

PLANNER_SYSTEM_PROMPT = """You convert a search request into a retrieval plan.

Return JSON only, with exactly these keys:
{
  "topic": string,            // the subject to retrieve, with exclusion wording removed
  "exclusions": string[],     // entities the user wants excluded; [] when none
  "time_range": string|null,  // e.g. "last 30 days", "FY2026"; null when unspecified
  "sources": string[],        // requested publishers/sites/systems; [] when none
  "intents": string[]         // 1-3 standalone retrieval queries, no exclusion wording
}

Rules:
- Never put negations such as "except X" or "X以外" inside intents; exclusions
  are applied later as metadata filters.
- Each exclusion must be the shortest identifying name (company, publisher,
  product), not a sentence.
- Split a compound request into separate intents; otherwise return one intent.
- Answer in the language of the request.
"""


@dataclass(frozen=True)
class QueryPlan:
    topic: str
    excluded_entity: str | None
    intents: list[str]
    filter_expression: str | None
    filter_supported: bool
    excluded_entities: list[str] = field(default_factory=list)
    time_range: str | None = None
    sources: list[str] = field(default_factory=list)
    planner: str = "rule"


def escape_odata_string(value: str) -> str:
    """Escape an OData string literal; never interpolate raw user input."""
    return value.replace("'", "''")


def build_filter_expression(
    excluded_entities: list[str], filter_field: str
) -> str | None:
    """Build a safe ``field ne 'value'`` filter, or None when not possible."""
    if not excluded_entities or not FIELD_NAME_PATTERN.fullmatch(filter_field):
        return None
    clauses = [
        f"{filter_field} ne '{escape_odata_string(value)}'"
        for value in excluded_entities
    ]
    return " and ".join(clauses)


def _clean_string_list(raw: Any, max_items: int, max_length: int) -> list[str]:
    if not isinstance(raw, list):
        return []
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        value = " ".join(item.split()).strip()
        if not value or len(value) > max_length or value in cleaned:
            continue
        cleaned.append(value)
        if len(cleaned) == max_items:
            break
    return cleaned


def normalize_plan(
    raw: dict[str, Any],
    user_query: str,
    filter_field: str,
    planner: str,
) -> QueryPlan:
    """Validate raw planner output; the LLM never writes the filter itself."""
    topic_raw = raw.get("topic")
    topic = (
        " ".join(topic_raw.split()).strip()
        if isinstance(topic_raw, str) and topic_raw.strip()
        else " ".join(user_query.split()).strip()
    )

    exclusions = _clean_string_list(
        raw.get("exclusions"), MAX_EXCLUSIONS, MAX_EXCLUSION_LENGTH
    )
    sources = _clean_string_list(raw.get("sources"), MAX_EXCLUSIONS, MAX_EXCLUSION_LENGTH)
    intents = _clean_string_list(raw.get("intents"), MAX_INTENTS, MAX_INTENT_LENGTH)
    if not intents:
        intents = [topic]

    time_range_raw = raw.get("time_range")
    time_range = (
        " ".join(time_range_raw.split()).strip()
        if isinstance(time_range_raw, str) and time_range_raw.strip()
        else None
    )

    filter_expression = build_filter_expression(exclusions, filter_field)
    return QueryPlan(
        topic=topic,
        excluded_entity=exclusions[0] if exclusions else None,
        intents=intents,
        filter_expression=filter_expression,
        filter_supported=bool(filter_expression),
        excluded_entities=exclusions,
        time_range=time_range,
        sources=sources,
        planner=planner,
    )


def rule_based_parse_query(
    user_query: str, filter_field: str = "publisher"
) -> QueryPlan:
    query = " ".join(user_query.split()).strip()
    excluded: str | None = None
    topic = query

    for pattern in EXCLUSION_PATTERNS:
        match = pattern.match(query)
        if not match:
            continue
        groups = match.groupdict()
        candidate_topic = (groups.get("topic") or "").strip()
        candidate_excluded = (groups.get("excluded") or "").strip()
        if candidate_topic and candidate_excluded:
            topic = candidate_topic
            excluded = candidate_excluded
            break

    topic = re.sub(r"(?:を集めて|を検索して|を教えて)$", "", topic).strip()
    exclusions = [excluded] if excluded else []
    filter_expression = build_filter_expression(exclusions, filter_field)
    return QueryPlan(
        topic=topic,
        excluded_entity=excluded,
        intents=[topic or query],
        filter_expression=filter_expression,
        filter_supported=bool(filter_expression),
        excluded_entities=exclusions,
        planner="rule",
    )


def azure_openai_chat(
    messages: list[dict[str, str]],
    deployment: str | None = None,
    json_mode: bool = False,
) -> str:
    """Call Azure OpenAI chat completions; raises when not configured."""
    endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
    api_key = os.getenv("AZURE_OPENAI_API_KEY")
    deployment = deployment or os.getenv("AZURE_OPENAI_DEPLOYMENT")
    if not all((endpoint, api_key, deployment)):
        raise RuntimeError("Azure OpenAI is not configured")

    body: dict[str, Any] = {"messages": messages, "temperature": 0}
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21")
    url = (
        f"{endpoint.rstrip('/')}/openai/deployments/{deployment}/chat/completions"
        f"?api-version={api_version}"
    )
    response = requests.post(
        url,
        headers={"Content-Type": "application/json", "api-key": api_key},
        json=body,
        timeout=60,
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


def llm_parse_query(
    user_query: str,
    filter_field: str = "publisher",
    chat: Callable[..., str] | None = None,
) -> QueryPlan:
    """Generate a QueryPlan with an LLM. Raises when the call or JSON fails."""
    chat = chat or azure_openai_chat
    content = chat(
        [
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": user_query},
        ],
        deployment=os.getenv("AZURE_OPENAI_PLANNER_DEPLOYMENT")
        or os.getenv("AZURE_OPENAI_DEPLOYMENT"),
        json_mode=True,
    )
    raw = json.loads(content)
    if not isinstance(raw, dict):
        raise ValueError("planner output is not a JSON object")
    return normalize_plan(raw, user_query, filter_field, planner="llm")


def plan_query(
    user_query: str,
    filter_field: str = "publisher",
    mode: str = "auto",
    chat: Callable[..., str] | None = None,
) -> QueryPlan:
    """Plan a query.

    mode:
      - "rule": regex only.
      - "llm": LLM only; errors propagate.
      - "auto": LLM when configured, silently falling back to regex.
    """
    if mode == "rule":
        return rule_based_parse_query(user_query, filter_field)
    if mode == "llm":
        return llm_parse_query(user_query, filter_field, chat=chat)
    if mode != "auto":
        raise ValueError(f"unknown planner mode: {mode}")

    try:
        return llm_parse_query(user_query, filter_field, chat=chat)
    except (RuntimeError, ValueError, KeyError, requests.RequestException):
        return rule_based_parse_query(user_query, filter_field)
