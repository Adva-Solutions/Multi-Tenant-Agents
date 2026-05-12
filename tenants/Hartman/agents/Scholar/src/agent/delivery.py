"""Durable background delivery queue and worker for article completion."""

from __future__ import annotations

import asyncio
import html
import re
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import structlog

from src.agent.auth import get_stored_graph_user_token_for_identity
from src.agent.channel import send_reply
from src.agent.feedback import build_email_feedback_block, build_feedback_card
from src.agent.manager_reports import append_output_artifact, mark_interaction_delivery_status
from src.common.config import settings
from src.common.logging import bind_log_context, clear_log_context, pipeline_audit
from src.common.models import (
    DeliveryJob,
    DeliveryJobKind,
    DeliveryJobStatus,
    OutputArtifactAudit,
    PipelineStatus,
    SessionState,
)
from src.documents.formatter import format_docx

logger = structlog.get_logger()

_ACTIVE_DELIVERY_STATUSES = {
    DeliveryJobStatus.queued,
    DeliveryJobStatus.generating,
    DeliveryJobStatus.rendering_docx,
    DeliveryJobStatus.emailing,
}
_RECOVERABLE_DELIVERY_STATUSES = {
    DeliveryJobStatus.generating,
    DeliveryJobStatus.rendering_docx,
    DeliveryJobStatus.emailing,
}
_WORKER_TASK: asyncio.Task[None] | None = None
_WORKER_ID = f"delivery-worker-{uuid4()}"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _future_iso(seconds: int) -> str:
    return (_utc_now() + timedelta(seconds=seconds)).isoformat()


def _is_active_delivery_job(job: DeliveryJob | None) -> bool:
    return bool(job and job.status in _ACTIVE_DELIVERY_STATUSES)


def _safe_filename(value: str) -> str:
    collapsed = re.sub(r"\s+", " ", value).strip()
    cleaned = re.sub(r'[<>:"/\\|?*]+', "", collapsed)
    cleaned = cleaned.strip(" .")
    return cleaned[:80] or "reshit-article"


def build_attachment_filename(session: SessionState) -> str:
    """Build a stable DOCX filename for delivery."""
    article = session.article
    if article is not None:
        title = article.title_block.title_en or article.title_block.title_he
    elif session.plan is not None:
        title = session.plan.title_proposal.title_en or session.plan.title_proposal.title_he
    else:
        title = "reshit-article"
    return f"{_safe_filename(title)}.docx"


def build_delivery_acknowledgement(kind: DeliveryJobKind) -> str:
    if kind == DeliveryJobKind.fast_path:
        return (
            "I'm drafting the full article in the background now. "
            "I'll post milestone updates here, then render the DOCX and email it when it's ready."
        )
    return (
        "The plan is approved. I'm drafting the full article in the background now. "
        "I'll post milestone updates here, then render the DOCX and email it when it's ready."
    )


def build_delivery_in_progress_message() -> str:
    return (
        "The article is still moving through background drafting and delivery. "
        "I'll keep posting milestones here, including when the DOCX is rendered and emailed."
    )


async def queue_delivery_job(
    session: SessionState,
    *,
    kind: DeliveryJobKind,
    service_url: str,
    reply_to_activity_id: str,
    user_aad_id: str,
    user_channel_id: str = "",
    channel_id: str = "",
    tenant_id: str = "",
    audit_record_id: str = "",
    audit_date: str = "",
) -> DeliveryJob:
    """Persist a background delivery job onto the current session."""
    from src.agent.conversation import save_session

    if _is_active_delivery_job(session.delivery_job):
        assert session.delivery_job is not None
        return session.delivery_job

    session.delivery_job = DeliveryJob(
        job_id=str(uuid4()),
        kind=kind,
        requested_by_activity_id=reply_to_activity_id,
        reply_to_activity_id=reply_to_activity_id,
        service_url=service_url,
        user_aad_id=user_aad_id,
        user_channel_id=user_channel_id,
        channel_id=channel_id,
        tenant_id=tenant_id,
        attachment_filename=build_attachment_filename(session),
        audit_record_id=audit_record_id,
        audit_date=audit_date,
    )
    session.error_details = ""
    session.status = PipelineStatus.queued_for_delivery
    await save_session(session)
    await append_output_artifact(
        audit_record_id=session.delivery_job.audit_record_id,
        audit_date=session.delivery_job.audit_date,
        artifact=OutputArtifactAudit(
            artifact_kind="docx",
            filename=session.delivery_job.attachment_filename,
            delivery_method="email",
            status="queued",
        ),
        session_status_after=session.status.value,
    )
    pipeline_audit(
        "delivery",
        "queued",
        job_id=session.delivery_job.job_id,
        kind=session.delivery_job.kind.value,
    )
    return session.delivery_job


