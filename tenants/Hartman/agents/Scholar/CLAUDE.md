# Hartman Scholar Agent

## What This Is

A M365 Copilot Custom Engine Agent that supports scholars writing for *Reshit* (ראשית), a peer-reviewed journal of Jewish studies published by the Shalom Hartman Institute.

Scholars work with the agent across the full arc of a project — discovery, source compilation, argument development, drafting, editing, translating, and full article generation — through Copilot chat. Source documents (their drafts) and reference documents (published works) come in via SharePoint attachments. The agent persists per-scholar memory and named projects across conversations.

## Architecture

- **Deployment:** Custom Engine Agent (CEA) via Bot Framework — same pattern as Hartman-Copilot-RAG
- **Server:** Unified FastAPI (REST API + Bot Framework `/api/messages` on same instance)
- **Conversation engine:** Microsoft Agent Framework (MAF) v1.0 `HandoffBuilder` workflow with a `TriageAgent` plus 8 specialized agents (Discovery, SourceCompilation, Argument, Drafting, Editor, Translator, Formatting, FullPipeline). The 3-stage Ingest → Plan → Generate pipeline is preserved as the FullPipelineAgent's `generate_full_article` tool — it is one of several available workflows, not the only one.
- **LLM:** Claude via Microsoft Foundry for the conversational workflow and the pipeline; abstraction layer supports multiple providers.
- **State:** Azure Cosmos DB — three containers for scholar/project memory plus the existing session container, and a `workflow_checkpoints` container for MAF checkpoint storage.
- **Documents:** SharePoint via Microsoft Graph API (delegated auth from scholar's identity).

### Persistent state machine

```
ScholarProfile  (1 per AAD user, partition /scholar_id)
   └── Project  (N per scholar, partition /scholar_id, doc id "{scholar_id}::{project_slug}")
         └── SessionState  (N per project, partition /id == conversation_id)
                └── WorkflowCheckpoint  (MAF, partition /workflow_id)
```

`SessionState` carries `scholar_id`, `active_project_id`, `workflow_pending_request_id`, and `workflow_checkpoint_id` so each turn can resume the right MAF workflow against the right project.

### Cosmos containers

| Container | Partition key | Purpose |
|---|---|---|
| `sessions` | `/id` (conversation id) | Per-conversation `SessionState` (TTL 24h) |
| `scholars` | `/scholar_id` (AAD object id) | `ScholarProfile` per user — interests, working languages, project ids |
| `projects` | `/scholar_id` | `Project` docs (`{scholar_id}::{project_slug}`) — stage, thesis, sources, plan, article, reflections log |
| `workflow_checkpoints` | `/workflow_id` (workflow name) | MAF `WorkflowCheckpoint` snapshots — enables `request_info` / multi-turn resume |
| `interaction_audits` | `/conversation_id` | Per-turn audit trail (existing) |
| `scholar-reports` | `/window_start` | Weekly and on-demand diagnostic reports over interaction-audit rows |

## Key Design Decisions

1. **Multi-agent over single intent ladder** — TriageAgent + handoff mesh replaces the rule-based `detect_intent` ladder. Each scholarly workflow has its own agent with its own prompt and tools.
2. **Explicit project switching** — no auto-detection from message content; scholar uses `list_projects` / `switch_project` / `create_project` (Triage tools).
3. **Reflection over auto-mutation** — the agent computes a `ReflectionDelta` periodically and after each turn but only patches the `Project` doc when the scholar confirms via `confirm_reflection_delta`.
4. **No RAG/embeddings** — scholarly synthesis requires full source context, not retrieved chunks.
5. **Plan-first pipeline preserved** — when the scholar asks for a full article, FullPipelineAgent runs the existing Ingest → Plan → Generate pipeline (`run_stage0/1/2`); fast path still kicks in when total input < 60 % of the context limit.
6. **Source vs Reference** — user drafts (synthesize FROM) vs published works (cite TO).
7. **Direct HTTP for the pipeline; MAF SDK for the conversational workflow** — pipeline LLM calls remain raw async HTTPX (the Windows event-loop lesson from the RAG repo); the MAF SDK is used only to wire the HandoffBuilder workflow and providers.
8. **Async throughout** — all I/O is async with tenacity retry.
9. **Feature flag for rollback** — `settings.workflow_mode` toggles between `agentic` (default) and `legacy` (the old intent ladder, kept for one release).

## Project Structure

```
src/
├── agent/                      # M365 Copilot CEA
│   ├── bot.py                  # FastAPI handler + dispatcher (agentic | legacy)
│   ├── bot_agentic.py          # workflow.run() entry point for the agentic path
│   ├── workflow.py             # build_scholar_workflow() + CosmosCheckpointStorage
│   ├── repository.py           # ScholarProfile / Project Cosmos CRUD
│   ├── agents/                 # TriageAgent + 7 specialists, shared TurnContext, @tool fns
│   │   ├── factories.py
│   │   ├── tools.py
│   │   └── context.py          # contextvars-based per-turn TurnContext
│   ├── providers/              # MAF ContextProviders
│   │   ├── scholar_profile.py
│   │   ├── active_project.py
│   │   └── reflection.py
│   ├── conversation.py         # SessionState load/save (legacy intent helpers deprecated)
│   ├── delivery.py / channel.py / history.py / middleware.py / auth.py
│   └── adapter.py
├── pipeline/                   # 3-stage article generation engine (used by FullPipelineAgent)
├── llm/                        # Pluggable LLM provider abstraction (Foundry / Claude)
├── documents/                  # PDF/DOCX extraction + SharePoint resolution
├── common/                     # Config, models, Azure clients, logging
└── api/                        # REST API routes
prompts/
├── agents/                     # 10 agent prompts (triage + 8 specialists + reflection) + _persona.md
├── stage0-summarize.md         # 5 pipeline prompts (still used by FullPipelineAgent)
├── stage1-plan.md
├── stage2-generate.md
├── stage2-abstract.md
├── fast-path.md
└── conversation.md             # DEPRECATED — kept one release for diff-ability
```

## Commands

```bash
# Local dev
uv run uvicorn src.agent.app:app --reload --port 8000

# Tests
uv run pytest

# Docker
docker build -t hartman-scholar:latest .
docker run -p 8000:8000 --env-file .env hartman-scholar:latest
```

## Deployment

Weekly scholar reports use `SCHOLAR_REPORT_ENABLED`, `SCHOLAR_REPORT_RECIPIENT_EMAIL`, `SCHOLAR_REPORT_ARCHIVE_USER_ID`, `SCHOLAR_REPORT_ARCHIVE_FOLDER`, `SCHOLAR_REPORT_SEND_HOUR_UTC`, `SCHOLAR_REPORT_LLM_MODEL`, and `SCHOLAR_REPORT_ADMIN_TOKEN`.

### Docker -> Azure Container Apps

```powershell
# Build and push (increment vN tag each time)
az acr build --registry acragentspayg --image hartman-scholar:vN .

# Deploy
az containerapp update `
  --name hartman-scholar `
  --resource-group rg-agents-payg `
  --image acragentspayg.azurecr.io/hartman-scholar:vN
```

Current image repository: `acragentspayg.azurecr.io/hartman-scholar`

### Teams App Package

The Teams/Copilot app package lives under `appPackage/`:

- `appPackage/manifest.json`
- `appPackage/color.png`
- `appPackage/outline.png`
- built zip: `appPackage/hartman-scholar-app.zip`

Root repo copies of the currently preferred icon assets are also kept at:

- `color.png`
- `outline.png`

If those root files are chosen as the source of truth, copy them into `appPackage/` before rebuilding the zip.

Before every upload:

1. Bump `"version"` in `appPackage/manifest.json`
2. Rebuild `appPackage/hartman-scholar-app.zip`
3. Upload/update the tenant catalog app

Build the zip with the real bot app ID substituted into the manifest:

```powershell
python -c "
import json, zipfile
from pathlib import Path
root = Path(r'C:\Users\User\PycharmProjects\Hartman-Scholar-Agent')
app_dir = root / 'appPackage'
bot_app_id = 'd996b373-3045-430d-9872-b4e31ca65d32'
manifest = (app_dir / 'manifest.json').read_text(encoding='utf-8').replace('\${{BOT_APP_ID}}', bot_app_id)
out = app_dir / 'hartman-scholar-app.zip'
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
    z.writestr('manifest.json', manifest)
    z.write(app_dir / 'color.png', 'color.png')
    z.write(app_dir / 'outline.png', 'outline.png')
print('Done:', json.loads(manifest)['version'])
print(out)
"
```

Upload via CLI with the Microsoft Teams PowerShell module:

```powershell
Import-Module MicrosoftTeams
Connect-MicrosoftTeams -TenantId '86804602-62ad-45b3-94ba-f4b22d000e86'
Set-TeamsApp -Id '85efc964-fe53-4200-905e-00aa363581e8' -Path 'C:\Users\User\PycharmProjects\Hartman-Scholar-Agent\appPackage\hartman-scholar-app.zip'
```

Important IDs:

- Teams catalog app ID: `85efc964-fe53-4200-905e-00aa363581e8`
- Bot / external ID: `d996b373-3045-430d-9872-b4e31ca65d32`
- Tenant ID: `86804602-62ad-45b3-94ba-f4b22d000e86`

Icon refresh notes:

- About/store surfaces usually refresh first
- The All Agents/chat header can lag
- If Teams still shows the old icon, unpin/re-pin or fully restart Teams

## Related

- **Existing RAG Agent:** `C:\Users\User\PycharmProjects\Hartman-Copilot-RAG`
- **Design Spec:** `docs/` directory (copied from reshit-copilot-agent.zip)
- **Conversational redesign plan:** `docs/superpowers/specs/2026-04-21-scholar-reports-design.md`
- **Prompts:** `prompts/` directory — 10 agent prompts under `prompts/agents/` (triage, discovery, source-compilation, argument, drafting, editor, translator, formatting, full-pipeline, reflection) plus 5 pipeline prompts (`stage0-summarize.md`, `stage1-plan.md`, `stage2-generate.md`, `stage2-abstract.md`, `fast-path.md`)
- **Schemas:** `schemas/` directory (3 JSON schemas for pipeline I/O)
