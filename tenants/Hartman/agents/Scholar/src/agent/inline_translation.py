"""Fast path for simple inline translation requests.

This bypasses the multi-agent handoff workflow for turns where the user has
already supplied the text to translate. It keeps project switching/listing
deterministic while using a single LLM call for the translation itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import structlog

from src.agent.repository import (
    list_projects,
    load_project,
    slugify_project_id,
    touch_project,
)
from src.common.config import settings
from src.common.models import Project, SessionState
from src.llm.base import is_retryable_llm_error
from src.llm.factory import create_provider

logger = structlog.get_logger()

_HEBREW_RE = re.compile(r"[\u0590-\u05FF]")
_QUOTED_PROJECT_RE = re.compile(
    r"(?:switch(?:\s+back)?\s+to|project)\s+(?:the\s+)?(?:persistent\s+)?project\s+[\"“]([^\"”]+)[\"”]",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class InlineTranslationRequest:
    source_text: str
    target_language: str
    project_hint: str = ""
    should_list_projects: bool = False
    include_thesis: bool = False


def detect_inline_translation_request(text: str) -> InlineTranslationRequest | None:
    """Detect direct inline translation turns and extract the source text."""
    lowered = text.lower()
    if "translate" not in lowered and "translation" not in lowered:
        return None

    has_hebrew = bool(_HEBREW_RE.search(text))
    if not has_hebrew and "to hebrew" not in lowered:
        return None

    target_language = "hebrew" if "to hebrew" in lowered else "english"
    source_text = _extract_source_text(text, target_language=target_language)
    if not source_text:
        return None

    project_hint = ""
    match = _QUOTED_PROJECT_RE.search(text)
    if match:
        project_hint = match.group(1).strip()

    return InlineTranslationRequest(
        source_text=source_text,
        target_language=target_language,
        project_hint=project_hint,
        should_list_projects=("list" in lowered and "project" in lowered),
        include_thesis="thesis" in lowered,
    )


def _extract_source_text(text: str, *, target_language: str) -> str:
    if target_language == "english":
        match = _HEBREW_RE.search(text)
        return text[match.start() :].strip(" \n:") if match else ""

    marker = "translate"
    idx = text.lower().find(marker)
    return text[idx + len(marker) :].strip(" \n:") if idx >= 0 else ""


async def handle_inline_translation_request(
    request: InlineTranslationRequest,
    *,
    session: SessionState,
    scholar_id: str,
) -> str:
    """Handle inline translation with deterministic registry operations."""
    sections: list[str] = []
    active_project: Project | None = None

    if request.should_list_projects:
        projects = await list_projects(scholar_id)
        sections.append(_format_project_list(projects, session.active_project_id))

    if request.project_hint:
        active_project = await _resolve_project(scholar_id, request.project_hint)
        if active_project is not None:
            await touch_project(active_project)
            session.active_project_id = active_project.project_id
            sections.append(
                f"Switched to project `{active_project.project_id}` — \"{active_project.title}\"."
            )
        else:
            sections.append(
                f"I could not find a project matching \"{request.project_hint}\". "
                "I will still translate the inline text."
            )

    translation = await _translate_with_fallback(request)
    heading = (
        "## Translation"
        if request.target_language == "english"
        else "## תרגום"
    )
    sections.append(f"{heading}\n\n{translation}")
    return "\n\n".join(section for section in sections if section.strip())


async def _resolve_project(scholar_id: str, hint: str) -> Project | None:
    slug = slugify_project_id(hint)
    project = await load_project(scholar_id, slug)
    if project is not None:
        return project

    hint_norm = hint.strip().casefold()
    for candidate in await list_projects(scholar_id):
        if candidate.project_id.casefold() == hint_norm or candidate.title.casefold() == hint_norm:
            return candidate
    return None


def _format_project_list(projects: list[Project], active_project_id: str) -> str:
    if not projects:
        return "No saved projects were found in the project registry."
    projects.sort(key=lambda p: p.last_active_at or p.updated_at, reverse=True)
    lines = ["Saved projects:"]
    for project in projects:
        marker = " (active)" if project.project_id == active_project_id else ""
        lines.append(
            f"- `{project.project_id}`{marker} — \"{project.title}\" [{project.stage.value}]"
        )
    return "\n".join(lines)


async def _translate_with_fallback(request: InlineTranslationRequest) -> str:
    system_prompt = _translation_system_prompt(request.target_language)
    user_message = f"Translate this text to {request.target_language}:\n\n{request.source_text}"
    if request.include_thesis:
        user_message += "\n\nAfter the translation, add one concise English thesis sentence."

    primary_provider_type = settings.inline_translation_provider.strip()
    primary_model = settings.inline_translation_model.strip()
    try:
        provider = create_provider(
            primary_provider_type,
            stage="conversation",
            model=primary_model,
        )
        out = await provider.complete(
            system_prompt=system_prompt,
            user_message=user_message,
            response_format="text",
            max_tokens=1800,
            temperature=0.2,
        )
        return out if isinstance(out, str) else str(out)
    except Exception as exc:
        if not settings.inline_translation_fallback_enabled or not is_retryable_llm_error(exc):
            raise
        logger.warning(
            "inline_translation_primary_failed_retrying_fallback",
            error_type=type(exc).__name__,
            error=str(exc),
        )

    fallback_provider_type = settings.conversation_fallback_provider.strip()
    fallback_model = settings.conversation_fallback_model.strip()
    if not fallback_provider_type:
        raise RuntimeError("Inline translation fallback provider is not configured.")

    fallback = create_provider(
        fallback_provider_type,
        stage="conversation",
        model=fallback_model,
    )
    out = await fallback.complete(
        system_prompt=system_prompt,
        user_message=user_message,
        response_format="text",
        max_tokens=1800,
        temperature=0.2,
    )
    return out if isinstance(out, str) else str(out)


def _translation_system_prompt(target_language: str) -> str:
    if target_language == "hebrew":
        return (
            "Translate academic English into Reshit-style scholarly Hebrew. "
            "Use a formal register, preserve citations, and do not summarize."
        )
    return (
        "Translate Reshit-style Hebrew academic prose into precise scholarly English. "
        "Preserve biblical and rabbinic terms in transliteration where useful. "
        "Do not summarize. If the request asks for a thesis, add one concise English thesis sentence "
        "after the translation."
    )