async def _claim_next_delivery_session() -> SessionState | None:
    from src.agent.conversation import save_session
    from src.common.azure_clients import get_sessions_container

    container = await get_sessions_container()
    if container is None:
        return None

    now_iso = _utc_now_iso()
    # No ORDER BY: cross-partition queries with ORDER BY require a composite index on this
    # container. We take up to N candidates and pick the oldest by updated_at in memory.
    query = (
        "SELECT TOP 32 * FROM c WHERE IS_DEFINED(c.delivery_job) AND ("
        "c.delivery_job.status = @queued OR "
        "((c.delivery_job.status = @generating OR c.delivery_job.status = @rendering OR "
        "c.delivery_job.status = @emailing) AND "
        "(NOT IS_DEFINED(c.delivery_job.lease_expires_at) OR c.delivery_job.lease_expires_at = '' "
        "OR c.delivery_job.lease_expires_at < @now)))"
    )
    parameters = [
        {"name": "@queued", "value": DeliveryJobStatus.queued.value},
        {"name": "@generating", "value": DeliveryJobStatus.generating.value},
        {"name": "@rendering", "value": DeliveryJobStatus.rendering_docx.value},
        {"name": "@emailing", "value": DeliveryJobStatus.emailing.value},
        {"name": "@now", "value": now_iso},
    ]

    rows: list[dict] = []
    # Omit partition_key for a cross-partition query. Do not pass enable_cross_partition_query:
    # azure-cosmos 4.15 forwards unknown kwargs to aiohttp and raises TypeError.
    async for row in container.query_items(
        query=query,
        parameters=parameters,
    ):
        rows.append(row)

    if not rows:
        return None

    rows.sort(key=lambda r: str(r.get("updated_at") or ""))
    item = rows[0]

    session = SessionState.model_validate(item)
    job = session.delivery_job
    if job is None:
        return None

    job.attempts += 1
    job.lease_owner = _WORKER_ID
    job.lease_expires_at = _future_iso(settings.delivery_job_lease_seconds)
    if not job.started_at:
        job.started_at = now_iso
    if job.status == DeliveryJobStatus.queued:
        if session.article is None:
            job.status = DeliveryJobStatus.generating
            session.status = PipelineStatus.generating_background
        else:
            if not job.article_ready_at:
                job.article_ready_at = now_iso
            job.status = DeliveryJobStatus.rendering_docx
            session.status = PipelineStatus.rendering_docx

    await save_session(session)
    logger.info(
        "delivery_job_claimed",
        conversation_id=session.conversation_id,
        job_id=job.job_id,
        kind=job.kind.value,
        status=job.status.value,
        attempts=job.attempts,
    )
    return session


async def _send_delivery_notice(
    session: SessionState,
    message: str,
    *,
    include_feedback: bool = False,
) -> None:
    job = session.delivery_job
    if job is None or not job.service_url or not job.reply_to_activity_id:
        return
    attachments = None
    if include_feedback and job.audit_record_id and job.audit_date:
        attachments = [
            build_feedback_card(
                junction="delivery",
                audit_record_id=job.audit_record_id,
                audit_date=job.audit_date,
            )
        ]
    try:
        await send_reply(
            job.service_url,
            session.conversation_id,
            job.reply_to_activity_id,
            message,
            attachments=attachments,
        )
    except Exception:
        logger.exception("delivery_notice_failed", conversation_id=session.conversation_id)


def _build_delivery_progress_callback(session: SessionState):
    """Build a deduplicated chat progress callback for background generation."""
    sent_messages: set[str] = set()

    async def _send_progress(message: str) -> None:
        if not message or message in sent_messages:
            return
        sent_messages.add(message)
        logger.info(
            "delivery_progress_update",
            conversation_id=session.conversation_id,
            message=message,
        )
        await _send_delivery_notice(session, message)

    return _send_progress


