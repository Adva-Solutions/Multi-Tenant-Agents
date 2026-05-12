---
name: fhs-debug
description: Diagnose live FHS Podcast Agent production issues by classifying the symptom, running the right log/audit query, and isolating root cause across the M365 Copilot bot path (Azure Container Apps, Cosmos DB, Azure AI Search, Azure OpenAI embeddings, Foundry Claude, Voxtral, Microsoft Graph). Use when the user says "FHS is broken", "the bot is down", "container error", "production issue", "what's wrong with the bot", "check container logs", "memory not working", "sources rendering badly", "Cosmos error", "the bot didn't respond", "conversation_save_failed", or any other live-production failure signal. Read-only by default; never restarts the container app or rolls back without explicit user approval. Hands off to fhs-issue-implement (via fhs-registry to open a GH issue) once the root cause is a code bug.
---

# fhs-debug

## What this skill does

Production diagnosis runbook. Mirrors and extends the "Diagnosing Issues"
section of [CLAUDE.md](../../../CLAUDE.md) into a triggerable workflow that
identifies the symptom, runs the right query, and isolates the layer at
fault.

## Hard rules

- **Read-only by default.** Never run `az containerapp restart`, `az containerapp revision deactivate`, image rollbacks, or any Cosmos write. Always ask first.
- **Never log into the user's M365 Copilot tab to "test live"** — that's the `fhs-ui-qa` skill's job. This skill investigates evidence, it doesn't generate it.
- **Always confirm the deployed image tag first.** Many "bugs" are the user looking at an old version. Run the image-tag check (recipe L1) before deeper digging.
- **Don't paste raw Cosmos keys or `COSMOS_KEY` env values into chat.** If you need to verify they exist, check truthiness only.

## Workflow

```
Task progress:
- [ ] 1. Capture the symptom in one sentence
- [ ] 2. Classify via failure-modes.md decision table
- [ ] 3. Run the matching log recipe(s) from log-recipes.md
- [ ] 4. Isolate the layer at fault (bot, Cosmos, Search, embeddings, LLM, Voxtral, Graph)
- [ ] 5. Fetch the failing conversation if applicable
- [ ] 6. Decide: code bug → fhs-issue-implement, ops issue → propose fix to user
- [ ] 7. If opening an issue, hand to fhs-registry
```

### 1. Capture the symptom

In your reply, restate the symptom in one sentence. Examples:

- "Bot returns generic 'I couldn't find anything' for queries that used to work."
- "Bot doesn't respond at all to new messages."
- "Bot's response includes the right text but no clickable sources."
- "Bot remembers the previous conversation incorrectly across new threads."
- "Daily report shows zero events for the last 24 h."

### 2. Classify

Use [references/failure-modes.md](references/failure-modes.md). The table maps symptom → likely layer → recipe IDs to run.

### 3. Run recipes

Use [references/log-recipes.md](references/log-recipes.md). Recipes are short shell snippets you can invoke directly (no edits needed). Run them in the order the failure-modes table suggests.

### 4. Isolate

Look for the gap. The successful path emits, in order:

```
bot_message_received → hybrid_search_complete → llm_response → rag_response_generated
```

Whichever event is missing is the layer that failed. `conversation_save_failed` (which fires *after* `rag_response_generated`) means the answer was generated but persistence broke — usually a Cosmos config issue, not a model issue.

### 5. Fetch the failing conversation

If the issue is reproducible from a specific conversation:

```bash
python -X utf8 scripts/daily_audit_report.py \
  --conversation-id "<conversation_id>" \
  --output-dir reports
```

Read the `latest_conversation.messages` array in the resulting JSON to see exactly what the user asked and what the bot replied.

### 6. Decide

- **Code bug** (e.g. routing error, prompt regression, schema mismatch) → propose opening a GH issue via `fhs-registry`, then hand to `fhs-issue-implement`.
- **Configuration / ops issue** (missing env var, expired key, scaled-to-zero replica) → propose the exact fix command and ask for approval before running.
- **External outage** (Foundry, Azure OpenAI, Azure Search) → tell the user, and add a row to REGISTRY.md Open issues with status `in-progress` and a note pointing to the upstream incident.

### 7. Open issue (only if code bug)

Hand to `fhs-registry` "Open a GitHub issue" with the evidence collected above.

## Discovery hints

Trigger phrases: "FHS is broken", "bot is down", "container error", "production issue", "check container logs", "memory not working", "sources rendering badly", "Cosmos error", "conversation_save_failed", "bot didn't respond", "AI search error", "Foundry timeout", "Voxtral failing", "embeddings error".
