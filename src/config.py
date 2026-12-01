"""Request-scoped configuration for the Agentic RAG debug console.

The server is stateless: every API call carries its own configuration, and
nothing is persisted server-side. Two rules drive this module:

1. **Secrets never leave.** ``AppConfig.redacted()`` is the only shape allowed
   into responses, traces, or logs.
2. **The server is not an open proxy.** Endpoints supplied by the browser are
   validated against a host allow-list before any outbound request, otherwise
   the container becomes an SSRF relay for whoever can reach the UI.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

AUTH_MANAGED_IDENTITY = "managedIdentity"
AUTH_API_KEY = "apiKey"
AUTH_MODES = (AUTH_MANAGED_IDENTITY, AUTH_API_KEY)

SEARCH_HOST_SUFFIXES = (".search.windows.net",)
AOAI_HOST_SUFFIXES = (".openai.azure.com", ".cognitiveservices.azure.com")

SEARCH_SCOPE = "https://search.azure.com/.default"
AOAI_SCOPE = "https://cognitiveservices.azure.com/.default"

OBJECT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,127}$")
FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
DEPLOYMENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]{0,63}$")
API_VERSION = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(-preview)?$")

SEARCH_API_VERSION = "2026-04-01"
SERVICE_API_VERSION = "2026-10-01"
PREVIEW_API_VERSION = "2026-11-01-preview"
DEFAULT_AOAI_API_VERSION = "2024-10-21"
# Azure AI Search admin keys and query keys are both opaque strings, so this is a
# heuristic only: it flags the length class admin keys usually fall into.
ADMIN_KEY_HINT_LENGTH = 52


class ConfigError(ValueError):
    """Raised when browser-supplied configuration is rejected."""


def extra_allowed_hosts() -> tuple[str, ...]:
    """Operator escape hatch for sovereign clouds, e.g. `.search.azure.us`."""
    raw = os.getenv("EXTRA_ALLOWED_HOST_SUFFIXES", "")
    return tuple(s.strip().lower() for s in raw.split(",") if s.strip())


def validate_endpoint(url: str, suffixes: tuple[str, ...], label: str) -> str:
    if not url:
        raise ConfigError(f"{label} endpoint is required.")
    url = url.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ConfigError(f"{label} endpoint must use https.")
    if not parsed.hostname:
        raise ConfigError(f"{label} endpoint is not a valid URL.")
    if parsed.port not in (None, 443):
        raise ConfigError(f"{label} endpoint must not specify a custom port.")
    host = parsed.hostname.lower()
    allowed = suffixes + extra_allowed_hosts()
    if not any(host.endswith(suffix) for suffix in allowed):
        raise ConfigError(
            f"{label} host '{host}' is not allowed. Permitted suffixes: "
            f"{', '.join(allowed)}. Set EXTRA_ALLOWED_HOST_SUFFIXES to extend this list."
        )
    return f"https://{host}"


def _name(value: Any, label: str, pattern: re.Pattern[str], required: bool = True) -> str:
    text = (value or "").strip() if isinstance(value, (str, type(None))) else ""
    if not text:
        if required:
            raise ConfigError(f"{label} is required.")
        return ""
    if not pattern.match(text):
        raise ConfigError(f"{label} '{text}' contains unsupported characters.")
    return text


def _bounded_int(value: Any, label: str, default: int, low: int, high: int) -> int:
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{label} must be an integer.") from None
    if not low <= number <= high:
        raise ConfigError(f"{label} must be between {low} and {high}.")
    return number


def _query_hints(value: Any) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ConfigError("previewQueryHints must be valid JSON.") from exc
    if not isinstance(value, dict) or set(value) - {"filters", "boosts"}:
        raise ConfigError("previewQueryHints must be an object with filters and/or boosts.")
    if len(json.dumps(value)) > 16000:
        raise ConfigError("previewQueryHints exceeds 16000 characters.")
    for kind, hints in value.items():
        if not isinstance(hints, list) or not all(isinstance(h, dict) for h in hints):
            raise ConfigError(f"previewQueryHints.{kind} must be an array of objects.")
        if any("autoConfiguration" in hint for hint in hints):
            raise ConfigError(
                "autoConfiguration is only supported on stored queryHints, "
                "not request-time queryHintOverrides."
            )
    return value


def _expected_publishers(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > 20:
        raise ConfigError("expectedExcludedPublishers must be an array of at most 20 names.")
    if any(not isinstance(v, str) or not v.strip() or len(v) > 128 for v in value):
        raise ConfigError("expectedExcludedPublishers must contain nonempty names up to 128 characters.")
    return tuple(dict.fromkeys(v.strip() for v in value))


@dataclass(frozen=True)
class AppConfig:
    search_endpoint: str
    knowledge_base: str
    knowledge_source: str
    auth_mode: str = AUTH_MANAGED_IDENTITY
    search_api_key: str = ""

    filter_field: str = "publisher"
    min_results: int = 3
    max_runtime_seconds: int = 30
    max_output_tokens: int = 6000

    planner_mode: str = "auto"
    aoai_endpoint: str = ""
    aoai_api_key: str = ""
    aoai_api_version: str = DEFAULT_AOAI_API_VERSION
    planner_deployment: str = ""
    answer_deployment: str = ""

    mock_search: bool = False
    preview_knowledge_base: str = ""
    preview_output_mode: str = "answerSynthesis"
    preview_reasoning_effort: str = "medium"
    service_query_mode: str = "direct"
    service_filter: str = ""
    preview_query_hints: dict[str, Any] | None = None
    expected_excluded_publishers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def uses_managed_identity(self) -> bool:
        return self.auth_mode == AUTH_MANAGED_IDENTITY

    @property
    def answer_enabled(self) -> bool:
        return bool(self.aoai_endpoint and self.answer_deployment)

    @property
    def planner_llm_available(self) -> bool:
        return bool(self.aoai_endpoint and (self.planner_deployment or self.answer_deployment))

    def effective_planner_deployment(self) -> str:
        return self.planner_deployment or self.answer_deployment

    def redacted(self) -> dict[str, Any]:
        """Safe projection for responses and logs. Never return the raw dataclass."""
        return {
            "searchEndpoint": self.search_endpoint,
            "knowledgeBase": self.knowledge_base,
            "knowledgeSource": self.knowledge_source,
            "authMode": self.auth_mode,
            "searchApiKey": "***" if self.search_api_key else "",
            "filterField": self.filter_field,
            "minResults": self.min_results,
            "maxRuntimeSeconds": self.max_runtime_seconds,
            "maxOutputTokens": self.max_output_tokens,
            "plannerMode": self.planner_mode,
            "aoaiEndpoint": self.aoai_endpoint,
            "aoaiApiKey": "***" if self.aoai_api_key else "",
            "aoaiApiVersion": self.aoai_api_version,
            "plannerDeployment": self.planner_deployment,
            "answerDeployment": self.answer_deployment,
            "mockSearch": self.mock_search,
            "previewKnowledgeBase": self.preview_knowledge_base,
            "previewOutputMode": self.preview_output_mode,
            "previewReasoningEffort": self.preview_reasoning_effort,
            "serviceQueryMode": self.service_query_mode,
            "serviceFilter": self.service_filter,
            "previewQueryHints": self.preview_query_hints,
            "expectedExcludedPublishers": list(self.expected_excluded_publishers),
            "warnings": list(self.warnings),
        }


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def build_config(payload: dict[str, Any] | None) -> AppConfig:
    """Validate a browser-supplied configuration object."""
    payload = payload or {}
    warnings: list[str] = []

    mock = _truthy(payload.get("mockSearch", os.getenv("MOCK_SEARCH", "false")))

    auth_mode = (payload.get("authMode") or AUTH_MANAGED_IDENTITY).strip()
    if auth_mode not in AUTH_MODES:
        raise ConfigError(f"authMode must be one of {', '.join(AUTH_MODES)}.")

    search_api_key = (payload.get("searchApiKey") or "").strip()
    if auth_mode == AUTH_API_KEY and not search_api_key and not mock:
        raise ConfigError("An API key is required when authMode is apiKey.")
    if auth_mode == AUTH_MANAGED_IDENTITY:
        search_api_key = ""
    if search_api_key and len(search_api_key) >= ADMIN_KEY_HINT_LENGTH:
        warnings.append(
            "The Search key looks like an admin key. Retrieval only needs a query key — "
            "use the least-privileged key available."
        )

    # Validate any supplied endpoint even in mock mode. Mock only relaxes the
    # *requirement* for an endpoint, never the allow-list, so an unvalidated host
    # can never be stored and later reused by a non-mock code path.
    raw_search_endpoint = (payload.get("searchEndpoint") or "").strip()
    if raw_search_endpoint:
        search_endpoint = validate_endpoint(
            raw_search_endpoint, SEARCH_HOST_SUFFIXES, "Azure AI Search"
        )
    elif mock:
        search_endpoint = "https://mock.search.windows.net"
    else:
        raise ConfigError("Azure AI Search endpoint is required.")

    aoai_endpoint_raw = (payload.get("aoaiEndpoint") or "").strip()
    aoai_endpoint = (
        validate_endpoint(aoai_endpoint_raw, AOAI_HOST_SUFFIXES, "Azure OpenAI")
        if aoai_endpoint_raw
        else ""
    )
    aoai_api_key = (payload.get("aoaiApiKey") or "").strip()
    if auth_mode == AUTH_MANAGED_IDENTITY:
        aoai_api_key = ""

    aoai_api_version = (payload.get("aoaiApiVersion") or DEFAULT_AOAI_API_VERSION).strip()
    if not API_VERSION.match(aoai_api_version):
        raise ConfigError(f"Azure OpenAI api-version '{aoai_api_version}' is not valid.")

    planner_mode = (payload.get("plannerMode") or "auto").strip()
    if planner_mode not in ("auto", "llm", "rule"):
        raise ConfigError("plannerMode must be auto, llm, or rule.")

    planner_deployment = _name(
        payload.get("plannerDeployment"), "Planner deployment", DEPLOYMENT_NAME, required=False
    )
    answer_deployment = _name(
        payload.get("answerDeployment"), "Answer deployment", DEPLOYMENT_NAME, required=False
    )
    if planner_mode == "llm" and not (aoai_endpoint and (planner_deployment or answer_deployment)):
        raise ConfigError(
            "plannerMode 'llm' requires an Azure OpenAI endpoint and a deployment name."
        )

    preview_output_mode = (payload.get("previewOutputMode") or "answerSynthesis").strip()
    if preview_output_mode not in ("answerSynthesis", "extractiveData"):
        raise ConfigError("previewOutputMode must be answerSynthesis or extractiveData.")

    preview_effort = (payload.get("previewReasoningEffort") or "medium").strip()
    if preview_effort not in ("low", "medium"):
        # 'minimal' exists in the API but the service rejects it with messages input.
        raise ConfigError(
            "previewReasoningEffort must be low or medium. The service rejects "
            "'minimal' when the request uses messages input."
        )

    service_filter = payload.get("serviceFilter", "")
    if not isinstance(service_filter, str) or len(service_filter) > 4000:
        raise ConfigError("serviceFilter must be a string up to 4000 characters.")

    service_query_mode = payload.get("serviceQueryMode", "direct")
    if service_query_mode not in ("direct", "raw"):
        raise ConfigError("serviceQueryMode must be direct or raw.")

    config = AppConfig(
        search_endpoint=search_endpoint,
        knowledge_base=_name(payload.get("knowledgeBase"), "Knowledge base", OBJECT_NAME),
        knowledge_source=_name(payload.get("knowledgeSource"), "Knowledge source", OBJECT_NAME),
        auth_mode=auth_mode,
        search_api_key=search_api_key,
        filter_field=_name(
            payload.get("filterField") or "publisher", "Filter field", FIELD_NAME
        ),
        min_results=_bounded_int(payload.get("minResults"), "minResults", 3, 0, 50),
        max_runtime_seconds=_bounded_int(
            payload.get("maxRuntimeSeconds"), "maxRuntimeSeconds", 30, 1, 300
        ),
        max_output_tokens=_bounded_int(
            # The service rejects values at or below 5000 with
            # "Configuration max output size must be greater than 5000".
            payload.get("maxOutputTokens"), "maxOutputTokens", 6000, 5001, 200000
        ),
        planner_mode=planner_mode,
        aoai_endpoint=aoai_endpoint,
        aoai_api_key=aoai_api_key,
        aoai_api_version=aoai_api_version,
        planner_deployment=planner_deployment,
        answer_deployment=answer_deployment,
        mock_search=mock,
        preview_knowledge_base=_name(
            payload.get("previewKnowledgeBase"), "Service-side knowledge base", OBJECT_NAME, required=False
        ),
        preview_output_mode=preview_output_mode,
        preview_reasoning_effort=preview_effort,
        service_query_mode=service_query_mode,
        service_filter=service_filter.strip(),
        preview_query_hints=_query_hints(payload.get("previewQueryHints")),
        expected_excluded_publishers=_expected_publishers(
            payload.get("expectedExcludedPublishers", [])
        ),
        warnings=tuple(warnings),
    )
    return config


def config_from_env() -> dict[str, Any]:
    """Seed values for the UI, so a deployed instance can ship preconfigured."""
    return {
        "searchEndpoint": os.getenv("SEARCH_ENDPOINT", ""),
        "knowledgeBase": os.getenv("KNOWLEDGE_BASE_NAME", ""),
        "knowledgeSource": os.getenv("KNOWLEDGE_SOURCE_NAME", ""),
        "authMode": os.getenv("AUTH_MODE", AUTH_MANAGED_IDENTITY),
        "filterField": os.getenv("FILTER_FIELD", "publisher"),
        "minResults": int(os.getenv("MIN_RESULTS", "3")),
        "maxRuntimeSeconds": int(os.getenv("MAX_RUNTIME_SECONDS", "30")),
        "maxOutputTokens": int(os.getenv("MAX_OUTPUT_TOKENS", "6000")),
        "plannerMode": os.getenv("QUERY_PLANNER", "auto"),
        "aoaiEndpoint": os.getenv("AZURE_OPENAI_ENDPOINT", ""),
        "aoaiApiVersion": os.getenv("AZURE_OPENAI_API_VERSION", DEFAULT_AOAI_API_VERSION),
        "plannerDeployment": os.getenv("AZURE_OPENAI_PLANNER_DEPLOYMENT", ""),
        "answerDeployment": os.getenv("AZURE_OPENAI_DEPLOYMENT", ""),
        "mockSearch": _truthy(os.getenv("MOCK_SEARCH", "false")),
        "previewKnowledgeBase": os.getenv("PREVIEW_KNOWLEDGE_BASE_NAME", ""),
        "previewOutputMode": os.getenv("PREVIEW_OUTPUT_MODE", "answerSynthesis"),
        "previewReasoningEffort": os.getenv("PREVIEW_REASONING_EFFORT", "medium"),
        "serviceQueryMode": "direct",
        "serviceFilter": "",
        "previewQueryHints": None,
        "expectedExcludedPublishers": [],
    }
