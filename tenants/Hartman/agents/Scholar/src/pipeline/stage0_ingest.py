"""Stage 0 — Ingest: extract text, classify, and summarize all documents.

For each document:
1. Extract text (DOCX/PDF)
2. Classify as source (user's research) or reference (published work)
3. Generate structured summary via LLM

Output: DocumentRegistry with metadata and summaries for all documents.
"""

from __future__ import annotations

import json
from time import perf_counter

import structlog
from pydantic import ValidationError

from src.common.config import settings
from src.common.logging import pipeline_audit
from src.common.models import (
    DocumentEntry,
    DocumentRegistry,
    DocumentSummary,
    BiblioInfo,
    Stage0SummaryPayload,
)
from src.documents.extractor import extract_text_async, ExtractedDocument
from src.llm.base import LLMProvider, LLMRefusalError, is_retryable_llm_error
from src.documents.resolver import DocumentInput
from src.pipeline.prompts import load_stage0_prompt

logger = structlog.get_logger()


def _build_stage0_user_message(
    extracted: ExtractedDocument,
    filename: str,
    file_type: str,
    *,
    doc_tokens: int,
    provider: LLMProvider,
    require_strict_json: bool = False,
    validation_error: str = "",
) -> str:
    """Build the Stage 0 prompt, optionally with stricter retry instructions."""
    raw_text = extracted.raw_text
    max_input = provider.context_limit - 10000  # Reserve for prompt + output

    if doc_tokens > max_input:
        chars_per_token = 2.5
        max_chars = int(max_input * chars_per_token)
        half = max_chars // 2
        raw_text = (
            extracted.raw_text[:half]
            + "\n\n[... middle portion omitted for length ...]\n\n"
            + extracted.raw_text[-half:]
        )
        truncation_note = f"Note: Document was truncated from {doc_tokens} tokens to fit context.\n"
    else:
        truncation_note = ""

    retry_block = ""
    if require_strict_json:
        retry_block = (
            "RETRY INSTRUCTIONS:\n"
            "- Return valid JSON only.\n"
            "- Do not wrap the JSON in markdown fences.\n"
            "- Do not add commentary before or after the JSON.\n"
            "- Include top-level keys role, language, and summary.\n"
            "- Inside summary include main_argument, key_claims, sources_cited, and sections.\n"
        )
        if validation_error:
            retry_block += f"- The previous output failed validation: {validation_error}\n"
        retry_block += "\n"

    return (
        f"Here is the document to summarize:\n\n"
        f"Filename: {filename}\n"
        f"File type: {file_type}\n"
        f"Page count: {extracted.page_count}\n"
        f"{truncation_note}\n"
        f"{retry_block}"
        f"--- DOCUMENT TEXT ---\n"
        f"{raw_text}\n"
        f"--- END ---"
    )


def _coerce_summary_payload(summary_data: dict, extracted: ExtractedDocument) -> dict:
    """Normalize Stage 0 output into the expected payload envelope."""
    if "summary" in summary_data and isinstance(summary_data["summary"], dict):
        payload = dict(summary_data)
    else:
        payload = {
            "role": summary_data.get("role", "source"),
            "language": summary_data.get("language", extracted.language),
            "summary": {
                "main_argument": summary_data.get("main_argument"),
                "key_claims": summary_data.get("key_claims"),
                "sources_cited": summary_data.get("sources_cited"),
                "sections": summary_data.get("sections"),
                "bibliographic_info": summary_data.get("bibliographic_info"),
            },
        }

    if not payload.get("language"):
        payload["language"] = extracted.language
    return payload


def _validate_summary_payload(summary_data: dict, extracted: ExtractedDocument) -> Stage0SummaryPayload:
    """Validate Stage 0 output against the Pydantic contract."""
    payload = Stage0SummaryPayload.model_validate(_coerce_summary_payload(summary_data, extracted))
    if not payload.summary.main_argument.strip():
        raise ValueError("summary.main_argument is empty")
    return payload


def _should_prefer_stage0_fallback_provider(
    extracted: ExtractedDocument,
    *,
    file_type: str,
    doc_tokens: int,
    fallback_provider: LLMProvider | None,
) -> bool:
    """Route larger, denser Stage 0 summaries to the stronger fallback model."""
    if fallback_provider is None:
        return False
    if doc_tokens >= settings.stage0_strong_fallback_min_tokens:
        return True
    return file_type == "docx" and extracted.language == "hebrew" and doc_tokens >= max(
        settings.stage0_strong_fallback_min_tokens // 2,
        2500,
    )


