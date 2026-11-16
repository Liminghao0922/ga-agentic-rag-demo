"""Agentic RAG Debug Console.

A stateless side-by-side comparison tool for two implementation modes:

    gaApp        Search GA API + Application
    previewOnly  Search Preview API Only

Every request carries its own configuration; nothing is stored server-side, so
replicas scale freely and the container never becomes a credential store.

Endpoints
    GET  /                     UI
    GET  /api/bootstrap        env-seeded defaults and the mode catalog
    GET  /api/health           liveness probe for Container Apps
    POST /api/test-connection  per-resource connectivity and permission check
    POST /api/introspect       knowledge source -> index -> filterable fields
    POST /api/compare          run two modes on one question and diff them
"""

from __future__ import annotations

import os
from typing import Any

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

from .clients import (
    AzureCallError,
    introspect,
    test_openai,
    test_search,
)
from .config import ConfigError, build_config, config_from_env
from .modes import MODES, run_mode
from .preview_client import get_instructions, set_instructions

MAX_INSTRUCTION_CHARS = 4000

SAMPLE_QUERIES = [
    "Contoso以外のAI情報を集めて",
    "AIガバナンスの取り組みを教えて",
    "Collect AI infrastructure news excluding Northwind",
    "RAGの検索精度とAIセキュリティについて教えて",
]

app = Flask(__name__)


def _fail(exc: Exception, status: int = 400):
    if isinstance(exc, ConfigError):
        return jsonify({"error": str(exc), "kind": "config"}), 400
    if isinstance(exc, AzureCallError):
        payload = exc.to_dict()
        payload["kind"] = "azure"
        return jsonify(payload), 502
    if isinstance(exc, ValueError):
        return jsonify({"error": str(exc), "kind": "config"}), 400
    return jsonify({"error": f"{type(exc).__name__}: {exc}", "kind": "unexpected"}), status


@app.get("/")
def index():
    return render_template("index.html", samples=SAMPLE_QUERIES, modes=list(MODES.values()))


@app.get("/api/health")
def health():
    return jsonify({"status": "ok"})


@app.get("/api/bootstrap")
def bootstrap():
    return jsonify(
        {
            "defaults": config_from_env(),
            "samples": SAMPLE_QUERIES,
            "modes": list(MODES.values()),
            "roles": {
                "required": "Search Index Data Reader (retrieval)",
                "optional": "Search Service Contributor (schema introspection only)",
                "preview": "Cognitive Services User on the model resource, held by the SEARCH service identity",
            },
        }
    )


@app.post("/api/test-connection")
def test_connection():
    body = request.get_json(silent=True) or {}
    target = body.get("target", "search")
    try:
        config = build_config(body.get("config"))
        if target == "search":
            return jsonify(test_search(config))
        if target == "openai":
            return jsonify(test_openai(config))
        if target == "introspect":
            return jsonify({"ok": True, **introspect(config)})
        return jsonify({"error": "target must be search, openai, or introspect"}), 400
    except (ConfigError, AzureCallError, ValueError) as exc:
        return _fail(exc)
    except Exception as exc:
        return _fail(exc, 500)


@app.post("/api/introspect")
def api_introspect():
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(introspect(build_config(body.get("config"))))
    except (ConfigError, AzureCallError, ValueError) as exc:
        return _fail(exc)
    except Exception as exc:
        return _fail(exc, 500)


def _describe(keys: list[str], details: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "docKey": key,
            "title": details.get(key, {}).get("title"),
            "publisher": details.get(key, {}).get("publisher"),
        }
        for key in keys
    ]


@app.post("/api/kb-instructions")
def api_kb_instructions():
    """Read or write retrievalInstructions / answerInstructions on the preview KB.

    These are knowledge base properties, not request parameters, so writing them
    mutates a shared object. The UI exposes this as an explicit action rather
    than applying it silently on every run.
    """
    body = request.get_json(silent=True) or {}
    action = body.get("action", "get")
    try:
        config = build_config(body.get("config"))
        if action == "get":
            return jsonify({"ok": True, **get_instructions(config)})
        if action == "set":
            retrieval = (body.get("retrievalInstructions") or "").strip() or None
            answer = (body.get("answerInstructions") or "").strip() or None
            for label, value in (("retrievalInstructions", retrieval), ("answerInstructions", answer)):
                if value and len(value) > MAX_INSTRUCTION_CHARS:
                    return jsonify({
                        "error": f"{label} exceeds {MAX_INSTRUCTION_CHARS} characters.",
                        "kind": "config",
                    }), 400
            result = set_instructions(config, retrieval, answer)
            return jsonify({"ok": True, **result})
        return jsonify({"error": "action must be get or set", "kind": "config"}), 400
    except (ConfigError, AzureCallError, ValueError) as exc:
        return _fail(exc)
    except Exception as exc:
        return _fail(exc, 500)


@app.post("/api/compare")
def api_compare():
    """Run two modes on the same question and diff the outcome."""
    body = request.get_json(silent=True) or {}
    user_query = (body.get("query") or "").strip()
    if not user_query:
        return jsonify({"error": "query is required", "kind": "config"}), 400

    left_mode = body.get("leftMode") or "gaApp"
    right_mode = body.get("rightMode") or "previewOnly"
    try:
        config = build_config(body.get("config"))
        left = run_mode(left_mode, user_query, config, body.get("leftPlanOverride"))
        right = run_mode(right_mode, user_query, config, body.get("rightPlanOverride"))
    except (ConfigError, AzureCallError, ValueError) as exc:
        return _fail(exc)
    except Exception as exc:
        return _fail(exc, 500)

    left_keys = [r.get("docKey") for r in left["references"]]
    right_keys = [r.get("docKey") for r in right["references"]]
    left_set, right_set = set(left_keys), set(right_keys)
    details = {
        r.get("docKey"): (r.get("sourceData") or {})
        for r in left["references"] + right["references"]
    }

    # An exclusion is only meaningful if some side actually derived one.
    exclusions = sorted(
        set(left["planning"].get("exclusions") or [])
        | set(right["planning"].get("exclusions") or [])
    )

    return jsonify(
        {
            "query": user_query,
            "left": left,
            "right": right,
            "config": config.redacted(),
            "diff": {
                "leftCount": len(left_keys),
                "rightCount": len(right_keys),
                "onlyLeft": _describe([k for k in left_keys if k not in right_set], details),
                "onlyRight": _describe([k for k in right_keys if k not in left_set], details),
                "shared": _describe([k for k in left_keys if k in right_set], details),
                "exclusions": exclusions,
                "leakedLeft": [e for e in exclusions if left["publishers"].get(e)],
                "leakedRight": [e for e in exclusions if right["publishers"].get(e)],
            },
        }
    )


def main() -> None:
    load_dotenv()
    port = int(os.getenv("WEB_PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=False)


if __name__ == "__main__":
    main()
