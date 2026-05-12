"""Durable background delivery for Microsoft document translation."""

from __future__ import annotations

import asyncio
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import structlog

from src.agent.channel import send_reply
from src.common.config import settings
from src.common.models import (
    DocumentTranslationFile,
    DocumentTranslationFileStatus,
    DocumentTranslationJob,
    DocumentTranslationJobStatus,
    PipelineStatus,
    SessionState,
)
from src.documents.resolver import DocumentInput
from src.documents.translation import (
    content_type_for_file_type,
    normalize_translation_language,
    translated_filename,
)

logger = structlog.get_logger()

_ACTIVE_STATUSES = {
    DocumentTranslationJobStatus.queued,
    DocumentTranslationJobStatus.submitted,
    DocumentTranslationJobStatus.translating,
    DocumentTranslationJobStatus.downloading,
    DocumentTranslationJobStatus.emailing,
}
_WORKER_TASK: asyncio.Task[None] | None = None
_WORKER_ID = f"document-translation-worker-{uuid4()}"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _future_iso(seconds: int) -> str:
    return (_utc_now() + timedelta(seconds=seconds)).isoformat()


def _is_active_job(job: DocumentTranslationJob | None) -> bool:
    return bool(job and job.status in _ACTIVE_STATUSES)


def _safe_blob_part(value: str) -> str:
    cleaned = re.sub(r"[^\w.\-]+", "_", value.strip(), flags=re.UNICODE)
    return cleaned.strip("._")[:120] or "document"


def build_document_translation_acknowledgement(job: DocumentTranslationJob) -> str:
    count = len(job.files)
    plural = "documents" if count != 1 else "document"
    return (
        f"I queued {count} attached {plural} for Microsoft document translation. "
        "I'll email the translated file when it's ready and post a completion note here."
    )


def build_document_translation_in_progress_message() -> str:
    return (
        "The attached document translation is still running in the background. "
        "I'll post here when the translated file has been emailed."
    )


async def queue_document_translation_job(
    session: SessionState,
    *,
    documents: list[DocumentInput],
    target_language: str,
    source_language: str = "",
    service_url: str,
    reply_to_activity_id: str,
    user_aad_id: str,
    user_channel_id: str = "",
    channel_id: str = "",
    tenant_id: str = "",
    audit_record_id: str = "",
    audit_date: str = "",
) -> DocumentTranslationJob:
    """Stage attached files and persist a background translation job."""
    from src.agent.conversation import save_session
    from src.common.blob_storage import build_translation_blob_sas_url, upload_translation_source_blob

    if _is_active_job(session.document_translation_job):
        assert session.document_translation_job is not None
        return session.document_translation_job
    if not documents:
        raise ValueError("No documents were resolved for translation.")
    if not settings.document_translation_batch_enabled:
        raise RuntimeError(
            "Batch document translation requires Translator and Blob Storage configuration."
        )

    target = normalize_translation_language(target_language)
    source = normalize_translation_language(source_language) if source_language.strip() else ""
    job_id = str(uuid4())
    files: list[DocumentTranslationFile] = []
    for index, document in enumerate(documents, start=1):
        translated_name = translated_filename(document.filename, target)
        source_blob_name = f"{job_id}/source/{index:02d}-{_safe_blob_part(document.filename)}"
        target_blob_name = f"{job_id}/target/{index:02d}-{_safe_blob_part(translated_name)}"
        content_type = content_type_for_file_type(document.file_type)
        await upload_translation_source_blob(
            blob_name=source_blob_name,
            content_bytes=document.content_bytes,
            content_type=content_type,
        )
        source_url = await build_translation_blob_sas_url(
            container_name=settings.document_translation_source_container,
            blob_name=source_blob_name,
            permission="r",
        )
        target_url = await build_translation_blob_sas_url(
            container_name=settings.document_translation_target_container,
            blob_name=target_blob_name,
            permission="cwl",
        )
        files.append(
            DocumentTranslationFile(
                original_filename=document.filename,
                translated_filename=translated_name,
                file_type=document.file_type,
                content_type=content_type,
                source_blob_name=source_blob_name,
                target_blob_name=target_blob_name,
                source_url=source_url,
                target_url=target_url,
            )
        )

    session.document_translation_job = DocumentTranslationJob(
        job_id=job_id,
        target_language=target,
        source_language=source,
        requested_by_activity_id=reply_to_activity_id,
        reply_to_activity_id=reply_to_activity_id,
        service_url=service_url,
        user_aad_id=user_aad_id,
        user_channel_id=user_channel_id,
        channel_id=channel_id,
        tenant_id=tenant_id,
        files=files,
        audit_record_id=audit_record_id,
        audit_date=audit_date,
    )
    session.status = PipelineStatus.document_translation_queued
    session.error_details = ""
    await save_session(session)
    logger.info(
        "document_translation_job_queued",
        conversation_id=session.conversation_id,
        job_id=job_id,
        files=len(files),
        target_language=target,
    )
    return session.document_translation_job


