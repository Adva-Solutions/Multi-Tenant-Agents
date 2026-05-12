"""Stage 1 — Plan: produce the article blueprint from document summaries.

Single LLM call receives the document registry + user prompt and outputs
an ArticlePlan with thesis, title, sectioning, and source-to-section mapping.
"""

from __future__ import annotations

import json
from time import perf_counter

import structlog
from pydantic import ValidationError

from src.common.config import settings
from src.common.logging import pipeline_audit
from src.common.models import (
    ArticlePlan,
    DocumentRegistry,
)
from src.llm.base import LLMProvider
from src.pipeline.prompts import load_stage1_prompt

logger = structlog.get_logger()


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def _serialize_registry_for_prompt(registry: DocumentRegistry) -> str:
    """Compact the registry payload so Stage 1 spends fewer tokens on structure."""
    compact_docs: list[dict[str, object]] = []
    for doc in registry.documents:
        summary = doc.summary
        compact_docs.append(
            {
                "doc_id": doc.doc_id,
                "filename": doc.filename,
                "role": doc.role,
                "language": doc.language,
                "page_count": doc.page_count,
                "token_count": doc.token_count,
                "main_argument": _truncate(summary.main_argument if summary else "", settings.stage1_registry_argument_chars),
                "key_claims": (summary.key_claims[: settings.stage1_registry_key_claim_limit] if summary else []),
                "sections": (summary.sections[: settings.stage1_registry_section_limit] if summary else []),
                "bibliographic_info": (summary.bibliographic_info.model_dump(exclude_none=True) if summary and summary.bibliographic_info else {}),
            }
        )

    payload = {
        "total_token_count": registry.total_token_count,
        "documents": compact_docs,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _build_user_message(
    registry: DocumentRegistry,
    user_prompt: str,
    external_context: str,
    *,
    require_strict_json: bool = False,
) -> str:
    """Build the Stage 1 prompt payload with optional retry guidance."""
    registry_json = _serialize_registry_for_prompt(registry)

    context_block = ""
    if external_context:
        trimmed_context = external_context[: settings.stage1_external_context_max_chars]
        context_block = (
            f"CONVERSATION CONTEXT:\n"
            f"The following messages preceded this request and may contain "
            f"relevant context about the scholar's intentions, thesis ideas, "
            f"or feedback on earlier work:\n\n"
            f"{trimmed_context}\n\n"
        )

    retry_block = ""
    if require_strict_json:
        retry_block = (
            "IMPORTANT:\n"
            "- Return only one valid JSON object.\n"
            "- Do not wrap the JSON in markdown code fences.\n"
            "- Do not include commentary before or after the JSON.\n"
            "- Do not use ellipses, trailing commas, or placeholders.\n"
            "- Ensure every array and object is closed properly.\n\n"
        )

    return (
        f"DOCUMENT REGISTRY:\n{registry_json}\n\n"
        f"{context_block}"
        f"USER PROMPT:\n{user_prompt}\n\n"
        f"{retry_block}"
        f"Produce the article plan as JSON."
    )


async def generate_plan(
    registry: DocumentRegistry,
    user_prompt: str,
    provider: LLMProvider,
    external_context: str = "",
) -> ArticlePlan:
    """Run Stage 1: generate the article plan from document summaries.

    Args:
        registry: Document registry from Stage 0 (summaries, no full text).
        user_prompt: The scholar's instructions.
        provider: LLM provider for the planning call.
        external_context: Prior conversation messages for additional context.

    Returns:
        ArticlePlan with thesis, sections, and source mapping.
    """
    system_prompt = load_stage1_prompt()

    logger.info(
        "stage1_planning",
        documents=len(registry.documents),
        total_tokens=registry.total_token_count,
        prompt_len=len(user_prompt),
    )
    pipeline_audit(
        "stage1",
        "started",
        documents=len(registry.documents),
        total_tokens=registry.total_token_count,
        provider=provider.name,
        provider_model=getattr(provider, "model", ""),
        response_schema="ArticlePlan",
    )

    retry_limit = max(settings.stage1_plan_retry_limit, 1)
    started = perf_counter()
    for attempt in range(1, retry_limit + 1):
        user_message = _build_user_message(
            registry,
            user_prompt,
            external_context,
            require_strict_json=attempt > 1,
        )
        attempt_started = perf_counter()
        try:
            result = await provider.complete(
                system_prompt=system_prompt,
                user_message=user_message,
                response_format="json",
                max_tokens=settings.stage1_plan_max_tokens,
                temperature=0.0 if attempt > 1 else settings.stage1_plan_temperature,
                response_model=ArticlePlan,
            )
            plan = _parse_plan(result)
            _validate_plan(plan, registry)
            break
        except (json.JSONDecodeError, ValidationError) as exc:
            pipeline_audit(
                "stage1",
                "failed_attempt",
                attempt=attempt,
                error_type=type(exc).__name__,
                response_schema="ArticlePlan",
            )
            logger.warning(
                "stage1_invalid_json",
                attempt=attempt,
                retrying=attempt < retry_limit,
                error=str(exc),
                elapsed_ms=int((perf_counter() - attempt_started) * 1000),
            )
            if attempt == retry_limit:
                raise
        else:
            logger.info(
                "stage1_attempt_complete",
                attempt=attempt,
                prompt_bytes=len(user_message),
                elapsed_ms=int((perf_counter() - attempt_started) * 1000),
            )
    else:
        raise RuntimeError("Stage 1 planning exited retry loop without a plan")

    logger.info(
        "stage1_complete",
        attempt=attempt,
        thesis_len=len(plan.thesis),
        sections=len(plan.sections),
        article_type=plan.article_type,
        sectioning=plan.sectioning_system,
        elapsed_ms=int((perf_counter() - started) * 1000),
    )
    pipeline_audit(
        "stage1",
        "completed",
        thesis_len=len(plan.thesis),
        sections=len(plan.sections),
        article_type=plan.article_type,
        sectioning=plan.sectioning_system,
        elapsed_ms=int((perf_counter() - started) * 1000),
        response_schema="ArticlePlan",
    )

    return plan


def _parse_plan(data: dict) -> ArticlePlan:
    """Parse LLM JSON response into an ArticlePlan model."""
    return ArticlePlan.model_validate(data)


def _validate_plan(plan: ArticlePlan, registry: DocumentRegistry) -> None:
    """Validate that the plan makes sense given the document registry."""
    # Check all source docs are used somewhere
    source_ids = {d.doc_id for d in registry.documents if d.role == "source"}
    used_ids: set[str] = set()
    for section in plan.sections:
        used_ids.update(section.source_docs)

    unused = source_ids - used_ids
    if unused:
        logger.warning("plan_unused_sources", unused_docs=list(unused))

    # Check section count
    if len(plan.sections) < 2:
        logger.warning("plan_too_few_sections", count=len(plan.sections))
    if len(plan.sections) > 10:
        logger.warning("plan_too_many_sections", count=len(plan.sections))
