# Weekly Scholar Reports Design

## Goal

Add a recurring weekly scholar report plus on-demand triggers (global and per-user) so the operator can monitor what the Scholar Agent did each week, what failed, and why. Use an LLM-driven analyzer over the durable interaction-audit rows. Make every entry point well-documented and reusable from a Cursor agent, the CLI, or a remote HTTP client.

## Relationship To Existing Work

- The earlier spec at `docs/superpowers/specs/2026-04-21-scholar-reports-design.md` proposed a daily scholar report subsystem with a deterministic classifier. It was never implemented.
- This spec supersedes the cadence and analyzer choices of that spec but keeps its module boundary, separate Cosmos container, and separate delivery configuration.
- The existing `src/agent/manager_reports.py` daily manager report stays unchanged. It serves as a per-day raw transcript log; the scholar report is the diagnostic monitoring tool.

## Cadence And Windows

### Scheduled Weekly Run

- The in-app worker fires every Sunday after `SCHOLAR_REPORT_SEND_HOUR_UTC` (default 6).
- The window is the prior **Sunday through Saturday** in UTC (the Israeli work week that just ended).
- One report record per week, idempotent by id `scholar-report:{start}:{end}`.

### On-Demand Windows

The same compile path accepts named windows or explicit dates:

- `last_week` — prior Sun..Sat
- `this_week` — current Sun..today
- `last_7_days` — rolling 7-day window ending yesterday
- `today`
- `yesterday`
- explicit `start_date` and `end_date` (inclusive, ISO yyyy-mm-dd)

`resolve_window(name, *, today=None)` lives in `src/agent/reporting_shared.py` so all surfaces resolve windows the same way.

### Backfill

On every worker tick that is past Sunday send-hour, the worker:

1. Computes the prior Sun..Sat window. Compiles it if no completed record exists.
2. Walks back through `SCHOLAR_REPORT_BACKFILL_LOOKBACK_WEEKS` (default 4) and compiles any missing weekly windows.

Hard cap of 4 weeks prevents a long outage from triggering an unbounded LLM cost spike when the app comes back up.

## Access Surfaces

### Programmatic Entrypoint

`compile_scholar_report(*, start_date, end_date, schedule_kind="custom", user_aad_id=None, user_display_name=None) -> ScholarReport`

The primitive everything else calls. Returns a `ScholarReport` Pydantic record. Does not deliver — delivery is a separate explicit call.

`deliver_scholar_report(report) -> ScholarReport` sends the email, archives the markdown, persists the record.

### CLI Script

`scripts/run_scholar_report.py`

Flags:

- `--window {last_week,this_week,last_7_days,today,yesterday}`
- `--start YYYY-MM-DD --end YYYY-MM-DD`
- `--user DISPLAY_NAME_OR_AAD_ID` (resolved against the audit container by exact match against `user_display_name`, then `user_aad_id`; the CLI fails fast with a list of nearby matches if neither hits)
- `--deliver / --no-deliver` (default `--no-deliver` for safety)
- `--out PATH` (write markdown locally; in addition to optional delivery)

Loads `.env`, calls `compile_scholar_report` directly. Default safe behavior: prints summary and writes markdown to a temp file, does not email.

### REST Endpoint

`POST /api/reports/scholar/run`

Body:

```json
{
  "window": "last_week",
  "user_aad_id": "optional",
  "user_display_name": "optional",
  "deliver": false,
  "reuse_existing": false
}
```

Or, instead of `window`:

```json
{ "start_date": "2026-04-19", "end_date": "2026-04-25" }
```

Returns the `ScholarReport` JSON.

`GET /api/reports/scholar/{report_id}` returns a stored report.

Both routes require `Authorization: Bearer <SCHOLAR_REPORT_ADMIN_TOKEN>`. If the env var is empty in a deployment, the routes return HTTP 503. In-memory token-bucket rate limit of 5 compiles per minute per token.

### Scheduled Worker

`start_scholar_report_worker()` and `stop_scholar_report_worker()` mirror the manager-report worker pattern. Wired into `src/agent/app.py` lifespan. Polls every `SCHOLAR_REPORT_POLL_SECONDS` (default 300).