async def _claim_next_translation_session() -> SessionState | None:
    from src.agent.conversation import save_session
    from src.common.azure_clients import get_sessions_container

    container = await get_sessions_container()
    if container is None:
        return None

    now_iso = _utc_now_iso()
    query = (
        "SELECT TOP 32 * FROM c WHERE IS_DEFINED(c.document_translation_job) AND ("
        "c.document_translation_job.status = @queued OR "
        "((c.document_translation_job.status = @submitted OR "
        "c.document_translation_job.status = @translating OR "
        "c.document_translation_job.status = @downloading OR "
        "c.document_translation_job.status = @emailing) AND "
        "(NOT IS_DEFINED(c.document_translation_job.lease_expires_at) OR "
        "c.document_translation_job.lease_expires_at = '' OR "
        "c.document_translation_job.lease_expires_at < @now)))"
    )
    parameters = [
        {"name": "@queued", "value": DocumentTranslationJobStatus.queued.value},
        {"name": "@submitted", "value": DocumentTranslationJobStatus.submitted.value},
        {"name": "@translating", "value": DocumentTranslationJobStatus.translating.value},
        {"name": "@downloading", "value": DocumentTranslationJobStatus.downloading.value},
        {"name": "@emailing", "value": DocumentTranslationJobStatus.emailing.value},
        {"name": "@now", "value": now_iso},
    ]
    rows: list[dict] = []
    async for row in container.query_items(query=query, parameters=parameters):
        rows.append(row)
    if not rows:
        return None
    rows.sort(key=lambda r: str(r.get("updated_at") or ""))
    session = SessionState.model_validate(rows[0])
    job = session.document_translation_job
    if job is None:
        return None
    job.attempts += 1
    job.lease_owner = _WORKER_ID
    job.lease_expires_at = _future_iso(settings.document_translation_job_lease_seconds)
    if not job.started_at:
        job.started_at = now_iso
    if job.status == DocumentTranslationJobStatus.queued:
        job.status = DocumentTranslationJobStatus.submitted
        session.status = PipelineStatus.document_translation_running
    await save_session(session)
    logger.info(
        "document_translation_job_claimed",
        conversation_id=session.conversation_id,
        job_id=job.job_id,
        status=job.status.value,
        attempts=job.attempts,
    )
    return session


async def _send_translation_notice(session: SessionState, message: str) -> None:
    job = session.document_translation_job
    if job is None or not job.service_url or not job.reply_to_activity_id:
        return
    try:
        await send_reply(
            job.service_url,
            session.conversation_id,
            job.reply_to_activity_id,
            message,
        )
    except Exception:
        logger.exception("document_translation_notice_failed", conversation_id=session.conversation_id)


