# Canonical UI QA prompt set

These prompts are derived from real audit-log incidents. Each one exercises
a distinct intent class in [src/retrieval/response_generator.py](../../../src/retrieval/response_generator.py).
A passing run of all four means the three known intent paths
(metadata-only, latest-episode-content, general topical RAG) and the
"frustrated retry" fallback all behave correctly.

Add a new prompt here when a fresh regression is fixed and we want to
keep it from coming back. Never delete prompts from this list.

> **Note on label-free assertions**: earlier versions of these checks looked for the literal `Metadata note:` prefix on manifest-derived answers. That prefix was removed because it read as awkward boilerplate in the Copilot UI. The assertions below now check the actual semantic invariants — does the answer mention the latest episode by title and date, do the citations point to the right YouTube ID, etc. The literal string `Metadata note:` should NEVER appear in a deployed response.

## P1 — Metadata-only "what was the most recent episode"

- **Intent class**: metadata-only (manifest lookup, no RAG)
- **Source**: surfaced in `daily-audit-2026-04-21-all-all` from a 2026-04-20 user query that received a stale answer pre-fix
- **Prompt to send (verbatim)**: `what was the most recent episode`
- **Expected first paragraph pattern**: names a specific recent episode title and at least one date (upload date and/or title date), or explicitly notes that one of those is unavailable. Should NOT include `[1]`, `[2]` style citations because no transcript chunks are retrieved. The literal label `Metadata note:` MUST NOT appear.
- **Failure signature** (regression): the response invents an episode title or date, OR it returns generic transcript hits with citations (which would mean it routed into RAG instead of the metadata path), OR it includes the literal label `Metadata note:` (regression of the implicit-labeling change).

## P2 — Latest-episode-content "I want to know what was discussed in the last episode"

- **Intent class**: latest-episode-content (manifest lookup → episode-filtered RAG → metadata woven into answer)
- **Source**: same audit transcript; this is where the v31 fix lives
- **Prompt to send (verbatim)**: `I want to know what was discussed in the last episode`
- **Expected first paragraph pattern**: identifies the latest episode by title (or YouTube ID if title unavailable) and provides a substantive RAG summary with timestamped citations of the form `[1]` / `[2]`. All cited YouTube IDs MUST match the latest episode's YouTube ID (this proves the episode filter was applied). The literal label `Metadata note:` MUST NOT appear.
- **Failure signature**: citations from multiple different episodes (means the episode filter was not applied), OR no mention of the latest episode title/ID (means the metadata flow was bypassed), OR a generic "I couldn't find" fallback, OR the literal label `Metadata note:` appearing in the answer.

## P3 — Topical RAG "how does this podcast perceive democracy and jewish values?"

- **Intent class**: general topical RAG (no metadata involvement)
- **Source**: same audit transcript; was working before the fix and must keep working after
- **Prompt to send (verbatim)**: `how does this podcast perceive democracy and jewish values?`
- **Expected first paragraph pattern**: a substantive multi-episode synthesis with citations of the form `[1]` / `[2]` drawn from at least two distinct episodes (i.e. the response is NOT silently routed into the latest-episode-content path).
- **Failure signature**: returns only one episode's content (means the metadata classifier over-fired and applied an episode filter), OR returns no citations, OR the literal label `Metadata note:` appears.

## P4 — Frustrated retry "there are more recent episodes - try again"

- **Intent class**: latest-episode-content (the retry phrase should still be classified correctly post-fix)
- **Source**: same audit transcript — the user's original frustration message
- **Prompt to send (verbatim)**: `there are more recent episodes - try again`
- **Expected first paragraph pattern**: identifies the latest episode by title and date. (This prompt does not have to return RAG content; the metadata acknowledgement is sufficient.) The literal label `Metadata note:` MUST NOT appear.
- **Failure signature**: a "what do you mean?" style clarifying question (means we lost the conversational context AND the metadata path), OR a generic "I couldn't find" fallback, OR the literal label `Metadata note:` appearing in the answer.

## Run summary format

After running all four, report as:

```
P1 metadata-only:           pass | fail
P2 latest-episode-content:  pass | fail
P3 general topical RAG:     pass | fail
P4 frustrated retry:        pass | fail

Overall: 4/4 pass
```

A run is considered `pass` only if all four pass. `partial` if 1-3 pass.
`fail` if 0 pass.
