# Setup

End-to-end setup for the application-side baseline: sample data in Blob Storage,
an Azure AI Search index, and a model-free knowledge base queried with API
version `2026-04-01`. For the **2026-10-01 GA vs 2026-11-01-preview service**
comparison, also create the model-backed KB described in the
[README comparison guide](../README.md#comparison-modes). Both service versions
reuse that KB and the same index/source; no Preview-specific reindexing is needed
for request-time query hints.

All commands are PowerShell and run from the repository root, not from `docs`.

## 0. Prerequisites

Want to see the pipeline before provisioning anything? Skip to
[Appendix: run without Azure](#appendix-run-without-azure).

- Azure CLI (`az login` completed).
- Python 3.10 or later.
- An Azure AI Search service on **Basic tier or higher**. The Free tier does not
  support agentic retrieval, and the semantic ranker must be enabled on the service.
- An Azure Storage account you can create blobs in.
- Optional: an Azure OpenAI chat deployment, used only for the LLM query planner
  and final answer generation.

## 1. Generate the sample data

```powershell
cd C:\src\ga-agentic-rag-demo
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python data\generate_data.py
```

This writes 20 JSON files to `data\docs`, one document per file:

| Field | Purpose |
| --- | --- |
| `id` | Document key (`doc-001` … `doc-020`). |
| `title`, `content` | Searchable text, mixed Japanese and English. |
| `publisher` | **Filterable exclusion field** — `Contoso`, `Fabrikam`, `Northwind`, `AdventureWorks`, `WideWorldImporters`. |
| `category` | `generative-ai`, `ai-governance`, `ai-infrastructure`, `ai-security`, `ai-industry`. |
| `language` | `ja` or `en`. |
| `published_date` | Filterable and sortable date. |
| `url` | Citation target. |

Publisher names are deliberately single words so that a request like
`Contoso以外のAI情報を集めて` yields an exclusion value that matches the indexed
`publisher` value exactly. In a real deployment, map extracted names to canonical
values with an alias table before building the filter.

## 2. Upload the data to Blob Storage

Pick a globally unique storage account name.

```powershell
$rg = "rg-ga-agentic-rag"
$location = "japaneast"
$storage = "stgaagenticrag$(Get-Random -Maximum 9999)"
$container = "ga-agentic-rag-data"

az group create --name $rg --location $location
az storage account create --name $storage --resource-group $rg --location $location --sku Standard_LRS
$conn = az storage account show-connection-string --name $storage --resource-group $rg --query connectionString -o tsv
az storage container create --name $container --connection-string $conn
az storage blob upload-batch --destination $container --source "data\docs" --connection-string $conn
```

## 3. Set your Search service variables

```powershell
$searchEndpoint = "https://YOUR-SERVICE.search.windows.net"
$searchKey = "YOUR-SEARCH-ADMIN-KEY"
$apiVersion = "2026-04-01"
$headers = @{ "api-key" = $searchKey; "Content-Type" = "application/json" }
```

An **admin key** is required for steps 4–6. The demo application itself only
needs a query key.

## 4. Create the index

```powershell
Invoke-RestMethod -Method Post `
  -Uri "$searchEndpoint/indexes?api-version=$apiVersion" `
  -Headers $headers `
  -InFile "setup\index.json" | Out-Null
```

The index defines `publisher` as `filterable`, and a semantic configuration named
`default-semantic-config`. Agentic retrieval requires a semantic configuration.

## 5. Create the data source and indexer

Inject the connection string into a local copy so the template stays free of secrets.

```powershell
(Get-Content "setup\datasource.json" -Raw).Replace("REPLACE_WITH_STORAGE_CONNECTION_STRING", $conn) |
  Set-Content "setup\datasource.local.json" -Encoding utf8

Invoke-RestMethod -Method Post `
  -Uri "$searchEndpoint/datasources?api-version=$apiVersion" `
  -Headers $headers `
  -InFile "setup\datasource.local.json" | Out-Null

Invoke-RestMethod -Method Post `
  -Uri "$searchEndpoint/indexers?api-version=$apiVersion" `
  -Headers $headers `
  -InFile "setup\indexer.json" | Out-Null
```

The indexer uses `"parsingMode": "json"`, so each blob becomes one search document
and each JSON property maps to the index field of the same name.

Check that all 20 documents landed:

```powershell
$status = Invoke-RestMethod -Method Get `
  -Uri "$searchEndpoint/indexers('ga-agentic-rag-indexer')/status?api-version=$apiVersion" `
  -Headers $headers
$status.lastResult.status
$status.lastResult.itemsProcessed
$status.lastResult.errors
```

Expect `success` and `20`. Re-run the indexer after changing data with:

```powershell
Invoke-RestMethod -Method Post `
  -Uri "$searchEndpoint/indexers('ga-agentic-rag-indexer')/run?api-version=$apiVersion" `
  -Headers $headers
```

`setup\datasource.local.json` contains an account key. It is covered by
`.gitignore` — do not commit it.

## 6. Create the knowledge source and knowledge base

These two calls use `PUT` and require the `Prefer` header.

```powershell
$putHeaders = $headers + @{ "Prefer" = "return=representation" }

Invoke-RestMethod -Method Put `
  -Uri "$searchEndpoint/knowledgesources('ga-agentic-rag-source')?api-version=$apiVersion" `
  -Headers $putHeaders `
  -InFile "setup\knowledge-source.json" | Out-Null

Invoke-RestMethod -Method Put `
  -Uri "$searchEndpoint/knowledgebases('ga-agentic-rag-kb')?api-version=$apiVersion" `
  -Headers $putHeaders `
  -InFile "setup\knowledge-base.json" | Out-Null
```

`knowledge-base.json` intentionally has **no `models` block**. Service-side query
planning is not used — the application sends explicit `intents`. Keep this
model-free application baseline separate. For service-side planning and answers,
create a separate model-backed knowledge base using the flags documented in
[README](../README.md#provisioning-azure-resources).
Despite their legacy `--preview-*` names, these flags create a KB through
`2026-10-01` that the console queries through either service API version.

## 7. Configure the demo

```powershell
Copy-Item .env.example .env
```

Set at least:

```
SEARCH_ENDPOINT=https://YOUR-SERVICE.search.windows.net
SEARCH_API_KEY=YOUR-SEARCH-QUERY-KEY
KNOWLEDGE_BASE_NAME=ga-agentic-rag-kb
KNOWLEDGE_SOURCE_NAME=ga-agentic-rag-source
FILTER_FIELD=publisher
QUERY_PLANNER=auto
```

Leave the Azure OpenAI values empty to run retrieval only. With `QUERY_PLANNER=auto`,
the planner falls back to the regex parser when Azure OpenAI is not configured.

## 8. Verify

```powershell
.\.venv\Scripts\python -m src.verify_setup
```

This runs one unfiltered retrieval and one with `publisher ne 'Contoso'`, prints the
publisher distribution of both, and fails loudly if any Contoso document survives
the filter.

## 9. Try the demo

```powershell
.\.venv\Scripts\python -m src.app "Contoso以外のAI情報を集めて"
.\.venv\Scripts\python -m src.app "AIガバナンスの取り組みを教えて"
.\.venv\Scripts\python -m src.app "Collect AI infrastructure news excluding Northwind" llm
```

Inspect `queryPlan` in the output to see the extracted topic, exclusions, intents, and
the generated `filter_expression`, then check `steps[*].activity` for the
actual search calls the service executed.

## 10. Open the inspection UI

```powershell
.\.venv\Scripts\python -m src.web
```

Browse to <http://127.0.0.1:5000>. Each run shows the query plan, the exact
`2026-04-01` request bodies, the searches the service executed, the merged
references, and the final answer with its grounding context.

## Appendix: run without Azure

To demo or develop the orchestration logic with no Search service and no Azure
OpenAI deployment:

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python data\generate_data.py

$env:MOCK_SEARCH="true"
$env:KNOWLEDGE_BASE_NAME="ga-agentic-rag-kb"
$env:KNOWLEDGE_SOURCE_NAME="ga-agentic-rag-source"
.\.venv\Scripts\python -m src.web
```

`src\mock_search.py` answers retrieval calls from `data\docs` using the same response
shape as the GA API, so exclusion filters, intent fan-out, result merging, and the
re-search step all behave as they will against the real service. Ranking quality is
not comparable — the mock uses keyword overlap, not the semantic reranker.

Without Azure OpenAI, the planner falls back to the regex parser and the answer
stage shows a clearly labeled extractive fallback rather than a generated answer.
Select GA mode on both sides in the UI; Preview mode requires a real service.

## Cleanup

```powershell
az group delete --name $rg --yes --no-wait

Invoke-RestMethod -Method Delete -Uri "$searchEndpoint/knowledgebases('ga-agentic-rag-kb')?api-version=$apiVersion" -Headers $headers
Invoke-RestMethod -Method Delete -Uri "$searchEndpoint/knowledgesources('ga-agentic-rag-source')?api-version=$apiVersion" -Headers $headers
Invoke-RestMethod -Method Delete -Uri "$searchEndpoint/indexers('ga-agentic-rag-indexer')?api-version=$apiVersion" -Headers $headers
Invoke-RestMethod -Method Delete -Uri "$searchEndpoint/datasources('ga-agentic-rag-datasource')?api-version=$apiVersion" -Headers $headers
Invoke-RestMethod -Method Delete -Uri "$searchEndpoint/indexes('ga-agentic-rag-index')?api-version=$apiVersion" -Headers $headers
```
