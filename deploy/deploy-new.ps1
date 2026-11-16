<#
.SYNOPSIS
    Create a complete new, authenticated Agentic RAG demo environment.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Subscription,
    [Parameter(Mandatory)][string]$ResourceGroup,
    [string]$Location = 'japaneast',
    [string]$AppName = 'agentic-rag-console',
    [Parameter(Mandatory)][string]$ModelName,
    [Parameter(Mandatory)][string]$ModelVersion,
    [string]$ModelSku = 'GlobalStandard',
    [int]$ModelCapacity = 50,
    [string]$ImageTag = (Get-Date -Format 'yyyyMMddHHmmss'),
    [string]$IngressAllowedIp = '192.0.2.1/32',
    [switch]$SkipBackend,
    [switch]$SkipAppDeployment,
    [ValidateSet('indexer', 'push')][string]$IngestionMode = 'indexer'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    throw 'Create .venv and install requirements.txt before deploying.'
}

function Invoke-Azure {
    param([string[]]$Arguments, [string]$What)
    & az @Arguments --subscription $Subscription
    if ($LASTEXITCODE -ne 0) { throw "$What failed (az exit $LASTEXITCODE)." }
}

$operatorId = az ad signed-in-user show --query id --output tsv
if ($LASTEXITCODE -ne 0 -or -not $operatorId) {
    throw 'The deploying user could not be resolved. Sign in with az login.'
}

if ($SkipBackend) {
    $state = Invoke-Azure @('deployment','sub','show','--name',"rag-$AppName",
        '--query','properties.provisioningState','--output','tsv') -What 'Backend status lookup'
    if ($state -ne 'Succeeded') { throw 'The existing backend deployment has not succeeded.' }
    $backendGroup = Invoke-Azure @('deployment','sub','show','--name',"rag-$AppName",
        '--query','properties.parameters.resourceGroupName.value','--output','tsv') -What 'Backend target verification'
    if ($backendGroup -ne $ResourceGroup) {
        throw "The existing backend belongs to '$backendGroup', not '$ResourceGroup'."
    }
    $backendJson = Invoke-Azure @('deployment','sub','show','--name',"rag-$AppName",
        '--query','properties.outputs','--output','json') -What 'Backend outputs lookup'
} else {
    Write-Host "Creating backend in $ResourceGroup ($Location)" -ForegroundColor Cyan
    $backendJson = Invoke-Azure @('deployment','sub','create','--name',"rag-$AppName",
        '--location',$Location,'--template-file',(Join-Path $PSScriptRoot 'new-environment.bicep'),
        '--parameters',"resourceGroupName=$ResourceGroup","location=$Location","operatorPrincipalId=$operatorId","modelName=$ModelName",
        "modelVersion=$ModelVersion","modelSku=$ModelSku","modelCapacity=$ModelCapacity",
        '--query','properties.outputs','--output','json') -What 'Backend deployment'
}
$backend = $backendJson | ConvertFrom-Json
$storage = $backend.storageAccountName.value
$search = $backend.searchServiceName.value
$openAi = $backend.openAiAccountName.value
$model = $backend.modelDeployment.value
$openAiEndpoint = $backend.openAiEndpoint.value

$deployParameters = @{
    Subscription = $Subscription
    ResourceGroup = $ResourceGroup
    Location = $Location
    AppName = $AppName
    AcrName = $backend.acrName.value
    ImageTag = $ImageTag
    SearchServiceName = $search
    SearchResourceGroup = $ResourceGroup
    KnowledgeBase = 'ga-agentic-rag-kb'
    KnowledgeSource = 'ga-agentic-rag-source'
    PreviewKnowledgeBase = 'ga-agentic-rag-kb-preview'
    OpenAiAccountName = $openAi
    OpenAiResourceGroup = $ResourceGroup
    OpenAiEndpoint = $openAiEndpoint
    AnswerDeployment = $model
    PlannerDeployment = $model
    GrantSchemaIntrospection = $true
    IngressAllowedIp = $IngressAllowedIp
}
if ($SkipAppDeployment) {
    $appState = Invoke-Azure @('containerapp','show','--name',$AppName,
        '--resource-group',$ResourceGroup,'--query','properties.provisioningState',
        '--output','tsv') -What 'Existing app status lookup'
    if ($appState -ne 'Succeeded') { throw 'The existing app deployment has not succeeded.' }
} else {
    & (Join-Path $PSScriptRoot 'deploy.ps1') @deployParameters
}

