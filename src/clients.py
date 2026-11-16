"""Azure clients for the debug console: retrieval, introspection, and chat.

Every outbound call is built from a validated :class:`AppConfig`. Failures are
translated into actionable diagnostics instead of raw HTTP errors, because the
whole point of this tool is telling the user *why* a call failed.

Permission note: querying and reading object definitions require **different**
Azure AI Search roles, and they do not overlap.

- ``Search Index Data Reader``  -> can retrieve from knowledge bases (required)
- ``Search Service Contributor`` -> can read index/knowledge-source definitions
  (optional; only needed for schema introspection, and it can also read admin
  keys, so it is deliberately not required)
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

import requests

from .config import (
    AOAI_SCOPE,
    SEARCH_API_VERSION,
    SEARCH_SCOPE,
    AppConfig,
)

TIMEOUT = 70
_credential_lock = threading.Lock()
_credential: Any = None


class AzureCallError(RuntimeError):
    """Carries a user-facing diagnostic alongside the raw failure."""

    def __init__(self, message: str, *, status: int | None = None, hint: str = "", detail: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.hint = hint
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": self.message,
            "status": self.status,
            "hint": self.hint,
            "detail": self.detail[:2000],
        }


def get_credential():
    """Lazily construct DefaultAzureCredential so key-only users need no import."""
    global _credential
    with _credential_lock:
        if _credential is None:
            try:
                from azure.identity import DefaultAzureCredential
            except ImportError as exc:
                raise AzureCallError(
                    "Managed identity support is unavailable.",
                    hint="Install azure-identity, or switch Auth mode to 'API key'.",
                    detail=str(exc),
                ) from exc
            _credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
        return _credential


def _bearer(scope: str) -> str:
    try:
        token = get_credential().get_token(scope)
    except AzureCallError:
        raise
    except Exception as exc:
        raise AzureCallError(
            "Could not acquire a Microsoft Entra token.",
            hint=(
                "Locally, run 'az login'. In Container Apps, confirm a managed identity "
                "is assigned to the app."
            ),
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc
    return token.token


def search_headers(config: AppConfig) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if config.uses_managed_identity:
        headers["Authorization"] = f"Bearer {_bearer(SEARCH_SCOPE)}"
    else:
        headers["api-key"] = config.search_api_key
    return headers


def aoai_headers(config: AppConfig) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if config.uses_managed_identity:
        headers["Authorization"] = f"Bearer {_bearer(AOAI_SCOPE)}"
    else:
        headers["api-key"] = config.aoai_api_key
    return headers


def _quote(value: str) -> str:
    return value.replace("'", "''")


def _diagnose(response: requests.Response, *, operation: str, config: AppConfig) -> AzureCallError:
    status = response.status_code
    body = response.text or ""
    identity = "the managed identity" if config.uses_managed_identity else "the API key"
    hints = {
        401: (
            f"{identity} was rejected. For managed identity, confirm role-based access is "
            "enabled on the search service. For keys, confirm the key belongs to this service."
        ),
        403: (
            f"{identity} is authenticated but lacks permission for {operation}. "
            "Retrieval needs 'Search Index Data Reader'; reading object definitions needs "
            "'Search Service Contributor'. These roles are separate."
        ),
        404: (
            "The target object was not found. Check the knowledge base and knowledge source "
            "names, and confirm they exist on this search service."
        ),
        429: "The service throttled the request. Retry, or reduce request volume.",
    }
    return AzureCallError(
        f"{operation} failed with HTTP {status}.",
        status=status,
        hint=hints.get(status, "See the raw response for details."),
        detail=body,
    )


def _post(url: str, headers: dict[str, str], payload: dict[str, Any], *, operation: str, config: AppConfig) -> dict[str, Any]:
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise AzureCallError(
            f"{operation} could not reach the service.",
            hint="Check the endpoint, network egress, and any firewall or private endpoint rules.",
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc
    if response.status_code >= 400:
        raise _diagnose(response, operation=operation, config=config)
    return response.json()


def _get(url: str, headers: dict[str, str], *, operation: str, config: AppConfig) -> dict[str, Any]:
    try:
        response = requests.get(url, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise AzureCallError(
            f"{operation} could not reach the service.",
            hint="Check the endpoint, network egress, and any firewall or private endpoint rules.",
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc
    if response.status_code >= 400:
        raise _diagnose(response, operation=operation, config=config)
    return response.json()


def build_retrieve_fn(config: AppConfig) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Return a retrieve callable bound to this configuration."""
    if config.mock_search:
        from .mock_search import mock_retrieve

        return mock_retrieve

    url = (
        f"{config.search_endpoint}/knowledgebases('{_quote(config.knowledge_base)}')"
        f"/retrieve?api-version={SEARCH_API_VERSION}"
    )

    def _retrieve(payload: dict[str, Any]) -> dict[str, Any]:
        return _post(
            url,
            search_headers(config),
            payload,
            operation="Knowledge base retrieval",
            config=config,
        )

    return _retrieve


