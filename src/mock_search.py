"""Offline stand-in for the Azure AI Search `2026-04-01` retrieve API.

Reads the generated sample documents from ``data/docs`` and returns the same
response shape as the real service (``references`` + ``activity``), so the UI and
the orchestration code behave identically with or without Azure resources.

This is a demo aid, not a search engine. Ranking is naive keyword overlap; the
real service uses BM25, vectors, and the semantic reranker.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DOCS_DIR = Path(__file__).resolve().parent.parent / "data" / "docs"
STOP_WORDS = {
    "the", "a", "an", "of", "for", "and", "or", "to", "in", "on", "about",
    "collect", "information", "news", "related", "please", "give", "me",
    "を", "が", "は", "の", "に", "で", "と", "も", "から", "まで",
    "教えて", "集めて", "検索して", "情報", "関する",
}
FILTER_CLAUSE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s+ne\s+'(.*)'\s*$")
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")

_CACHE: list[dict[str, Any]] | None = None


def load_documents() -> list[dict[str, Any]]:
    global _CACHE
    if _CACHE is None:
        if not DOCS_DIR.exists():
            raise RuntimeError(
                f"{DOCS_DIR} not found. Run: py data/generate_data.py"
            )
        _CACHE = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(DOCS_DIR.glob("doc-*.json"))
        ]
    return _CACHE


def parse_filter(expression: str | None) -> list[tuple[str, str]]:
    """Parse ``field ne 'value' and field ne 'value'`` into (field, value) pairs."""
    if not expression:
        return []
    clauses = []
    for part in expression.split(" and "):
        match = FILTER_CLAUSE.match(part)
        if not match:
            raise ValueError(f"mock backend cannot parse filter clause: {part!r}")
        field, value = match.group(1), match.group(2).replace("''", "'")
        clauses.append((field, value))
    return clauses


def apply_filter(
    documents: list[dict[str, Any]], expression: str | None
) -> list[dict[str, Any]]:
    clauses = parse_filter(expression)
    if not clauses:
        return documents
    return [
        doc
        for doc in documents
        if all(str(doc.get(field, "")) != value for field, value in clauses)
    ]


def tokenize(text: str) -> list[str]:
    latin = [
        token
        for token in re.findall(r"[A-Za-z0-9]+", text.lower())
        if token not in STOP_WORDS and len(token) > 1
    ]
    cjk_runs = re.findall(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+", text)
    bigrams = [
        run[i : i + 2]
        for run in cjk_runs
        for i in range(len(run) - 1)
        if run[i : i + 2] not in STOP_WORDS
    ]
    return latin + bigrams


MAX_TOKEN_SCORE = 2.5 * 2 + 1.0 * 3 + 1.5 * 1


def score_document(doc: dict[str, Any], tokens: list[str]) -> float:
    if not tokens:
        return 1.0
    title = doc["title"].lower()
    body = doc["content"].lower()
    meta = f"{doc['publisher']} {doc['category']}".lower()
    score = 0.0
    for token in tokens:
        # Cap repetitions so one long document cannot saturate the score.
        score += 2.5 * min(title.count(token), 2)
        score += 1.0 * min(body.count(token), 3)
        score += 1.5 * min(meta.count(token), 1)
    # Scale proportionally into the same rough range as rerankerScore (0-4).
    normalized = score / (len(tokens) * MAX_TOKEN_SCORE) * 4.0
    return round(min(4.0, normalized), 2)


def mock_retrieve(payload: dict[str, Any], reranker_threshold: float = 0.25) -> dict[str, Any]:
    """Return a `2026-04-01`-shaped response built from the local sample data."""
    documents = load_documents()
    source_params = (payload.get("knowledgeSourceParams") or [{}])[0]
    source_name = source_params.get("knowledgeSourceName", "mock-source")
    filter_expression = source_params.get("filterAddOn")
    intents = [
        intent.get("search", "")
        for intent in payload.get("intents", [])
        if isinstance(intent, dict)
    ] or [""]

    candidates = apply_filter(documents, filter_expression)
    activity: list[dict[str, Any]] = []
    best: dict[str, dict[str, Any]] = {}

    for activity_id, intent in enumerate(intents):
        started = time.perf_counter()
        tokens = tokenize(intent)
        hits = []
        for doc in candidates:
            score = score_document(doc, tokens)
            if score >= reranker_threshold:
                hits.append((score, doc))
        hits.sort(key=lambda item: (-item[0], item[1]["id"]))
        hits = hits[:10]

        for score, doc in hits:
            # Result merging: keep the highest score across intents, deduplicated by key.
            existing = best.get(doc["id"])
            if existing is None or score > existing["rerankerScore"]:
                best[doc["id"]] = {
                    "type": "searchIndex",
                    "id": doc["id"],
                    "activitySource": activity_id,
                    "docKey": doc["id"],
                    "rerankerScore": score,
                    "sourceData": doc,
                }

        activity.append(
            {
                "type": "searchIndex",
                "id": activity_id,
                "knowledgeSourceName": source_name,
                "queryTime": datetime.now(timezone.utc).isoformat(),
                "count": len(hits),
                "elapsedMs": round((time.perf_counter() - started) * 1000, 2),
                "searchIndexArguments": {
                    "search": intent,
                    "filter": filter_expression,
                    "semanticConfigurationName": "default-semantic-config",
                },
            }
        )

    references = sorted(
        best.values(), key=lambda ref: (-ref["rerankerScore"], ref["docKey"])
    )
    return {
        "response": [
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            [ref["sourceData"] for ref in references],
                            ensure_ascii=False,
                        ),
                    }
                ]
            }
        ],
        "activity": activity,
        "references": references,
        "mock": True,
    }
