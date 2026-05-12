# Create the FHS daily-ops Azure Container Apps Job (PowerShell-safe).
#
# Run ONCE to create the job. Use aca_job_update.ps1 for image/config bumps.
#
# Prerequisites (already true for hartman-fhs):
# - Resource group: rg-agents-payg
# - ACR: acragentspayg with hartman-fhs:vN image already pushed
# - Container Apps environment that hartman-fhs uses
# - All secrets present in the env (COSMOS_ENDPOINT, COSMOS_KEY, AZURE_OPENAI_*,
#   AZURE_SEARCH_*, BOT_APP_ID/PASSWORD, GRAPH_TENANT_ID, etc.)
# - A GitHub fine-grained PAT with "Contents: Read and write" + "Issues: Read
#   and write" on Adva-Solutions/Hartman-FHS-Agent
# - A Microsoft Graph mail-sender mailbox (PIPELINE_EMAIL_FROM)
#
# Usage (PowerShell):
#   $env:GITHUB_TOKEN = "ghp_xxx"
#   $env:COSMOS_KEY   = "<primary key>"
#   .\infrastructure\aca_job_create.ps1 -ImageTag v32

param(
    [Parameter(Mandatory = $true)]
    [string]$ImageTag,

    [string]$ResourceGroup = "rg-agents-payg",
    [string]$JobName       = "hartman-fhs-daily-ops",

    # The same Container Apps environment that hartman-fhs already runs in.
    # Discover with: az containerapp show -n hartman-fhs -g rg-agents-payg --query properties.environmentId -o tsv
    [Parameter(Mandatory = $true)]
    [string]$EnvironmentId,

    [string]$AcrServer  = "acragentspayg.azurecr.io",
    [string]$ImageName  = "hartman-fhs",

    # Cron in UTC. Default: 06:00 UTC daily (= 09:00 IDT / 02:00 EDT).
    [string]$CronExpression = "0 6 * * *",

    # Pipeline behaviour
    [string]$GithubRepo        = "Adva-Solutions/Hartman-FHS-Agent",
    [string]$GithubBranch      = "main",
    [string]$GithubAutoIssues  = "true",
    [int]   $DaysBack          = 1,
    [string]$EmailFrom         = "noam@advas.ai",
    [string]$EmailTo           = "noam@advas.ai"
)

$env:MSYS_NO_PATHCONV = "1"
$ErrorActionPreference = "Stop"

if (-not $env:GITHUB_TOKEN)   { throw "Set `$env:GITHUB_TOKEN before running." }
if (-not $env:COSMOS_KEY)     { throw "Set `$env:COSMOS_KEY before running." }
if (-not $env:COSMOS_ENDPOINT){ throw "Set `$env:COSMOS_ENDPOINT before running." }

$image = "$AcrServer/$ImageName`:$ImageTag"
Write-Host "Creating Container Apps Job '$JobName' from image: $image"

# We override the entrypoint to run the pipeline module instead of the bot.
# The same image already has all required source under /app/src/.
az containerapp job create `
    --name $JobName `
    --resource-group $ResourceGroup `
    --environment $EnvironmentId `
    --trigger-type Schedule `
    --cron-expression $CronExpression `
    --replica-timeout 1800 `
    --replica-retry-limit 1 `
    --image $image `
    --cpu 0.5 `
    --memory 1.0Gi `
    --registry-server $AcrServer `
    --command "python" `
    --args "-X" "utf8" "-m" "src.pipelines.daily_pipeline" `
    --env-vars `
        "GITHUB_TOKEN=secretref:github-token" `
        "GITHUB_REPO=$GithubRepo" `
        "GITHUB_BRANCH=$GithubBranch" `
        "GITHUB_AUTO_ISSUES=$GithubAutoIssues" `
        "PIPELINE_DAYS_BACK=$DaysBack" `
        "PIPELINE_OUTPUT_DIR=/tmp/reports" `
        "PIPELINE_EMAIL_FROM=$EmailFrom" `
        "PIPELINE_EMAIL_TO=$EmailTo" `
        "COSMOS_ENDPOINT=$env:COSMOS_ENDPOINT" `
        "COSMOS_KEY=secretref:cosmos-key" `
        "COSMOS_DATABASE=hartman-rag" `
    --secrets `
        "github-token=$env:GITHUB_TOKEN" `
        "cosmos-key=$env:COSMOS_KEY"

if ($LASTEXITCODE -ne 0) { throw "az containerapp job create failed (exit $LASTEXITCODE)." }

Write-Host ""
Write-Host "Job created. Trigger a one-off run to verify with:"
Write-Host "  az containerapp job start --name $JobName --resource-group $ResourceGroup"
Write-Host ""
Write-Host "Tail the most recent execution logs with:"
Write-Host "  az containerapp job execution list --name $JobName --resource-group $ResourceGroup --output table"