class TokenMeter:
    """Records token usage for the Azure OpenAI calls the application makes.

    Search-side token counts arrive in the retrieve response's activity array,
    but application-side planning and answer generation are ordinary chat
    completions — their cost is only visible in each response's ``usage`` object.
    Without this, a comparison would show the service-side mode spending tokens
    and the application-side mode spending none, which is wrong.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def record(
        self,
        purpose: str,
        deployment: str,
        usage: dict[str, Any] | None,
        elapsed_ms: float,
    ) -> None:
        usage = usage or {}
        self.calls.append(
            {
                "purpose": purpose,
                "deployment": deployment,
                "promptTokens": usage.get("prompt_tokens"),
                "completionTokens": usage.get("completion_tokens"),
                "totalTokens": usage.get("total_tokens"),
                # Reasoning models report thinking tokens in a nested field.
                "reasoningTokens": (usage.get("completion_tokens_details") or {}).get(
                    "reasoning_tokens"
                ),
                "elapsedMs": round(elapsed_ms, 1),
            }
        )

    def totals(self) -> dict[str, Any]:
        def _sum(key: str) -> int:
            return sum(c.get(key) or 0 for c in self.calls)

        return {
            "promptTokens": _sum("promptTokens"),
            "completionTokens": _sum("completionTokens"),
            "reasoningTokens": _sum("reasoningTokens"),
            "subtotal": _sum("totalTokens"),
            "elapsedMs": round(sum(c.get("elapsedMs") or 0 for c in self.calls), 1),
            "callCount": len(self.calls),
            "calls": self.calls,
        }


def _chat_body(messages: list[dict[str, str]], json_mode: bool) -> dict[str, Any]:
    body: dict[str, Any] = {"messages": messages, "temperature": 0}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    return body


def _is_temperature_unsupported(detail: str) -> bool:
    return "temperature" in detail and "unsupported_value" in detail


def build_chat_fn(
    config: AppConfig,
    deployment: str,
    meter: TokenMeter | None = None,
    purpose: str = "chat",
) -> Callable[..., str]:
    """Return an Azure OpenAI chat callable matching query_planner's contract."""

    def _chat(messages: list[dict[str, str]], deployment_override: str | None = None, json_mode: bool = False, **kwargs: Any) -> str:
        target = deployment_override or deployment
        if not (config.aoai_endpoint and target):
            raise RuntimeError("Azure OpenAI is not configured")
        url = (
            f"{config.aoai_endpoint}/openai/deployments/{target}/chat/completions"
            f"?api-version={config.aoai_api_version}"
        )
        headers = aoai_headers(config)
        started = time.perf_counter()
        try:
            data = _post(
                url,
                headers,
                _chat_body(messages, json_mode),
                operation="Azure OpenAI chat completion",
                config=config,
            )
        except AzureCallError as exc:
            # Reasoning models (gpt-5 and later) reject an explicit temperature and
            # only accept the default. Retry once without it rather than forcing
            # callers to know which model family they configured.
            if exc.status == 400 and _is_temperature_unsupported(exc.detail):
                body = _chat_body(messages, json_mode)
                body.pop("temperature", None)
                data = _post(
                    url,
                    headers,
                    body,
                    operation="Azure OpenAI chat completion",
                    config=config,
                )
            else:
                raise
        if meter is not None:
            meter.record(
                purpose, target, data.get("usage"), (time.perf_counter() - started) * 1000
            )
        return data["choices"][0]["message"]["content"]

    return _chat