async def _submit_pending_files(session: SessionState) -> SessionState:
    from src.agent.conversation import save_session
    from src.documents.translation import start_batch_document_translation

    job = session.document_translation_job
    if job is None:
        raise ValueError("No document translation job attached to session")
    for item in job.files:
        if item.status != DocumentTranslationFileStatus.queued:
            continue
        operation = await start_batch_document_translation(
            source_url=item.source_url,
            target_url=item.target_url,
            target_language=job.target_language,
            source_language=job.source_language,
        )
        item.translator_operation_url = operation.operation_url
        item.translator_job_id = operation.job_id
        item.status = DocumentTranslationFileStatus.submitted
    job.status = DocumentTranslationJobStatus.translating
    session.status = PipelineStatus.document_translation_running
    await save_session(session)
    await _send_translation_notice(
        session,
        "I submitted the attached document to Microsoft Translator. I'm waiting for the translated file now.",
    )
    return session


async def _poll_and_download_files(session: SessionState) -> SessionState:
    from src.agent.conversation import save_session
    from src.common.blob_storage import download_translation_target_blob
    from src.documents.translation import poll_batch_document_translation

    job = session.document_translation_job
    if job is None:
        raise ValueError("No document translation job attached to session")
    job.status = DocumentTranslationJobStatus.downloading
    session.status = PipelineStatus.document_translation_running
    await save_session(session)
    for item in job.files:
        if item.status != DocumentTranslationFileStatus.submitted:
            continue
        status = await poll_batch_document_translation(operation_url=item.translator_operation_url)
        if status.status.lower() != "succeeded":
            item.status = DocumentTranslationFileStatus.failed
            item.last_error = status.error or f"Translator finished with status {status.status}."
            continue
        content = await download_translation_target_blob(blob_name=item.target_blob_name)
        item.translated_bytes = len(content)
        item.status = DocumentTranslationFileStatus.translated
    await save_session(session)
    return session


async def _email_translated_files(session: SessionState) -> SessionState:
    from src.agent.auth import get_stored_graph_user_token_for_identity
    from src.agent.conversation import save_session
    from src.common.blob_storage import download_translation_target_blob
    from src.common.graph_mail import send_file_email
    from src.documents.translation_formatting import normalize_translated_document_formatting

    job = session.document_translation_job
    if job is None:
        raise ValueError("No document translation job attached to session")
    job.status = DocumentTranslationJobStatus.emailing
    session.status = PipelineStatus.document_translation_emailing
    await save_session(session)

    user_graph_token = ""
    if settings.is_delegated_graph_mode:
        if not job.user_channel_id or not job.channel_id:
            raise ValueError("Delegated document translation delivery requires Bot Framework user/channel IDs.")
        user_graph_token = await get_stored_graph_user_token_for_identity(
            user_id=job.user_channel_id,
            channel_id=job.channel_id,
            connection_name=settings.graph_oauth_connection_name,
            tenant_id=job.tenant_id,
            conversation_id=session.conversation_id,
        )
        if not user_graph_token:
            raise ValueError("The Microsoft 365 sign-in token is no longer available for translation delivery.")

    successes: list[str] = []
    failures: list[str] = []
    for item in job.files:
        if item.status == DocumentTranslationFileStatus.failed:
            failures.append(f"{item.original_filename}: {item.last_error}")
            continue
        if item.status != DocumentTranslationFileStatus.translated:
            continue
        content = await download_translation_target_blob(blob_name=item.target_blob_name)
        content = normalize_translated_document_formatting(
            content,
            file_type=item.file_type,
            target_language=job.target_language,
        )
        recipient = await send_file_email(
            recipient_user_id=job.user_aad_id,
            filename=item.translated_filename,
            content_bytes=content,
            content_type=item.content_type or content_type_for_file_type(item.file_type),
            subject=f"Translated document: {item.translated_filename}",
            body_text=(
                "Your translated document is attached.\n\n"
                f"Original file: {item.original_filename}\n"
                f"Target language: {job.target_language}"
            ),
            graph_tenant_id=job.tenant_id,
            user_graph_token=user_graph_token,
        )
        item.recipient_email = recipient
        item.status = DocumentTranslationFileStatus.emailed
        successes.append(f"`{item.translated_filename}` to `{recipient}`")

    if successes:
        job.status = DocumentTranslationJobStatus.emailed
        job.completed_at = _utc_now_iso()
        session.status = PipelineStatus.document_translation_completed
        await _send_translation_notice(
            session,
            "I finished the document translation and emailed:\n- " + "\n- ".join(successes),
        )
    else:
        job.status = DocumentTranslationJobStatus.failed
        job.completed_at = _utc_now_iso()
        job.last_error = "; ".join(failures)[:4000] or "No translated files were emailed."
        session.status = PipelineStatus.document_translation_failed
        session.error_details = job.last_error
        await _send_translation_notice(
            session,
            "I couldn't complete the document translation delivery. "
            f"{job.last_error[:1000]}",
        )

    job.lease_owner = ""
    job.lease_expires_at = ""
    await save_session(session)
    return session


