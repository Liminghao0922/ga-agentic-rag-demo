# Agentic RAG Debug Console

A side-by-side debugging tool for agentic retrieval on Azure AI Search. It runs
the same question through **two implementation modes** and shows exactly
where they diverge: query planning, retrieval, results, model cost, and answer.

![Debug console](docs/images/console.png)

## The two modes

| Mode | API version | Query planning | Filter | Answer |
| --- | --- | --- | --- | --- |
| **Search GA API + Application** | `2026-04-01` | Application | Application | Application |
| **Search Preview API Only** | `2026-05-01-preview` | Service (`messages`) | none | Service (`answerSynthesis`) |

**Preview API Only runs the service defaults.** The question is sent as-is and no
application filter is injected — that is the point: it shows what Azure AI Search
does on its own.

The two modes sit on opposite sides of the same decision: whether query planning
and answer generation happen in your application or inside the search service.

## What the comparison surfaces

Measured against the bundled sample data with `Contoso以外のAI情報を集めて`:

| | GA + Application | Preview Only |
| --- | --- | --- |
| Queries issued | `AI情報` (1) | 5 service-generated |
| OData filter | `publisher ne 'Contoso'` | none |
| Contoso in results | **0** | **4** |
| Model tokens inside Search | 0 | ~5,500 + ~7,400 reasoning |

**Service-side query planning does not convert a natural-language exclusion into
a filter.** It writes search queries, and the exclusion phrasing is lost. The
generated queries also reach for entities absent from the corpus (`OpenAI`,
`Google DeepMind`, `Microsoft`), because the planner works from the question
alone rather than from the indexed content.

Exclusion is only reliable when the application derives it and expresses it as a
metadata filter — in **either** API version.

## Measured preview behavior

These were found by running against a live service; they are not in the docs.

**`intents` alone does not skip service-side planning.** The reasoning effort
decides:

| `retrievalReasoningEffort` | Planning tokens | Queries actually executed |
| --- | --- | --- |
| `minimal` | 0 | exactly the 1 intent supplied |
| `low` | ~900 | 3, rewritten by the service |
| `medium` | ~3,300 | 5, rewritten by the service |

This is why a "preview endpoint + application planning" hybrid was dropped from
the console: at anything above `minimal` the service silently replaces the
intents the application sent, so the mode does not mean what its name implies.

**Other quirks:**

- `minimal` is rejected with `messages` input: *"Messages input not supported when
  'minimal' reasoning effort is requested. Use intents input instead."*
- The preview API reports `elapsedMs: 0` for every `searchIndex` activity; GA
  returns real values. Per-search latency is not measurable on preview.
- Preview behavior is **not deterministic**. Retrieval itself is: a plain semantic
  search and a GA `retrieve` with fixed intents each returned identical documents
  in identical order across 4 runs. The variance comes entirely from the LLM
  planner, which produced 2, 5, 10, and 0 queries across four runs of the same
  question. Prompt instructions reduce this substantially (see below).
- `maxOutputSizeInTokens` must be **greater than 5000**, in both versions.
- GPT-5 and later reject an explicit `temperature`; the client retries without it.

## Token accounting

Both sides of a comparison are metered, so the cost figures are symmetric:

- **Inside Search** — from the retrieve response's `activity` array
  (`modelQueryPlanning`, `agenticReasoning`, `modelAnswerSynthesis`).
- **In the application** — from the `usage` object on every Azure OpenAI chat
  completion the app makes for query planning and answer generation, broken out
  per call.

