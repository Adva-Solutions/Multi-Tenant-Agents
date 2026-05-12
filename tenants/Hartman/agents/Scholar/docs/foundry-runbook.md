# Foundry Runbook

## Overview

This document records the current Azure-hosted runtime for the Hartman Scholar Agent, how the app was moved to Microsoft Foundry-backed Claude inference, and how to verify the deployment end to end.

The current production shape is:

- Azure Container App: `hartman-scholar`
- Current live revision after the Opus rollout: `hartman-scholar--0000043`
- Azure Container Registry: `acragentspayg`
- Current deployed image: `acragentspayg.azurecr.io/hartman-scholar:v14`
- Foundry account: `hartman-scholar-foundry`
- Foundry project: `scholar`
- Anthropic model deployments:
  - `claude-opus-4-6` (current target deployment)
  - `claude-sonnet-4-6` (older deployment retained for fallback/debugging)

## Current LLM Configuration

The live app is configured to use Foundry-backed Claude rather than direct Anthropic:

- `LLM_PROVIDER=foundry`
- `FOUNDRY_RESOURCE_NAME=hartman-scholar-foundry`
- `FOUNDRY_API_KEY` is stored as a Container App secret (`foundrykey`)
- `CLAUDE_MODEL=claude-opus-4-6`
- `STAGE0_CLAUDE_MODEL=claude-sonnet-4-6`
- `FAST_PATH_CLAUDE_MODEL=claude-sonnet-4-6`
- `ABSTRACT_CLAUDE_MODEL=claude-sonnet-4-6`

This keeps Opus on the quality-critical planning and section-writing path while routing latency-sensitive summary, fast-path, and abstract calls through Sonnet.

The Foundry account lives in `eastus2`, which is required for the Claude deployment currently in use.

## Azure Provisioning Steps

### 1. Create the Foundry account

```powershell
az cognitiveservices account create `
  --name hartman-scholar-foundry `
  --resource-group rg-agents-payg `
  --kind AIServices `
  --sku S0 `
  --location eastus2 `
  --allow-project-management true `
  --custom-domain hartman-scholar-foundry `
  --yes
```

### 2. Create the Foundry project

```powershell
az cognitiveservices account project create `
  --name hartman-scholar-foundry `
  --resource-group rg-agents-payg `
  --project-name scholar `
  --location eastus2
```

### 3. Create the Anthropic deployment

The current Azure CLI can create the Anthropic deployment directly:

```powershell
az cognitiveservices account deployment create `
  --resource-group rg-agents-payg `
  --name hartman-scholar-foundry `
  --deployment-name claude-opus-4-6 `
  --model-name claude-opus-4-6 `
  --model-version 1 `
  --model-format Anthropic `
  --sku-name GlobalStandard `
  --sku-capacity 10
```

You can verify capacity and limits with:

```powershell
az cognitiveservices account deployment show `
  --resource-group rg-agents-payg `
  --name hartman-scholar-foundry `
  --deployment-name claude-opus-4-6
```

Expected throughput for the current deployment:

- requests: `10 / 60s`
- tokens: `10000 / 60s`
- `currentCapacity`: `10`

## Container App Configuration

### 1. Store the Foundry key as a secret

```powershell
az containerapp secret set `
  --name hartman-scholar `
  --resource-group rg-agents-payg `
  --secrets foundrykey=<foundry-api-key>
```

### 2. Point the app at Foundry

```powershell
az containerapp update `
  --name hartman-scholar `
  --resource-group rg-agents-payg `
  --set-env-vars `
    LLM_PROVIDER=foundry `
    FOUNDRY_RESOURCE_NAME=hartman-scholar-foundry `
    FOUNDRY_API_KEY=secretref:foundrykey `
    CLAUDE_MODEL=claude-opus-4-6 `
    STAGE0_CLAUDE_MODEL=claude-sonnet-4-6 `
    FAST_PATH_CLAUDE_MODEL=claude-sonnet-4-6 `
    ABSTRACT_CLAUDE_MODEL=claude-sonnet-4-6
```

