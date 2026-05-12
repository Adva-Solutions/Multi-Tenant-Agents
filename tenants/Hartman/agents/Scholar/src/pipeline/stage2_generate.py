"""Stage 2 — Generate: write the article section-by-section.

Supports two modes:
  - Sequential (original): each section sees previous sections' text for continuity
  - Parallel (new): body sections generated concurrently for lower latency,
    while intro and conclusion remain sequential for quality
"""

from __future__ import annotations

import asyncio
import json
import re
from time import perf_counter
from typing import Awaitable, Callable

import structlog
from pydantic import ValidationError

from src.common.config import settings
from src.common.logging import pipeline_audit
from src.common.models import (
    AbstractEN,
    ArticleBody,
    ArticlePlan,
    ArticleSection,
    AuthorInfo,
    DocumentRegistry,
    Footnote,
    PlanSection,
    ReshitArticle,
    SectionGenerationPayload,
    TitleBlock,
)
from src.llm.base import LLMProvider
from src.pipeline.context_budget import calculate_budget, trim_documents_to_budget
from src.pipeline.prompts import load_stage2_prompt
from src.pipeline.stage2_abstract import generate_abstract

logger = structlog.get_logger()

ProgressCallback = Callable[[str], Awaitable[None]]


def _script_counts(text: str) -> tuple[int, int]:
    hebrew = sum(1 for ch in text if "\u0590" <= ch <= "\u05FF")
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    return hebrew, latin


def _has_hebrew(text: str) -> bool:
    return any("\u0590" <= ch <= "\u05FF" for ch in text)


def _is_predominantly_hebrew(text: str, *, minimum_hebrew_chars: int = 20) -> bool:
    hebrew, latin = _script_counts(text)
    if hebrew < minimum_hebrew_chars:
        return False
    return hebrew >= max(latin, 1)


def _footnote_markers(text: str) -> set[int]:
    return {int(match) for match in re.findall(r"\[\^(\d+)\]", text)}


def _truncate_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def _section_retry_guidance(attempt: int) -> str:
    """Return increasingly compact retry guidance for fragile section outputs."""
    if attempt <= 1:
        return ""
    if attempt == 2:
        return (
            "RETRY INSTRUCTIONS:\n"
            "- The previous output was malformed JSON or violated the Reshit contract.\n"
            "- Keep the section header and body in Hebrew.\n"
            "- Return clean JSON only, with inline [^N] markers and matching structured footnotes.\n"
            "- Keep this retry compact: target roughly 3-5 paragraphs and 4-6 footnotes.\n"
            "- Prefer paraphrase over long quotations.\n"
            "- Keep each footnote concise and citation-focused rather than discursive.\n\n"
        )
    return (
        "RETRY INSTRUCTIONS:\n"
        "- The previous output was malformed JSON or violated the Reshit contract.\n"
        "- Keep the section header and body in Hebrew.\n"
        "- Return clean JSON only, with inline [^N] markers and matching structured footnotes.\n"
        "- Use compact recovery mode: target roughly 2-4 paragraphs and 3-5 footnotes.\n"
        "- Do not use block quotes.\n"
        "- Keep each footnote to a single compact citation sentence when possible.\n"
        "- Prefer a shorter valid section over a long malformed one.\n\n"
    )