if ($IngestionMode -eq 'indexer') {
    Write-Host 'Uploading sample corpus using Entra authentication' -ForegroundColor Cyan
    Invoke-Azure @('storage','blob','upload-batch','--account-name',$storage,'--auth-mode','login',
        '--destination','ga-agentic-rag-data','--source',(Join-Path $root 'data\docs'),
        '--overwrite','true','--output','none') -What 'Corpus upload'
} else {
    Write-Host 'Using direct index upload; Blob network restrictions are unchanged.' -ForegroundColor Yellow
}

Write-Host 'Provisioning Search index and both knowledge bases' -ForegroundColor Cyan
# The admin key stays in memory; it is never saved in settings or command logs.
$searchId = Invoke-Azure @('resource','show','--resource-group',$ResourceGroup,'--name',$search,
    '--resource-type','Microsoft.Search/searchServices','--query','id','--output','tsv') -What 'Search lookup'
$key = Invoke-Azure @('rest','--method','POST','--url',
    "https://management.azure.com$searchId/listAdminKeys?api-version=2025-05-01",
    '--query','primaryKey','--output','tsv') -What 'Search setup authentication'
try {
    & $python (Join-Path $root 'setup\provision.py') `
        --endpoint "https://$search.search.windows.net" --api-key $key `
        --mode $IngestionMode --storage-account $storage --subscription $Subscription `
        --resource-group $ResourceGroup --preview-model-endpoint $openAiEndpoint `
        --preview-model-deployment $model --preview-model-name $ModelName
    if ($LASTEXITCODE -ne 0) { throw 'Search provisioning or exclusion verification failed.' }
} finally {
    $key = $null
}

& (Join-Path $PSScriptRoot 'setup-auth.ps1') `
    -Subscription $Subscription -ResourceGroup $ResourceGroup -AppName $AppName -GrantCurrentUser

# Keep the temporary IP restriction until login and user assignment are verified.
$authJson = Invoke-Azure @('containerapp','auth','show','--name',$AppName,
    '--resource-group',$ResourceGroup,'--query',
    '{enabled:platform.enabled,action:globalValidation.unauthenticatedClientAction}',
    '--output','json') -What 'Authentication configuration verification'
$auth = $authJson | ConvertFrom-Json
if (-not $auth.enabled -or $auth.action -ne 'RedirectToLoginPage') {
    throw 'Entra protection is not enabled; temporary ingress restriction remains in place.'
}
Invoke-Azure @('containerapp','ingress','access-restriction','remove','--name',$AppName,
    '--resource-group',$ResourceGroup,'--rule-name','deployment-client','--output','none') -What 'Removing temporary ingress restriction'

$url = Invoke-Azure @('containerapp','show','--name',$AppName,'--resource-group',$ResourceGroup,
    '--query','properties.configuration.ingress.fqdn','--output','tsv') -What 'App endpoint lookup'
foreach ($path in @('/', '/api/bootstrap', '/api/compare')) {
    $code = curl.exe -s -o NUL -w '%{http_code}' --max-time 30 --max-redirs 0 "https://$url$path"
    if ($LASTEXITCODE -ne 0 -or $code -notin @('401', '403', '302')) {
        throw "Anonymous access verification failed at $path (HTTP $code)."
    }
}
Write-Host "Deployed: https://$url" -ForegroundColor Green
Write-Host "Search: $search; OpenAI: $openAi; Storage: $storage"