### Cursor Project Skill

`.cursor/skills/scholar-reporting/SKILL.md` documents the trigger phrases (`weekly report`, `scholar report`, `last week`, `analyze interactions`, `follow user X`) and tells any agent in the repo to prefer the REST/CLI path over ad-hoc shell snippets.

## Analyzer

### Pre-Filter

A single rule excludes obvious synthetic test traffic before paying LLM tokens:

- `user_aad_id` starts with `e2e-user-`
- `conversation_id` contains `live-feedback-`

Filtered rows are still counted in the report's `total_test_traffic` field but are not sent to the LLM and do not appear in findings.

### LLM Diagnosis

A single LLM call (or a chunked sequence) per compile. Model: Claude Opus via Microsoft Foundry, through the existing `src/llm/` provider abstraction. Configured via `SCHOLAR_REPORT_LLM_MODEL` (default points to the Opus deployment already used by the planning stage of the article pipeline).

**Cost note.** Opus per-token cost is meaningfully higher than Sonnet. The cost guard fields below are first-class on every report record so usage is visible after each run.

**Input shape.** Each interaction is normalized to:

- `id`, `created_at`, `user_display_name`, `user_aad_id`
- `intent`, `session_status_before`, `session_status_after`, `response_delivery_status`
- `user_prompt` truncated to ~1500 chars (Hebrew preserved verbatim)
- `assistant_response` truncated to ~1500 chars
- `error_details` truncated to ~2000 chars
- `resolved_documents` (filename + file_type only)
- `output_artifacts` (artifact_kind + status only)

Truncation is right-side and marked with `…` so the model knows content was cut.

**Chunking.** If the row count exceeds `SCHOLAR_REPORT_LLM_MAX_INTERACTIONS` (default 250), batch into chunks of that size. Each chunk gets its own analyzer call. Findings are merged across chunks by `(category, title)`; affected user lists, interaction id lists, and prompt examples are unioned (with caps on examples per finding).

**Prompt.** Lives at `prompts/scholar-report-analyzer.md` following the existing prompt-as-markdown convention. System message describes the Scholar Agent (purpose, source vs reference documents, plan→draft loop, translation/delivery flows, Hebrew-first user base, available agents). User message contains the audit batch as JSON plus the analysis instructions. For per-user reports the prompt is told to focus on that single scholar.

**Output schema.** Structured JSON via the LLM's response-format / JSON-schema features:

```json
{
  "executive_summary": "string",
  "findings": [
    {
      "title": "string",
      "category": "product_bug | likely_product_bug | environment_or_config | user_correctable_input | delivery_failure | rate_limit | unknown",
      "severity": "high | medium | low",
      "confidence": "high | medium | low",
      "summary": "string",
      "evidence": "string (cite specific behavior, quote prompts/errors, Hebrew preserved verbatim)",
      "affected_users": ["display name"],
      "affected_user_ids": ["aad id"],
      "interaction_ids": ["conv:activity"],
      "prompt_examples": ["short excerpts"],
      "suggested_fix": "string"
    }
  ],
  "per_user_notes": {
    "<user_aad_id>": "one-line summary of this scholar's week"
  }
}
```

`per_user_notes` is filled by the same analyzer call and feeds the per-user breakdown section so we don't pay for a second LLM call.

Findings are sorted by `severity_weight × len(interaction_ids)` descending before render.

**Parse failure handling.** One retry with a `JSON only` reminder. Second failure → degraded report (counts and per-user breakdown only, no findings); raw response saved to `last_error`; report is still emailed and archived.

### Cost Guard

Every `ScholarReport` record carries:

- `llm_calls`
- `llm_input_tokens`
- `llm_output_tokens`
- `llm_model`

Logged in `scholar_report_completed`. Surfaced in the report markdown footer.

## Report Output

### Email Summary (sent to `SCHOLAR_REPORT_RECIPIENT_EMAIL`)

- Title: "Hartman Scholar weekly report — Sun YYYY-MM-DD through Sat YYYY-MM-DD"
- Executive summary (one paragraph from the analyzer)
- Headline counts (total interactions, unique users, findings count by severity, test-traffic count, llm token totals)
- Top three findings (title + one-line summary + affected user count)
- Link to the archived markdown

