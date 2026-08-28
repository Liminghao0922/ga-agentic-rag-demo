<#
.SYNOPSIS
    Lock the console behind Microsoft Entra sign-in, and invite specific guests.

.DESCRIPTION
    Sets up the access model that lets a customer use the tool without opening it
    to the internet:

      1. Single-tenant app registration with the Container Apps callback URI.
      2. Container Apps built-in authentication ("Easy Auth") requiring sign-in.
      3. appRoleAssignmentRequired on the service principal.

    Step 3 is the one that is easy to miss. Without it, *every user in your
    tenant* can sign in — Entra issues tokens to any tenant member by default.
    With it, only explicitly assigned users get in.

    Health probes are unaffected: they reach the container directly rather than
    passing through the auth sidecar, so /api/health returning 401 from outside
    does not make the revision unhealthy.

.PARAMETER InviteEmail
    Email addresses to invite as B2B guests and assign to the application.
    Can be used on its own once auth is already configured.

.EXAMPLE
    # First-time setup
    ./setup-auth.ps1 -ResourceGroup rg-rag-console -AppName agentic-rag-console

.EXAMPLE
    # Invite a customer to an already-protected app
    ./setup-auth.ps1 -ResourceGroup rg-rag-console -AppName agentic-rag-console `
        -InviteEmail customer@contoso.com -SkipAuthSetup

.EXAMPLE
    # Revoke someone's access
    ./setup-auth.ps1 -ResourceGroup rg-rag-console -AppName agentic-rag-console `
        -RevokeEmail customer@contoso.com -SkipAuthSetup
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ResourceGroup,
    [string]$AppName = 'agentic-rag-console',
    [string[]]$InviteEmail,
    [string[]]$RevokeEmail,
    [switch]$SkipAuthSetup,
    [int]$SecretYears = 1
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false) } catch { }

function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "    $m" -ForegroundColor Yellow }

$account = az account show --output json | ConvertFrom-Json
$tenantId = $account.tenantId
Write-Host "Subscription: $($account.name)"
Write-Host "Tenant      : $tenantId"

$fqdn = az containerapp show -n $AppName -g $ResourceGroup `
    --query properties.configuration.ingress.fqdn --output tsv
if ([string]::IsNullOrWhiteSpace($fqdn)) { throw "Container app '$AppName' not found in '$ResourceGroup'." }
$appUrl = "https://$fqdn"
Write-Host "App URL     : $appUrl"

# ---------------------------------------------------------------- auth setup
if (-not $SkipAuthSetup) {
    $callback = "$appUrl/.auth/login/aad/callback"

    Step "Ensuring app registration '$AppName'"
    $appId = az ad app list --display-name $AppName --query "[0].appId" --output tsv 2>$null
    if ([string]::IsNullOrWhiteSpace($appId)) {
        $appId = az ad app create --display-name $AppName `
            --sign-in-audience AzureADMyOrg `
            --web-redirect-uris $callback `
            --enable-id-token-issuance true `
            --query appId --output tsv
        Write-Host "    created: $appId"
    } else {
        # Idempotent: make sure the callback is present even on an existing app.
        az ad app update --id $appId --web-redirect-uris $callback `
            --enable-id-token-issuance true --output none
        Write-Host "    reused: $appId"
    }

    Step "Ensuring service principal"
    $spId = az ad sp list --filter "appId eq '$appId'" --query "[0].id" --output tsv 2>$null
    if ([string]::IsNullOrWhiteSpace($spId)) {
        $spId = az ad sp create --id $appId --query id --output tsv
        Write-Host "    created: $spId"
    } else {
        Write-Host "    reused: $spId"
    }

    Step "Creating a client secret (valid $SecretYears year(s))"
    # 2>$null keeps the CLI's credential warning out of the captured value.
    $secretJson = az ad app credential reset --id $appId `
        --display-name "aca-auth" --years $SecretYears --output json 2>$null
    $secret = ($secretJson | ConvertFrom-Json).password
    if ([string]::IsNullOrWhiteSpace($secret)) { throw "Could not obtain a client secret." }
    Write-Host "    ok (rotating this later requires re-running this script)"

    Step "Configuring Container Apps authentication"
    az containerapp auth microsoft update -n $AppName -g $ResourceGroup `
        --client-id $appId --client-secret $secret --tenant-id $tenantId --yes --output none
    if ($LASTEXITCODE -ne 0) { throw "Failed to configure the Microsoft identity provider." }
    az containerapp auth update -n $AppName -g $ResourceGroup `
        --unauthenticated-client-action RedirectToLoginPage `
        --redirect-provider azureactivedirectory --output none
    if ($LASTEXITCODE -ne 0) { throw "Failed to set the unauthenticated client action." }
    $secret = $null

    Step "Requiring explicit user assignment"
    # Without this, any member of the tenant can sign in.
    az rest --method PATCH `
        --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$spId" `
        --headers "Content-Type=application/json" `
        --body '{\"appRoleAssignmentRequired\": true}' --output none
    if ($LASTEXITCODE -ne 0) { throw "Failed to set appRoleAssignmentRequired." }
    Write-Host "    only assigned users can now sign in"

    Step "Restarting so the new secret takes effect"
    $revision = az containerapp show -n $AppName -g $ResourceGroup `
        --query properties.latestRevisionName --output tsv
    az containerapp revision restart -n $AppName -g $ResourceGroup --revision $revision --output none
    Start-Sleep -Seconds 30

    Step "Verifying that anonymous access is blocked"
    $anon = @{}
    foreach ($path in @('/', '/api/bootstrap', '/api/compare')) {
        $code = curl.exe -s -o NUL -w "%{http_code}" --max-redirs 0 "$appUrl$path" 2>$null
        $anon[$path] = $code
        $ok = $code -in @('401', '403', '302')
        Write-Host ("    {0,-16} -> HTTP {1} {2}" -f $path, $code, $(if ($ok) { 'blocked' } else { 'NOT BLOCKED' })) `
            -ForegroundColor $(if ($ok) { 'Green' } else { 'Red' })
    }
    if ($anon.Values | Where-Object { $_ -notin @('401', '403', '302') }) {
        throw "Anonymous access is still possible. Do not share the URL."
    }

    $health = az containerapp revision show -n $AppName -g $ResourceGroup `
        --revision $revision --query properties.healthState --output tsv 2>$null
    Write-Host "    revision health: $health"
    if ($health -ne 'Healthy') {
        Warn "Revision is not Healthy yet. Probes reach the container directly and should"
        Warn "not be affected by auth, but check 'az containerapp logs show' if it persists."
    }
}