## Local Verification

### Foundry provider smoke test

This verifies the repo code can create a Foundry-backed Claude client and successfully round-trip a request:

```powershell
$env:LLM_PROVIDER='foundry'
$env:FOUNDRY_RESOURCE_NAME='hartman-scholar-foundry'
$env:FOUNDRY_API_KEY='<foundry-api-key>'
$env:CLAUDE_MODEL='claude-opus-4-6'

python -c "import asyncio, json; from src.llm.factory import create_provider; provider=create_provider('foundry'); result=asyncio.run(provider.complete('Return valid JSON with key ok set to true.', 'Do it now.', max_tokens=128, temperature=0)); print(json.dumps(result) if isinstance(result, dict) else result)"
```

Expected result:

```json
{"ok": true}
```

## Live Verification

### Health check

```text
GET https://hartman-scholar.agreeabledune-45a18550.eastus.azurecontainerapps.io/api/health
```

Expected result:

```json
{"status":"ok","service":"hartman-scholar-agent"}
```

### Bot ingress smoke test

The deployed `/api/messages` route can be verified with a Bot Framework-style payload and a disposable request capture endpoint such as `webhook.site`.

Observed live behavior during verification:

- inbound `POST /api/messages` returned `200 OK`
- outbound typing callback was emitted
- outbound progress/acknowledgement message was emitted
- document resolution, extraction, and Foundry requests were all logged end to end
- the failing turn reached Stage 1 planning and then returned the generic error reply after a JSON parse failure

This means the HTTP bot ingress path, token acquisition, outbound callback logic, and basic asynchronous turn handling are working in the live environment.

## Runtime Hardening Added In Repo

The following changes were added while investigating the live failure:

- `src/agent/context.py`
  - extracted conversation-context helpers out of `src/agent/history.py`
  - prevents document-processing turns from importing the Agent Framework history/provider stack just to read prior conversation context
- `src/agent/history.py`
  - added compatibility fallback imports for `ContextProvider`, `HistoryProvider`, and `Message`
  - also seeds a default `agent_framework.__version__` for broken package layouts that assume it exists
- `pyproject.toml`
  - pinned:
    - `agent-framework==1.0.0`
    - `agent-framework-anthropic==1.0.0b260402`
- `src/common/logging.py` and `src/agent/app.py`
  - request-scoped structured logging for HTTP and bot turns
  - confirms request start/completion, LLM request/response, and pipeline exceptions in live logs
- `src/pipeline/stage1_plan.py`
  - retries Stage 1 once when the model returns malformed JSON
  - second attempt forces stricter JSON-only output with temperature `0`
- `src/common/config.py`
  - adds `STAGE1_PLAN_MAX_TOKENS`, `STAGE1_PLAN_TEMPERATURE`, and `STAGE1_PLAN_RETRY_LIMIT`
  - adds `SECTION_GENERATION_TEMPERATURE` and `SECTION_GENERATION_RETRY_LIMIT` for Stage 2 contract retries
  - supports per-stage model routing so summaries, planning, generation, abstracts, and chat can use different Claude deployments
  - sets `MAX_PARALLEL_SECTION_GENERATIONS=3` to reduce end-to-end article latency during Stage 2
- `docs/reshit-writing-contract.md`
  - central shared contract for prompt wording, runtime validation, and long-turn progress expectations
- `src/pipeline/stage2_generate.py`
  - rejects English-heavy or wrapper-filled section output for standard Hebrew articles and retries with stricter instructions
  - validates the assembled article before returning it
  - uses a slimmer per-section plan payload and a condensed abstract input to reduce token and wall-clock cost
- `src/pipeline/stage0_ingest.py` and `src/pipeline/stage1_plan.py`
  - log extraction/planning wall-clock timings and use smaller prompt payloads where safe
- `src/pipeline/orchestrator.py` and `src/pipeline/executors.py`
  - share one fast-path threshold calculation and support workflow-backed Stage 2 execution for long runs