### Archived Markdown

Filename `hartman-scholar-weekly-report-{start}-to-{end}.md` (per-user variant adds `-user-{aad_id}.md`). Uploaded to `SCHOLAR_REPORT_ARCHIVE_FOLDER` in the configured drive. Sections:

1. **Header** — window, schedule_kind, user_filter (if any), generated-at timestamp, llm cost line.
2. **Executive Summary** — analyzer's paragraph.
3. **Headline Counts** — total interactions, unique users, intents histogram (count of interactions per `intent` value), plans produced, articles generated, delivery failures, by-category counts (one row per finding category), test-traffic count.
4. **Findings** — one section per finding with all schema fields, sorted by severity × impact.
5. **Incident Table** — compact one-row-per-finding table: user · requested outcome · what happened · category · likely fix.
6. **Per-User Breakdown** — one block per active user that week, ordered by interaction count desc:
   - display name + AAD id
   - interaction count, intents histogram, failure count
   - the analyzer's one-line note (`per_user_notes[aad_id]`)
   - findings where this user appears in `affected_user_ids`
7. **Appendix: Raw Interaction IDs** — for traceability back into the audit container.

### Per-User Standalone Report

Per-user reports are **manual only** — the scheduled worker never produces them, and they are never auto-emailed unless `deliver=true` was explicit on the trigger. They are intended for ad-hoc investigation ("show me Shraga's last 30 days").

When a user filter is supplied the markdown structure differs from the global report:

1. **Header** — same fields plus `user_filter_display_name` and `user_filter_aad_id`.
2. **Executive Summary** — analyzer's paragraph, scoped to that user.
3. **User Stats** — replaces the global Headline Counts. Total interactions, intents histogram, failure count, list of conversation ids, by-category counts.
4. **Findings** — only findings where the user appears in `affected_user_ids`.
5. **Incident Table** — same shape as global, scoped to this user's findings.
6. **Appendix: Raw Interaction IDs** — same.

The Per-User Breakdown section is omitted (the entire report is the breakdown).

## Storage

### New Cosmos Container

- Name: `scholar-reports` (configurable via `COSMOS_SCHOLAR_REPORTS_CONTAINER`)
- Partition key: `/window_start`
- TTL: `SCHOLAR_REPORTS_TTL_SECONDS` (default 31_536_000 = 1 year)
- Provisioned in `infrastructure/main.bicep` next to `manager-reports`.

### Record Ids

- Global weekly: `scholar-report:{start}:{end}`
- Per-user: `scholar-report:{start}:{end}:user:{aad_id}`

Both id patterns share the same `/window_start` partition, so all reports for a given week (global plus any per-user investigations) live in the same Cosmos partition. This keeps queries for "everything that happened around week X" cheap.

### Models

In `src/common/models.py`:

- `ScholarReportFinding` — fields per the analyzer schema above.
- `PerUserBreakdown` — display_name, user_aad_id, interaction_count, intents (Counter as dict), failure_count, llm_note, finding_indices.
- `ScholarReportLLMOutput` — the parsed analyzer JSON.
- `ScholarReport` — id, record_type=`scholar_report`, schedule_kind, window_start, window_end, user_filter_aad_id, user_filter_display_name, status (reuses `ManagerReportStatus`), recipient_email, total_interactions, unique_users, total_test_traffic, executive_summary, findings, per_user_breakdowns, summary_text, detail_markdown, interaction_ids, archived_report_filename, archived_report_url, email_sent_at, archive_saved_at, compiled_at, llm_model, llm_calls, llm_input_tokens, llm_output_tokens, last_error, created_at, updated_at, ttl.

## Module Layout