# ------------------------------------------------------------------- invites
$spId = az ad sp list --filter "appId eq '$(az ad app list --display-name $AppName --query '[0].appId' -o tsv)'" `
    --query "[0].id" --output tsv

function Get-AppRoleId {
    # Default access: the app exposes no custom roles, so use the zero GUID.
    '00000000-0000-0000-0000-000000000000'
}

foreach ($email in $InviteEmail) {
    Step "Inviting $email"
    $existing = az ad user list --filter "mail eq '$email' or userPrincipalName eq '$email'" `
        --query "[0].id" --output tsv 2>$null

    if ([string]::IsNullOrWhiteSpace($existing)) {
        $invite = az rest --method POST --uri "https://graph.microsoft.com/v1.0/invitations" `
            --headers "Content-Type=application/json" `
            --body (@{
                invitedUserEmailAddress = $email
                inviteRedirectUrl       = $appUrl
                sendInvitationMessage   = $true
                invitedUserMessageInfo  = @{
                    customizedMessageBody = "You have been invited to the Agentic RAG Debug Console."
                }
            } | ConvertTo-Json -Depth 5 -Compress) --output json | ConvertFrom-Json
        $userId = $invite.invitedUser.id
        Write-Host "    guest created: $userId"
        Write-Host "    invitation email sent"
    } else {
        $userId = $existing
        Write-Host "    user already in the directory: $userId"
    }

    $already = az rest --method GET `
        --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$spId/appRoleAssignedTo" `
        --query "value[?principalId=='$userId'] | length(@)" --output tsv 2>$null
    if ($already -eq '0') {
        az rest --method POST `
            --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$spId/appRoleAssignedTo" `
            --headers "Content-Type=application/json" `
            --body (@{
                principalId = $userId
                resourceId  = $spId
                appRoleId   = Get-AppRoleId
            } | ConvertTo-Json -Compress) --output none
        Write-Host "    assigned to the application" -ForegroundColor Green
    } else {
        Write-Host "    already assigned"
    }
}

foreach ($email in $RevokeEmail) {
    Step "Revoking $email"
    $userId = az ad user list --filter "mail eq '$email' or userPrincipalName eq '$email'" `
        --query "[0].id" --output tsv 2>$null
    if ([string]::IsNullOrWhiteSpace($userId)) { Warn "not found in the directory"; continue }
    $assignmentId = az rest --method GET `
        --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$spId/appRoleAssignedTo" `
        --query "value[?principalId=='$userId'].id | [0]" --output tsv 2>$null
    if ([string]::IsNullOrWhiteSpace($assignmentId)) { Warn "no assignment to remove"; continue }
    az rest --method DELETE `
        --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$spId/appRoleAssignedTo/$assignmentId" `
        --output none
    Write-Host "    access removed" -ForegroundColor Green
    Warn "The guest account still exists. Delete it with: az ad user delete --id $userId"
}

Step "Who can sign in right now"
az rest --method GET `
    --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$spId/appRoleAssignedTo?`$select=principalDisplayName,principalType" `
    --query "value[].{name:principalDisplayName,type:principalType}" --output table

Write-Host ""
Write-Host "URL: $appUrl" -ForegroundColor Cyan
Warn "Global Administrators bypass the assignment requirement and can always sign in."
Warn "Anyone with access shares one knowledge base: applying or clearing prompt"
Warn "instructions changes what everyone else sees."
