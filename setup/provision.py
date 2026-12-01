"""Provision the Azure AI Search objects for an end-to-end test.

Creates the index, ingests the sample documents, creates the knowledge source
and knowledge base, then verifies that exclusion filtering actually works.

Two ingestion modes:

``--mode indexer`` (default)
    Blob data source + indexer connected with the search service's managed
    identity. Mirrors a real deployment. Requires the search service identity to
    hold 'Storage Blob Data Reader' on the storage account.

``--mode push``
    Uploads documents straight to the index. Useful when Blob access is blocked
    by policy, or for a fast loop while iterating on the data.

Usage:
    py setup/provision.py --endpoint https://svc.search.windows.net --api-key KEY \
        --mode indexer --storage-account stgacct --subscription SUB --resource-group RG
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import requests

API_VERSION = "2026-04-01"
SERVICE_API_VERSION = "2026-10-01"
ROOT = Path(__file__).resolve().parent.parent
SETUP_DIR = ROOT / "setup"
DOCS_DIR = ROOT / "data" / "docs"


def load(name: str) -> dict[str, Any]:
    return json.loads((SETUP_DIR / name).read_text(encoding="utf-8"))


def quote(value: str) -> str:
    return value.replace("'", "''")


class SearchAdmin:
    def __init__(self, endpoint: str, api_key: str):
        self.endpoint = endpoint.rstrip("/")
        self.headers = {"Content-Type": "application/json", "api-key": api_key}

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        extra: dict | None = None,
        api_version: str = API_VERSION,
    ) -> requests.Response:
        headers = dict(self.headers)
        if extra:
            headers.update(extra)
        url = f"{self.endpoint}/{path}?api-version={api_version}"
        response = requests.request(method, url, headers=headers, json=body, timeout=120)
        if response.status_code >= 400:
            raise SystemExit(f"{method} {path} -> HTTP {response.status_code}\n{response.text[:1500]}")
        return response

    def put_object(
        self, path: str, body: dict[str, Any], label: str, api_version: str = API_VERSION
    ) -> None:
        self.request("PUT", path, body, extra={"Prefer": "return=representation"}, api_version=api_version)
        print(f"  {label}: ok")


def ingest_push(admin: SearchAdmin, index_name: str, docs: list[dict[str, Any]]) -> None:
    print(f"Pushing {len(docs)} documents directly to the index")
    payload = {"value": [{"@search.action": "upload", **doc} for doc in docs]}
    result = admin.request("POST", f"indexes('{quote(index_name)}')/docs/index", payload).json()
    failed = [r for r in result.get("value", []) if not r.get("status")]
    if failed:
        raise SystemExit(f"Some documents failed to index:\n{json.dumps(failed[:3], indent=2)}")
    print(f"  accepted: {len(result.get('value', []))}")


def ingest_indexer(
    admin: SearchAdmin,
    index_name: str,
    storage_account: str,
    container: str,
    subscription: str,
    resource_group: str,
) -> None:
    datasource = load("datasource.json")
    # ResourceId= form authenticates with the search service's managed identity,
    # so no account key is stored and shared-key-disabled accounts still work.
    datasource["credentials"] = {
        "connectionString": (
            f"ResourceId=/subscriptions/{subscription}/resourceGroups/{resource_group}"
            f"/providers/Microsoft.Storage/storageAccounts/{storage_account};"
        )
    }
    datasource["container"] = {"name": container}

    print(f"Data source '{datasource['name']}' (managed identity)")
    admin.put_object(f"datasources('{quote(datasource['name'])}')", datasource, "created or updated")

    indexer = load("indexer.json")
    indexer["dataSourceName"] = datasource["name"]
    indexer["targetIndexName"] = index_name
    print(f"Indexer '{indexer['name']}'")
    admin.put_object(f"indexers('{quote(indexer['name'])}')", indexer, "created or updated")

    admin.request("POST", f"indexers('{quote(indexer['name'])}')/run")
    print("  run: queued")

    for _ in range(40):
        time.sleep(3)
        status = admin.request("GET", f"indexers('{quote(indexer['name'])}')/status").json()
        last = status.get("lastResult") or {}
        state = last.get("status")
        if state in ("success", "transientFailure", "persistentFailure"):
            print(
                f"  status: {state}, itemsProcessed={last.get('itemsProcessed')}, "
                f"itemsFailed={last.get('itemsFailed')}"
            )
            if state != "success":
                errors = last.get("errors") or []
                raise SystemExit(f"Indexer failed:\n{json.dumps(errors[:3], indent=2)}")
            return
    raise SystemExit("Indexer did not finish in time. Check its status in the portal.")


def wait_for_count(admin: SearchAdmin, index_name: str, expected: int) -> None:
    for _ in range(20):
        time.sleep(2)
        text = admin.request("GET", f"indexes('{quote(index_name)}')/docs/$count").text
        count = text.strip().lstrip("\ufeff")
        if count.isdigit() and int(count) >= expected:
            print(f"  searchable documents: {count}")
            return
    print("  warning: document count did not reach the expected total yet")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--mode", choices=("indexer", "push"), default="indexer")
    parser.add_argument("--storage-account")
    parser.add_argument("--container", default="ga-agentic-rag-data")
    parser.add_argument("--subscription")
    parser.add_argument("--resource-group")
    parser.add_argument(
        "--preview-model-endpoint",
        help="Azure OpenAI endpoint. Supplying it also creates a service-side knowledge base with an LLM attached.",
    )
    parser.add_argument("--preview-model-deployment", default="gpt-5-mini")
    parser.add_argument("--preview-model-name", default="gpt-5-mini")
    parser.add_argument(
        "--preview-reasoning-effort", choices=("minimal", "low", "medium"), default="medium"
    )
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if args.mode == "indexer" and not all(
        (args.storage_account, args.subscription, args.resource_group)
    ):
        raise SystemExit(
            "--mode indexer requires --storage-account, --subscription, and --resource-group"
        )

    admin = SearchAdmin(args.endpoint, args.api_key)
    index = load("index.json")
    source = load("knowledge-source.json")
    base = load("knowledge-base.json")

    docs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(DOCS_DIR.glob("doc-*.json"))]
    if not docs:
        raise SystemExit(f"No documents in {DOCS_DIR}. Run: py data/generate_data.py")

    print(f"Index '{index['name']}'")
    admin.put_object(f"indexes('{quote(index['name'])}')", index, "created or updated")

    if args.mode == "indexer":
        ingest_indexer(
            admin,
            index["name"],
            args.storage_account,
            args.container,
            args.subscription,
            args.resource_group,
        )
    else:
        ingest_push(admin, index["name"], docs)
    wait_for_count(admin, index["name"], len(docs))

    print(f"Knowledge source '{source['name']}'")
    admin.put_object(f"knowledgesources('{quote(source['name'])}')", source, "created or updated")

    print(f"Knowledge base '{base['name']}'")
    admin.put_object(f"knowledgebases('{quote(base['name'])}')", base, "created or updated")

    if args.preview_model_endpoint:
        preview = load("knowledge-base-preview.json")
        preview["models"][0]["azureOpenAIParameters"] = {
            # No apiKey: the search service's managed identity authenticates,
            # which requires 'Cognitive Services User' on the model resource.
            "resourceUri": args.preview_model_endpoint.rstrip("/") + "/",
            "deploymentId": args.preview_model_deployment,
            "modelName": args.preview_model_name,
        }
        preview["retrievalReasoningEffort"] = {"kind": args.preview_reasoning_effort}
        print(f"Knowledge base '{preview['name']}' (service-side, LLM attached)")
        admin.put_object(
            f"knowledgebases('{quote(preview['name'])}')",
            preview,
            "created or updated",
            api_version=SERVICE_API_VERSION,
        )

    print("\nVerifying retrieval with an exclusion filter")
    body = {
        "intents": [{"type": "semantic", "search": "AI"}],
        "knowledgeSourceParams": [
            {
                "knowledgeSourceName": source["name"],
                "kind": "searchIndex",
                "includeReferences": True,
                "includeReferenceSourceData": True,
                "filterAddOn": "publisher ne 'Contoso'",
            }
        ],
        "includeActivity": True,
        "maxRuntimeInSeconds": 30,
        "maxOutputSizeInTokens": 8000,
    }
    data = admin.request("POST", f"knowledgebases('{quote(base['name'])}')/retrieve", body).json()
    refs = data.get("references", [])
    publishers = sorted(
        {(r.get("sourceData") or {}).get("publisher") for r in refs if r.get("sourceData")}
    )
    print(f"  references: {len(refs)}")
    print(f"  publishers: {', '.join(p for p in publishers if p)}")

    if not refs:
        raise SystemExit("FAIL: retrieval returned no references.")
    if "Contoso" in publishers:
        raise SystemExit("FAIL: the exclusion filter did not remove Contoso.")
    print("\nPASS: knowledge base is queryable and the exclusion filter works.")


if __name__ == "__main__":
    main()
