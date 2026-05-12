# Scholar Reports

Scholar reports are weekly and on-demand diagnostics over the app's durable interaction audit rows. They are intended for operators who need to understand what users did, what failed, and what likely needs attention.

## Scheduled Weekly Report

When `SCHOLAR_REPORT_ENABLED=true`, the app worker runs every Sunday after `SCHOLAR_REPORT_SEND_HOUR_UTC`. It reports on the prior Sunday through Saturday window.

The report is emailed to `SCHOLAR_REPORT_RECIPIENT_EMAIL`, archived as markdown under `SCHOLAR_REPORT_ARCHIVE_FOLDER`, and stored in the `scholar-reports` Cosmos container.

## Manual CLI

Preview last week without sending email:

```powershell
uv run python scripts/run_scholar_report.py --window last_week
```

Run a custom window and write markdown locally:

```powershell
uv run python scripts/run_scholar_report.py --start 2026-04-19 --end 2026-04-25 --out .tmp-scholar-report.md
```

Run a per-user investigation:

```powershell
uv run python scripts/run_scholar_report.py --window last_7_days --user "Shraga Bar-on"
```

Email and archive the report:

```powershell
uv run python scripts/run_scholar_report.py --window last_week --deliver
```

## Manual REST

Set `SCHOLAR_REPORT_ADMIN_TOKEN` in the deployment. Then call:

```powershell
curl -X POST https://<app-host>/api/reports/scholar/run ^
  -H "Authorization: Bearer <token>" ^
  -H "Content-Type: application/json" ^
  -d "{\"window\":\"last_week\",\"deliver\":false}"
```

Per-user REST:

```powershell
curl -X POST https://<app-host>/api/reports/scholar/run ^
  -H "Authorization: Bearer <token>" ^
  -H "Content-Type: application/json" ^
  -d "{\"window\":\"last_7_days\",\"user_display_name\":\"Shraga Bar-on\",\"deliver\":false}"
```

## What The Report Shows

- Executive summary from the Opus analyzer
- Interaction and user counts
- Findings by severity and category
- Evidence with interaction ids and prompt/error excerpts
- Suggested fixes
- Per-user weekly activity breakdown
- LLM token usage and call count

## Finding Categories

- `product_bug`: likely app behavior bug
- `likely_product_bug`: suspicious app behavior that needs inspection
- `environment_or_config`: deployment, Graph, Foundry, or permission issue
- `user_correctable_input`: bad filename, missing file, or unclear user input
- `delivery_failure`: email, DOCX, Drive, or chat delivery failure
- `rate_limit`: model quota or overload
- `unknown`: real issue without enough evidence for a stronger label

## Troubleshooting

- No weekly email: confirm `SCHOLAR_REPORT_ENABLED=true`, recipient/archive settings are populated, and the app is not in delegated Graph mode.
- REST returns 503: set `SCHOLAR_REPORT_ADMIN_TOKEN`.
- Report is degraded: the Opus analyzer failed twice; inspect `last_error` on the stored report.
- No per-user results: use the exact `user_display_name` or `user_aad_id` found in audit rows.
