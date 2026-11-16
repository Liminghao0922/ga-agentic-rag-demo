# Deploying the Debug Console to Azure Container Apps

Run the commands below from the repository root, not from `docs`.
The examples use PowerShell 7 and Azure CLI.

The console is a **stateless** app: every request carries its own configuration
and nothing is persisted server-side. That is what makes it safe to scale and
keeps the container from becoming a credential store.

## Security model

Three properties hold this design together. Do not skip the third.

**1. Managed identity first.** The deployed app uses a user-assigned managed
identity, so no keys are entered in the browser at all. API-key mode still exists
for local debugging; those keys live in `sessionStorage` for the tab's lifetime
and never reach the server's disk or logs.

**2. Endpoint allow-list.** Because endpoints are typed into a web page, the
server would otherwise be an open forwarder for anyone who can reach it. Only
`*.search.windows.net`, `*.openai.azure.com`, and `*.cognitiveservices.azure.com`
are accepted. Extend with `EXTRA_ALLOWED_HOST_SUFFIXES` for sovereign clouds.

**3. You must enable Entra authentication.** `deploy.ps1` creates the app with
**public, unauthenticated ingress**. Run `deploy/setup-auth.ps1` to require
sign-in and restrict access to explicitly assigned users. Until you do, anyone
with the URL can drive queries through your managed identity. Treat this as a
required step, not an optional hardening pass.

## Required Azure roles

Querying and reading object definitions need **different, non-overlapping** roles
in Azure AI Search:

| Capability | Role | Required? |
| --- | --- | --- |
| Retrieve from the knowledge base | `Search Index Data Reader` | **Yes** |
| Read the index schema (filterable-field dropdown) | `Search Service Contributor` | No |
| Call Azure OpenAI | `Cognitive Services OpenAI User` | Only for LLM planning/answers |

`Search Service Contributor` can also read admin keys, so `deploy.ps1` does
**not** grant it unless you pass `-GrantSchemaIntrospection`. Without it,
retrieval works normally and only schema introspection returns 403 — the UI
falls back to a free-text filter field and says why.

Role-based access must also be enabled on the search service itself:

```powershell
az search service update --name <search-service> --resource-group <rg> --auth-options aadOrApiKey
```

## Deploy

### Create everything from scratch

`deploy/deploy-new.ps1` also creates Search Basic with semantic search, an Azure
OpenAI model deployment, private Blob data, and a Basic registry. It uploads the
sample corpus, provisions both knowledge bases, enables Entra sign-in and grants
the deploying user access. Use a new app name to avoid reusing an old Entra
registration. Verify the model version/SKU and regional quota first.

```powershell
.\deploy\deploy-new.ps1 `
    -Subscription <subscription-id> `
    -ResourceGroup <new-resource-group> `
    -AppName <new-app-name> `
    -Location japaneast `
    -ModelName <supported-model> `
    -ModelVersion <supported-version> `
    -IngressAllowedIp <your-public-ip/32>
```

The temporary ingress IP restriction is removed only after Entra protection is
verified. If `-IngressAllowedIp` is omitted, it uses the non-routable documentation
address `192.0.2.1/32` to block public clients during setup; revision probes still
verify container health. Backend service credentials are not written to files.
Blob access and model calls use managed identities; setup uses a Search admin key
in memory.
The script requires the root `.venv` with `requirements.txt` installed and
permission to create resources, role assignments and app registrations.
If backend provisioning succeeded but a later step failed, `-SkipBackend` reuses
that successful deployment's outputs when retrying the same app name.
`-SkipAppDeployment` also skips the completed image/app phase. When subscription
policy disables public Blob access, use `-IngestionMode push` to ingest the same
20 documents directly into Search without relaxing storage network controls.
In that mode the storage account is created but no Blob data source/indexer is used.

### Use existing Search and model resources

```powershell
.\deploy\deploy.ps1 `
    -ResourceGroup rg-rag-console `
    -Location japaneast `
    -SearchServiceName my-search-service `
    -SearchResourceGroup rg-search `
    -KnowledgeBase ga-agentic-rag-kb `
    -KnowledgeSource ga-agentic-rag-source `
    -OpenAiAccountName my-openai `
    -OpenAiResourceGroup rg-openai `
    -OpenAiEndpoint https://my-openai.openai.azure.com `
    -AnswerDeployment gpt-4o `
    -PlannerDeployment gpt-4o-mini
```

The script creates the resource group and registry, builds the image with
`az acr build` (**no local Docker required**), deploys `main.bicep`, and grants
RBAC. Role propagation can take a few minutes; a 403 immediately after deployment
usually resolves on retry.

To try the deployment before any Search resources exist, add `-MockSearch` and
omit the search parameters. The image bundles the sample dataset.

## Lock down the ingress

Use the authentication script before sharing the URL. It configures the callback,
creates a client secret, enables sign-in, and requires explicit user assignment:

```powershell
.\deploy\setup-auth.ps1 -ResourceGroup rg-rag-console -GrantCurrentUser
```

Creating the app registration requires directory permissions. If you cannot
create one, restrict access another way — Container Apps ingress IP restrictions
or an internal-only environment — before sharing the URL.

## What the Bicep creates

