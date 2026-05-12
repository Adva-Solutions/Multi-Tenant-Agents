---
name: fhs-registry
description: Maintains the FHS ops registry — the markdown index of daily audit reports, live UI QA runs, and open/closed issues at reports/REGISTRY.md, and opens GitHub issues for actionable bugs using a standard template. Use when a daily report surfaces a new issue, when a UI QA run passes or fails, when the user asks "open an issue for this", "log this in the registry", "what issues are open", or whenever another FHS skill (fhs-daily-ops, fhs-ui-qa, fhs-debug, fhs-issue-implement) needs to record or update an entry. Append-only on existing rows except for the Status and GH issues columns. Never edits a closed row. Never opens a GitHub issue without explicit user confirmation.
---

# fhs-registry

## What this skill does

Owns two artifacts:

1. `reports/REGISTRY.md` — single markdown index, three tables (Reports, UI QA runs, Open issues) plus a Closed issues table.
2. GitHub issues in the current repo — opened on demand via `gh issue create` using a standard body template.

Other FHS skills delegate registry writes here so the format stays consistent and append-only rules are enforced in one place.

## Hard rules

- **Append-only for new rows.** Never delete rows. Never reorder rows.
- **Mutable cells on existing rows are limited to `Status` and `GH issues`.** Everything else is frozen at write time.
- **Never edit a row whose Status is `closed`.** Add a follow-up row instead.
- **Never run `gh issue create` without explicit user confirmation.** Always show the proposed title + body and ask first.
- **Never close a GH issue from the agent.** The user does that. The skill only flips REGISTRY.md status to `verified` after a successful UI QA run and to `closed` after the next clean daily-ops cycle.

## Status transitions

```
open  →  in-progress  →  fixed  →  verified  →  closed
                ↑                      ↑
        fhs-issue-implement        fhs-ui-qa
```

- `open` — discovered (by daily-ops, debug, or manually)
- `in-progress` — fhs-issue-implement is actively working it
- `fixed` — code merged + deployed (set by fhs-deploy)
- `verified` — fhs-ui-qa confirmed in the live agent against the deployed image tag
- `closed` — one full daily-ops cycle has passed with no regression; row moves to the Closed issues table

## When invoked

### "Append a report row"

Inputs: report file basename, days_back, tenant scope (`all` / `adva` / `hartman` / `<other-tenant-id>`), issues_found summary string, status.

1. Read [reports/REGISTRY.md](../../../reports/REGISTRY.md).
2. Append a single row to the Reports table.
3. Show the diff to the user before writing.

### "Append a UI QA run row"

Inputs: image_tag, manifest_version, prompts_run summary, result (`pass` / `fail` / `partial`), notes.

1. Read REGISTRY.md.
2. Append a single row to the UI QA runs table.
3. If `result` is `fail` or `partial`, also offer to open a GH issue (see below).

### "Open a GitHub issue"

Inputs: title, symptom, audit evidence, affected users/tenants, suggested fix, linked report path.

1. Read [templates/issue-body.md](templates/issue-body.md) and fill placeholders.
2. Show the user the rendered title + body. Confirm before running.
3. Run:

```bash
gh issue create \
  --label "auto-detected,audit-finding" \
  --title "<title>" \
  --body-file <rendered-temp-file>
```

4. On success, capture the issue URL. Append a new row to the Open issues section of REGISTRY.md with the URL, and update the matching Reports row's `GH issues` column.

### "Update issue status"

Inputs: issue identifier (GH URL, REGISTRY row title, or row index), new status.

1. Find the row. If it's `closed`, refuse — instruct the caller to append a new row instead.
2. Replace the `Status` cell only.
3. If transitioning to `closed`, also move the row from Open issues to the Closed issues table (cut + paste; do not duplicate).

## Templates

- [templates/REGISTRY.md](templates/REGISTRY.md) — empty registry skeleton (used only when `reports/REGISTRY.md` does not yet exist).
- [templates/issue-body.md](templates/issue-body.md) — GH issue body with placeholders.

## Discovery hints

Trigger phrases the description should match: "open an issue", "log this", "log in the registry", "track this", "what issues are open", "registry status", "close the issue", "mark as fixed", "mark as verified".