def _stage0_summary_max_tokens(
    *,
    active_provider: LLMProvider,
    primary_provider: LLMProvider,
    doc_tokens: int,
) -> int:
    """Use a slightly larger output budget for stronger Stage 0 summaries."""
    max_tokens = settings.max_tokens_per_summary
    if active_provider is primary_provider and doc_tokens < settings.stage0_strong_fallback_min_tokens:
        return max_tokens
    return max(max_tokens, 1800)


async def summarize_document(
    doc_id: str,
    extracted: ExtractedDocument,
    filename: str,
    file_type: str,
    provider: LLMProvider,
    fallback_provider: LLMProvider | None = None,
) -> dict:
    """Summarize a single document using the LLM.

    Returns the parsed summary JSON from the model.
    """
    system_prompt = load_stage0_prompt()

    doc_tokens = provider.count_tokens(extracted.raw_text)
    primary_provider = (
        fallback_provider
        if _should_prefer_stage0_fallback_provider(
            extracted,
            file_type=file_type,
            doc_tokens=doc_tokens,
            fallback_provider=fallback_provider,
        )
        else provider
    )
    secondary_provider = provider if primary_provider is fallback_provider else fallback_provider
    retry_limit = max(settings.stage0_summary_retry_limit, 1)
    started = perf_counter()
    last_error: Exception | None = None
    saw_retryable_service_error = False

    async def _attempt_summary(
        active_provider: LLMProvider,
        *,
        strict_json: bool,
        temperature: float,
        attempt_label: str,
        validation_error: str = "",
    ) -> Stage0SummaryPayload:
        attempt_started = perf_counter()
        max_tokens = _stage0_summary_max_tokens(
            active_provider=active_provider,
            primary_provider=primary_provider,
            doc_tokens=doc_tokens,
        )
        user_message = _build_stage0_user_message(
            extracted,
            filename,
            file_type,
            doc_tokens=doc_tokens,
            provider=active_provider,
            require_strict_json=strict_json,
            validation_error=validation_error,
        )
        try:
            result = await active_provider.complete(
                system_prompt=system_prompt,
                user_message=user_message,
                response_format="json",
                max_tokens=max_tokens,
                temperature=temperature,
                response_model=Stage0SummaryPayload,
            )
            payload = _validate_summary_payload(result, extracted)
        except LLMRefusalError:
            raise
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            logger.warning(
                "document_summary_attempt_recovering",
                doc_id=doc_id,
                filename=filename,
                attempt=attempt_label,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            result = await active_provider.complete(
                system_prompt=system_prompt,
                user_message=user_message,
                response_format="json",
                max_tokens=max_tokens,
                temperature=0.0,
                response_model=None,
            )
            payload = _validate_summary_payload(result, extracted)
        logger.info(
            "document_summary_attempt_complete",
            doc_id=doc_id,
            filename=filename,
            role=payload.role or "unknown",
            attempt=attempt_label,
            elapsed_ms=int((perf_counter() - attempt_started) * 1000),
        )
        return payload

    validation_error = ""
    for attempt in range(1, retry_limit + 1):
        try:
            payload = await _attempt_summary(
                primary_provider,
                strict_json=attempt > 1,
                temperature=0.0 if attempt > 1 else settings.stage0_summary_temperature,
                attempt_label=f"{getattr(primary_provider, 'model', 'primary')}:{attempt}",
                validation_error=validation_error,
            )
            break
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            last_error = exc
            validation_error = str(exc)
            logger.warning(
                "document_summary_invalid",
                doc_id=doc_id,
                filename=filename,
                attempt=attempt,
                retrying=attempt < retry_limit,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            if attempt == retry_limit:
                payload = None
        except LLMRefusalError:
            raise
        except Exception as exc:
            if not is_retryable_llm_error(exc):
                raise
            saw_retryable_service_error = True
            last_error = exc
            logger.warning(
                "document_summary_service_busy",
                doc_id=doc_id,
                filename=filename,
                attempt=attempt,
                retrying=attempt < retry_limit,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            if attempt == retry_limit:
                payload = None
    else:
        payload = None

    if (
        payload is None
        and secondary_provider is not None
        and secondary_provider is not primary_provider
        and (validation_error or saw_retryable_service_error or last_error is not None)
    ):
        logger.warning(
            "document_summary_fallback",
            doc_id=doc_id,
            filename=filename,
            error=str(last_error) if last_error else "stage0 retries exhausted",
            fallback_model=getattr(secondary_provider, "model", ""),
        )
        payload = await _attempt_summary(
            secondary_provider,
            strict_json=True,
            temperature=0.0,
            attempt_label="fallback:1",
            validation_error=validation_error,
        )

    if payload is None:
        if last_error is not None:
            raise last_error
        raise RuntimeError("Stage 0 summary exited without a validated payload")

    elapsed_ms = int((perf_counter() - started) * 1000)
    logger.info(
        "document_summarized",
        doc_id=doc_id,
        filename=filename,
        role=payload.role or "unknown",
        elapsed_ms=elapsed_ms,
    )
    return payload.model_dump(exclude_none=True)


def _parse_summary(summary_data: dict, extracted: ExtractedDocument) -> tuple[DocumentSummary, str, str]:
    """Parse LLM summary response into models. Returns (summary, role, language)."""
    payload = _validate_summary_payload(summary_data, extracted)
    summary = payload.summary
    return (
        summary,
        payload.role or "source",
        payload.language or extracted.language,
    )


async def _ingest_one(
    i: int,
    doc: DocumentInput,
    provider: LLMProvider,
    fallback_provider: LLMProvider | None = None,
) -> tuple[DocumentEntry, str, str]:
    """Extract, classify, and summarize a single document."""
    doc_id = f"doc_{i + 1:03d}"

    logger.info("extracting_text", doc_id=doc_id, filename=doc.filename, file_type=doc.file_type)
    extract_started = perf_counter()
    extracted = await extract_text_async(doc.content_bytes, doc.file_type)
    extract_elapsed_ms = int((perf_counter() - extract_started) * 1000)
    token_count = provider.count_tokens(extracted.raw_text)

    summary_data = await summarize_document(
        doc_id=doc_id,
        extracted=extracted,
        filename=doc.filename,
        file_type=doc.file_type,
        provider=provider,
        fallback_provider=fallback_provider,
    )

    summary, role, language = _parse_summary(summary_data, extracted)

    entry = DocumentEntry(
        doc_id=doc_id,
        filename=doc.filename,
        file_type=doc.file_type,
        role=role,
        language=language,
        page_count=extracted.page_count,
        token_count=token_count,
        summary=summary,
    )

    logger.info(
        "document_ingested",
        doc_id=doc_id,
        filename=doc.filename,
        role=entry.role,
        tokens=token_count,
        pages=extracted.page_count,
        extraction_elapsed_ms=extract_elapsed_ms,
    )

    return entry, doc_id, extracted.raw_text


async def ingest_documents(
    documents: list[DocumentInput],
    provider: LLMProvider,
    fallback_provider: LLMProvider | None = None,
) -> tuple[DocumentRegistry, dict[str, str]]:
    """Run Stage 0: extract, classify, and summarize all documents.

    Summarizes documents concurrently when there are multiple.
    """
    import asyncio

    started = perf_counter()
    pipeline_audit(
        "stage0",
        "started",
        documents=len(documents),
        provider=provider.name,
        provider_model=getattr(provider, "model", ""),
        fallback_model=getattr(fallback_provider, "model", "") if fallback_provider else "",
        response_schema="Stage0SummaryPayload",
    )
    max_concurrency = max(settings.stage0_max_concurrency, 1)
    semaphore = asyncio.Semaphore(max_concurrency)

    async def _ingest_with_limit(i: int, doc: DocumentInput):
        async with semaphore:
            return await _ingest_one(i, doc, provider, fallback_provider=fallback_provider)

    tasks = [_ingest_with_limit(i, doc) for i, doc in enumerate(documents)]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    entries: list[DocumentEntry] = []
    full_texts: dict[str, str] = {}
    total_tokens = 0
    failures: list[str] = []

    for result in results:
        if isinstance(result, Exception):
            logger.warning(
                "document_ingest_failed",
                error_type=type(result).__name__,
                error=str(result),
            )
            failures.append(str(result))
            continue
        entry, doc_id, raw_text = result
        entries.append(entry)
        full_texts[doc_id] = raw_text
        total_tokens += entry.token_count

    if not entries:
        if failures:
            raise RuntimeError("All documents failed ingestion: " + "; ".join(failures[:3]))
        raise RuntimeError("Stage 0 completed without any ingested documents")

    if failures:
        logger.warning(
            "stage0_partial_success",
            succeeded=len(entries),
            failed=len(failures),
            failed_documents=failures[:5],
        )

    registry = DocumentRegistry(documents=entries, total_token_count=total_tokens)

    logger.info(
        "stage0_complete",
        documents=len(entries),
        total_tokens=total_tokens,
        sources=sum(1 for e in entries if e.role == "source"),
        references=sum(1 for e in entries if e.role == "reference"),
        elapsed_ms=int((perf_counter() - started) * 1000),
    )
    pipeline_audit(
        "stage0",
        "completed",
        documents=len(entries),
        total_tokens=total_tokens,
        sources=sum(1 for e in entries if e.role == "source"),
        references=sum(1 for e in entries if e.role == "reference"),
        elapsed_ms=int((perf_counter() - started) * 1000),
        response_schema="DocumentRegistry",
    )

    return registry, full_texts
