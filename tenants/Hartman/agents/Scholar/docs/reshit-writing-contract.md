# Reshit Writing Contract

This document is the shared contract for prompts, runtime validation, and developer guidance.

## Non-Negotiable Output Shape

- The article body is written in formal academic Hebrew unless the scholar explicitly requested a full English article.
- English is allowed in `title_en`, `subtitle_en`, and `abstract_en`. English citations inside footnotes are allowed.
- The final output must conform to the `ReshitArticle` shape: `title_block`, `acknowledgment`, `body.sections`, `footnotes`, `abstract_en`.
- The body must contain a coherent introduction, body sections, and conclusion.

## Reshit Article Conventions

- Hebrew title first. The Hebrew title should follow standard Reshit scholarly conventions.
- Section headers should be Hebrew: either descriptive Hebrew headers, Hebrew letters, or a hybrid structure with `מבוא` and `סיכום`.
- The body should remain predominantly Hebrew even when citing English scholarship.
- Footnotes are mandatory. Use inline markers like `[^N]` inside section text and return the corresponding structured footnotes list.
- The English abstract is a separate concluding component, not a substitute for the article body.

## Failure Conditions

Treat the generation as invalid and retry if any of the following happen:

- The body or section output is predominantly English when a Hebrew article was requested.
- Section headers are missing Hebrew for a Hebrew article.
- The model returns commentary, markdown fences, or other wrapper text instead of clean JSON.
- The article body is missing core Reshit structure or omits footnote markers entirely.

## Progress Messaging

Long generations should provide concise milestone updates:

- generation started
- section progress during drafting
- abstract / formatting finalization

These updates should be brief and should not dump schemas or raw JSON back to the user.