- **New:** `src/agent/reporting_shared.py` — `iter_report_dates`, `query_interactions_for_window`, `resolve_window`, helpers shared with `manager_reports`.
- **New:** `src/agent/scholar_reports.py` — analyzer, compiler, delivery, worker, on-demand entrypoints.
- **New:** `src/api/routes/scholar_reports.py` — REST router.
- **New:** `prompts/scholar-report-analyzer.md` — analyzer prompt.
- **New:** `scripts/run_scholar_report.py` — CLI.
- **New:** `.cursor/skills/scholar-reporting/SKILL.md` — project skill.
- **New:** `docs/scholar-reports.md` — operator guide.
- **Modified:** `src/agent/app.py` — start/stop scholar report worker in lifespan.
- **Modified:** `src/api/__init__.py` (or wherever routers are mounted) — mount the new router.
- **Modified:** `src/common/azure_clients.py` — `get_scholar_reports_container()`.
- **Modified:** `src/common/config.py` — new settings (see below).
- **Modified:** `src/common/models.py` — new models.
- **Modified:** `infrastructure/main.bicep` — provision the new container + parameters.
- **Modified:** `.env.example` — new env vars.
- **Modified:** `CLAUDE.md` — Cosmos containers table + deployment env vars.
- **Modified:** `docs/scholar-agent-quick-start.md` — short pointer to operator guide.

## Configuration

New settings in `src/common/config.py` (and matching `.env.example` entries):

| Env var | Default | Purpose |
|---|---|---|
| `COSMOS_SCHOLAR_REPORTS_CONTAINER` | `scholar-reports` | Cosmos container name |
| `SCHOLAR_REPORTS_TTL_SECONDS` | `31536000` | TTL on report records |
| `SCHOLAR_REPORT_ENABLED` | `false` | Master flag for the weekly worker |
| `SCHOLAR_REPORT_RECIPIENT_EMAIL` | `""` | Where the weekly summary email goes |
| `SCHOLAR_REPORT_ARCHIVE_USER_ID` | `""` | Drive owner for archive uploads |
| `SCHOLAR_REPORT_ARCHIVE_FOLDER` | `Hartman Scholar Reports/Weekly` | Drive folder for archives |
| `SCHOLAR_REPORT_SEND_HOUR_UTC` | `6` | Earliest UTC hour Sunday on which the worker sends |
| `SCHOLAR_REPORT_POLL_SECONDS` | `300` | Worker tick interval |
| `SCHOLAR_REPORT_BACKFILL_LOOKBACK_WEEKS` | `4` | Hard cap on backfill compiles per tick |
| `SCHOLAR_REPORT_LLM_MODEL` | `claude-opus-4` (deployment name) | LLM used by the analyzer |
| `SCHOLAR_REPORT_LLM_MAX_INTERACTIONS` | `250` | Chunk size before splitting analyzer calls |
| `SCHOLAR_REPORT_ADMIN_TOKEN` | `""` | Bearer token required by the REST endpoints |

Bicep parameters mirror these names so they can be set per-environment at deploy time.

## Idempotency And Failure Handling

| Failure | Behavior |
|---|---|
| Audit query fails | Log `scholar_report_query_failed`, set `status=failed`, `last_error`, retry on next tick. |
| LLM call fails | One retry via existing `tenacity` pattern. Second failure → degraded report (counts + per-user breakdown only, no findings); still email + archive. |
| LLM returns invalid JSON | One retry with `JSON only` reminder. Second failure → degraded report; raw response saved to `last_error`. |
| Email send fails | Mark `status=failed`, keep compiled record. Next worker tick or manual trigger can retry only delivery (not recompile). |
| Drive upload fails | Same pattern: mark failed, keep record. |
| User filter resolves to zero rows | Compile a `no activity` report and return it. Don't email unless `deliver=true` was explicit. |
| Existing record `running` < 1 hour | Skip — another worker mid-run. |
| Existing record `running` ≥ 1 hour | Treat as crashed, recompile. |
| Manual trigger with existing completed record | Recompile and overwrite by default; `--no-overwrite` / `"reuse_existing": true` returns the cached one. |

## Logging

Structlog events (same conventions as `manager_reports`):

- `scholar_report_started` — window, schedule_kind, user_filter, total_rows
- `scholar_report_pre_filter` — kept_count, test_traffic_count
- `scholar_report_llm_call` — chunk_index, input_tokens, output_tokens, latency_ms
- `scholar_report_llm_retry` — chunk_index, attempt, reason
- `scholar_report_completed` — window, findings_count, llm_input_tokens_total, llm_output_tokens_total, archive_url
- `scholar_report_failed` — window, error
- `scholar_report_worker_started`
- `scholar_report_worker_iteration_failed`

