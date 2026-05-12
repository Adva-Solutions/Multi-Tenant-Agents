# Update the FHS daily-ops Azure Container Apps Job in place.
#
# Bumps the image tag (most common reason to re-run) and/or pipeline env vars.
# Secrets stay as-is unless explicitly re-set via the create script.
#
# Usage:
#   .\infrastructure\aca_job_update.ps1 -ImageTag v33
#   .\infrastructure\aca_job_update.ps1 -ImageTag v33 -GithubAutoIssues "false"   # kill-switch
#   .\infrastructure\aca_job_update.ps1 -CronExpression "0 7 * * *"               # change schedule

param(
    [string]$ImageTag,
    [string]$ResourceGroup    = "rg-agents-payg",
    [string]$JobName          = "hartman-fhs-daily-ops",
    [string]$AcrServer        = "acragentspayg.azurecr.io",
    [string]$ImageName        = "hartman-fhs",

    [string]$CronExpression,
    [string]$GithubRepo,
    [string]$GithubBranch,
    [string]$GithubAutoIssues,
    [Nullable[int]]$DaysBack,
    [string]$EmailFrom,
    [string]$EmailTo
)

$env:MSYS_NO_PATHCONV = "1"
$ErrorActionPreference = "Stop"

$updateArgs = @(
    "containerapp", "job", "update",
    "--name", $JobName,
    "--resource-group", $ResourceGroup
)

if ($ImageTag) {
    $updateArgs += @("--image", "$AcrServer/$ImageName`:$ImageTag")
}

if ($CronExpression) {
    $updateArgs += @("--cron-expression", $CronExpression)
}

# Build env-var overrides only for the values the caller supplied.
$envOverrides = @()
if ($GithubRepo)       { $envOverrides += "GITHUB_REPO=$GithubRepo" }
if ($GithubBranch)     { $envOverrides += "GITHUB_BRANCH=$GithubBranch" }
if ($GithubAutoIssues) { $envOverrides += "GITHUB_AUTO_ISSUES=$GithubAutoIssues" }
if ($DaysBack -ne $null) { $envOverrides += "PIPELINE_DAYS_BACK=$DaysBack" }
if ($EmailFrom)        { $envOverrides += "PIPELINE_EMAIL_FROM=$EmailFrom" }
if ($EmailTo)          { $envOverrides += "PIPELINE_EMAIL_TO=$EmailTo" }

if ($envOverrides.Count -gt 0) {
    $updateArgs += @("--set-env-vars") + $envOverrides
}

if ($updateArgs.Count -le 6) {
    Write-Host "No changes specified. Pass at least one of: -ImageTag, -CronExpression, or any pipeline env override."
    exit 1
}

Write-Host "Updating job '$JobName' with: $($updateArgs -join ' ')"
& az @updateArgs
if ($LASTEXITCODE -ne 0) { throw "az containerapp job update failed (exit $LASTEXITCODE)." }

Write-Host ""
Write-Host "Run a one-off execution to verify:"
Write-Host "  az containerapp job start --name $JobName --resource-group $ResourceGroup"
