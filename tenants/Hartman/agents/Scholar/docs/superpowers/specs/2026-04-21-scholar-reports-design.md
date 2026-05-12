# Scholar Reports Design

## Goal
Add a new in-app `scholar_reports` subsystem that compiles and delivers a deeper daily scholar interaction report, supports custom analysis windows on demand, diagnoses likely product issues from interaction audits, preserves Hebrew prompts correctly, and is available through a shared project skill for all agents working in this repository.

## Why A Separate Subsystem
The existing `manager_reports` flow is a lightweight operational digest. The new scholar report needs materially different behavior:

- richer issue diagnosis, not just counts
- custom windows such as daily, weekly, and explicit date ranges
- Hebrew-aware prompt handling and analysis
- user-by-user incident surfacing
- stronger differentiation between product bugs, environment/config issues, user-correctable issues, and test traffic
- its own delivery settings and archive location

Because of that, this should be implemented as a sibling subsystem rather than an extension of `manager_reports`.

## Architecture

### Core Shape
Add a new `src/agent/scholar_reports.py` module with its own:

- report compiler
- issue analyzer
- daily worker
- delivery/archive flow
- on-demand timespan entrypoints

Extract shared interaction-audit query helpers from `manager_reports` into reusable lower-level helpers so both reporting subsystems can use the same audit source cleanly.

### Boundaries
- `manager_reports`: keep current simple daily operational digest behavior
- `scholar_reports`: deep scholar-focused analysis
- shared audit query layer: date-window selection, interaction loading, grouping helpers

This keeps the current manager flow stable and allows the scholar flow to evolve independently.

## Data Sources
The system should use durable `interaction-audit` rows as the source of truth. Analysis must be based on the full interaction rows, not only on precomputed daily summaries.

Each report should inspect:

- user display name
- user AAD ID
- prompt text
- assistant response
- intent
- session status before/after
- response delivery status
- resolved documents
- artifacts
- error details
- timestamps

Hebrew prompts must be preserved exactly as stored and handled as first-class analysis input.

## Scholar Report Output

### Executive Summary
The top of the report should include:

- report window
- total interactions
- unique users
- counts by high-level intent
- count of article plans produced
- count of article generations completed
- count of delivery failures
- count of likely product bugs
- count of likely environment/config issues
- count of likely user-correctable input issues
- count of likely test interactions

### Findings Section
The report should surface findings ordered by severity and impact.

Each finding should include:

- finding title
- classification
- evidence summary
- affected users
- affected conversations count
- representative prompt excerpts
- suggested fix
- confidence level

### Incident Table
Include a compact incident table with one row per noteworthy problematic interaction or grouped issue cluster:

- user
- requested outcome
- what happened
- category
- likely fix

### Prompt Analysis
The report should preserve representative prompt excerpts, including Hebrew, and use them in diagnostics. This is important both for filename extraction failures and intent-routing failures.

## Issue Classification Model
The analyzer should be deterministic first and optionally summarized second.

### Deterministic Categories
At minimum:

- `product_bug`
- `likely_product_bug`
- `environment_or_config`
- `user_correctable_input`
- `delivery_failure`
- `rate_limit`
- `test_traffic`
- `unknown`

### Initial Rules
Known patterns that should be classified explicitly:

1. Hebrew filename extraction bug:
   prompts where the missing-file message echoes a full sentence ending in a filename instead of the filename itself

2. Plan-vs-generate intent routing bug:
   `awaiting_approval` interactions where Hebrew prompt text clearly asks for the full article but the assistant replies with a plan revision prompt

3. Missing delegated access:
   sign-in / delegated token blockers

4. SharePoint/OneDrive lookup misses:
   referenced file genuinely not found

5. Rate-limit failures:
   `429` / `RateLimitReached`

6. Generic pipeline failures:
   interactions with resolved documents followed by generic processing failure

7. Test traffic:
   known synthetic user IDs, test conversations, or explicit e2e markers

The deterministic layer should produce structured findings. If an LLM is used at all, it should only summarize already-classified evidence rather than invent diagnoses.

## Delivery And Storage

### Delivery
Scholar reports should use separate delivery settings from manager reports:

- enabled flag
- recipient email
- archive user ID
- archive folder
- send hour UTC
- poll interval

Default delivery mode:

- email summary text
- archive full markdown report to drive
- store compiled report in Cosmos

### Storage
Use a separate Cosmos container for scholar reports rather than sharing the manager report container. The records have a different purpose and will likely grow different metadata over time.

Recommended record shape:

- report ID
- record type
- report kind
- window start / end
- scheduled vs on-demand
- status
- summary text
- detail markdown
- structured findings
- interaction IDs
- generated timestamp
- delivery metadata
- last error

## Daily Trigger
The daily trigger should run inside the app, next to the existing reporting worker model, not as a Cursor hook or external scheduler.

### Required Behavior
- compile the prior day scholar report once the configured UTC hour is reached
- deliver email summary and archive the full report
- persist the report record
- avoid duplicate sends if the day was already completed

### Improvement Over Current Manager Flow
The worker should backfill missing report dates rather than only considering yesterday. If the app was down or the worker was disabled, it should catch up missing scholar reports up to a bounded lookback window.

## On-Demand Timespan Support
The subsystem should expose a programmatic entrypoint that supports:

- default daily window
- `today`
- `yesterday`
- `last_7_days`
- `last_week`
- explicit `start_date` / `end_date`

The same compile/analyze logic must be reused for both scheduled and on-demand generation.

## Project Skill
Create a project skill under `.cursor/skills/` so all agents working in this repo can discover and use the scholar reporting workflow.

The skill should instruct agents to:

- use the in-app scholar report pathway rather than one-off shell snippets
- support custom windows when the user asks
- inspect full interaction rows, not just summary counts
- preserve Hebrew prompt meaning and diagnose Hebrew-specific issues
- distinguish product bugs from configuration issues and noisy/test rows
- return a structured report with summary, findings, affected users, prompt excerpts, and suggested fixes

Trigger terms should include phrases like:

- scholar report
- daily scholar report
- weekly scholar report
- usage report
- analyze interactions
- analyze last week
- diagnose issues from usage

## Configuration
Add separate config for scholar reports. Expected fields:

- scholar report enabled flag
- scholar report recipient email
- scholar report archive user ID
- scholar report archive folder
- scholar report send hour UTC
- scholar report poll seconds
- scholar report TTL
- scholar report container name
- scholar report backfill lookback days

Infrastructure should expose matching deployment parameters.

## Testing
Add focused tests for:

- date-window normalization
- backfill behavior
- daily worker idempotency
- delivery/archive behavior
- issue categorization
- Hebrew prompt preservation
- Hebrew filename extraction signature recognition
- plan-vs-generate misrouting recognition
- custom timespan compilation
- test traffic labeling

## Risks
- report logic may become too heuristic if categorization is not clearly layered
- using an LLM too early in diagnosis could reduce trustworthiness
- report records may grow large if prompt excerpts are not bounded
- backfill behavior must avoid duplicate emails

## Recommendation
Implement the scholar report as a separate subsystem with shared audit-query helpers, deterministic issue categorization, separate delivery settings, in-app daily scheduling with backfill, and a shared project skill under `.cursor/skills/`.