- `src/agent/bot.py`
  - routes stages through stage-specific providers and emits short milestone updates during long generation

## Teams App Package Update

The deployed Teams/Copilot app package for this agent is updated via CLI, not only through the browser portal.

Package location:

- source manifest/icons: `appPackage/`
- uploadable zip: `appPackage/hartman-scholar-app.zip`

Current tenant app identifiers:

- Teams catalog app ID: `85efc964-fe53-4200-905e-00aa363581e8`
- Bot / external ID: `d996b373-3045-430d-9872-b4e31ca65d32`
- Tenant ID: `86804602-62ad-45b3-94ba-f4b22d000e86`

Update flow:

1. bump `appPackage/manifest.json` version
2. rebuild `appPackage/hartman-scholar-app.zip` with `${{BOT_APP_ID}}` replaced by the real bot ID
3. run:

```powershell
Import-Module MicrosoftTeams
Connect-MicrosoftTeams -TenantId '86804602-62ad-45b3-94ba-f4b22d000e86'
Set-TeamsApp -Id '85efc964-fe53-4200-905e-00aa363581e8' -Path 'C:\Users\User\PycharmProjects\Hartman-Scholar-Agent\appPackage\hartman-scholar-app.zip'
```

Observed result for the latest icon refresh:

```text
Successfully updated app - AppId: 85efc964-fe53-4200-905e-00aa363581e8
```

Important note:

- the `FHS Podcast` app from the sibling repo uses a different Teams catalog app ID; do not reuse that ID here
- if the update fails with an external ID mismatch, re-check that you are using the `Reshit Scholar` catalog app ID above

### Hartman Tenant Catalog Update

The Hartman tenant org catalog entry was successfully located and updated through a guest-enabled account with Teams app catalog permissions.

Hartman tenant details confirmed during the update:

- Hartman tenant ID: `1bdfe490-c8df-4400-91d5-6e6131539bb6`
- Hartman catalog app ID: `94376f05-f563-4f40-8a66-39e434d618b7`
- Shared external ID / bot app ID: `d996b373-3045-430d-9872-b4e31ca65d32`

Useful discovery commands:

```powershell
Import-Module MicrosoftTeams
Connect-MicrosoftTeams -TenantId '1bdfe490-c8df-4400-91d5-6e6131539bb6'

Get-TeamsApp -DistributionMethod organization |
 Where-Object { $_.DisplayName -like '*Reshit*' -or $_.ExternalId -eq 'd996b373-3045-430d-9872-b4e31ca65d32' } |
 Select-Object DisplayName, Id, ExternalId, DistributionMethod
```

Observed result:

```text
DisplayName        : Reshit Scholar
Id                 : 94376f05-f563-4f40-8a66-39e434d618b7
ExternalId         : d996b373-3045-430d-9872-b4e31ca65d32
DistributionMethod : organization
```

Useful verification command for app state in the Hartman tenant:

```powershell
Import-Module MicrosoftTeams
Connect-MicrosoftTeams -TenantId '1bdfe490-c8df-4400-91d5-6e6131539bb6'
Get-M365TeamsApp -Id '94376f05-f563-4f40-8a66-39e434d618b7'
```

This cmdlet returns app availability and install-state metadata, but it does not reliably echo the uploaded manifest version in the org catalog view. For manifest-version verification, inspect the local zip and rely on `Set-TeamsApp` success plus the Teams UI refresh.

Package rebuild and upload flow that succeeded:

