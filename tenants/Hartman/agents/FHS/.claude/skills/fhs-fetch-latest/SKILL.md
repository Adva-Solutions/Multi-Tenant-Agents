---
name: fhs-fetch-latest
description: Pull the newest FHS podcast episode(s) from the YouTube playlist, stage them in SharePoint, and run the full ingestion pipeline (audio extract → Voxtral transcription → Claude enrichment → embeddings → Azure AI Search index → Cosmos manifest update). Use when the user says "fetch the latest episode", "ingest the new FHS episode", "download today's podcast", "process the latest FHS", "pull the newest episode", "trigger the latest-episode flow", "is there a new FHS episode", "ingest what's new on YouTube", or any phrasing that means "go get whatever's new on the FHS YouTube channel and put it into the bot's index". Wraps `scripts/process_latest_episode.py`. Verifies prerequisites (bgutil-provider, ffmpeg, node, Firefox cookies) before running. Always offers a dry-run first because a full ingest is 30-60 minutes per episode and consumes Voxtral + Claude + embedding tokens. Recovers from the known transient SharePoint upload-failure mode that aborts the runner. Hands off to fhs-ui-qa once ingestion completes so the new episode is verifiable in the live bot.
---

# fhs-fetch-latest

## What this skill does

Triggers the one-off "newest episode" pipeline documented in
[CLAUDE.md](../../../CLAUDE.md) under "One-off latest-episode trigger".
Wraps `scripts/process_latest_episode.py` end-to-end:

1. yt-dlp scans the FHS playlist for new videos and downloads any pending ones into `fhs_downloads/` (audio + `.info.json`).
2. New `.m4a` and `.info.json` files are uploaded to the SharePoint `Episodes` folder via Microsoft Graph.
3. The runner re-reads SharePoint metadata, picks every staged episode whose Cosmos manifest is **not** `completed`, newest first.
4. Each selected episode is run through the full ingestion pipeline (`src/ingestion/pipeline.py::ingest_episode`): audio extract → Voxtral transcription → Claude enrichment → 3072-dim embeddings → Azure AI Search index → Cosmos manifest mark `completed`.
5. On any episode failure, a summary email is sent to `noam@advas.ai` via Microsoft Graph.

A successful ingest takes **~30-60 minutes per episode** depending on
length. It also burns Voxtral + Claude + Azure OpenAI tokens, so always
offer a `--dry-run` first.

## Hard rules