Reasoning tokens are billed, so they are included in the Search subtotal and also
shown on their own line. (`parse_activity`'s raw total omits them.)

Measured on the sample data for `Contoso以外のAI情報を集めて`:

| | GA + Application (LLM planner) | Preview API Only |
| --- | --- | --- |
| Inside Search | 0 | 12,868 |
| In the application | 2,871 (2 calls) | 0 |
| **Total** | **2,871** | **12,868** |

The service-side mode cost roughly 4.5× more here, dominated by ~7,400 reasoning
tokens. Numbers vary between runs because preview behavior is non-deterministic.

## Tuning the service's prompts

The preview knowledge base exposes two prompt fields, editable from the
**Preview API** tab:

| Field | Steers |
| --- | --- |
| `retrievalInstructions` | the service's query planner |
| `answerInstructions` | answer synthesis |

These are **knowledge base properties, not request parameters**, so applying them
edits a shared object that every caller sees until cleared. The console therefore
makes it an explicit action (*Load* / *Apply* / *Clear*) rather than something that
happens silently per run, and records the active instructions in every preview
trace so an exported comparison stays reproducible. Writing them needs
`Search Service Contributor`.

### What they actually do — measured

**They reduce run-to-run variance.** Same question, 4 runs per strategy:

| Instructions | Result counts | Distinct doc sets | Excluded content returned |
| --- | --- | --- | --- |
| none | 14, 10, 16, 14 | 4 of 4 | 2, 3, 4, 3 |
| corpus scoping | 16, 16, 16, 16 | 2 of 4 | 4, 0, 0, 0 |
| deterministic recipe | 16, 16, 16, 16 | **1 of 4** | **0, 0, 0, 0** |

Constraining the output space — naming the corpus, fixing the query count, and
dictating the query format — made all four runs return the same documents. Both
presets are available in the UI.

The "deterministic recipe" preset works because it removes the planner's freedom:

```
Step 1: determine which publishers the user wants, excluding any named as unwanted.
Step 2: generate exactly one query per remaining publisher, formatted verbatim as
        '<PublisherName> AI' with no extra words, no years, and no other terms.
Step 3: issue those queries in alphabetical order of the publisher names.
Never generate any other query. Never ask a clarifying question.
```

Observed queries then became `AdventureWorks AI`, `Fabrikam AI`, `Northwind AI`,
`WideWorldImporters AI` — reproducible across runs.

**But it is not a guarantee.** One run still worded the queries differently, and the
model cannot be pinned to `temperature: 0` (GPT-5 and later reject it). This is
"much more stable", not "stable". Only a metadata filter is deterministic.

### Without instructions, the planner invents off-corpus queries

With no instructions the planner reached for `OpenAI`, `Google DeepMind`,
`Anthropic`, and `NVIDIA` — none of which exist in the indexed corpus. One run
returned zero references because the model asked a clarifying question instead of
searching.

## Running locally

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt

# Point at your own resources (this file is gitignored)
Copy-Item run-local.settings.example.json run-local.settings.json
# edit it, then:
.\run-local.ps1
```

`run-local.ps1` seeds the UI, checks your `az login` session, and refuses ports
browsers block as unsafe. Resource names come from `run-local.settings.json`, an
explicit parameter, or `-Mock` — nothing environment-specific is committed.

```powershell
.\run-local.ps1 -Planner auto           # use the LLM planner
.\run-local.ps1 -Port 5065              # different port
.\run-local.ps1 -Mock                   # offline, GA mode only
```

## Quick start (no Azure resources)
Mock mode covers the GA mode only — the preview modes need a real service.
Select **Search GA API + Application** on both sides when comparing offline.

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python data\generate_data.py

$env:MOCK_SEARCH="true"
$env:KNOWLEDGE_BASE_NAME="ga-agentic-rag-kb"
$env:KNOWLEDGE_SOURCE_NAME="ga-agentic-rag-source"
.\.venv\Scripts\python -m src.web  # http://127.0.0.1:5000
```

Mock mode answers retrieval from `data/docs` with the same response shape as the
real API. Ranking quality is **not** comparable — it uses keyword overlap, not the
semantic reranker.

## Debugging features

| Feature | What it answers |
| --- | --- |
| **Mode selectors** | How does responsibility placement change the outcome? |
| **Read index schema** | Which fields are actually filterable? Turns the filter field into a dropdown. |
| **Reference diff** | Which documents appear on only one side? |
| **Model cost panel** | What does each split of responsibility actually cost, in Search and in the app? |
| **Test retrieval / Test Azure OpenAI** | Is this a connectivity, permission, or naming problem? |
| **Export comparison JSON** | Share a reproducible case. |

Failures are translated into actionable diagnostics rather than raw HTTP errors —
401 vs 403 vs 404 each get a specific explanation, including which RBAC role is
missing.

## Configuration

All configuration lives in the browser, not on the server:

- Non-secret settings → `localStorage`
- Keys → `sessionStorage` (cleared when the tab closes)
- The server is stateless and stores nothing

Environment variables only **seed** the panel. See [DEPLOY.md](docs/DEPLOY.md).

### Credentials

**Managed identity is the default.** Deployed to Container Apps, no keys are
entered anywhere. API-key mode exists for local debugging.

| Capability | Role | Held by |
| --- | --- | --- |
| Retrieve from a knowledge base | `Search Index Data Reader` | app identity |
| Read the index schema (optional) | `Search Service Contributor` | app identity |
| Application-side LLM calls | `Cognitive Services OpenAI User` | app identity |
| **Preview knowledge base LLM calls** | `Cognitive Services User` | **search service identity** |

The last row is easy to miss: a preview knowledge base calls the model from
*inside* Azure AI Search, so the search service needs its own access.

### Endpoint allow-list

Since endpoints are typed into a web page, the server validates them against an
allow-list (`*.search.windows.net`, `*.openai.azure.com`,
`*.cognitiveservices.azure.com`) before any outbound call. Without this the
container would be an open forwarder. Extend via `EXTRA_ALLOWED_HOST_SUFFIXES`.

## Provisioning Azure resources

`setup/provision.py` creates the index, ingests the sample documents, creates the
knowledge source and both knowledge bases, then verifies exclusion filtering:

```powershell
$key = az search admin-key show --service-name <svc> --resource-group <rg> --query primaryKey -o tsv

py setup\provision.py --endpoint https://<svc>.search.windows.net --api-key $key `
    --mode indexer --storage-account <storage> --subscription <sub> --resource-group <rg> `
    --preview-model-endpoint https://<aoai>.openai.azure.com `
    --preview-model-deployment gpt-5-mini --preview-model-name gpt-5-mini
```

Use `--mode push` to skip Blob storage entirely. Omit the `--preview-*` flags to
create only the GA knowledge base. See [SETUP.md](docs/SETUP.md) for the manual steps.

## Sample data

`data/generate_data.py` writes 20 JSON documents to `data/docs` — 4 per publisher
(`Contoso`, `Fabrikam`, `Northwind`, `AdventureWorks`, `WideWorldImporters`), half
Japanese and half English, across five AI categories. One JSON file becomes one
blob and one search document, which keeps `publisher` a genuine filterable field
rather than text buried in the body.

Publisher names are single words on purpose, so `Contoso以外のAI情報` produces an
exclusion value matching the indexed value exactly. In production, map extracted
names to canonical values with an alias table before building the filter.

## Files

| File | Purpose |
| --- | --- |
| `src/web.py`, `src/templates/` | Stateless Flask API + UI |
| `src/modes.py` | The two modes, normalized into one trace shape |
| `src/config.py` | Config validation, endpoint allow-list, secret redaction |
| `src/clients.py` | Search/OpenAI calls, managed identity, introspection, diagnostics |
| `src/preview_client.py` | Preview retrieval and activity parsing |
| `src/app.py` | GA pipeline orchestration |
| `src/query_planner.py` | Rule-based and LLM query planners |
| `src/mock_search.py` | Offline stand-in for the retrieve API |
| `src/verify_setup.py` | Live setup verification |
| `tests/` | Offline unit tests |
| `docs/` | Setup/deployment guides and screenshots |
| `data/`, `setup/` | Sample dataset and Azure resource definitions |
| `deploy/` | Bicep + deployment script for Container Apps |

## Application-side query planning

`src/query_planner.py` provides two planners, selected with `QUERY_PLANNER` or the UI:

| Mode | Behavior |
| --- | --- |
| `rule` | Regex only. No LLM cost, no network call, fully deterministic. |
| `llm` | Azure OpenAI extracts topic/exclusions/time/sources/intents as JSON. Errors propagate. |
| `auto` | Tries the LLM, falls back to the regex planner on any failure. |

The LLM produces **structured plan data only** — it never writes the OData filter.
Every field is validated (type checks, length caps, max 3 intents, max 5
exclusions) and the application builds the filter itself with quote escaping and a
field-name allow-list.

## Other docs

- [SETUP.md](docs/SETUP.md) — create the index, indexer, and knowledge bases
- [DEPLOY.md](docs/DEPLOY.md) — Container Apps deployment, RBAC, and required hardening

Run Python entry points as modules from the repository root (`py -m src.web`,
`py -m src.app`, or `py -m src.verify_setup`). Keep `.env` and
`run-local.settings.json` at the root.

Local settings, `.env`, Azure deployment records (`.azure/`, `.copilot-azure/`),
private Bicep parameters, credentials, virtual environments, caches, logs and
build outputs are gitignored. Keep example settings and the synthetic sample
corpus under version control; do not add real customer documents to `data/docs`.

## Tests

```powershell
py -m unittest discover -s tests -p "test_*.py"
```

No Azure calls: the LLM planner uses an injected fake chat client, retrieval runs
against the mock backend, and preview activity parsing is tested against a
recorded real response shape.