def introspect(config: AppConfig) -> dict[str, Any]:
    """Resolve knowledge source -> index -> filterable fields.

    Requires 'Search Service Contributor'. Retrieval works without it, so callers
    must degrade gracefully rather than treating failure as fatal.
    """
    if config.mock_search:
        return {
            "indexName": "mock-index",
            "filterableFields": ["id", "publisher", "category", "language", "published_date"],
            "allFields": [
                "id", "title", "content", "publisher",
                "category", "language", "published_date", "url",
            ],
            "semanticConfiguration": "default-semantic-config",
            "mock": True,
        }

    headers = search_headers(config)
    source_url = (
        f"{config.search_endpoint}/knowledgesources('{_quote(config.knowledge_source)}')"
        f"?api-version={SEARCH_API_VERSION}"
    )
    source = _get(source_url, headers, operation="Reading the knowledge source", config=config)

    params = source.get("searchIndexParameters") or {}
    index_name = params.get("searchIndexName")
    if not index_name:
        raise AzureCallError(
            f"Knowledge source '{config.knowledge_source}' is kind "
            f"'{source.get('kind', 'unknown')}', which has no backing search index.",
            hint="Schema introspection is only available for searchIndex knowledge sources.",
        )

    index_url = (
        f"{config.search_endpoint}/indexes('{_quote(index_name)}')"
        f"?api-version={SEARCH_API_VERSION}"
    )
    index = _get(index_url, headers, operation="Reading the index schema", config=config)
    fields = index.get("fields", [])
    semantic = (index.get("semantic") or {}).get("configurations") or []

    return {
        "indexName": index_name,
        "filterableFields": [f["name"] for f in fields if f.get("filterable")],
        "allFields": [f["name"] for f in fields],
        "fieldDetails": [
            {
                "name": f["name"],
                "type": f.get("type"),
                "filterable": bool(f.get("filterable")),
                "searchable": bool(f.get("searchable")),
                "key": bool(f.get("key")),
            }
            for f in fields
        ],
        "semanticConfiguration": params.get("semanticConfigurationName")
        or (semantic[0]["name"] if semantic else None),
        "mock": False,
    }


def test_search(config: AppConfig) -> dict[str, Any]:
    """Cheapest call that proves retrieval permissions actually work."""
    retrieve = build_retrieve_fn(config)
    payload = {
        "intents": [{"type": "semantic", "search": "connectivity probe"}],
        "knowledgeSourceParams": [
            {
                "knowledgeSourceName": config.knowledge_source,
                "kind": "searchIndex",
                "includeReferences": True,
                "includeReferenceSourceData": False,
            }
        ],
        "includeActivity": True,
        "maxRuntimeInSeconds": min(config.max_runtime_seconds, 15),
        # The service requires this to be greater than 5000.
        "maxOutputSizeInTokens": 5001,
    }
    result = retrieve(payload)
    return {
        "ok": True,
        "message": "Retrieval succeeded.",
        "referenceCount": len(result.get("references") or []),
    }


def test_openai(config: AppConfig) -> dict[str, Any]:
    deployment = config.effective_planner_deployment()
    if not (config.aoai_endpoint and deployment):
        return {
            "ok": False,
            "message": "Azure OpenAI is not configured.",
            "hint": "Set an endpoint and at least one deployment name to enable LLM planning and answers.",
        }
    chat = build_chat_fn(config, deployment)
    content = chat([{"role": "user", "content": "Reply with the single word: ok"}])
    return {"ok": True, "message": f"Azure OpenAI responded ({deployment}).", "sample": content[:80]}
