# fhs-fetch-latest — failure recovery recipes

All recipes assume Windows PowerShell, `cwd` is the repo root, and
`.env` is loaded by the script automatically.

## R1 — Transient SharePoint upload failure

**Symptom**

```
  FAIL J28Sg61QsoI.info.json
Aborting because the upload stage reported 1 failure(s).
```

The error string after the filename is usually whitespace because
`src/ingestion/sharepoint_stage.py` truncates `str(exc)[:80]` and a
504/throttle from Graph often serializes to an empty `repr`.

**Root cause**

`src/common/sharepoint_client.py::_upload_simple` and `_upload_large`
have no retry-on-5xx/429 logic (unlike `download_file` in the same
module, which does). A single transient Graph error aborts the runner
because `latest_episode_runner.py` raises `RuntimeError` whenever
`upload_summary.failed > 0`.

**Recovery**

1. Re-run the dry-run. The runner will skip already-uploaded files
   (`file_exists` check inside `upload_downloaded_episodes`), so the
   second attempt usually succeeds:

   ```powershell
   python -X utf8 scripts/process_latest_episode.py --dry-run
   ```

2. If it fails again on the **same** file, isolate the upload to get a
   real exception trace:

   ```powershell
   python -X utf8 -c "import asyncio, traceback; from dotenv import load_dotenv; load_dotenv(override=True); from src.common.sharepoint_client import file_exists, upload_file
   async def main():
       name='<FAILED_FILENAME>'
       path=f'fhs_downloads/{name}'
       try:
           print('exists:', await file_exists(name))
       except Exception as e:
           print('exists ERR:', repr(e))
       try:
           r=await upload_file(path, name)
           print('upload OK id=', r.get('id'))
       except Exception as e:
           print('upload ERR:', repr(e)); traceback.print_exc()
   asyncio.run(main())"
   ```

3. If the isolated upload also fails persistently:
   - Check the file is non-zero on disk: `Get-Item fhs_downloads\<name>`
   - Check Graph token still valid: re-run `await get_graph_token()` in a REPL.
   - Check the SharePoint Episodes folder isn't full / locked.

**Long-term fix**: open a GH issue via `fhs-registry` to add tenacity
retry to `upload_file` (mirror the pattern in `download_file`, lines
105-119 of `sharepoint_client.py`).

## R2 — yt-dlp authentication / bot detection

**Symptom**

```
ERROR: [youtube] <id>: Sign in to confirm you're not a bot
```

or download stage fails with `failed: N > 0`.

**Recovery**

1. Open Firefox, go to youtube.com, sign in with the account whose
   cookies the script uses (`cookiesfrombrowser=("firefox",)` in
   `src/discovery/youtube_downloader.py`).
2. Solve any captcha / 2FA prompt manually.
3. Re-run the dry-run.

If still failing, suspect bgutil-provider:

```powershell
docker ps --filter "name=bgutil-provider" --format "{{.Names}} {{.Status}}"
docker logs --tail 50 bgutil-provider
```

If logs are stale or the container exited, restart:

```powershell
docker restart bgutil-provider
```

## R3 — SharePoint metadata load failure

**Symptom**

```
Aborting because N metadata file(s) failed to load from SharePoint.
```

**Diagnosis**

```powershell
python -X utf8 -c "import asyncio; from dotenv import load_dotenv; load_dotenv(override=True); from src.ingestion.sharepoint_episode_source import load_sharepoint_episodes
async def main():
    r = await load_sharepoint_episodes()
    print('loaded:', len(r.episodes), 'failed:', len(r.failed_files))
    for f in r.failed_files:
        print(' -', f)
asyncio.run(main())"
```

**Recovery**

For each failed file, decide:
- If it's clearly corrupt (zero-byte `.info.json`) → delete from SharePoint Episodes folder via the web UI, then re-trigger the latest-fetch (the script will re-download + re-upload).
- If it's a parse error in otherwise good JSON → `fhs-debug` to inspect why `Episode.from_youtube_info` rejects it.

## R4 — Selected 0 episodes when YouTube has a new one

**Symptom**

The user knows there's a new FHS episode on the YouTube channel, but
the dry-run says `Selected 0 episode(s)` / `No new unprocessed episodes
found in SharePoint`.

**Possible causes (check in order)**

1. **Manifest already marks it `completed`** — someone (or a previous
   pipeline run) already ingested it.

   ```powershell
   python -X utf8 -c "import asyncio; from dotenv import load_dotenv; load_dotenv(override=True); from src.ingestion.manifest import get_entry
   asyncio.run(get_entry('fhs_<YT_ID>'))"
   ```

   If the entry's `ingestion_status` is `completed`, the bot already
   knows about it. To force a re-ingest, use `--force` (with user
   confirmation — it re-processes ALL staged episodes).

2. **yt-dlp silently skipped the playlist entry** — check the playlist
   summary line: `Playlist: N total | private: M | pending: P`. If
   `P=0` but a new episode definitely exists, yt-dlp may be mis-counting
   it as already downloaded. Check `fhs_downloads/` for the expected
   `<id>.m4a` and `<id>.info.json`.

3. **Episode is private / unlisted** — the `is_private_video` check in
   `src/discovery/youtube_downloader.py` skips entries with title
   `[Private video]`. Tell the user; ask them to make it public.

4. **SharePoint listing didn't include the new episode** — call
   `list_episodes()` from `src/common/sharepoint_client.py` and verify.
   If missing, the upload step never landed it; re-run the dry-run.

## R5 — Ingestion hang during real run

**Symptom**

The real-run process is alive (`Get-Process -Id <pid>` returns it) but
no new structlog event for >90 minutes.

**Diagnosis**

Tail the structlog output and look for the last logged event:

```powershell
Get-Content terminals\<task_id>.txt -Tail 100
```

Common hang points:
- `voxtral_transcription_started` with no `voxtral_transcription_complete`
  → Voxtral upload stalled. See `src/ingestion/voxtral.py`.
- `embedding_batch_started` with no completion → Azure OpenAI throttling.
  Check Azure portal for embedding RU usage.
- `index_documents_uploading` with no completion → Azure AI Search
  throttling. Check the `fhs-podcast-index` portal blade.

**Recovery**

1. Confirm with the user before killing — partial state is recoverable
   on a re-run because `ingest_episode(force=False)` is idempotent at
   the chunk level, but a kill mid-Voxtral wastes ~30 min of compute.
2. If killing: `Stop-Process -Id <pid> -Force`.
3. Re-run with `--force` only if the manifest got into a half-baked
   state (`ingestion_status` not in `completed` or `pending`).