async def _run_generation_step(session: SessionState) -> SessionState:
    from src.agent.conversation import save_session
    from src.llm.factory import create_provider
    from src.pipeline.orchestrator import _generate_fast_path, run_stage2

    job = session.delivery_job
    if job is None:
        raise ValueError("No delivery job attached to session")

    if session.registry is None:
        raise ValueError("Cannot generate without an ingested document registry")

    if job.kind == DeliveryJobKind.article_from_plan and session.plan is None:
        raise ValueError("Cannot generate from plan without an approved plan")

    stage2_provider = create_provider(stage="stage2")
    abstract_provider = create_provider(stage="abstract")
    fast_path_provider = create_provider(stage="fast_path")

    pipeline_audit(
        "delivery",
        "generation_started",
        job_id=job.job_id,
        kind=job.kind.value,
        attempt=job.attempts,
    )
    send_progress_update = _build_delivery_progress_callback(session)

    if job.kind == DeliveryJobKind.fast_path:
        article = await _generate_fast_path(
            session.registry,
            session.full_texts,
            session.user_prompt,
            fast_path_provider,
            external_context=session.external_context,
            progress_callback=send_progress_update,
        )
    else:
        article = await run_stage2(
            session.plan,
            session.registry,
            session.full_texts,
            session.user_prompt,
            stage2_provider,
            external_context=session.external_context,
            progress_callback=send_progress_update,
            abstract_provider=abstract_provider,
        )

    session.article = article
    job.article_ready_at = _utc_now_iso()
    job.status = DeliveryJobStatus.rendering_docx
    session.status = PipelineStatus.rendering_docx
    await save_session(session)
    pipeline_audit(
        "delivery",
        "article_ready",
        job_id=job.job_id,
        kind=job.kind.value,
        sections=len(article.body.sections),
        footnotes=len(article.footnotes),
    )
    await _send_delivery_notice(
        session,
        "I've finished drafting the article. I'm rendering the DOCX now.",
    )
    return session


async def _run_render_and_email_steps(session: SessionState) -> SessionState:
    from src.agent.conversation import save_session
    from src.common.graph_mail import send_docx_email

    job = session.delivery_job
    article = session.article
    if job is None or article is None:
        raise ValueError("Cannot render or email without both a job and an article")

    docx_bytes = format_docx(article)
    job.attachment_filename = job.attachment_filename or build_attachment_filename(session)

    if job.status == DeliveryJobStatus.rendering_docx:
        now_iso = _utc_now_iso()
        job.docx_rendered_at = now_iso
        job.email_started_at = now_iso
        job.status = DeliveryJobStatus.emailing
        session.status = PipelineStatus.emailing
        await save_session(session)
        await append_output_artifact(
            audit_record_id=job.audit_record_id,
            audit_date=job.audit_date,
            artifact=OutputArtifactAudit(
                artifact_kind="docx",
                filename=job.attachment_filename,
                delivery_method="email",
                status="rendered",
                size_bytes=len(docx_bytes),
            ),
            session_status_after=session.status.value,
        )
        pipeline_audit(
            "delivery",
            "docx_rendered",
            job_id=job.job_id,
            filename=job.attachment_filename,
            bytes_len=len(docx_bytes),
        )
        await _send_delivery_notice(
            session,
            f"I've rendered the DOCX and I'm emailing `{job.attachment_filename}` now.",
        )

    subject = f"Your Reshit article is ready: {article.title_block.title_en or article.title_block.title_he}"
    title = article.title_block.title_en or article.title_block.title_he
    body_text = (
        "Your article is ready.\n\n"
        f"Title: {title}\n"
        "The completed DOCX is attached to this email."
    )
    feedback_block = build_email_feedback_block(
        audit_record_id=job.audit_record_id,
        audit_date=job.audit_date,
        junction="delivery",
    )
    body_html = (
        "<html><body style=\"font-family:Arial,sans-serif;font-size:14px;color:#111827;\">"
        "<p>Your article is ready.</p>"
        f"<p><strong>Title:</strong> {html.escape(title)}</p>"
        "<p>The completed DOCX is attached to this email.</p>"
        f"{feedback_block}"
        "</body></html>"
        if feedback_block
        else ""
    )
    user_graph_token = ""
    if settings.is_delegated_graph_mode:
        if not job.user_channel_id or not job.channel_id:
            raise ValueError("Delegated DOCX delivery requires the Bot Framework user and channel IDs.")
        user_graph_token = await get_stored_graph_user_token_for_identity(
            user_id=job.user_channel_id,
            channel_id=job.channel_id,
            connection_name=settings.graph_oauth_connection_name,
            tenant_id=job.tenant_id,
            conversation_id=session.conversation_id,
        )
        if not user_graph_token:
            raise ValueError("The Microsoft 365 sign-in token is no longer available for email delivery.")
    recipient_email = await send_docx_email(
        recipient_user_id=job.user_aad_id,
        filename=job.attachment_filename,
        docx_bytes=docx_bytes,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        graph_tenant_id=job.tenant_id,
        user_graph_token=user_graph_token,
    )

    job.recipient_email = recipient_email
    job.status = DeliveryJobStatus.emailed
    job.completed_at = _utc_now_iso()
    job.lease_owner = ""
    job.lease_expires_at = ""
    session.status = PipelineStatus.completed
    session.error_details = ""
    await save_session(session)
    await append_output_artifact(
        audit_record_id=job.audit_record_id,
        audit_date=job.audit_date,
        artifact=OutputArtifactAudit(
            artifact_kind="docx",
            filename=job.attachment_filename,
            delivery_method="email",
            status="emailed",
            size_bytes=len(docx_bytes),
            recipient=recipient_email,
        ),
        session_status_after=session.status.value,
    )
    await mark_interaction_delivery_status(
        audit_record_id=job.audit_record_id,
        audit_date=job.audit_date,
        response_delivery_status="sent",
        session_status_after=session.status.value,
    )
    pipeline_audit(
        "delivery",
        "email_sent",
        job_id=job.job_id,
        recipient_email=recipient_email,
        filename=job.attachment_filename,
    )
    await _send_delivery_notice(
        session,
        f"I finished the article and emailed `{job.attachment_filename}` to `{recipient_email}`.",
        include_feedback=True,
    )
    return session