def _build_section_plan_context(plan: ArticlePlan, current_index: int) -> str:
    """Build a compact plan payload for one section generation call."""
    window = max(settings.stage2_plan_section_window, 0)
    compact_sections: list[dict[str, object]] = []
    for idx, section in enumerate(plan.sections):
        if idx == current_index or abs(idx - current_index) <= window or idx in {0, len(plan.sections) - 1}:
            compact_sections.append(
                {
                    "index": idx + 1,
                    "header": section.header,
                    "role": section.role,
                    "intent": section.intent,
                    "key_points": section.key_points[:4],
                    "current": idx == current_index,
                }
            )

    payload = {
        "title_proposal": {
            "title_he": plan.title_proposal.title_he,
            "title_en": plan.title_proposal.title_en,
        },
        "thesis": plan.thesis,
        "article_type": plan.article_type,
        "language": plan.language,
        "sectioning_system": plan.sectioning_system,
        "total_sections": len(plan.sections),
        "sections": compact_sections,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _build_abstract_context(plan: ArticlePlan, generated_sections: list[ArticleSection]) -> str:
    """Build a compact article digest for abstract generation."""
    section_summaries: list[str] = []
    for section in generated_sections[: settings.abstract_max_sections_in_context]:
        excerpt = _truncate_text(section.text.replace("\n\n", "\n"), settings.abstract_excerpt_chars_per_section)
        section_summaries.append(
            f"[{section.role}] {section.header}\n{excerpt}"
        )

    parts = [
        f"THESIS:\n{plan.thesis}",
        f"ARTICLE TYPE: {plan.article_type}",
        f"LANGUAGE: {plan.language}",
        f"SECTIONING SYSTEM: {plan.sectioning_system}",
        "SECTION DIGEST:",
        "\n\n".join(section_summaries),
    ]
    return "\n\n".join(part for part in parts if part)


def _validate_section_against_contract(
    section: ArticleSection,
    footnotes: list[Footnote],
    *,
    expected_role: str,
    expects_hebrew: bool,
    starting_footnote_number: int | None = None,
) -> list[str]:
    errors: list[str] = []

    if section.role != expected_role:
        errors.append(f"role drifted from {expected_role} to {section.role}")

    if "```" in section.text or "```" in section.header:
        errors.append("section includes markdown fences")

    if not section.text.strip():
        errors.append("section text is empty")

    if expects_hebrew:
        if not _has_hebrew(section.header):
            errors.append("section header is missing Hebrew text")
        if not _is_predominantly_hebrew(section.text):
            errors.append("section body is not predominantly Hebrew")

    markers = _footnote_markers(section.text)
    if footnotes and not markers:
        errors.append("section footnotes were returned without inline markers")

    footnote_numbers = {fn.number for fn in footnotes}
    required_markers = (
        {marker for marker in markers if marker >= starting_footnote_number}
        if starting_footnote_number is not None
        else markers
    )
    if required_markers and not required_markers.issubset(footnote_numbers):
        errors.append("some inline footnote markers are missing from the structured footnotes")

    return errors


def _validate_generated_section(
    plan: ArticlePlan,
    plan_section: PlanSection,
    section: ArticleSection,
    footnotes: list[Footnote],
    *,
    starting_footnote_number: int | None = None,
) -> list[str]:
    expects_hebrew = plan.language != "english" and plan.article_type != "english_article"
    return _validate_section_against_contract(
        section,
        footnotes,
        expected_role=plan_section.role,
        expects_hebrew=expects_hebrew,
        starting_footnote_number=starting_footnote_number,
    )


def validate_reshit_article(article: ReshitArticle) -> None:
    """Raise ValueError if the assembled article violates the shared Reshit contract."""
    errors: list[str] = []
    expects_hebrew = (
        article.title_block.language != "english"
        and article.title_block.article_type != "english_article"
    )

    if not article.title_block.title_he.strip():
        errors.append("missing Hebrew title")
    elif expects_hebrew and not _has_hebrew(article.title_block.title_he):
        errors.append("Hebrew title does not contain Hebrew text")

    if not article.title_block.title_en.strip():
        errors.append("missing English title")

    if len(article.body.sections) < 2:
        errors.append("article must contain at least two sections")

    for index, section in enumerate(article.body.sections, start=1):
        section_errors = _validate_section_against_contract(
            section,
            [fn for fn in article.footnotes if fn.number in _footnote_markers(section.text)],
            expected_role=section.role,
            expects_hebrew=expects_hebrew,
        )
        errors.extend(f"section {index}: {error}" for error in section_errors)

    if not article.abstract_en.text.strip():
        errors.append("missing English abstract")

    if errors:
        raise ValueError("; ".join(errors))


async def _emit_progress(progress_callback: ProgressCallback | None, message: str) -> None:
    if progress_callback is None:
        return
    try:
        await progress_callback(message)
    except Exception:
        logger.warning("progress_callback_failed", message=message)


def _should_emit_section_progress(completed_sections: int, total_sections: int) -> bool:
    return completed_sections in {1, 3, total_sections}


def _section_progress_message(completed_sections: int, total_sections: int) -> str:
    if completed_sections == total_sections:
        return f"I've drafted all {total_sections} sections and I'm preparing the abstract and final structure now."
    if completed_sections == 1:
        return f"I've finished the opening section and I'm moving through the rest ({completed_sections} of {total_sections})."
    if completed_sections == 3:
        return f"I'm through {completed_sections} of {total_sections} sections and the argument is taking shape."
    return f"I'm through {completed_sections} of {total_sections} sections and the argument is taking shape."


def _should_pace_section_requests(provider: LLMProvider) -> bool:
    model = getattr(provider, "model", "").lower()
    return "opus" in model and settings.stage2_opus_inter_section_delay_seconds > 0


async def _maybe_wait_before_next_section(
    provider: LLMProvider,
    *,
    completed_sections: int,
    total_sections: int,
) -> None:
    if completed_sections >= total_sections:
        return
    if not _should_pace_section_requests(provider):
        return

    delay_seconds = settings.stage2_opus_inter_section_delay_seconds
    logger.info(
        "section_generation_pacing_wait",
        completed_sections=completed_sections,
        total_sections=total_sections,
        delay_seconds=delay_seconds,
        model=getattr(provider, "model", ""),
    )
    pipeline_audit(
        "stage2_execution",
        "paced_wait",
        completed_sections=completed_sections,
        total_sections=total_sections,
        delay_seconds=delay_seconds,
        model=getattr(provider, "model", ""),
    )
    await asyncio.sleep(delay_seconds)


async def _generate_one_section(
    i: int,
    plan_section: PlanSection,
    plan: ArticlePlan,
    registry: DocumentRegistry,
    full_texts: dict[str, str],
    provider: LLMProvider,
    system_prompt: str,
    external_context: str = "",
    previous_sections_text: str = "",
    next_footnote_number: int = 1,
) -> tuple[ArticleSection, list[Footnote], int]:
    """Generate a single section. Returns (section, footnotes, next_footnote_number)."""
    started = perf_counter()
    logger.info(
        "generating_section",
        index=i + 1,
        total=len(plan.sections),
        header=plan_section.header,
        role=plan_section.role,
    )
    pipeline_audit(
        "stage2_section",
        "started",
        section_index=i + 1,
        total_sections=len(plan.sections),
        header=plan_section.header,
        role=plan_section.role,
        provider=provider.name,
        provider_model=getattr(provider, "model", ""),
        response_schema="SectionGenerationPayload",
    )

    prev_tokens = provider.count_tokens(previous_sections_text)
    budget = calculate_budget(provider, prev_tokens)

    source_texts = {
        doc_id: full_texts[doc_id]
        for doc_id in plan_section.source_docs
        if doc_id in full_texts
    }
    source_texts = trim_documents_to_budget(source_texts, budget.source_docs_budget, provider)

    ref_texts = {
        doc_id: full_texts[doc_id]
        for doc_id in plan_section.reference_docs
        if doc_id in full_texts
    }
    ref_texts = trim_documents_to_budget(ref_texts, budget.reference_docs_budget, provider)

    plan_json = _build_section_plan_context(plan, i)
    key_points = "\n".join(f"- {kp}" for kp in plan_section.key_points)

    source_docs_text = ""
    for doc_id, text in source_texts.items():
        entry = next((d for d in registry.documents if d.doc_id == doc_id), None)
        filename = entry.filename if entry else doc_id
        source_docs_text += f"--- {doc_id}: {filename} ---\n{text}\n--- END ---\n\n"

    ref_docs_text = ""
    for doc_id, text in ref_texts.items():
        entry = next((d for d in registry.documents if d.doc_id == doc_id), None)
        filename = entry.filename if entry else doc_id
        ref_docs_text += f"--- {doc_id}: {filename} ---\n{text}\n--- END ---\n\n"

    prev_sections_str = previous_sections_text if previous_sections_text else "None — this is the first section"

    context_block = ""
    if external_context:
        trimmed = external_context[: settings.stage2_external_context_max_chars]
        context_block = (
            f"CONVERSATION CONTEXT:\n"
            f"The following messages preceded this request and may contain "
            f"relevant context about the scholar's intentions:\n\n"
            f"{trimmed}\n\n"
        )

    retry_limit = max(settings.section_generation_retry_limit, 1)
    section: ArticleSection | None = None
    footnotes: list[Footnote] = []
    next_fn = next_footnote_number + 5

    for attempt in range(1, retry_limit + 1):
        retry_block = _section_retry_guidance(attempt)

        user_message = (
            f"ARTICLE PLAN:\n{plan_json}\n\n"
            f"PREVIOUSLY WRITTEN SECTIONS:\n{prev_sections_str}\n\n"
            f"CURRENT SECTION TO WRITE:\n"
            f"Section index: {i + 1}\n"
            f"Header: {plan_section.header}\n"
            f"Role: {plan_section.role}\n"
            f"Intent: {plan_section.intent}\n"
            f"Key points to make:\n{key_points}\n\n"
            f"RUNNING FOOTNOTE COUNTER: next footnote number is {next_footnote_number}\n\n"
            f"{retry_block}"
            f"{context_block}"
            f"SOURCE DOCUMENTS FOR THIS SECTION:\n{source_docs_text or 'None'}\n\n"
            f"REFERENCE DOCUMENTS FOR THIS SECTION:\n{ref_docs_text or 'None'}\n\n"
            f"Write this section now. Return JSON only."
        )

        try:
            attempt_started = perf_counter()
            result = await provider.complete(
                system_prompt=system_prompt,
                user_message=user_message,
                response_format="json",
                max_tokens=settings.section_generation_max_tokens,
                temperature=0.0 if attempt > 1 else settings.section_generation_temperature,
                response_model=SectionGenerationPayload,
            )
        except (json.JSONDecodeError, ValidationError) as exc:
            pipeline_audit(
                "stage2_section",
                "failed_attempt",
                section_index=i + 1,
                attempt=attempt,
                error_type=type(exc).__name__,
                response_schema="SectionGenerationPayload",
            )
            logger.warning(
                "section_generation_invalid_json",
                index=i + 1,
                attempt=attempt,
                retrying=attempt < retry_limit,
                error=str(exc),
                elapsed_ms=int((perf_counter() - attempt_started) * 1000),
            )
            if attempt == retry_limit:
                raise
            continue

        payload = SectionGenerationPayload.model_validate(result)
        section = payload.section
        footnotes = payload.footnotes
        next_fn = payload.next_footnote_number or (next_footnote_number + 5)

        validation_errors = _validate_generated_section(
            plan,
            plan_section,
            section,
            footnotes,
            starting_footnote_number=next_footnote_number,
        )
        if not validation_errors:
            break

        logger.warning(
            "section_generation_invalid",
            index=i + 1,
            attempt=attempt,
            retrying=attempt < retry_limit,
            errors=validation_errors,
            elapsed_ms=int((perf_counter() - attempt_started) * 1000),
        )
        pipeline_audit(
            "stage2_section",
            "failed_attempt",
            section_index=i + 1,
            attempt=attempt,
            error_type="ContractValidationError",
            validation_errors=validation_errors,
            response_schema="SectionGenerationPayload",
        )
        if attempt == retry_limit:
            raise ValueError(
                f"Section {i + 1} failed Reshit validation: {'; '.join(validation_errors)}"
            )

    logger.info(
        "section_generated",
        index=i + 1,
        header=section.header,
        text_len=len(section.text),
        footnotes=len(footnotes),
        next_fn=next_fn,
        elapsed_ms=int((perf_counter() - started) * 1000),
        plan_context_len=len(plan_json),
        source_docs_len=len(source_docs_text),
        reference_docs_len=len(ref_docs_text),
    )
    pipeline_audit(
        "stage2_section",
        "completed",
        section_index=i + 1,
        header=section.header,
        footnotes=len(footnotes),
        next_footnote_number=next_fn,
        elapsed_ms=int((perf_counter() - started) * 1000),
        response_schema="SectionGenerationPayload",
    )

    return section, footnotes, next_fn


async def generate_staged(
    plan: ArticlePlan,
    registry: DocumentRegistry,
    full_texts: dict[str, str],
    user_prompt: str,
    provider: LLMProvider,
    external_context: str = "",
    progress_callback: ProgressCallback | None = None,
    abstract_provider: LLMProvider | None = None,
) -> ReshitArticle:
    """Original sequential generation: each section sees all previous sections."""
    generated_sections, all_footnotes = await generate_sections_sequential(
        plan=plan,
        registry=registry,
        full_texts=full_texts,
        provider=provider,
        external_context=external_context,
        progress_callback=progress_callback,
    )
    await _emit_progress(progress_callback, "I've drafted the sections. I'm preparing the abstract and final structure now.")
    abstract = await generate_article_abstract(
        plan,
        generated_sections,
        abstract_provider or provider,
        fallback_provider=provider if abstract_provider and abstract_provider is not provider else None,
    )
    return assemble_article(plan, generated_sections, all_footnotes, abstract)


async def generate_sections_sequential(
    plan: ArticlePlan,
    registry: DocumentRegistry,
    full_texts: dict[str, str],
    provider: LLMProvider,
    external_context: str = "",
    progress_callback: ProgressCallback | None = None,
) -> tuple[list[ArticleSection], list[Footnote]]:
    """Generate all sections sequentially."""
    system_prompt = load_stage2_prompt()

    generated_sections: list[ArticleSection] = []
    all_footnotes: list[Footnote] = []
    next_footnote_number = 1
    previous_sections_text = ""
    completed_sections = 0

    for i, plan_section in enumerate(plan.sections):
        section, footnotes, next_footnote_number = await _generate_one_section(
            i=i,
            plan_section=plan_section,
            plan=plan,
            registry=registry,
            full_texts=full_texts,
            provider=provider,
            system_prompt=system_prompt,
            external_context=external_context,
            previous_sections_text=previous_sections_text,
            next_footnote_number=next_footnote_number,
        )
        generated_sections.append(section)
        all_footnotes.extend(footnotes)
        previous_sections_text += f"\n\n## {section.header}\n{section.text}"
        completed_sections += 1
        if _should_emit_section_progress(completed_sections, len(plan.sections)):
            await _emit_progress(
                progress_callback,
                _section_progress_message(completed_sections, len(plan.sections)),
            )
        await _maybe_wait_before_next_section(
            provider,
            completed_sections=completed_sections,
            total_sections=len(plan.sections),
        )

    return generated_sections, all_footnotes


async def generate_staged_parallel(
    plan: ArticlePlan,
    registry: DocumentRegistry,
    full_texts: dict[str, str],
    user_prompt: str,
    provider: LLMProvider,
    external_context: str = "",
    progress_callback: ProgressCallback | None = None,
    abstract_provider: LLMProvider | None = None,
) -> ReshitArticle:
    """Parallel generation: intro sequential, body sections concurrent, conclusion sequential.

    Body sections each receive the plan context (which describes all sections) but
    NOT the generated text of sibling sections. This trades minor cross-section
    coherence for 2-4x faster generation.
    """
    started = perf_counter()
    generated_sections, all_footnotes = await generate_sections_parallel(
        plan=plan,
        registry=registry,
        full_texts=full_texts,
        provider=provider,
        external_context=external_context,
        progress_callback=progress_callback,
    )
    await _emit_progress(progress_callback, "I've drafted the sections. I'm preparing the abstract and final structure now.")
    abstract = await generate_article_abstract(
        plan,
        generated_sections,
        abstract_provider or provider,
        fallback_provider=provider if abstract_provider and abstract_provider is not provider else None,
    )
    logger.info(
        "stage2_generation_complete",
        sections=len(generated_sections),
        footnotes=len(all_footnotes),
        elapsed_ms=int((perf_counter() - started) * 1000),
    )
    return assemble_article(plan, generated_sections, all_footnotes, abstract)


async def generate_sections_parallel(
    plan: ArticlePlan,
    registry: DocumentRegistry,
    full_texts: dict[str, str],
    provider: LLMProvider,
    external_context: str = "",
    progress_callback: ProgressCallback | None = None,
) -> tuple[list[ArticleSection], list[Footnote]]:
    """Generate sections with sequential intro/conclusion and parallel body."""
    system_prompt = load_stage2_prompt()

    intro_sections = [s for s in plan.sections if s.role == "introduction"]
    body_sections = [s for s in plan.sections if s.role == "body"]
    conclusion_sections = [s for s in plan.sections if s.role == "conclusion"]

    generated_sections: list[ArticleSection] = []
    all_footnotes: list[Footnote] = []
    next_footnote_number = 1
    previous_sections_text = ""
    completed_sections = 0

    for plan_section in intro_sections:
        i = plan.sections.index(plan_section)
        section, footnotes, next_footnote_number = await _generate_one_section(
            i=i,
            plan_section=plan_section,
            plan=plan,
            registry=registry,
            full_texts=full_texts,
            provider=provider,
            system_prompt=system_prompt,
            external_context=external_context,
            previous_sections_text=previous_sections_text,
            next_footnote_number=next_footnote_number,
        )
        generated_sections.append(section)
        all_footnotes.extend(footnotes)
        previous_sections_text += f"\n\n## {section.header}\n{section.text}"
        completed_sections += 1
        if _should_emit_section_progress(completed_sections, len(plan.sections)):
            await _emit_progress(
                progress_callback,
                _section_progress_message(completed_sections, len(plan.sections)),
            )
        await _maybe_wait_before_next_section(
            provider,
            completed_sections=completed_sections,
            total_sections=len(plan.sections),
        )

    intro_text = previous_sections_text

    if body_sections:
        estimated_fn_per_section = 5
        body_tasks: list[asyncio.Task[tuple[int, ArticleSection, list[Footnote], int]]] = []
        parallel_limit = max(1, settings.max_parallel_section_generations)
        semaphore = asyncio.Semaphore(parallel_limit)

        async def _run_limited_section(index: int, task_coro):
            async with semaphore:
                section, footnotes, next_fn = await task_coro
                return index, section, footnotes, next_fn

        for j, plan_section in enumerate(body_sections):
            i = plan.sections.index(plan_section)
            fn_start = next_footnote_number + j * estimated_fn_per_section
            body_tasks.append(
                asyncio.create_task(
                    _run_limited_section(
                        i,
                        _generate_one_section(
                            i=i,
                            plan_section=plan_section,
                            plan=plan,
                            registry=registry,
                            full_texts=full_texts,
                            provider=provider,
                            system_prompt=system_prompt,
                            external_context=external_context,
                            previous_sections_text=intro_text,
                            next_footnote_number=fn_start,
                        )
                    )
                )
            )

        logger.info(
            "parallel_body_generation",
            count=len(body_tasks),
            concurrency_limit=parallel_limit,
        )
        body_results: dict[int, tuple[ArticleSection, list[Footnote], int]] = {}
        try:
            for completed_task in asyncio.as_completed(body_tasks):
                index, section, footnotes, next_fn = await completed_task
                body_results[index] = (section, footnotes, next_fn)
                completed_sections += 1
                if _should_emit_section_progress(completed_sections, len(plan.sections)):
                    await _emit_progress(
                        progress_callback,
                        _section_progress_message(completed_sections, len(plan.sections)),
                    )
        except Exception:
            for task in body_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*body_tasks, return_exceptions=True)
            raise

        for index in sorted(body_results):
            section, footnotes, _ = body_results[index]
            generated_sections.append(section)
            all_footnotes.extend(footnotes)
            previous_sections_text += f"\n\n## {section.header}\n{section.text}"

        next_footnote_number = max((fn.number for fn in all_footnotes), default=0) + 1

    for plan_section in conclusion_sections:
        i = plan.sections.index(plan_section)
        section, footnotes, next_footnote_number = await _generate_one_section(
            i=i,
            plan_section=plan_section,
            plan=plan,
            registry=registry,
            full_texts=full_texts,
            provider=provider,
            system_prompt=system_prompt,
            external_context=external_context,
            previous_sections_text=previous_sections_text,
            next_footnote_number=next_footnote_number,
        )
        generated_sections.append(section)
        all_footnotes.extend(footnotes)
        previous_sections_text += f"\n\n## {section.header}\n{section.text}"
        completed_sections += 1
        if _should_emit_section_progress(completed_sections, len(plan.sections)):
            await _emit_progress(
                progress_callback,
                _section_progress_message(completed_sections, len(plan.sections)),
            )

    return generated_sections, all_footnotes


