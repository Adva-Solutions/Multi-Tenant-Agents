# FHS Ops Registry

Single index for daily audit reports, live UI QA runs, and open issues.
Maintained by the `fhs-registry` skill. Append-only on existing rows except
for the `Status` and `GH issues` columns. Never edit a `closed` row.

## Reports

| Date | Report file | Days back | Tenant | Issues found | GH issues | Status |
|------|-------------|-----------|--------|--------------|-----------|--------|

## UI QA runs

| Date | Image tag | Manifest | Prompts run | Result | Notes |
|------|-----------|----------|-------------|--------|-------|

## Open issues

| Opened | Title | GH | Linked report | Status |
|--------|-------|----|---------------|--------|

## Closed issues

| Closed date | Title | GH | Linked report | Verified by UI QA |
|-------------|-------|----|---------------|-------------------|

## Status legend

- `open` — discovered, not yet started
- `in-progress` — `fhs-issue-implement` is actively working it
- `fixed` — code merged + deployed
- `verified` — `fhs-ui-qa` confirmed in the live agent against the deployed image tag
- `closed` — moved from `verified` to the closed table after one full daily-ops cycle with no regression