async def _process_delivery_session(session: SessionState) -> None:
    from src.agent.conversation import save_session

    job = session.delivery_job
    if job is None or job.status == DeliveryJobStatus.emailed:
        return

    clear_log_context()
    bind_log_context(
        conversation_id=session.conversation_id,
        user_aad_id=job.user_aad_id,
        service_url=job.service_url,
        activity_id=job.reply_to_activity_id,
        component="delivery_worker",
        delivery_job_id=job.job_id,
    )

    try:
        logger.info(
            "delivery_job_processing_started",
            kind=job.kind.value,
            status=job.status.value,
            attempts=job.attempts,
        )
        if job.status == DeliveryJobStatus.generating:
            session = await _run_generation_step(session)
            job = session.delivery_job
            assert job is not None

        if job.status in {DeliveryJobStatus.rendering_docx, DeliveryJobStatus.emailing}:
            await _run_render_and_email_steps(session)

        logger.info("delivery_job_processing_completed", status=session.status.value)
    except Exception as exc:
        job = session.delivery_job
        if job is not None:
            job.status = DeliveryJobStatus.failed
            job.completed_at = _utc_now_iso()
            job.last_error = str(exc)[:4000]
            job.lease_owner = ""
            job.lease_expires_at = ""
        session.status = PipelineStatus.delivery_failed
        session.error_details = str(exc)[:4000]
        await save_session(session)
        await append_output_artifact(
            audit_record_id=job.audit_record_id if job else "",
            audit_date=job.audit_date if job else "",
            artifact=OutputArtifactAudit(
                artifact_kind="docx",
                filename=job.attachment_filename if job else "",
                delivery_method="email",
                status="failed",
            ),
            session_status_after=session.status.value,
            error_details=session.error_details,
        )
        await mark_interaction_delivery_status(
            audit_record_id=job.audit_record_id if job else "",
            audit_date=job.audit_date if job else "",
            response_delivery_status="delivery_failed",
            session_status_after=session.status.value,
            error_details=session.error_details,
        )
        pipeline_audit(
            "delivery",
            "failed",
            job_id=job.job_id if job else "",
            error_type=type(exc).__name__,
        )
        logger.exception("delivery_job_failed", conversation_id=session.conversation_id)
        await _send_delivery_notice(
            session,
            "I generated part of the article but couldn't finish email delivery. "
            "Please try again or ask me to save the latest version.",
            include_feedback=True,
        )
    finally:
        clear_log_context()


async def _delivery_worker_loop() -> None:
    logger.info("delivery_worker_started", worker_id=_WORKER_ID)
    while True:
        try:
            session = await _claim_next_delivery_session()
            if session is None:
                await asyncio.sleep(settings.delivery_worker_poll_seconds)
                continue
            await _process_delivery_session(session)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("delivery_worker_iteration_failed", worker_id=_WORKER_ID)
            await asyncio.sleep(settings.delivery_worker_poll_seconds)


def start_delivery_worker() -> asyncio.Task[None] | None:
    """Start the background delivery worker once per process."""
    global _WORKER_TASK
    if not settings.delivery_worker_enabled or not settings.doc_delivery_enabled:
        logger.info("delivery_worker_disabled")
        return None
    if _WORKER_TASK is not None and not _WORKER_TASK.done():
        return _WORKER_TASK
    _WORKER_TASK = asyncio.create_task(_delivery_worker_loop(), name="delivery-worker")
    return _WORKER_TASK


async def stop_delivery_worker() -> None:
    """Stop the background delivery worker during shutdown."""
    global _WORKER_TASK
    if _WORKER_TASK is None:
        return
    _WORKER_TASK.cancel()
    with suppress(asyncio.CancelledError):
        await _WORKER_TASK
    _WORKER_TASK = None
