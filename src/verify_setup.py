"""Verify that the sample data, index, and knowledge base work end to end.

Runs two GA `2026-04-01` retrievals against the sample data:
  1. No exclusion filter.
  2. `publisher ne 'Contoso'`.

If the second run still returns Contoso documents, the filter field is not
wired correctly and exclusion queries cannot be trusted.

Usage:
    py -m src.verify_setup
"""

from __future__ import annotations

import collections
import os
import sys

from dotenv import load_dotenv

from .app import build_retrieve_payload, extract_references, retrieve
from .query_planner import QueryPlan

EXCLUDED_PUBLISHER = "Contoso"
PROBE_INTENT = "AI"


def publisher_counts(references: list[dict]) -> collections.Counter:
    return collections.Counter(
        (ref.get("sourceData") or {}).get("publisher", "<unknown>")
        for ref in references
    )


def run_probe(plan: QueryPlan, config: dict[str, str]) -> list[dict]:
    payload = build_retrieve_payload(
        plan, config["source_name"], int(config["max_runtime"]), int(config["max_tokens"])
    )
    result = retrieve(
        config["endpoint"], config["api_key"], config["kb_name"], payload
    )
    return extract_references(result)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    load_dotenv()
    config = {
        "endpoint": os.environ["SEARCH_ENDPOINT"],
        "api_key": os.environ["SEARCH_API_KEY"],
        "kb_name": os.environ["KNOWLEDGE_BASE_NAME"],
        "source_name": os.environ["KNOWLEDGE_SOURCE_NAME"],
        "max_runtime": os.getenv("MAX_RUNTIME_SECONDS", "30"),
        "max_tokens": os.getenv("MAX_OUTPUT_TOKENS", "6000"),
    }
    filter_field = os.getenv("FILTER_FIELD", "publisher")

    baseline = QueryPlan(
        topic=PROBE_INTENT,
        excluded_entity=None,
        intents=[PROBE_INTENT],
        filter_expression=None,
        filter_supported=False,
    )
    baseline_refs = run_probe(baseline, config)
    baseline_counts = publisher_counts(baseline_refs)
    print(f"Baseline references: {len(baseline_refs)}")
    for publisher, count in sorted(baseline_counts.items()):
        print(f"  {publisher}: {count}")

    filtered = QueryPlan(
        topic=PROBE_INTENT,
        excluded_entity=EXCLUDED_PUBLISHER,
        intents=[PROBE_INTENT],
        filter_expression=f"{filter_field} ne '{EXCLUDED_PUBLISHER}'",
        filter_supported=True,
        excluded_entities=[EXCLUDED_PUBLISHER],
    )
    filtered_refs = run_probe(filtered, config)
    filtered_counts = publisher_counts(filtered_refs)
    print(f"\nFiltered references ({filter_field} ne '{EXCLUDED_PUBLISHER}'): {len(filtered_refs)}")
    for publisher, count in sorted(filtered_counts.items()):
        print(f"  {publisher}: {count}")

    leaked = filtered_counts.get(EXCLUDED_PUBLISHER, 0)
    if not baseline_refs:
        raise SystemExit("\nFAIL: baseline returned no references. Check the indexer status.")
    if leaked:
        raise SystemExit(
            f"\nFAIL: {leaked} '{EXCLUDED_PUBLISHER}' document(s) survived the filter. "
            f"Confirm that '{filter_field}' is filterable and populated."
        )
    if not filtered_refs:
        raise SystemExit("\nFAIL: the filter removed every result. Widen the probe intent.")

    print("\nPASS: exclusion filter removed the target publisher and kept other results.")


if __name__ == "__main__":
    main()