```powershell
# Rebuild zip with the real bot app ID substituted into the manifest
$root='C:\Users\User\PycharmProjects\Hartman-Scholar-Agent'
$appDir=Join-Path $root 'appPackage'
$tmp=Join-Path $env:TEMP ('hartman-scholar-app-' + [guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $tmp | Out-Null
$botAppId='d996b373-3045-430d-9872-b4e31ca65d32'
$placeholder='${{BOT_APP_ID}}'
$manifest=((Get-Content (Join-Path $appDir 'manifest.json') -Raw) -replace [regex]::Escape($placeholder), $botAppId)
Set-Content -Path (Join-Path $tmp 'manifest.json') -Value $manifest -Encoding utf8
Copy-Item (Join-Path $appDir 'color.png') (Join-Path $tmp 'color.png')
Copy-Item (Join-Path $appDir 'outline.png') (Join-Path $tmp 'outline.png')
$out=Join-Path $appDir 'hartman-scholar-app.zip'
if (Test-Path $out) { Remove-Item $out -Force }
Compress-Archive -Path (Join-Path $tmp '*') -DestinationPath $out

# Publish to the Hartman org catalog
Import-Module MicrosoftTeams
Connect-MicrosoftTeams -TenantId '1bdfe490-c8df-4400-91d5-6e6131539bb6'
Set-TeamsApp -Id '94376f05-f563-4f40-8a66-39e434d618b7' -Path 'C:\Users\User\PycharmProjects\Hartman-Scholar-Agent\appPackage\hartman-scholar-app.zip'
```

Observed successful publish result:

```text
Successfully updated app - AppId: 94376f05-f563-4f40-8a66-39e434d618b7
```

Permission note:

- guest visibility into the Hartman tenant was enough to discover the app record
- `Set-TeamsApp` initially failed with `Forbidden`
- the update succeeded only after Hartman IT granted the account permission to manage Teams app catalog entries

### Delegated Graph Hosted Mode Status

The currently deployed hosted runtime is in delegated-read mode:

- `GRAPH_AUTH_MODE=delegated`
- `ASYNC_DOCX_EMAIL_ENABLED=false`
- `DELEGATED_DOCX_EMAIL_ENABLED=false`
- `MANAGER_REPORT_ENABLED=false`
- `GRAPH_SITE_IDS=''`

This means:

- attachment-based turns can still work without broad app-only Graph access
- file-reference lookup by name now uses a Bot Framework OAuth connection plus Teams token exchange instead of app-only Graph permissions

SSO remediation completed on `2026-04-14`:

- the Entra app registration was changed from `AzureADMyOrg` to `AzureADMultipleOrgs`
- the app now exposes `api://botid-d996b373-3045-430d-9872-b4e31ca65d32` with the `access_as_user` scope
- the Bot Framework redirect URI `https://token.botframework.com/.auth/web/redirect` is registered
- Teams desktop/web clients were pre-authorized for `access_as_user`
- the bot now has an Azure Bot OAuth connection named `GraphDelegated`
- the live container app is configured with:
  - `GRAPH_AUTH_MODE=delegated`
  - `GRAPH_OAUTH_CONNECTION_NAME=GraphDelegated`
  - `GRAPH_DELEGATED_SCOPES=openid profile offline_access User.Read Files.Read Sites.Read.All`
- the backend now sends a Microsoft 365 OAuth card when a file-reference turn needs delegated access
- Bot Framework sign-in resource generation was verified live for the bot connection

Current first-user-test path:

1. In the Hartman tenant, send a prompt that references a file by name from the signed-in user's OneDrive.
2. If prompted, click the Microsoft 365 sign-in button and complete consent.
3. Retry the same prompt after the bot replies that Microsoft 365 access is connected.
4. Confirm the referenced OneDrive file resolves without the old delegated-access error.

Remaining limitation for broader SharePoint lookup:

- broader SharePoint filename lookup now expects `Sites.Read.All` in the delegated scope set, plus tenant consent
- `GRAPH_SITE_IDS` can stay empty if you want discovery via delegated site enumeration; set it when you want to restrict search to specific sites

Delegated DOCX email delivery can now be re-enabled without restoring app-only mail:

- keep `GRAPH_AUTH_MODE=delegated`
- add `Mail.Send` to the `GraphDelegated` OAuth connection scopes and Hartman tenant consent
- set `ASYNC_DOCX_EMAIL_ENABLED=true`
- set `DELEGATED_DOCX_EMAIL_ENABLED=true`
- optionally set `DOCX_EMAIL_ADDITIONAL_RECIPIENT` if Hartman wants every generated article copied to a second inbox

