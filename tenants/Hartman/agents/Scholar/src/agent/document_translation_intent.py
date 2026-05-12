"""Deterministic routing for attached-document translation requests."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class DocumentTranslationRequest:
    target_language: str = "en"
    source_language: str = ""


_TRANSLATION_CUES = (
    "translate",
    "translation",
    "תרגם",
    "תרגום",
    "תתרגם",
)
_DOCUMENT_CUES = (
    "document",
    "file",
    "attachment",
    "docx",
    "pdf",
    "pptx",
    "מסמך",
    "קובץ",
    "מצורף",
)


def detect_document_translation_request(
    text: str,
    *,
    has_attachments: bool,
) -> DocumentTranslationRequest | None:
    """Detect explicit requests to translate attached files.

    This intentionally requires attachments. Pasted-text translation remains a
    separate lightweight path and should never steal attached-document requests.
    """
    if not has_attachments:
        return None
    lowered = (text or "").strip().lower()
    if not lowered:
        return None
    if not any(cue in lowered for cue in _TRANSLATION_CUES):
        return None
    if not any(cue in lowered for cue in _DOCUMENT_CUES):
        return None

    if _has_explicit_target(lowered, ("hebrew", "עברית")) or "לעברית" in lowered:
        return DocumentTranslationRequest(target_language="he")
    if _has_explicit_target(lowered, ("english", "אנגלית")) or "לאנגלית" in lowered:
        return DocumentTranslationRequest(target_language="en")
    if "hebrew" in lowered or "עברית" in lowered:
        return DocumentTranslationRequest(target_language="he")
    return DocumentTranslationRequest(target_language="en")


def _has_explicit_target(text: str, languages: tuple[str, ...]) -> bool:
    """Return true for target-language phrases without matching source metadata."""
    language_pattern = "|".join(re.escape(language) for language in languages)
    return bool(
        re.search(
            rf"\b(?:to|into|in)\s+(?:the\s+)?(?:target\s+)?(?:language\s+)?(?:{language_pattern})\b",
            text,
            re.IGNORECASE,
        )
    )