async def _process_translation_session(session: SessionState) -> None:
    from src.agent.conversation import save_session

    job = session.document_translation_job
    if job is None or job.status == DocumentTranslationJobStatus.emailed:
        return
    try:
        if job.status == DocumentTranslationJobStatus.submitted:
            session = await _submit_pending_files(session)
            job = session.document_translation_job
            assert job is not None
        if job.status == DocumentTranslationJobStatus.translating:
            session = await _poll_and_download_files(session)
            job = session.document_translation_job
            assert job is not None
        if job.status in {
            DocumentTranslationJobStatus.downloading,
            DocumentTranslationJobStatus.emailing,
        } or any(f.status == DocumentTranslationFileStatus.translated for f in job.files):
            await _email_translated_files(session)
    except Exception as exc:
        job = session.document_translation_job
        if job is not None:
            job.status = DocumentTranslationJobStatus.failed
            job.completed_at = _utc_now_iso()
            job.last_error = str(exc)[:4000]
            job.lease_owner = ""
            job.lease_expires_at = ""
        session.status = PipelineStatus.document_translation_failed
        session.error_details = str(exc)[:4000]
        await save_session(session)
        logger.exception("document_translation_job_failed", conversation_id=session.conversation_id)
        await _send_translation_notice(
            session,
            "I couldn't complete the document translation. "
            "Please try again, or reconnect Microsoft 365 if this was an email delivery issue.",
        )


async def _translation_worker_loop() -> None:
    logger.info("document_translation_worker_started", worker_id=_WORKER_ID)
    while True:
        try:
            session = await _claim_next_translation_session()
            if session is None:
                await asyncio.sleep(settings.document_translation_worker_poll_seconds)
                continue
            await _process_translation_session(session)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("document_translation_worker_iteration_failed", worker_id=_WORKER_ID)
            await asyncio.sleep(settings.document_translation_worker_poll_seconds)


def start_document_translation_worker() -> asyncio.Task[None] | None:
    """Start the background translation worker once per process."""
    global _WORKER_TASK
    if not settings.document_translation_worker_enabled or not settings.document_translation_batch_enabled:
        logger.info("document_translation_worker_disabled")
        return None
    if _WORKER_TASK is not None and not _WORKER_TASK.done():
        return _WORKER_TASK
    _WORKER_TASK = asyncio.create_task(_translation_worker_loop(), name="document-translation-worker")
    return _WORKER_TASK


async def stop_document_translation_worker() -> None:
    """Stop the background translation worker during shutdown."""
    global _WORKER_TASK
    if _WORKER_TASK is None:
        return
    _WORKER_TASK.cancel()
    with suppress(asyncio.CancelledError):
        await _WORKER_TASK
    _WORKER_TASK = None