## Testing

`tests/test_scholar_reports.py`:

- `test_resolve_window_last_week_returns_prior_sun_sat` (freeze time)
- `test_resolve_window_handles_today_yesterday_this_week_last_7_days`
- `test_iter_report_dates_inclusive`
- `test_query_interactions_for_window_loads_multiple_dates`
- `test_compile_excludes_test_traffic_before_llm`
- `test_compile_chunks_when_over_max_interactions`
- `test_compile_merges_chunked_findings_dedupe_by_title_and_category`
- `test_compile_per_user_breakdown_built_from_llm_output`
- `test_compile_with_user_filter_only_includes_matching_rows`
- `test_compile_handles_invalid_json_then_retry_then_degraded`
- `test_run_pending_weekly_only_fires_on_sunday_after_send_hour`
- `test_run_pending_weekly_idempotent_when_completed_record_exists`
- `test_run_pending_weekly_backfills_missing_weeks_within_lookback`
- `test_compile_records_token_usage`
- `test_global_weekly_id_pattern`
- `test_per_user_id_pattern`
- `test_user_filter_zero_rows_returns_no_activity_report`

`tests/test_scholar_reports_routes.py`:

- `test_run_endpoint_requires_admin_token`
- `test_run_endpoint_503_when_admin_token_unset`
- `test_run_endpoint_with_window_last_week_returns_report`
- `test_run_endpoint_with_user_filter_returns_per_user_report`
- `test_run_endpoint_deliver_true_invokes_delivery`
- `test_get_report_endpoint_returns_404_for_missing_id`
- `test_run_endpoint_rate_limit_blocks_after_5_per_minute`

`tests/test_config.py`:

- New scholar-report settings exist with the documented defaults.

`tests/test_azure_clients.py`:

- `get_scholar_reports_container()` wires the configured container name.

LLM is always mocked in tests. A separate `scripts/smoke_scholar_analyzer.py` runs the real Opus call against a hand-picked window for manual validation.

## Documentation Deliverables

- `docs/scholar-reports.md` — operator guide. Sections: what the report shows, scheduled cadence, on-demand REST examples, on-demand CLI examples, per-user runs, finding categories explained, where reports live, what the env vars mean, troubleshooting (missing report, degraded report, missing token).
- `docs/scholar-agent-quick-start.md` — add a short "Accessing the weekly report" section that points at the operator guide.
- `CLAUDE.md` — add `scholar-reports` to the Cosmos containers table; add the new env vars to the deployment notes.
- `.cursor/skills/scholar-reporting/SKILL.md` — agent-facing trigger phrases and workflow.

## Out Of Scope (YAGNI)

- Bot-side trigger ("send me a weekly report" inside Copilot chat).
- Per-user weekly emails on a schedule.
- LLM-narrated rewrites of the headline counts beyond the executive summary the analyzer already returns.
- Cross-week trend analysis ("issues that recurred from last week"). Could be added later by feeding prior reports into the prompt.

## Risks

- **Opus cost at scale.** A busy week could push token usage. Cost guard fields are surfaced in every report; if needed we can switch the model env var to Sonnet without code changes.
- **LLM hallucination of findings.** Mitigation: the prompt requires the analyzer to cite specific interaction ids and quote prompts/errors verbatim. Findings without `interaction_ids` are dropped on parse.
- **Backfill cost spike after long outage.** Hard cap of `SCHOLAR_REPORT_BACKFILL_LOOKBACK_WEEKS` (default 4) limits exposure.
- **Admin token leakage.** Token is a deployment secret, kept out of `.env.example` (only the variable name is documented), and the rate limit caps blast radius.

## Recommendation

Implement the weekly scholar report as described. Single Opus-driven analyzer pass per compile, structured JSON output, per-user breakdown built into the same call. Sunday morning weekly worker for the prior Sun..Sat window plus REST and CLI on-demand triggers (with per-user filtering) so the operator can pull a custom report at any time. Documented operator guide and Cursor skill so the workflow is discoverable.