| Resource | Purpose |
| --- | --- |
| User-assigned managed identity | Image pull **and** data-plane access |
| Role assignment (`AcrPull`) | Lets the identity pull its own image |
| Log Analytics workspace | Container Apps logs |
| Managed environment | Container Apps environment |
| Container App | 0.5 vCPU / 1 GiB, ingress on 8000, liveness + readiness on `/api/health` |

A *user-assigned* identity is used deliberately: a system-assigned identity does
not exist until the app is created, so it cannot authorize the pull of the image
that creates it.

`AZURE_CLIENT_ID` is set to the identity's client ID so `DefaultAzureCredential`
selects the right identity inside the container.

## Environment variables

These only **seed the UI**; users can override everything in the browser except
the allow-list.

| Variable | Purpose |
| --- | --- |
| `AUTH_MODE` | `managedIdentity` (default in the deployed app) or `apiKey` |
| `SEARCH_ENDPOINT`, `KNOWLEDGE_BASE_NAME`, `KNOWLEDGE_SOURCE_NAME` | Connection defaults |
| `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_PLANNER_DEPLOYMENT` | Model defaults |
| `FILTER_FIELD`, `MIN_RESULTS`, `MAX_RUNTIME_SECONDS`, `MAX_OUTPUT_TOKENS` | Retrieval defaults |
| `QUERY_PLANNER` | `auto`, `llm`, or `rule` |
| `MOCK_SEARCH` | Serve from the bundled sample data |
| `EXTRA_ALLOWED_HOST_SUFFIXES` | Comma-separated extra endpoint suffixes |

## Local container run

```powershell
docker build -t agentic-rag-console .
docker run --rm -p 8000:8000 -e MOCK_SEARCH=true `
    -e KNOWLEDGE_BASE_NAME=kb -e KNOWLEDGE_SOURCE_NAME=ks agentic-rag-console
```

For managed-identity mode locally, run `py -m src.web` after `az login` instead;
`DefaultAzureCredential` then picks up your Azure CLI session.

## Restricting access to specific people

`deploy.ps1` leaves ingress **public and unauthenticated**. `deploy/setup-auth.ps1`
locks it down and manages who can get in:

```powershell
# One-time: require Entra sign-in, and require explicit assignment
.\deploy\setup-auth.ps1 -ResourceGroup rg-rag-console -GrantCurrentUser

# Invite a customer as a B2B guest and grant them access
.\deploy\setup-auth.ps1 -ResourceGroup rg-rag-console -SkipAuthSetup `
    -InviteEmail customer@contoso.com

# Revoke access later
.\deploy\setup-auth.ps1 -ResourceGroup rg-rag-console -SkipAuthSetup `
    -RevokeEmail customer@contoso.com
```

The script verifies that `/`, `/api/bootstrap`, and `/api/compare` all reject
anonymous requests, and fails loudly if any of them do not.

Pass `-GrantCurrentUser` to assign the deploying user. The script appends a new
auth secret instead of deleting other credentials on an existing registration.

### Why "assignment required" matters

A single-tenant app registration is **not** by itself a restriction: Entra issues
tokens to any member of the tenant, so everyone in your directory could sign in.
`setup-auth.ps1` sets `appRoleAssignmentRequired` on the service principal, which
narrows access to explicitly assigned users.

A **multi-tenant** registration is wider still — any user in any tenant can
authenticate, and there is no invitation step at all. Use single-tenant plus B2B
guest invitations instead when the goal is "let this specific customer in".

Global Administrators bypass the assignment requirement by design.

### Before sharing the URL

Anyone who can sign in can:

- see every document in the knowledge base,
- spend Azure OpenAI tokens (roughly 17k per comparison, unmetered),
- and **change prompt instructions on the shared knowledge base** — applying or
  clearing them changes what every other user sees, including mid-demo.

The endpoint allow-list still applies, and the managed identity only holds RBAC on
your own search service, so a signed-in user cannot reach other resources through
the tool.

## Known service constraints

Both of these were found by running against a live service, not from the docs:

**`maxOutputSizeInTokens` must be greater than 5000.** Smaller values are rejected
with `Configuration max output size must be greater than 5000`. The console
enforces a floor of 5001.

**GPT-5 and later reject an explicit `temperature`.** These models accept only the
default value and return
`Unsupported value: 'temperature' does not support 0 with this model`. The chat
client sends `temperature: 0` first and transparently retries without it, so both
model generations work with no configuration change.

## Known Azure CLI quirk

`deploy.ps1` builds with `az acr build --no-logs` and then polls the run status.
This is required, not cosmetic: the CLI's log streamer writes build output through
`colorama` using a hardcoded cp1252 encoder, and it crashes with
`UnicodeEncodeError` on the non-ASCII characters pip prints in its progress bars.
The build itself succeeds server-side, so streaming logs would report a false
failure — and, if exit codes are not checked, silently deploy a stale or missing
image. Changing the console code page does not help, because the encoder lives
inside the CLI's own bundled Python.

To read build logs manually:

```powershell
az acr task logs --registry <acr-name> --run-id <run-id>
```

## Cleanup

```powershell
az group delete --name rg-rag-console --yes --no-wait
```

Role assignments on Search and Azure OpenAI live outside this resource group and
must be removed separately:

```powershell
az role assignment delete --assignee <principalId> --scope <searchServiceId>
az role assignment delete --assignee <principalId> --scope <openAiAccountId>
```
