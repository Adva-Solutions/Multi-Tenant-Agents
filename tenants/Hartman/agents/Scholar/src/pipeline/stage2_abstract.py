"""Stage 2 — Abstract: generate the English abstract after all sections are written."""

from __future__ import annotations

import json
from time import perf_counter

import structlog
from pydantic import ValidationError

from src.common.logging import pipeline_audit
from src.common.models import AbstractEN, AbstractResponsePayload
from src.llm.base import LLMProvider
from src.pipeline.prompts import load_abstract_prompt

logger = structlog.get_logger()


async def generate_abstract(
    article_text: str,
    title_he: str,
    title_en: str,
    provider: LLMProvider,
    author_info: str = "",
    fallback_provider: LLMProvider | None = None,
) -> AbstractEN:
    """Generate the English abstract for a completed article.

    Args:
        article_text: Full article text (all sections concatenated).
        title_he: Hebrew title.
        title_en: English title.
        provider: LLM provider.
        author_info: Author names and affiliations (optional).

    Returns:
        AbstractEN with the abstract text.
    """
    system_prompt = load_abstract_prompt()

    user_message = (
        f"ARTICLE TITLE:\n"
        f"Hebrew: {title_he}\n"
        f"English: {title_en}\n\n"
        f"AUTHOR(S):\n{author_info or '(not specified)'}\n\n"
        f"COMPLETE ARTICLE TEXT:\n{article_text}\n\n"
        f"Write the English abstract. Return JSON only."
    )

    started = perf_counter()
    pipeline_audit(
        "stage2_abstract",
        "started",
        provider=provider.name,
        provider_model=getattr(provider, "model", ""),
        fallback_model=getattr(fallback_provider, "model", "") if fallback_provider else "",
        article_chars=len(article_text),
        response_schema="AbstractResponsePayload",
    )
    try:
        result = await provider.complete(
            system_prompt=system_prompt,
            user_message=user_message,
            response_format="json",
            max_tokens=1000,
            temperature=0.3,
            response_model=AbstractResponsePayload,
        )
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        pipeline_audit(
            "stage2_abstract",
            "failed_attempt",
            provider=provider.name,
            provider_model=getattr(provider, "model", ""),
            error_type=type(exc).__name__,
            response_schema="AbstractResponsePayload",
        )
        if fallback_provider is None or fallback_provider is provider:
            raise
        logger.warning("abstract_generation_fallback", error=str(exc))
        result = await fallback_provider.complete(
            system_prompt=system_prompt,
            user_message=user_message,
            response_format="json",
            max_tokens=1000,
            temperature=0.1,
            response_model=AbstractResponsePayload,
        )

    payload = AbstractResponsePayload.model_validate(result)
    text = payload.abstract_en.text

    logger.info("abstract_generated", length=len(text), elapsed_ms=int((perf_counter() - started) * 1000))
    pipeline_audit(
        "stage2_abstract",
        "completed",
        length=len(text),
        elapsed_ms=int((perf_counter() - started) * 1000),
        response_schema="AbstractEN",
    )

    return payload.abstract_en