In this mode:

- file lookup still uses per-user delegated Graph access
- the delivery worker re-hydrates the signed-in user's Bot Framework OAuth token at send time
- DOCX emails are sent through `POST /me/sendMail` as the requesting Hartman user
- manager reports remain disabled because they still depend on app-only mail and drive writes

Targeted feedback flow added on `2026-04-14`:

- Teams/Copilot feedback cards are now attached only at three junctions: plan-stage replies, user-visible error replies, and the final delivery notice
- final delivery emails now append lightweight HTML feedback links that point back to `GET /api/feedback`
- the hosted app must expose `PUBLIC_APP_BASE_URL` so email feedback links resolve to the live Container App hostname
- feedback is stored on the existing interaction-audit record in Cosmos, correlated to the original outbound turn
- when Teams/Copilot omits `activity.from.name`, the bot now uses the delegated Graph `/me` token to resolve and persist the user display name before writing the audit record
- blank display names from earlier `2026-04-14` feedback records were backfilled from the same delegated Graph identity

Live deployment for this feedback + identity fix:

- image `acragentspayg.azurecr.io/hartman-scholar:v20260414-feedback`
- follow-up image `acragentspayg.azurecr.io/hartman-scholar:v20260414-feedback-names`
- `PUBLIC_APP_BASE_URL=https://hartman-scholar.agreeabledune-45a18550.eastus.azurecontainerapps.io`

Fallback if tenant consent policy blocks the prompt:

- attach the file directly in chat for now
- or have Hartman IT grant consent for the delegated Microsoft Graph scopes requested by the `GraphDelegated` connection

## Current Known Failure Mode

The live failure observed on `2026-04-09` was not a transport failure and not a Foundry 429. The request reached Stage 1 planning, received a `200 OK` response from Foundry, and then failed while parsing the plan JSON.

Observed runtime failure:

```text
json.decoder.JSONDecodeError: Could not extract JSON from LLM response
```

Observed sequence in the live logs:

- multiple Microsoft Graph search requests returned `429 Too Many Requests`, but document resolution still completed
- Stage 0 ingest completed
- Stage 1 planning called Foundry successfully
- Foundry returned `HTTP/1.1 200 OK`
- the planner response could not be extracted as valid JSON, so `pipeline_error` was logged and the generic apology reply was sent

Important scope note:

- live health endpoint works
- live bot ingress works
- live logging is working and captures the failing turn end to end
- the current fix is to use `claude-opus-4-6` in production and retry Stage 1 planning once on invalid JSON

## Recommended Next Fix

After the code and config changes are deployed, rerun a real document-processing turn and check for:

- `model="claude-opus-4-6"` in `llm_request`
- stage-specific model routing behaving as intended (`stage0`, `abstract`, and conversation may use lighter models while Stage 1/Stage 2 remain on Opus by default)
- no `json_extraction_failed` event during Stage 1
- no `section_generation_invalid` retries that exhaust the retry limit
- timing logs for Stage 0, Stage 1, Stage 2 sections, abstract generation, and overall pipeline wall-clock
- visible `generation_progress_update` log entries during long Stage 2 turns
- no `pipeline_error` fallback reply
- successful progression from planning into approval or generation
- no acceptance of an English-body article when the request is for the standard Hebrew Reshit format

If failures continue, inspect the logged `json_extraction_failed` payload and tighten the Stage 1 prompt/schema rather than the transport layer.

## Regression Check

After any dependency/runtime fix, rerun all of the following:

1. `python -m pytest`
2. local Foundry provider smoke test
3. live `GET /api/health`
4. live `/api/messages` smoke test with a document-bearing turn

Success criteria for the final live test:

- typing callback sent
- progress/ack sent
- `llm_request` logs show `model="claude-opus-4-6"`
- final article or plan reply sent without the generic error fallback
