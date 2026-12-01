<#
.SYNOPSIS
    Build and deploy the Agentic RAG Debug Console to Azure Container Apps.

.DESCRIPTION
    1. Creates a resource group and an Azure Container Registry.
    2. Builds the image in ACR (no local Docker required).
    3. Deploys the Container App with a user-assigned managed identity.
    4. Grants that identity least-privilege RBAC on Azure AI Search and Azure OpenAI.

    The console is deployed with PUBLIC ingress. Run step 5 (printed at the end)
    to require Microsoft Entra sign-in before sharing the URL.

.EXAMPLE
    ./deploy.ps1 -ResourceGroup rg-rag-console -SearchServiceName my-search `
        -SearchResourceGroup rg-search -KnowledgeBase kb-1 -KnowledgeSource ks-1
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ResourceGroup,
    [string]$Subscription,
    [string]$Location = 'japaneast',
    [string]$AppName = 'agentic-rag-console',
    [string]$AcrName = "acragenticrag$((Get-Random -Maximum 99999))",
    [string]$ImageTag = 'v1',

    # Azure AI Search target (RBAC is granted only when these are supplied)
    [string]$SearchServiceName,
    [string]$SearchResourceGroup,
    [string]$KnowledgeBase,
    [string]$KnowledgeSource,

    # Preview knowledge base (created with an LLM attached) for GA vs Preview comparison.
    [string]$PreviewKnowledgeBase,
    [ValidateSet('low', 'medium')][string]$PreviewReasoningEffort = 'medium',

    # Grants the role that allows reading index definitions. Optional: it also
    # permits reading admin keys, so it is off by default.
    [switch]$GrantSchemaIntrospection,

    # Azure OpenAI target (optional)
    [string]$OpenAiAccountName,
    [string]$OpenAiResourceGroup,
    [string]$OpenAiEndpoint,
    [string]$AnswerDeployment,
    [string]$PlannerDeployment,

    [switch]$MockSearch,
    [string]$IngressAllowedIp
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

# The Azure CLI streams build logs through colorama, which crashes with
# UnicodeEncodeError on a cp1252 console. Force UTF-8 so a successful build is
# not reported as a failure (and vice versa).
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
} catch { }
$env:PYTHONIOENCODING = 'utf-8'

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

# External commands do not throw on failure, so every az call must be checked
# explicitly. Without this, a failed build silently deploys a missing image.
function Invoke-Az {
    param([Parameter(Mandatory)][string[]]$Arguments, [string]$What)
    & az @Arguments --subscription $Subscription
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed (az exited with $LASTEXITCODE). Command: az $($Arguments -join ' ')"
    }
}

Step "Checking Azure CLI login"
$accountArguments = @('account', 'show', '--output', 'json')
if ($Subscription) { $accountArguments += @('--subscription', $Subscription) }
$accountJson = & az @accountArguments
if ($LASTEXITCODE -ne 0) { throw 'Azure CLI login check failed.' }
$account = $accountJson | ConvertFrom-Json
$Subscription = $account.id
Write-Host "Subscription: $($account.name) ($($account.id))"

Step "Creating resource group '$ResourceGroup'"
Invoke-Az @('group','create','--name',$ResourceGroup,'--location',$Location,'--output','none') -What 'Resource group creation'

Step "Creating container registry '$AcrName'"
Invoke-Az @('acr','create','--name',$AcrName,'--resource-group',$ResourceGroup,
    '--sku','Basic','--location',$Location,'--output','none') -What 'Container registry creation'

Step "Building image in ACR (no local Docker needed)"
$image = "$AcrName.azurecr.io/${AppName}:$ImageTag"

# --no-logs is required, not a preference: the CLI's log streamer writes build
# output through colorama with a hardcoded cp1252 encoder and crashes on the
# non-ASCII characters pip emits in its progress bars. The build itself succeeds
# server-side, so streaming would turn a good build into a false failure.
$runJson = az acr build --registry $AcrName --image "${AppName}:$ImageTag" $root --no-logs --output json --subscription $Subscription
if ($LASTEXITCODE -ne 0) { throw "Queueing the container image build failed (az exited with $LASTEXITCODE)." }
$runId = ($runJson | ConvertFrom-Json).runId
Write-Host "Build run: $runId"

$status = ''
foreach ($attempt in 1..120) {
    $status = Invoke-Az @('acr','task','show-run','--registry',$AcrName,'--run-id',$runId,'--query','status','--output','tsv') -What 'Build status query'
    if ($status -in @('Succeeded', 'Failed', 'Canceled', 'Error', 'Timeout')) { break }
    Start-Sleep -Seconds 5
}
if ($status -ne 'Succeeded') {
    throw "Image build $runId ended with status '$status'. Inspect it with: az acr task logs --registry $AcrName --run-id $runId"
}

# Confirm the image really landed; a crashed log stream must not look like success.
$tagExists = Invoke-Az @('acr','repository','show-tags','--name',$AcrName,'--repository',$AppName,
    '--query',"[?@=='$ImageTag'] | length(@)",'--output','tsv') -What 'Image tag query'
if ($tagExists -ne '1') {
    throw "Image tag '$ImageTag' is not present in $AcrName. Check: az acr task list-runs --registry $AcrName"
}
Write-Host "Image: $image"

$searchEndpoint = if ($SearchServiceName) { "https://$SearchServiceName.search.windows.net" } else { '' }

Step "Deploying Container App"
$deploymentJson = az deployment group create `
    --subscription $Subscription `
    --resource-group $ResourceGroup `
    --template-file (Join-Path $PSScriptRoot 'main.bicep') `
    --parameters `
        appName=$AppName `
        acrName=$AcrName `
        image=$image `
        searchEndpoint=$searchEndpoint `
        knowledgeBaseName=$KnowledgeBase `
        knowledgeSourceName=$KnowledgeSource `
        previewKnowledgeBaseName=$PreviewKnowledgeBase `
        previewReasoningEffort=$PreviewReasoningEffort `
        azureOpenAiEndpoint=$OpenAiEndpoint `
        answerDeployment=$AnswerDeployment `
        plannerDeployment=$PlannerDeployment `
        mockSearch=$($MockSearch.IsPresent.ToString().ToLower()) `
        ingressAllowedIp=$IngressAllowedIp `
    --query properties.outputs --output json
if ($LASTEXITCODE -ne 0) { throw "Container App deployment failed (az exited with $LASTEXITCODE)." }
$deployment = $deploymentJson | ConvertFrom-Json

$appUrl = $deployment.appUrl.value
$principalId = $deployment.principalId.value

Step "Granting RBAC to the app identity"
if ($SearchServiceName -and $SearchResourceGroup) {
    $searchId = Invoke-Az @('resource','show','--name',$SearchServiceName,
        '--resource-type','Microsoft.Search/searchServices','--resource-group',$SearchResourceGroup,
        '--query','id','--output','tsv') -What 'Search resource lookup'

    # Required: allows retrieving from knowledge bases.
    Invoke-Az @('role','assignment','create','--assignee-object-id',$principalId,
        '--assignee-principal-type','ServicePrincipal','--role','Search Index Data Reader',
        '--scope',$searchId,'--output','none') -What 'Search retrieval role assignment'
    Write-Host "Granted 'Search Index Data Reader' on $SearchServiceName"

    if ($GrantSchemaIntrospection) {
        # Optional: enables the filterable-field dropdown. This role can also read
        # admin keys, so grant it only when you accept that.
        Invoke-Az @('role','assignment','create','--assignee-object-id',$principalId,
            '--assignee-principal-type','ServicePrincipal','--role','Search Service Contributor',
            '--scope',$searchId,'--output','none') -What 'Search schema role assignment'
        Write-Host "Granted 'Search Service Contributor' (schema introspection)"
    } else {
        Write-Host "Skipped 'Search Service Contributor'. Schema introspection will return 403;" -ForegroundColor Yellow
        Write-Host "the UI degrades to a free-text filter field. Re-run with -GrantSchemaIntrospection to enable it." -ForegroundColor Yellow
    }

    Write-Host "Reminder: role-based access must be enabled on the search service itself" -ForegroundColor Yellow
    Write-Host "  az search service update --name $SearchServiceName --resource-group $SearchResourceGroup --auth-options aadOrApiKey" -ForegroundColor Yellow
} else {
    Write-Host "No search service specified - skipping Search RBAC." -ForegroundColor Yellow
}

if ($OpenAiAccountName -and $OpenAiResourceGroup) {
    $aoaiId = Invoke-Az @('cognitiveservices','account','show','--name',$OpenAiAccountName,
        '--resource-group',$OpenAiResourceGroup,'--query','id','--output','tsv') -What 'OpenAI resource lookup'
    Invoke-Az @('role','assignment','create','--assignee-object-id',$principalId,
        '--assignee-principal-type','ServicePrincipal','--role','Cognitive Services OpenAI User',
        '--scope',$aoaiId,'--output','none') -What 'OpenAI role assignment'
    Write-Host "Granted 'Cognitive Services OpenAI User' on $OpenAiAccountName"

    # A service-side knowledge base calls the model from inside the search service, so
    # the SEARCH service's own identity needs access too - not just the app's.
    if ($PreviewKnowledgeBase -and $SearchServiceName -and $SearchResourceGroup) {
        $searchMi = Invoke-Az @('resource','show','--name',$SearchServiceName,
            '--resource-type','Microsoft.Search/searchServices','--resource-group',$SearchResourceGroup,
            '--query','identity.principalId','--output','tsv') -What 'Search identity lookup'
        if ([string]::IsNullOrWhiteSpace($searchMi)) {
            Write-Host "Search service has no managed identity. Enable one so the service-side knowledge base can call the model:" -ForegroundColor Yellow
            Write-Host "  az search service update --name $SearchServiceName --resource-group $SearchResourceGroup --identity-type SystemAssigned" -ForegroundColor Yellow
        } else {
            Invoke-Az @('role','assignment','create','--assignee-object-id',$searchMi,
                '--assignee-principal-type','ServicePrincipal','--role','Cognitive Services User',
                '--scope',$aoaiId,'--output','none') -What 'Search model role assignment'
            Write-Host "Granted 'Cognitive Services User' to the search service identity (required by the service-side knowledge base)"
        }
    }
} else {
    Write-Host "No Azure OpenAI account specified - skipping OpenAI RBAC." -ForegroundColor Yellow
}

Step "Verifying the deployment"
$healthy = $false
foreach ($attempt in 1..10) {
    if ($IngressAllowedIp) {
        $health = Invoke-Az @('containerapp','revision','list','--name',$AppName,
            '--resource-group',$ResourceGroup,'--query',
            "[?properties.active && properties.healthState=='Healthy'] | length(@)",'--output','tsv') -What 'Revision health query'
        if ([int]$health -gt 0) {
            $healthy = $true; break
        }
        Start-Sleep -Seconds 6
    } else {
        try {
            if ((Invoke-RestMethod "$appUrl/api/health" -TimeoutSec 20).status -eq 'ok') {
                $healthy = $true; break
            }
        } catch {
            Write-Host "Health check attempt $attempt failed: $($_.Exception.Message)" -ForegroundColor Yellow
            Start-Sleep -Seconds 6
        }
    }
}
if ($healthy) {
    Write-Host "Health check passed." -ForegroundColor Green
} else {
    throw "Health check failed. Inspect logs: az containerapp logs show -n $AppName -g $ResourceGroup --subscription $Subscription --tail 100"
}

Step "Deployed"
Write-Host "URL: $appUrl"
Write-Host ""
Write-Host "SECURITY: ingress is PUBLIC and unauthenticated." -ForegroundColor Red
Write-Host "Restrict access before sharing this URL:" -ForegroundColor Red
Write-Host "  ./setup-auth.ps1 -ResourceGroup $ResourceGroup -AppName $AppName" -ForegroundColor Red
Write-Host "then invite people with:" -ForegroundColor Red
Write-Host "  ./setup-auth.ps1 -ResourceGroup $ResourceGroup -AppName $AppName -SkipAuthSetup -InviteEmail someone@example.com" -ForegroundColor Red
Write-Host ""
Write-Host "Role propagation can take a few minutes. If retrieval returns 403 right after deployment, wait and retry."