async def generate_article_abstract(
    plan: ArticlePlan,
    generated_sections: list[ArticleSection],
    provider: LLMProvider,
    fallback_provider: LLMProvider | None = None,
) -> AbstractEN:
    """Generate the English abstract after sections are written."""
    article_digest = _build_abstract_context(plan, generated_sections)
    return await generate_abstract(
        article_text=article_digest,
        title_he=plan.title_proposal.title_he,
        title_en=plan.title_proposal.title_en,
        provider=provider,
        fallback_provider=fallback_provider,
    )


def assemble_article(
    plan: ArticlePlan,
    generated_sections: list[ArticleSection],
    all_footnotes: list[Footnote],
    abstract: AbstractEN,
) -> ReshitArticle:
    """Assemble the final ReshitArticle once sections and abstract exist."""
    article = ReshitArticle(
        title_block=TitleBlock(
            title_he=plan.title_proposal.title_he,
            subtitle_he=plan.title_proposal.subtitle_he,
            title_en=plan.title_proposal.title_en,
            subtitle_en=plan.title_proposal.subtitle_en,
            authors=[AuthorInfo(**a.model_dump()) for a in plan.authors],
            language=plan.language,
            article_type=plan.article_type,
        ),
        acknowledgment=plan.acknowledgment,
        body=ArticleBody(
            sectioning_system=plan.sectioning_system,
            sections=generated_sections,
        ),
        footnotes=_renumber_footnotes(all_footnotes),
        abstract_en=abstract,
    )

    logger.info(
        "stage2_complete",
        sections=len(generated_sections),
        footnotes=len(all_footnotes),
        abstract_len=len(abstract.text),
    )

    validate_reshit_article(article)

    return article


def _renumber_footnotes(footnotes: list[Footnote]) -> list[Footnote]:
    """Ensure footnotes are sequentially numbered starting from 0 or 1."""
    if not footnotes:
        return []

    sorted_fns = sorted(footnotes, key=lambda f: f.number)
    has_ack = sorted_fns[0].number == 0

    renumbered = []
    for i, fn in enumerate(sorted_fns):
        if i == 0 and has_ack:
            renumbered.append(Footnote(number=0, text=fn.text))
        else:
            new_num = i if has_ack else i + 1
            renumbered.append(Footnote(number=new_num, text=fn.text))

    return renumbered
