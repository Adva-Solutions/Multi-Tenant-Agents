---
name: fhs-daily-ops
description: Generates the FHS Podcast Agent daily audit report from Cosmos `fhs-audit-log`, analyzes it for actionable issues (negative feedback, frustrated retries, zero-citation factual queries, slow responses, error events), surfaces a triage summary, and on user approval logs the run plus any issues into reports/REGISTRY.md and GitHub Issues. Use whenever the user asks for "the daily report", "fhs daily", "audit report", "what's happening with FHS", "what's new in the bot", "morning report", or wants to know whether anything has gone wrong with the agent in production. Hands off discovered issues to fhs-issue-implement on request and uses fhs-registry for all writes.
---

# fhs-daily-ops

## What this skill does

Run the daily audit report, find issues, propose actions. The orchestrator that ties together:

- [scripts/daily_audit_report.py](../../../scripts/daily_audit_report.py) (data + report generation)
- [references/issue-heuristics.md](references/issue-heuristics.md) (analysis rules)
- `fhs-registry` (recording)
- `fhs-issue-implement` (fix-now handoff, optional)

Note: an unattended sibling at [src/pipelines/daily_pipeline.py](../../../src/pipelines/daily_pipeline.py) runs the same heuristics on a daily cron via Azure Container Apps Jobs. See the "Daily ops pipeline" section in [CLAUDE.md](../../../CLAUDE.md). This skill is for human-in-the-loop runs (different windows, different filters, drilling into a specific conversation, etc.).

## Hard rules

- **Never email reports unless the user explicitly says "email it".** The script supports `--email-to` / `--email-from`; do not pass them by default.
- **Never auto-open GitHub issues.** Always show proposed titles and ask first; the actual `gh issue create` runs through `fhs-registry`.
- **Never run with `--days-back > 7`** unless the user explicitly asks. The audit log is partitioned by month and large queries are slow.
- **Always use `python -X utf8`** when invoking the script on Windows. Some report contents (Hebrew titles, smart quotes) crash the default cp1252 stdout.
- **The automated pipeline already runs daily.** Before generating a new report, check `reports/REGISTRY.md` for today's entry. If the automated pipeline already ran (look for today's date with `Status: open` or `closed`), prefer reading that report instead of regenerating. The interactive flow exists for ad-hoc / on-demand triage and for windows other than the default 1 day.

## Workflow

```
Task progress:
- [ ] 1. Generate report
- [ ] 2. Analyze report against heuristics
- [ ] 3. Present triage block to user
- [ ] 4. Get user decision (open issues / skip / register only)
- [ ] 5. Update REGISTRY.md (always)
- [ ] 6. Open GH issues (only if approved)
- [ ] 7. Optionally hand off to fhs-issue-implement
```

### 1. Generate report

Default invocation:

```bash
python -X utf8 scripts/daily_audit_report.py --days-back 1 --output-dir reports
```

Common variations:
- "last week" → `--days-back 7`
- "for the Hartman tenant" → `--tenant-id 1bdfe490-c8df-4400-91d5-6e6131539bb6`
- "for the Adva tenant" → `--tenant-id 86804602-62ad-45b3-94ba-f4b22d000e86`
- "for user <name>" → `--user-name "<name>"`
- "for conversation <id>" → `--conversation-id "<id>"`

Capture the three saved file paths (JSON, Markdown, Text) printed under "Saved Files" in the script's stdout. Read the JSON for analysis (richer than the markdown).

### 2. Analyze report

Open the saved JSON and apply the heuristics in [references/issue-heuristics.md](references/issue-heuristics.md). Each heuristic produces an `issue` dict with: `severity` (`critical` / `warning` / `info`), `title`, `evidence` (timestamp, conversation_id, query/response excerpt), `suggested_owner_skill` (`fhs-issue-implement` / `fhs-debug`).

### 3. Present triage block

Format:

```
## Daily ops triage — <date>, last <N> day(s)

**Summary**: <total_events> events · <unique_users> users · <unique_tenants> tenants · avg query <ms> ms

**Issues**: <n> total — <c> critical, <w> warning, <i> info

### Critical
- [<title>] · <timestamp> · conv `<short_id>...`
  - Evidence: "<excerpt>"
  - Suggested owner: `<skill>`

### Warning
...

### Info
...
```

If `n == 0`, say so explicitly: "No new issues detected. Daily report saved to `<path>`. Append to REGISTRY?"

### 4. Get user decision

Ask the user one structured question with these options:

- "Open GitHub issues for the critical ones and update REGISTRY"
- "Update REGISTRY only — I'll triage the issues manually"
- "Skip — don't record this run at all" (rare; only used for ad-hoc debug runs)

### 5. Update REGISTRY.md (always, unless user picked Skip)

Hand to `fhs-registry` "Append a report row" with the report file basename, days_back, tenant scope, issues_found one-line summary, and status (`closed` if zero issues, `open` if any issues found).

### 6. Open GH issues (only if approved)

For each `critical` issue, hand to `fhs-registry` "Open a GitHub issue" with the issue dict. `fhs-registry` will show the rendered body and require a second confirmation before running `gh issue create`.

### 7. Optional fix-now handoff

If the user says "fix it now" or "let's address this", invoke `fhs-issue-implement` with the issue body or the GH issue number.

## Discovery hints

Trigger phrases: "daily report", "fhs daily", "audit report", "what's happening with FHS", "what's new in the bot", "morning report", "anything bad in production", "user feedback this week", "any complaints".
