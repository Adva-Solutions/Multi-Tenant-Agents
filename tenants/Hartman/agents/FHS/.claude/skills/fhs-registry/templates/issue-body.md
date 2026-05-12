## Symptom

<!-- One-paragraph description of the user-visible symptom. What did the user
type, what did the bot return, why is it wrong? Include the exact prompt(s)
when possible. -->

## Audit evidence

<!-- Concrete evidence from the FHS audit log (Cosmos `fhs-audit-log`). Include
ISO timestamps, conversation_id(s), tenant_id(s), and user_id(s). Quote the
relevant `query` and `response_preview` fields. -->

- Timestamp(s):
- Conversation ID(s):
- Affected query/response:

## Affected users / tenants

<!-- Who hit this and how many times. If feedback was given, quote the
feedback_note. -->

## Suggested fix

<!-- High-level direction. Link to the relevant source files. Don't write the
patch here; this issue gets handed to the `fhs-issue-implement` skill which
will spec it via `superpowers/writing-plans`. -->

## Linked report

<!-- Path under reports/ that surfaced this issue. -->

- Report: `reports/<file>.md`
- REGISTRY row date: `YYYY-MM-DD`

---

_Auto-detected by the `fhs-daily-ops` / `fhs-debug` / `fhs-ui-qa` skill. See
`.claude/skills/fhs-registry/SKILL.md` for status transition rules._
