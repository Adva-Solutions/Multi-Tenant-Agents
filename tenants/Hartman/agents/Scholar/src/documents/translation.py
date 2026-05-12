"""Microsoft Azure AI document translation helpers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import PurePath
from time import monotonic

import httpx
import structlog

from src.common.config import settings
from src.documents.resolver import DocumentInput

logger = structlog.get_logger()


_CONTENT_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "txt": "text/plain",
}


@dataclass(frozen=True)
class TranslatedDocument:
    filename: str
    file_type: str
    content_bytes: bytes
    content_type: str


@dataclass(frozen=True)
class BatchTranslationOperation:
    operation_url: str
    job_id: str


@dataclass(frozen=True)
class BatchTranslationStatus:
    status: str
    error: str = ""


def normalize_translation_language(value: str) -> str:
    """Map common user-facing language names to Microsoft Translator language codes."""
    normalized = (value or "").strip().lower()
    aliases = {
        "english": "en",
        "eng": "en",
        "en-us": "en",
        "hebrew": "he",
        "he": "he",
        "iw": "he",
    }
    return aliases.get(normalized, normalized or "en")


def _translated_filename(filename: str, target_language: str) -> str:
    path = PurePath(filename)
    suffix = path.suffix
    stem = path.name[: -len(suffix)] if suffix else path.name
    return f"{stem}.{target_language}{suffix}" if suffix else f"{path.name}.{target_language}"


def content_type_for_file_type(file_type: str) -> str:
    return _CONTENT_TYPES.get(file_type.lower(), "application/octet-stream")


def translated_filename(filename: str, target_language: str) -> str:
    """Public filename helper for queued translation jobs."""
    return _translated_filename(filename, normalize_translation_language(target_language))


def _retry_after_seconds(response: httpx.Response) -> float:
    raw = response.headers.get("Retry-After", "").strip()
    if not raw:
        return 0.0
    try:
        return max(float(raw), 0.0)
    except ValueError:
        return 0.0


def _is_transient_status(status_code: int) -> bool:
    return status_code in {408, 429, 500, 502, 503, 504}


async def _send_with_retry(
    client: httpx.AsyncClient,
    request: httpx.Request,
    *,
    operation: str,
) -> httpx.Response:
    attempts = max(settings.document_translation_max_attempts, 1)
    last_response: httpx.Response | None = None
    for attempt in range(1, attempts + 1):
        response = await client.send(request)
        if not _is_transient_status(response.status_code):
            return response
        last_response = response
        if attempt >= attempts:
            return response
        delay = _retry_after_seconds(response) or min(2 ** (attempt - 1), 8)
        logger.warning(
            "microsoft_document_translation_retrying",
            operation=operation,
            status_code=response.status_code,
            attempt=attempt,
            delay_seconds=delay,
        )
        await asyncio.sleep(delay)
    assert last_response is not None
    return last_response


def _extract_batch_error(payload: dict) -> str:
    error = payload.get("error")
    if isinstance(error, dict):
        parts = [
            str(error.get("code") or "").strip(),
            str(error.get("message") or "").strip(),
        ]
        inner = error.get("innerError")
        if isinstance(inner, dict):
            parts.append(str(inner.get("message") or "").strip())
        return " - ".join(part for part in parts if part)
    return ""


def _job_id_from_operation_url(operation_url: str) -> str:
    path = operation_url.split("?", 1)[0].rstrip("/")
    return path.rsplit("/", 1)[-1]


async def start_batch_document_translation(
    *,
    source_url: str,
    target_url: str,
    target_language: str,
    source_language: str = "",
    client: httpx.AsyncClient | None = None,
) -> BatchTranslationOperation:
    """Start an async Azure Translator batch job for one staged file."""
    if not settings.document_translation_enabled:
        raise RuntimeError("Microsoft document translation is not configured.")

    target = normalize_translation_language(target_language)
    source = normalize_translation_language(source_language) if source_language.strip() else ""
    endpoint = settings.document_translation_endpoint.rstrip("/")
    payload: dict[str, object] = {
        "inputs": [
            {
                "storageType": "File",
                "source": {
                    "sourceUrl": source_url,
                    "storageSource": "AzureBlob",
                },
                "targets": [
                    {
                        "targetUrl": target_url,
                        "language": target,
                        "storageSource": "AzureBlob",
                    }
                ],
            }
        ]
    }
    if source:
        inputs = payload["inputs"]
        assert isinstance(inputs, list)
        first_input = inputs[0]
        assert isinstance(first_input, dict)
        source_payload = first_input["source"]
        assert isinstance(source_payload, dict)
        source_payload["language"] = source

    close_client = client is None
    http_client = client or httpx.AsyncClient(timeout=settings.document_translation_timeout_seconds)
    try:
        request = http_client.build_request(
            "POST",
            f"{endpoint}/translator/document/batches",
            params={"api-version": settings.document_translation_api_version},
            headers={
                "Ocp-Apim-Subscription-Key": settings.document_translation_key,
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response = await _send_with_retry(http_client, request, operation="batch_start")
        response.raise_for_status()
    finally:
        if close_client:
            await http_client.aclose()

    operation_url = response.headers.get("Operation-Location", "").strip()
    if not operation_url:
        raise RuntimeError("Azure Translator did not return an Operation-Location header.")

    operation = BatchTranslationOperation(
        operation_url=operation_url,
        job_id=_job_id_from_operation_url(operation_url),
    )
    logger.info("microsoft_document_batch_translation_started", job_id=operation.job_id)
    return operation


async def poll_batch_document_translation(
    *,
    operation_url: str,
    client: httpx.AsyncClient | None = None,
) -> BatchTranslationStatus:
    """Poll an Azure Translator batch job until it reaches a terminal state."""
    if not operation_url.strip():
        raise ValueError("operation_url is required")

    deadline = monotonic() + settings.document_translation_poll_timeout_seconds
    close_client = client is None
    http_client = client or httpx.AsyncClient(timeout=settings.document_translation_timeout_seconds)
    try:
        while True:
            request = http_client.build_request(
                "GET",
                operation_url,
                headers={"Ocp-Apim-Subscription-Key": settings.document_translation_key},
            )
            response = await _send_with_retry(http_client, request, operation="batch_poll")
            response.raise_for_status()
            payload = response.json()
            status = str(payload.get("status") or "").strip()
            if status.lower() in {"succeeded", "failed", "cancelled", "validationfailed"}:
                error = _extract_batch_error(payload)
                logger.info(
                    "microsoft_document_batch_translation_terminal",
                    status=status,
                    error=error[:500],
                )
                return BatchTranslationStatus(status=status, error=error)
            if monotonic() >= deadline:
                raise TimeoutError(
                    "Timed out waiting for Azure Translator document translation to complete."
                )
            delay = _retry_after_seconds(response) or settings.document_translation_poll_interval_seconds
            await asyncio.sleep(delay)
    finally:
        if close_client:
            await http_client.aclose()


async def translate_document_with_microsoft(
    *,
    document: DocumentInput,
    target_language: str,
    source_language: str = "",
    client: httpx.AsyncClient | None = None,
) -> TranslatedDocument:
    """Translate one attached document through Azure AI Translator Document Translation.

    Uses the synchronous single-document endpoint so v1 does not require Blob
    staging. It preserves the input format when the Translator service supports it.
    """
    if not settings.document_translation_enabled:
        raise RuntimeError("Microsoft document translation is not configured.")

    target = normalize_translation_language(target_language)
    source = normalize_translation_language(source_language) if source_language.strip() else ""
    endpoint = settings.document_translation_endpoint.rstrip("/")
    params = {
        "targetLanguage": target,
        "api-version": settings.document_translation_api_version,
    }
    if source:
        params["sourceLanguage"] = source

    close_client = client is None
    http_client = client or httpx.AsyncClient(timeout=settings.document_translation_timeout_seconds)
    try:
        response = await http_client.post(
            f"{endpoint}/translator/document:translate",
            params=params,
            headers={"Ocp-Apim-Subscription-Key": settings.document_translation_key},
            files={
                "document": (
                    document.filename,
                    document.content_bytes,
                    content_type_for_file_type(document.file_type),
                )
            },
        )
        response.raise_for_status()
    finally:
        if close_client:
            await http_client.aclose()

    content_type = response.headers.get("content-type") or content_type_for_file_type(document.file_type)
    translated = TranslatedDocument(
        filename=_translated_filename(document.filename, target),
        file_type=document.file_type,
        content_bytes=response.content,
        content_type=content_type.split(";")[0].strip(),
    )
    logger.info(
        "microsoft_document_translation_completed",
        source_filename=document.filename,
        translated_filename=translated.filename,
        target_language=target,
        bytes_len=len(translated.content_bytes),
    )
    return translated
