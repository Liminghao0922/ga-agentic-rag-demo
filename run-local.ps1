<#
.SYNOPSIS
    Run the debug console locally against the deployed Azure resources.

.DESCRIPTION
    Seeds the UI from environment variables and starts Flask on 127.0.0.1.

    Auth uses DefaultAzureCredential, which picks up your `az login` session, so
    your user account needs the data-plane roles on the search service:

        Search Index Data Reader        (retrieval)
        Search Service Contributor      (schema introspection, optional)
        Cognitive Services OpenAI User  (on the model resource)

    Control-plane roles such as Owner do NOT grant data-plane access.

.EXAMPLE
    ./run-local.ps1
    ./run-local.ps1 -Port 5065 -Planner rule
#>
[CmdletBinding()]
param(
    [int]$Port = 5062,
    [string]$SearchService,
    [string]$OpenAiAccount,
    [string]$KnowledgeBase,
    [string]$KnowledgeSource,
    [string]$PreviewKnowledgeBase,
    [ValidateSet('auto', 'llm', 'rule')][string]$Planner = 'rule',
    [ValidateSet('low', 'medium')][string]$PreviewEffort = 'medium',
    [string]$AnswerDeployment,
    [switch]$Mock
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

# Resource names are environment-specific, so they are not hardcoded here.
# Precedence: explicit parameter > run-local.settings.json > .env > built-in name.
# run-local.settings.json is gitignored, so your own values never reach the repo.
$settings = @{}
if (Test-Path '.\run-local.settings.json') {
    $settings = Get-Content '.\run-local.settings.json' -Raw | ConvertFrom-Json
}
function Setting([string]$param, [string]$key, [string]$fallback) {
    if ($param) { return $param }
    if ($settings.PSObject.Properties.Name -contains $key -and $settings.$key) { return $settings.$key }
    return $fallback
}
$SearchService        = Setting $SearchService        'searchService'        ''
$OpenAiAccount        = Setting $OpenAiAccount        'openAiAccount'        ''
$KnowledgeBase        = Setting $KnowledgeBase        'knowledgeBase'        'ga-agentic-rag-kb'
$KnowledgeSource      = Setting $KnowledgeSource      'knowledgeSource'      'ga-agentic-rag-source'
$PreviewKnowledgeBase = Setting $PreviewKnowledgeBase 'previewKnowledgeBase' 'ga-agentic-rag-kb-preview'
$AnswerDeployment     = Setting $AnswerDeployment     'answerDeployment'     'gpt-5-mini'

if (-not $Mock -and -not $SearchService) {
    Write-Host "No search service configured." -ForegroundColor Red
    Write-Host "Either pass -SearchService <name>, create run-local.settings.json" -ForegroundColor Red
    Write-Host "(copy run-local.settings.example.json), or use -Mock." -ForegroundColor Red
    exit 1
}

# Browsers refuse a handful of ports (ERR_UNSAFE_PORT); 5061 is one of them.
$unsafe = @(5060, 5061, 6000, 6665, 6666, 6667, 6668, 6669, 6697)
if ($unsafe -contains $Port) {
    throw "Port $Port is blocked by browsers as unsafe. Pick another, e.g. 5062."
}

$env:PYTHONIOENCODING = 'utf-8'
$env:WEB_PORT = "$Port"
$env:QUERY_PLANNER = $Planner
$env:AUTH_MODE = 'managedIdentity'
$env:KNOWLEDGE_BASE_NAME = $KnowledgeBase
$env:KNOWLEDGE_SOURCE_NAME = $KnowledgeSource
$env:PREVIEW_KNOWLEDGE_BASE_NAME = $PreviewKnowledgeBase
$env:PREVIEW_REASONING_EFFORT = $PreviewEffort
$env:AZURE_OPENAI_DEPLOYMENT = $AnswerDeployment
$env:AZURE_OPENAI_PLANNER_DEPLOYMENT = $AnswerDeployment
$env:MOCK_SEARCH = $Mock.IsPresent.ToString().ToLower()

if ($Mock) {
    Write-Host "Mock mode: serving from data/docs. Preview modes are unavailable." -ForegroundColor Yellow
    $env:SEARCH_ENDPOINT = ''
    $env:AZURE_OPENAI_ENDPOINT = ''
} else {
    $env:SEARCH_ENDPOINT = "https://$SearchService.search.windows.net"
    $env:AZURE_OPENAI_ENDPOINT = if ($OpenAiAccount) { "https://$OpenAiAccount.openai.azure.com" } else { '' }
    try {
        $null = az account show --output none 2>$null
        if ($LASTEXITCODE -ne 0) { throw }
    } catch {
        Write-Host "Not signed in to Azure. Run 'az login' first, or use -Mock." -ForegroundColor Red
        exit 1
    }
}

$python = if (Test-Path '.\.venv\Scripts\python.exe') { '.\.venv\Scripts\python.exe' } else { 'py' }

Write-Host ""
Write-Host "  Agentic RAG Debug Console" -ForegroundColor Cyan
Write-Host "  http://127.0.0.1:$Port" -ForegroundColor Cyan
Write-Host ""
Write-Host "  search   : $($env:SEARCH_ENDPOINT)"
Write-Host "  kb / ks  : $KnowledgeBase / $KnowledgeSource"
Write-Host "  preview  : $PreviewKnowledgeBase"
Write-Host "  planner  : $Planner"
Write-Host "  effort   : preview=$PreviewEffort"
Write-Host ""
Write-Host "  Ctrl+C to stop." -ForegroundColor DarkGray
Write-Host ""

& $python web.py
