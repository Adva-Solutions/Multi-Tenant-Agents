# Issue heuristics for the FHS daily audit report

Apply these in order. Each rule operates on the JSON saved by
`scripts/daily_audit_report.py`. Use the `daily_summary.top_queries`,
`focus.feedback`, `focus.latest_conversation.messages`, and the raw event
list (visible in the script's underlying Cosmos query — re-fetch via the
`fhs-logs` MCP `query_audit_log` tool if richer detail is needed).

## Severity levels

- **critical** — user-visible incorrect answer, error event, or explicit negative feedback. Always triage.
- **warning** — pattern that suggests degraded quality (slow, no-citation, repeated phrasing). Worth opening if it recurs.
- **info** — interesting but not actionable on its own (e.g. a brand-new tenant appears).

## Heuristics

### H1 — Negative feedback with a note (critical)

Trigger: any event with `event_type == "feedback"` AND `feedback_value == "not_helpful"` AND non-empty `feedback_note`.

Why: a user wrote down what was wrong. Highest signal we get.

Issue body fields:
- `title`: `"Negative feedback: <first 60 chars of feedback_note>"`
- `evidence`: timestamp, conversation_id, the original `query` (look up the matching `query` event by `conversation_id`), the assistant `response_preview`, and the verbatim `feedback_note`.
- `suggested_owner_skill`: `fhs-issue-implement`

### H2 — Frustration retry phrases (critical)

Trigger: a `query` event whose text (case-insensitive) matches any of:

- `"try again"`
- `"more recent"`
- `"that's wrong"` / `"thats wrong"`
- `"that is wrong"`
- `"not what I asked"`
- `"no, I meant"` / `"no i meant"`
- `"you're wrong"` / `"youre wrong"`

…AND the same `conversation_id` had a prior `query` event in the previous turn (i.e. this is the user pushing back on the bot, not an opening message).

Why: catches dissatisfaction even when the user didn't click a thumb. Today's "latest episode" bug was caught this way ("there are more recent episodes - try again").

Issue body fields:
- `title`: `"User frustration retry: <first 60 chars of query>"`
- `evidence`: both the prior turn (bot's bad answer) and the retry (user's correction). Include both `response_preview` excerpts.
- `suggested_owner_skill`: `fhs-issue-implement`

### H3 — Zero citations on a factual query (warning)

Trigger: `event_type == "query"` AND `citations_count == 0` AND the query is factual (heuristic: contains `?`, or starts with `who`, `what`, `when`, `where`, `which`, `how`, `did`, `does`, `is`).

Why: factual questions with no citations usually mean retrieval failed or the answer was hallucinated.

Exclusions: queries that look like greetings (`"hi"`, `"hello"`, `"thanks"`, etc.) — the bot won't and shouldn't cite for those.

Issue body fields:
- `title`: `"Zero-citation factual query: <first 60 chars>"`
- `evidence`: timestamp, query, response_preview.
- `suggested_owner_skill`: `fhs-debug` (could be retrieval, could be a corpus gap)

### H4 — Slow response (warning)

Trigger: `event_type == "query"` AND `duration_ms > 25000` (25 s).

Why: M365 Copilot starts surfacing "still working…" UI around 20 s and users abandon at ~30 s.

If multiple slow events in the same window, group them into one issue.

Issue body fields:
- `title`: `"Slow query (<ms>ms): <first 60 chars>"`
- `evidence`: timestamp, duration_ms, query, response_preview, citations_count, input_tokens, output_tokens.
- `suggested_owner_skill`: `fhs-debug` (could be Cosmos memory load, Voxtral, Foundry, Azure Search — debug runbook will narrow it)

### H5 — Error events (critical)

Trigger: `event_type == "error"` OR any event with non-empty `error` field.

Issue body fields:
- `title`: `"Error: <error first 80 chars>"`
- `evidence`: full `error` string, timestamp, conversation_id (if present), the prior `query` event in the same conversation if any.
- `suggested_owner_skill`: `fhs-debug`

### H6 — Same query repeated by same user (warning)

Trigger: same user_id sends the same (or near-identical, edit distance ≤ 5) query within 10 minutes across two different conversations OR within the same conversation more than twice.

Why: usually means the answer didn't satisfy them.

Issue body fields:
- `title`: `"Repeated query: <first 60 chars>"`
- `evidence`: all timestamps + conversation_ids, the response_previews of each.
- `suggested_owner_skill`: `fhs-issue-implement`

### H7 — New tenant appears (info)

Trigger: a tenant_id appears in `month_tenants` with `query_count >= 1` that has not appeared in any prior REGISTRY.md report row.

Why: track customer growth, anticipate cross-tenant Graph permission needs (see CLAUDE.md note about `User.Read.All`).

Issue body fields:
- `title`: `"New tenant active: <tenant_id>"`
- `evidence`: tenant_id, last_active timestamp, query_count, list of distinct user_ids in that tenant.
- `suggested_owner_skill`: none (info only)

## Calibration

- If a critical issue identical to one in REGISTRY's Open or Closed table appears, deduplicate: link to the existing GH issue instead of opening a new one. Bump the existing row's "last seen" timestamp in a comment on the GH issue.
- If `total_events == 0` for the window, that itself is a critical issue (the bot has no traffic — either nobody is using it OR ingress is broken). Title: `"No audit events in last <N> day(s) — verify bot reachability"`.