- **Always run `--dry-run` first** unless the user has already explicitly
  confirmed they want a real run (e.g. "yes ingest it", "do the real
  run", "no dry-run, just go"). The dry-run still downloads + uploads,
  but skips the expensive ingestion stage.
- **Never use `--force`** without explicit user confirmation. `--force`
  re-processes every staged episode in SharePoint, not just one — that
  could mean reprocessing 130+ episodes.
- **Never delete files from `fhs_downloads/`** without telling the user.
  Old leftover downloads are evidence; if the user wants them cleaned,
  they'll say so.
- **Never restart `bgutil-provider` if it's already healthy.** Only
  `docker start` when it's stopped/exited. Restarting kills active
  yt-dlp sessions.
- **Always close the loop by reporting the YouTube ID, title, and
  upload date** of every episode that was selected and ingested. Don't
  end the turn with just a "done" message.

## Workflow

```
Task progress:
- [ ] 1. Verify prerequisites (bgutil-provider, ffmpeg, node)
- [ ] 2. Dry-run to see what would be ingested
- [ ] 3. Get user approval to run for real (skip if user already said so)
- [ ] 4. Execute real run in the background; monitor progress
- [ ] 5. Report final result with chunk counts
- [ ] 6. (Optional) Hand off to fhs-ui-qa to verify the new episode in the live bot
```

### 1. Verify prerequisites

Run all checks in one shot:

```powershell
docker ps --filter "name=bgutil-provider" --format "{{.Names}} {{.Status}}"
ffmpeg -version | Select-Object -First 1
node --version
```

If `bgutil-provider` is missing from the `docker ps` output, check if
it just needs to be started (not recreated):

```powershell
docker ps -a --filter "name=bgutil-provider" --format "{{.Names}} {{.Status}}"
```

- If it shows `Exited`, run `docker start bgutil-provider; Start-Sleep -Seconds 2; docker ps --filter "name=bgutil-provider"`.
- If it does not exist at all, create it per CLAUDE.md: `docker run --name bgutil-provider -d --init -p 4416:4416 brainicism/bgutil-ytdlp-pot-provider`.

If `ffmpeg` or `node` is missing, **stop and tell the user**. Do not try
to install them.

The runner also requires Firefox cookies (`cookiesfrombrowser=("firefox",)`
in `src/discovery/youtube_downloader.py`). If the download stage fails
with `Sign in to confirm your age` / `bot detection`, ask the user to
open Firefox and re-authenticate to YouTube before retrying.

### 2. Dry-run

```powershell
python -X utf8 scripts/process_latest_episode.py --dry-run
```

This will:
- Run yt-dlp against the playlist (downloading new episodes locally — `--dry-run` does NOT skip the download).
- Upload any new local files to SharePoint.
- List the episodes that would be ingested.
- Skip the expensive ingestion stage.

Capture the last ~60 lines of output. The relevant block looks like:

```
Playlist: 141 total | private: 3 | pending: 0 | downloaded: 0 | failed: 0
SharePoint staging: 0 uploaded | 276 skipped | 0 failed
Selecting the newest staged episodes to ingest...
Selected 1 episode(s):
  - Hopes for Israel's 78th Birthday [DZ9pNWhuNhQ] (20260423)
Dry run only — skipping ingestion.
```

If `Selected 0 episode(s)` / `No new unprocessed episodes found in
SharePoint`, tell the user nothing is pending and stop. Do not invent
work.

If the run aborts with `Aborting because the upload stage reported N
failure(s).`, follow the recovery recipes in
[references/failure-recovery.md](references/failure-recovery.md). Do
NOT proceed to step 3.

### 3. Get user approval

Show the user:
- The episode title, YouTube ID, upload date.
- Estimated time (~30-60 min per episode).
- Whether more than one episode is queued — if N>1, double-check the
  user wants all of them. The script processes them sequentially.

Wait for explicit confirmation before step 4. Skip this step only if
the user opened the conversation with explicit "real run" intent.

### 4. Real run

Always launch in the background — the foreground will time out:

```powershell
python -X utf8 scripts/process_latest_episode.py
```

Use `block_until_ms: 0` and poll with `AwaitShell`. The script writes
structured JSON logs via structlog. Watch for these milestones:

- `youtube_audio_extracted` — ffmpeg done
- `voxtral_transcription_complete` — ASR done (longest stage)
- `claude_enrichment_complete` — speakers + topics labelled
- `chunks_embedded` — embeddings written
- `index_documents_uploaded` — Azure AI Search updated
- `manifest_updated` — Cosmos marked `completed`
- Final stdout: `Done! Created N chunks for '<title>'`

Poll cadence: 2 min, then 5 min, then 10 min. If 90 minutes elapse with
no new milestone log, suspect a hang and ask the user how to proceed.

### 5. Report final result

For every successful episode, include:
- Title
- YouTube ID
- Upload date
- Chunk count
- A direct link `https://www.youtube.com/watch?v=<id>`

For any failed episode:
- Include the truncated `error_details` (first 500 chars).
- Mention whether the failure email was sent (`Failure summary emailed
  to noam@advas.ai.`) or failed (`Failure email could not be sent: ...`).

### 6. Hand off to fhs-ui-qa (optional)

If at least one episode ingested successfully, suggest:

> "New episode is in the index. Want me to run `fhs-ui-qa` against the
> live bot to confirm it answers correctly for this episode?"

Do not auto-invoke `fhs-ui-qa` — it is a separate, expensive browser
flow that the user should opt into.

## Known failure modes

See [references/failure-recovery.md](references/failure-recovery.md)
for the full recovery playbook. Quick index:

| Symptom | Root cause | Recovery |
|---------|-----------|----------|
| `Aborting because the upload stage reported N failure(s).` with empty error in `FAIL <name>` line | Transient Graph 5xx / throttle in `sharepoint_client.upload_file` (no retry logic) | Re-run dry-run; the failed file usually goes through on retry (skip-if-exists is checked first) |
| `Aborting because N metadata file(s) failed to load from SharePoint.` | Stale or corrupt `.info.json` in SharePoint `Episodes/` | Inspect `load_result.failed_files`; remove the bad entries via SharePoint Web UI |
| `Aborting because the download stage reported N failure(s).` | YouTube auth (Firefox cookies stale) or bgutil-provider down | Re-auth Firefox to YouTube + restart bgutil-provider |
| `Selected 0 episode(s)` after a known-new episode is on YouTube | Manifest already marked `completed`, OR yt-dlp failed silently | Check Cosmos `fhs-episodes` for `fhs_<id>`; check `fhs_downloads/` for the `.m4a` |
| Ingestion hangs >90 min on `voxtral_transcription` | Voxtral file upload timeout | Kill the process, check `src/ingestion/voxtral.py` for retry exhaustion, restart |

## Discovery hints

Trigger phrases (English):
- "fetch the latest episode" / "fetch the newest episode"
- "ingest the new FHS episode" / "ingest today's podcast"
- "process the latest FHS" / "process today's episode"
- "pull the newest episode"
- "trigger the latest-episode flow"
- "is there a new FHS episode" / "anything new on the channel"
- "download and ingest the new podcast"
- "run the YouTube fetch"
- "what's the latest FHS" (when context implies ingestion, not just metadata)

Hand-offs:
- Ingestion bug discovered → `fhs-debug` to triage, then `fhs-issue-implement`.
- Successful ingest of a new episode → suggest `fhs-ui-qa` for live verification.
- Recurring upload-failure pattern → open a tracked issue via `fhs-registry`.
