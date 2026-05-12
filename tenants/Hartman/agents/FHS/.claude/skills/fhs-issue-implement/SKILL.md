---
name: fhs-issue-implement
description: Take an FHS audit-finding or GitHub issue from "open" all the way through to "verified in production" by chaining brainstorming → writing-plans → test-driven-development → subagent-driven review → verification-before-completion → fhs-deploy → fhs-ui-qa, then updating reports/REGISTRY.md via fhs-registry. Use when the user says "fix this issue", "implement the fix", "address the audit finding", "work on issue #N", "let's fix the bug from today's report", or after fhs-daily-ops surfaces a critical issue that the user wants fixed now. Never commits without user approval, never amends a commit it didn't author this session, never pushes to main, never deploys without re-running tests first. Honors all the constraints in CLAUDE.md (Python 3.12+, async/await, type hints, Pydantic v2, structlog, tenacity, httpx, ~300 line file budget).
---

# fhs-issue-implement

## What this skill does

The full fix workflow that we ran by hand for the metadata-aware
answering bug today, packaged into a reusable skill. Composes existing
superpowers; this skill is mostly orchestration glue plus FHS-specific
constraints.

## Hard rules

- **Never commit without explicit user approval.** Always show the planned commit message first.
- **Never amend a commit you didn't author this session.** Per the global git safety protocol.
- **Never push to `main`.** Push to a feature branch and let the user open the PR (or open it via `gh pr create` only after explicit approval).
- **Never run `fhs-deploy` until all tests pass and code review is clean.** Verification before completion is non-negotiable.
- **Honor the FHS coding standards from [CLAUDE.md](../../../CLAUDE.md):** Python 3.12+, `async`/`await` throughout, type hints on every function, Pydantic v2 models for contracts, structlog for logging, tenacity for retries, direct httpx (avoid SDKs that hang on Windows), one concern per file with ~300 line budget.

## Workflow

```
Task progress:
- [ ] 1. Load the issue
- [ ] 2. Brainstorm (superpowers/brainstorming)
- [ ] 3. Write the plan (superpowers/writing-plans)
- [ ] 4. Implement TDD (superpowers/test-driven-development)
- [ ] 5. Subagent review — spec compliance + code quality
- [ ] 6. Verify (superpowers/verification-before-completion)
- [ ] 7. Code review request (superpowers/requesting-code-review)
- [ ] 8. Update REGISTRY status: open → in-progress → fixed
- [ ] 9. Hand off to fhs-deploy
- [ ] 10. Hand off to fhs-ui-qa
- [ ] 11. After UI QA passes, update REGISTRY status: fixed → verified
```

### 1. Load the issue

Three sources, in priority order:

- GitHub issue number (`gh issue view N --json title,body,labels,url`)
- REGISTRY.md row title (read [reports/REGISTRY.md](../../../reports/REGISTRY.md))
- Inline issue dict from `fhs-daily-ops` triage output

Capture: title, symptom, audit evidence, suggested fix, linked report.

### 2. Brainstorm

Invoke `superpowers/brainstorming` to confirm intent and scope. Critical
for FHS issues because many surface symptoms have multiple root causes
(e.g. "wrong latest episode" can be: manifest stale, intent classifier
miss, RAG filter wrong, or LLM ignoring the system prompt).

### 3. Write the plan

Invoke `superpowers/writing-plans` to produce a small spec. The spec
should explicitly call out:

- Affected files (cite under `src/`)
- Test files to add or modify
- Backwards-compat concerns (Cosmos schema, Search index, manifest version)
- Whether this requires `appPackage/manifest.json` bump (most don't; only manifest content changes do)

### 4. TDD implementation

Invoke `superpowers/test-driven-development`. Failing tests first:

- Unit tests live under `tests/<module>/`. Mirror source layout.
- Use pytest async style — `pytest.mark.asyncio` for async tests.
- For Cosmos / Search / Foundry / Voxtral, mock at the HTTP layer (httpx) — never call live services from tests.
- Use the existing fakes in `tests/fixtures/` if they exist for the dependency.

Then implement until tests pass. Use `superpowers/subagent-driven-development`
when there are multiple independent files to change in parallel.

### 5. Subagent review (two-stage)

This is the pattern that worked today:

- **Stage 1 — spec compliance reviewer**: a subagent reads the plan from step 3 and the diff from step 4, and answers "does this implementation deliver what the spec promised? what's missing or wrong?"
- **Stage 2 — code quality reviewer**: a separate subagent reads only the diff and answers "are there bugs, edge cases, type-system holes, FHS coding-standard violations?"

If either subagent surfaces a real issue, loop back to step 4. If both
say clean, proceed.

### 6. Verify

Invoke `superpowers/verification-before-completion`. Must pass:

- `pytest -q` (all tests, not just the new ones)
- `ruff check .` (or whichever linter the repo uses — check `pyproject.toml`)
- `mypy src/` if mypy is configured (check `pyproject.toml`)

Capture exact command output before claiming any of these passed. Evidence
before assertion.

### 7. Code review request

Invoke `superpowers/requesting-code-review` for a final human-review
checkpoint.

### 8. Update REGISTRY (in-progress → fixed)

Hand to `fhs-registry` "Update issue status" with the new status.

### 9. Deploy

Hand to `fhs-deploy`. fhs-deploy will refuse if the working tree has
uncommitted code changes, so commit first (with user approval).

### 10. Live verify

Hand to `fhs-ui-qa`. fhs-ui-qa will run the canonical prompt set against
the new image tag.

### 11. Verified

If `fhs-ui-qa` returns `pass`, hand to `fhs-registry` to flip status to
`verified` and tag the row with the deployed image tag. If `partial` or
`fail`, hand to `fhs-debug` to investigate the regression — do NOT roll
back without user approval.

## Discovery hints

Trigger phrases: "fix this issue", "implement the fix", "address the audit
finding", "work on issue", "let's fix the bug", "fix the bot", "patch the
agent", "implement the suggestion from the report".
