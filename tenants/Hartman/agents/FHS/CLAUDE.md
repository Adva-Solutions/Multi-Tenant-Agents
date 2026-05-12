# Hartman FHS Podcast Agent

## What This Is
M365 Copilot Custom Engine Agent for the "For Heaven's Sake" (FHS) podcast by the Shalom Hartman Institute. Enables conversational search across all FHS episodes with timestamped YouTube citations.

## Architecture
- **Agent**: M365 Copilot CEA via Bot Framework v3 REST protocol (no SDK — direct httpx)
- **Backend**: FastAPI + Pydantic v2
- **LLM**: Claude Sonnet 4.6 via Microsoft Foundry (direct HTTP) for RAG generation + speaker identification
- **Embeddings**: Azure OpenAI text-embedding-3-large (3072-dim, direct HTTP)
- **Vector Store**: Azure AI Search (`fhs-podcast-index`, HNSW, hybrid + semantic ranker; stores transcript chunks in the `content` field plus embeddings)
- **Manifest**: Azure Cosmos DB (`fhs-episodes` container, tracks ingestion state, chunk counts, and speaker mappings; does not store transcript text)
- **Audio Staging**: Azure Blob Storage (`fhs-audio` container)
- **Episode Media Cache**: SharePoint document library folder `Episodes` (stores uploaded `.m4a` audio files and yt-dlp `.info.json` metadata)
- **Source Media**: Google Cloud Storage (`gs://hartman-rag-sources/video-sources/`)
- **Transcription**: Voxtral Mini (Mistral) — direct file upload, segment + word timestamps, speaker diarization
- **Enrichment**: Claude-based transcript enrichment — consolidates segments into topic-coherent blocks, maps speaker IDs to names, assigns topic labels (adapted from LEBBA project's Gemini reaggregation pattern)
- **MCP Server**: `src/mcp_server.py` — FastMCP server exposing audit logs, feedback, conversation history, and container logs to Claude/Cursor/agents via stdio or streamable-http

## Key Design Decisions
- **Audio-only processing**: MP4s stay in GCS; ffmpeg extracts audio locally for Voxtral. No Video Indexer — podcast has no educational visual content.
- **Voxtral over Azure Speech**: Simpler API (no batch job polling), built-in diarization, two-call strategy (segments + words). Adapted from LEBBA project.
- **Claude enrichment**: Single LLM pass that groups fine-grained ASR segments into topic-coherent blocks (~30-60s), maps speaker IDs to real names, and assigns topic labels. Replaces separate speaker identification + improves chunking.
- **Podcast-optimized chunking**: Speaker-turn boundaries + 120s max window + 20s overlap. Wider than Copilot-RAG's 90s windows because FHS hosts develop arguments over 2-3 minutes.
- **Separate index**: `fhs-podcast-index` (not shared `hartman-knowledge-index`). Simpler schema tailored to podcast content.
- **Transcript persistence**: Final transcript text is stored as chunk documents in Azure AI Search. `fhs-episodes` in Cosmos is only the ingestion manifest and does not contain the chunk text.
- **YouTube deep links**: Citations include `https://www.youtube.com/watch?v={id}&t={seconds}` for direct timestamp navigation.
- **Batch pipeline**: CLI-driven batch processing (not webhook-based). All episodes pre-exist.

## Related Projects
- `Hartman-Copilot-RAG` — multimodal RAG system (PDFs, videos, podcasts). This project reuses embedder, indexer, manifest, bot patterns.
- `Hartman-Scholar-Agent` — scholarly article generation agent.

## Commands
```bash
# Local dev
uv sync
cp .env.example .env  # Fill in values
uvicorn src.agent.app:app --reload --port 8000

# Discovery
python scripts/discover_episodes.py

# Ingest single episode
python scripts/ingest_episode.py <youtube-id>

# Download, stage, and ingest the newest unprocessed episodes
python scripts/process_latest_episode.py

# Batch ingest all FHS episodes
python scripts/ingest_all.py

# Test RAG queries
python scripts/test_rag_query.py

# Daily audit report (saves JSON/MD/TXT under reports/)
python scripts/daily_audit_report.py

# Daily audit report for a specific tenant/user
python scripts/daily_audit_report.py --tenant-id <tenant-id> --user-id <user-id>

# Email a report through Microsoft Graph
python scripts/daily_audit_report.py --email-from "noam@advas.ai" --email-to "noam@advas.ai"

# MCP logging server (for Cursor / Claude Code)
pip install "mcp[cli]>=1.9"
python -m src.mcp_server
```

### One-off latest-episode trigger
Use `python scripts/process_latest_episode.py` when you want a single manual command to:
1. download any pending YouTube playlist episodes into `fhs_downloads/`
2. upload new `.info.json` and `.m4a` files to the SharePoint `Episodes` folder
3. choose every staged episode whose manifest is not already `completed`
4. run the existing ingestion pipeline for all of those episodes, newest first

Useful flags:
- `--dry-run` — show which episodes would be chosen without ingesting them
- `--force` — reprocess all staged episodes even if already completed
- `--downloads-dir <path>` — use a different local staging directory

Prerequisites for the trigger:
- same `.env` values as the ingestion pipeline (`AZURE_*`, `COSMOS_*`, `SHAREPOINT_*`, etc.)
- local `ffmpeg`
- Firefox cookies available for yt-dlp
- Node.js runtime for yt-dlp JS extraction
- bgutil provider running locally on port `4416`:

```bash
docker run --name bgutil-provider -d --init -p 4416:4416 brainicism/bgutil-ytdlp-pot-provider
```

## Deployment

### Docker → Azure Container Apps
```bash
# Build and push (increment vN tag each time)
docker build -t acragentspayg.azurecr.io/hartman-fhs:vN .
az acr login --name acragentspayg && docker push acragentspayg.azurecr.io/hartman-fhs:vN

# Deploy
MSYS_NO_PATHCONV=1 az containerapp update \
  --name hartman-fhs \
  --resource-group rg-agents-payg \
  --image acragentspayg.azurecr.io/hartman-fhs:vN
```
Current image: `acragentspayg.azurecr.io/hartman-fhs` (check latest tag with `az containerapp show`)
Resource group: `rg-agents-payg` | ACR: `acragentspayg` | Cosmos: `hartman-rag-cosmos` (rg: `hartman-rag-rg`)

### Teams App Package (appPackage.zip)
The `appPackage/` folder contains `manifest.json`, `color.png` (192×192), `outline.png` (32×32), and `copilotAgents/customEngineAgent.json`.

**Before every upload**: bump `"version"` in `manifest.json` (e.g. 1.2.0 → 1.3.0). Teams rejects downgrades and silently ignores same-version updates — the version MUST increase or clients won't get the update.

**Build the zip** (substitutes `${{BOT_APP_ID}}` with the real ID):
```python
# Run from project root
python -c "
import zipfile, json
bot_app_id = 'd7d39e17-ff1b-4eb1-bc6b-00cfdefba853'
with open('appPackage/manifest.json') as f:
    manifest = f.read().replace('\${{BOT_APP_ID}}', bot_app_id)
with zipfile.ZipFile('appPackage.zip', 'w', zipfile.ZIP_DEFLATED) as z:
    z.writestr('manifest.json', manifest)
    z.write('appPackage/color.png', 'color.png')
    z.write('appPackage/outline.png', 'outline.png')
    z.write('appPackage/copilotAgents/customEngineAgent.json', 'copilotAgents/customEngineAgent.json')
print('Done:', json.loads(manifest)['version'])
"
```

**Upload via PowerShell** (MicrosoftTeams module, already installed):
```powershell
Import-Module MicrosoftTeams
Connect-MicrosoftTeams -TenantId '86804602-62ad-45b3-94ba-f4b22d000e86'
Set-TeamsApp -Id '8dff144f-a01f-4734-94c6-19c43d40d259' -Path '.\appPackage.zip'
```
Teams catalog app ID: `8dff144f-a01f-4734-94c6-19c43d40d259` (stable — never changes)
Bot/external ID: `d7d39e17-ff1b-4eb1-bc6b-00cfdefba853`

**Note**: `Set-TeamsApp` works for regular updates. CEA-specific manifest changes (e.g. changing `copilotAgents`) may require manual upload via Teams Admin Center (admin.teams.microsoft.com → Manage apps → FHS Podcast → Upload file).

**Hartman org tenant note**: Connecting to tenant `1bdfe490-c8df-4400-91d5-6e6131539bb6` (`shi.org.il`) succeeded, but the app couldn't be confirmed/updated there from this environment. Most likely cause is missing permission to publish or update apps in that tenant's Teams app catalog. If needed later, have a Hartman org Teams admin upload the same `appPackage.zip` manually through Teams Admin Center.

**Prompt starter quirk**: In the current Teams/Copilot client, the starter cards shown for this app follow `bots[].commandLists[].commands` in `manifest.json`. The card title comes from `title`, but clicking the card inserts the `description` text into the compose box. To show a short label while inserting a full query, use `title=<short label>` and `description=<full question>`.

### Icon refresh after upload
Teams caches icons at multiple layers — "about" page refreshes fastest, sidebar is slowest:
1. **About page**: refreshes within minutes of upload
2. **App store listing**: refreshes within minutes
3. **Sidebar pinned icon**: requires unpin → re-pin, or full Teams quit/restart
4. **Copilot chat header**: may take hours or a full Teams restart

If sidebar still shows old icon after upload: right-click the app in the sidebar → Unpin → re-pin it.

## Diagnosing Issues

### Check live logs
```bash
az containerapp logs show --name hartman-fhs --resource-group rg-agents-payg --tail 300 --format text
```
Key log events:
- `bot_message_received` — query arrived (includes `text_preview` first 80 chars)
- `hybrid_search_complete` — search ran, shows `result_count`
- `llm_response` — Claude responded, shows `input_tokens` (high = history loaded)
- `rag_response_generated` — full pipeline complete, shows `citations_count`
- `conversation_save_failed` — Cosmos DB unreachable (check `COSMOS_ENDPOINT` env var)

### Check conversation memory
Memory is stored in Cosmos DB (`fhs-conversations` container, `hartman-rag` database).
The container app requires two env vars for Cosmos access (no managed identity):
- `COSMOS_ENDPOINT=https://hartman-rag-cosmos.documents.azure.com:443/`
- `COSMOS_KEY=<primary key from hartman-rag-cosmos>`

If `conversation_save_failed` appears, check which error is underneath it:
- `ValueError: Invalid URL scheme` → `COSMOS_ENDPOINT` env var missing
- `ModuleNotFoundError: No module named 'aiohttp'` → `aiohttp` missing from `pyproject.toml` (already fixed in v13)
- Auth errors → `COSMOS_KEY` env var missing (container has no managed identity)

### Memory not working across sessions
- If `input_tokens` on second query ≈ same as first → history not loading (Cosmos issue or different `conversation_id`)
- Container restart wipes nothing now — history is in Cosmos, not in-process
- Each Copilot conversation thread has its own `conversation_id` — history does NOT carry across new conversations

### Sources rendering badly
Sources are rendered as markdown footnotes (not Adaptive Cards). The `_format_response()` function in `src/agent/bot.py` produces inline `[**[1]**](#1)` refs with a `---\n**Sources:**` footer. If sources look garbled, check that `_format_response` returns a plain `str` (not a tuple).

## MCP Logging Server

A standalone MCP server (`src/mcp_server.py`) exposes the app's Cosmos DB audit log, user feedback, conversation history, and live container logs to Claude, Cursor, or any MCP-compatible agent.

### Setup
```bash
# Install the MCP dependency (separate from the main app)
pip install "mcp[cli]>=1.9"
```
The server reuses the same `.env` / Cosmos credentials as the main app — no extra configuration needed.

### Running
```bash
# Local (stdio — for Cursor / Claude Code)
python -m src.mcp_server

# Remote (streamable-http — for other agents)
python -m src.mcp_server --transport streamable-http --port 9100
```

### Cursor auto-discovery
`.cursor/mcp.json` registers the server as `fhs-logs`. Cursor starts it automatically on workspace load. If it doesn't appear, restart Cursor or reload the window.

### Available tools

| Tool | What it does |
|------|-------------|
| `query_audit_log` | Search audit events with filters: `days_back`, `event_type`, `tenant_id`, `user_id`, `user_name`, `search_text`, `limit` |
| `get_user_feedback` | Retrieve feedback events (helpful/not_helpful) with `feedback_note` free text, filterable by `tenant_id`, `user_id`, `feedback_value` |
| `list_users` | Distinct users for a month with query/feedback counts and last activity |
| `get_audit_stats` | Monthly aggregates: event counts by type, avg duration, unique users, feedback breakdown |
| `get_conversation_history` | Full message history for a conversation thread by `conversation_id` |
| `get_container_logs` | Tail live Azure Container App logs via `az` CLI (requires local Azure CLI auth) |
| `list_tenants` | Distinct tenants for a month with query counts |

### Available resources

| URI | Description |
|-----|-------------|
| `audit://recent` | Last 24 hours of user queries (quick snapshot) |
| `audit://{month}/stats` | Monthly stats (e.g. `audit://2026-04/stats`) |

### Data source
All data comes from Cosmos DB container `fhs-audit-log` (database `hartman-rag`), partitioned by `YYYY-MM`. Each audit document includes: `event_type` (query/greeting/feedback/welcome/error), `timestamp`, `query`, `tenant_id`, `user_id`, `user_name`, `conversation_id`, `response_preview`, `citations_count`, `duration_ms`, `feedback_value`, `feedback_note`, `input_tokens`, `output_tokens`, and `error`.

### Audit queries and reporting

Use the MCP tools when you want structured reporting instead of raw container logs.

Common reporting tasks:
- **Last 24 hours report**: ask the MCP server for `query_audit_log(days_back=1, limit=500)`, then summarize counts, active users, active tenants, top queries, feedback, errors, and average response times.
- **Feedback review**: use `get_user_feedback(days_back=30)` to inspect `feedback_value` and `feedback_note` for recent responses.
- **Tenant activity**: use `list_tenants(month="YYYY-MM")` to compare usage across tenants.
- **User activity**: use `list_users(month="YYYY-MM")` to see who is using the bot, query volume, feedback counts, and last activity.
- **Monthly stats**: use `get_audit_stats(month="YYYY-MM")` or the resource `audit://YYYY-MM/stats`.
- **Conversation inspection**: use `get_conversation_history(conversation_id)` when debugging a specific thread.

Example prompts for Claude/Cursor:
- `Give me a daily report for the last 24 hours: queries, users, tenants, feedback, errors, and performance.`
- `Show me all negative feedback from the last 7 days with notes.`
- `Which tenants were active this month, and how many queries came from each?`
- `List the most recent user queries from the last 3 days.`

Emailing reports:
- Reports can be emailed through Microsoft Graph once the sending app has `Mail.Send`.
- The current setup successfully sent mail through the existing bot app registration after granting Microsoft Graph application permission `Mail.Send`.
- If you want audit/report tooling to resolve missing `user_name` values from `user_id`, grant the app Microsoft Graph application permission `User.Read.All` (minimal recommended) with admin consent. Without it, reports still work and simply leave unresolved names blank.
- For cross-tenant reporting, the home tenant app registration must request `User.Read.All`, and each external tenant must create/consent the multi-tenant enterprise app before app-only user lookups will work there.
- The report script resolves names against each audit event's `tenant_id`, but Cosmos DB access still uses the home tenant (`86804602-62ad-45b3-94ba-f4b22d000e86`). If Azure CLI is switched to another tenant for debugging, switch back before running audit/Cosmos queries.
- Recommended pattern: generate the report from MCP audit data first, then send through Graph using the bot app credentials rather than Outlook desktop automation.

## Daily ops pipeline (automated)

A non-interactive sibling of the `fhs-daily-ops` skill runs unattended every day from an Azure Container Apps Job. It generates the audit report, applies the same H0-H6 heuristics, opens GitHub issues for critical findings, commits the report + REGISTRY update to the repo, and emails a summary.

### Architecture
- **Trigger**: Azure Container Apps Job `hartman-fhs-daily-ops` in `rg-agents-payg` (cron, default `0 6 * * *` UTC)
- **Image**: same `acragentspayg.azurecr.io/hartman-fhs:vN` as the bot, with command override `python -X utf8 -m src.pipelines.daily_pipeline`
- **Code**: `src/pipelines/` (`config.py`, `heuristics.py`, `github_client.py`, `registry_writer.py`, `daily_pipeline.py`)
- **Tests**: `tests/pipelines/` (37 tests; run with `python -X utf8 -m pytest tests/pipelines/ -q`)
- **Infra scripts**: `infrastructure/aca_job_create.ps1` (one-time create), `infrastructure/aca_job_update.ps1` (image bumps + config changes)

### Required env vars on the job
In addition to the existing `COSMOS_*`, `BOT_APP_*`, `GRAPH_TENANT_ID`:
- `GITHUB_TOKEN` (secret) — fine-grained PAT on `Adva-Solutions/Hartman-FHS-Agent` with `Contents: R/W` + `Issues: R/W`
- `GITHUB_REPO=Adva-Solutions/Hartman-FHS-Agent`
- `GITHUB_BRANCH=main`
- `GITHUB_AUTO_ISSUES=true` — kill-switch; set `false` to suppress issue creation while keeping commits + email
- `PIPELINE_DAYS_BACK=1` — audit window
- `PIPELINE_OUTPUT_DIR=/tmp/reports` — ephemeral; the pipeline reads `reports/REGISTRY.md` directly from GitHub when no local copy exists
- `PIPELINE_EMAIL_FROM=noam@advas.ai`
- `PIPELINE_EMAIL_TO=noam@advas.ai`
- `PIPELINE_DRY_RUN=false`

### Create the job (one-off)
```powershell
$env:GITHUB_TOKEN   = "ghp_xxx"
$env:COSMOS_KEY     = "<primary key>"
$env:COSMOS_ENDPOINT = "https://hartman-rag-cosmos.documents.azure.com:443/"
$envId = az containerapp show -n hartman-fhs -g rg-agents-payg --query properties.environmentId -o tsv
.\infrastructure\aca_job_create.ps1 -ImageTag v32 -EnvironmentId $envId
```

### Bump the image after each `fhs-deploy`
```powershell
.\infrastructure\aca_job_update.ps1 -ImageTag v33
```

### Manual one-off run (no waiting for cron)
```powershell
az containerapp job start --name hartman-fhs-daily-ops --resource-group rg-agents-payg
az containerapp job execution list --name hartman-fhs-daily-ops --resource-group rg-agents-payg --output table
```

### Kill-switches
- **Pause issue creation only** (still email + commit reports):
  ```powershell
  .\infrastructure\aca_job_update.ps1 -GithubAutoIssues "false"
  ```
- **Pause the whole pipeline** (deactivate the schedule trigger):
  ```bash
  az containerapp job stop --name hartman-fhs-daily-ops --resource-group rg-agents-payg
  ```
- **Resume**: re-run `aca_job_update.ps1` with the new image tag, then `az containerapp job start ...` for verification.

### Local dry-run
```bash
$env:PIPELINE_DRY_RUN = "true"
python -X utf8 -m src.pipelines.daily_pipeline
```
With `PIPELINE_DRY_RUN=true`, the pipeline still generates report files and runs heuristics, but skips `gh issue create`, the GitHub commit, and the email send. Use this to sanity-check changes before bumping the job image.

### Coordination with the interactive skills
- The interactive `fhs-daily-ops` skill is for ad-hoc / on-demand triage with a human in the loop.
- The pipeline runs on schedule and only auto-acts on `critical` heuristics. `warning` / `info` candidates land in the report but are NOT auto-opened — the operator promotes them through `fhs-daily-ops` if needed.
- Both paths share the same heuristics file (`src/pipelines/heuristics.py` mirrors `.claude/skills/fhs-daily-ops/references/issue-heuristics.md`) and the same registry writer, so artifacts are consistent across paths.
- `fhs-deploy` should re-run `infrastructure/aca_job_update.ps1 -ImageTag <new>` after each container bump so the daily run uses the latest code.

## Coding Standards
- Python 3.12+, async/await throughout
- Type hints on every function
- Pydantic models for all contracts
- structlog for JSON logging
- tenacity for retries with exponential backoff
- Direct HTTP via httpx (avoid SDKs that hang on Windows)
- One concern per file, max ~300 lines
- Conventional commits
