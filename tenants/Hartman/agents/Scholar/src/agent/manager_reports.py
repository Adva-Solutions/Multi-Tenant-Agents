"""Durable interaction auditing plus once-daily manager reports."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from src.common.config import settings
from src.common.models import (
    DailyManagerReport,
    InputAttachmentAudit,
    InteractionAuditRecord,
    ManagerReportStatus,
    OutputArtifactAudit,
    ResolvedDocumentAudit,
    UserFeedbackAudit,
)

logger = structlog.get_logger()

_MANAGER_REPORT_TASK: asyncio.Task[None] | None = None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _iso_to_date(value: str) -> str:
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        return _utc_now().date().isoformat()


def build_interaction_audit_id(conversation_id: str, activity_id: str) -> str:
    return f"{conversation_id}:{activity_id}"


def summarize_inbound_attachments(attachments: list[dict]) -> list[InputAttachmentAudit]:
    summary: list[InputAttachmentAudit] = []
    for attachment in attachments:
        content = attachment.get("content")
        content_url = str(attachment.get("contentUrl") or "")
        has_download_url = False
        has_inline_content = False
        if isinstance(content, dict):
            has_download_url = bool(
                content.get("downloadUrl")
                or (content.get("fileDownloadInfo") or {}).get("downloadUrl")
            )
            has_inline_content = bool(content.get("text"))
        elif isinstance(content, str):
            has_inline_content = bool(content)
        summary.append(
            InputAttachmentAudit(
                name=str(attachment.get("name") or ""),
                content_type=str(attachment.get("contentType") or ""),
                file_type=_infer_file_type(str(attachment.get("name") or "")),
                has_content_url=bool(content_url),
                has_download_url=has_download_url,
                has_inline_content=has_inline_content,
            )
        )
    return summary


def summarize_resolved_documents(documents: list[object]) -> list[ResolvedDocumentAudit]:
    summary: list[ResolvedDocumentAudit] = []
    for document in documents:
        content_bytes = getattr(document, "content_bytes", b"") or b""
        summary.append(
            ResolvedDocumentAudit(
                filename=str(getattr(document, "filename", "")),
                file_type=str(getattr(document, "file_type", "")),
                input_method=str(getattr(document, "input_method", "")),
                size_bytes=len(content_bytes),
            )
        )
    return summary


def _infer_file_type(filename: str) -> str:
    lower = filename.lower()
    for suffix in (".docx", ".pdf", ".txt", ".pptx", ".doc"):
        if lower.endswith(suffix):
            return suffix.lstrip(".")
    return ""


async def _load_interaction_audit(audit_record_id: str, audit_date: str) -> InteractionAuditRecord | None:
    from src.common.azure_clients import get_interaction_audit_container

    container = await get_interaction_audit_container()
    if container is None:
        return None
    try:
        item = await container.read_item(item=audit_record_id, partition_key=audit_date)
        return InteractionAuditRecord.model_validate(item)
    except Exception as exc:
        if "NotFound" in str(type(exc).__name__) or "404" in str(exc):
            return None
        logger.warning("interaction_audit_load_failed", audit_record_id=audit_record_id, error=str(exc))
        return None


async def save_interaction_audit(record: InteractionAuditRecord) -> None:
    """Persist a durable per-turn interaction audit record."""
    from src.common.azure_clients import get_interaction_audit_container

    if not settings.interaction_audit_enabled:
        return

    container = await get_interaction_audit_container()
    if container is None:
        return

    record.updated_at = _utc_now_iso()
    record.ttl = settings.interaction_audit_ttl_seconds
    await container.upsert_item(record.model_dump())


async def record_interaction_audit(
    *,
    conversation_id: str,
    activity_id: str,
    channel_id: str,
    service_url: str,
    from_user_id: str,
    user_display_name: str,
    user_aad_id: str,
    tenant_id: str,
    user_prompt: str,
    assistant_response: str,
    assistant_response_format: str,
    response_delivery_status: str,
    reply_activity_id: str,
    intent: str = "",
    session_status_before: str = "",
    session_status_after: str = "",
    inbound_attachments: list[InputAttachmentAudit] | None = None,
    resolved_documents: list[ResolvedDocumentAudit] | None = None,
    output_artifacts: list[OutputArtifactAudit] | None = None,
    error_details: str = "",
    audit_date: str = "",
) -> InteractionAuditRecord:
    """Create or replace the durable audit record for a user turn."""
    created_at = _utc_now_iso()
    normalized_audit_date = audit_date or _iso_to_date(created_at)
    record = InteractionAuditRecord(
        id=build_interaction_audit_id(conversation_id, activity_id),
        audit_date=normalized_audit_date,
        conversation_id=conversation_id,
        activity_id=activity_id,
        channel_id=channel_id,
        service_url=service_url,
        from_user_id=from_user_id,
        user_display_name=user_display_name,
        user_aad_id=user_aad_id,
        tenant_id=tenant_id,
        intent=intent,
        session_status_before=session_status_before,
        session_status_after=session_status_after,
        user_prompt=user_prompt,
        assistant_response=assistant_response,
        assistant_response_format=assistant_response_format,
        response_delivery_status=response_delivery_status,
        reply_activity_id=reply_activity_id,
        inbound_attachments=inbound_attachments or [],
        resolved_documents=resolved_documents or [],
        output_artifacts=output_artifacts or [],
        error_details=error_details[:4000],
        created_at=created_at,
    )
    await save_interaction_audit(record)
    return record


async def append_output_artifact(
    *,
    audit_record_id: str,
    audit_date: str,
    artifact: OutputArtifactAudit,
    session_status_after: str = "",
    error_details: str = "",
) -> None:
    """Append a generated artifact to an existing interaction record."""
    record = await _load_interaction_audit(audit_record_id, audit_date)
    if record is None:
        return
    duplicate = any(
        existing.filename == artifact.filename
        and existing.delivery_method == artifact.delivery_method
        and existing.status == artifact.status
        and existing.artifact_kind == artifact.artifact_kind
        for existing in record.output_artifacts
    )
    if not duplicate:
        record.output_artifacts.append(artifact)
    if session_status_after:
        record.session_status_after = session_status_after
    if error_details:
        record.error_details = error_details[:4000]
    await save_interaction_audit(record)


async def mark_interaction_delivery_status(
    *,
    audit_record_id: str,
    audit_date: str,
    response_delivery_status: str = "",
    session_status_after: str = "",
    error_details: str = "",
) -> None:
    """Update top-level delivery state on an existing interaction record."""
    record = await _load_interaction_audit(audit_record_id, audit_date)
    if record is None:
        return
    if response_delivery_status:
        record.response_delivery_status = response_delivery_status
    if session_status_after:
        record.session_status_after = session_status_after
    if error_details:
        record.error_details = error_details[:4000]
    await save_interaction_audit(record)


async def record_interaction_feedback(
    *,
    audit_record_id: str,
    audit_date: str,
    junction: str,
    sentiment: str,
    note: str = "",
    source: str = "",
    related_reply_activity_id: str = "",
) -> InteractionAuditRecord | None:
    """Attach or update feedback on an existing interaction audit record."""
    record = await _load_interaction_audit(audit_record_id, audit_date)
    if record is None:
        return None

    existing = record.feedback or UserFeedbackAudit()
    record.feedback = UserFeedbackAudit(
        junction=junction or existing.junction,
        sentiment=sentiment or existing.sentiment,
        note=note if note else existing.note,
        source=source or existing.source,
        related_reply_activity_id=related_reply_activity_id or existing.related_reply_activity_id,
        submitted_at=_utc_now_iso(),
    )
    await save_interaction_audit(record)
    return record


async def _query_interactions_for_date(report_date: str) -> list[InteractionAuditRecord]:
    from src.common.azure_clients import get_interaction_audit_container

    container = await get_interaction_audit_container()
    if container is None:
        return []

    query = "SELECT * FROM c WHERE c.audit_date = @report_date"
    parameters = [{"name": "@report_date", "value": report_date}]
    rows: list[InteractionAuditRecord] = []
    async for row in container.query_items(
        query=query,
        parameters=parameters,
        partition_key=report_date,
    ):
        rows.append(InteractionAuditRecord.model_validate(row))
    rows.sort(key=lambda item: item.created_at)
    return rows


async def _load_daily_report(report_date: str) -> DailyManagerReport | None:
    from src.common.azure_clients import get_manager_reports_container

    container = await get_manager_reports_container()
    if container is None:
        return None
    report_id = f"manager-report:{report_date}"
    try:
        item = await container.read_item(item=report_id, partition_key=report_date)
        return DailyManagerReport.model_validate(item)
    except Exception as exc:
        if "NotFound" in str(type(exc).__name__) or "404" in str(exc):
            return None
        logger.warning("manager_report_load_failed", report_date=report_date, error=str(exc))
        return None


async def _save_daily_report(report: DailyManagerReport) -> None:
    from src.common.azure_clients import get_manager_reports_container

    container = await get_manager_reports_container()
    if container is None:
        return
    report.updated_at = _utc_now_iso()
    report.ttl = settings.manager_reports_ttl_seconds
    await container.upsert_item(report.model_dump())


def _render_report_summary(report_date: str, interactions: list[InteractionAuditRecord]) -> str:
    unique_users = {row.user_aad_id for row in interactions if row.user_aad_id}
    failures = [row for row in interactions if row.error_details or row.response_delivery_status.endswith("failed")]
    artifact_count = sum(len(row.output_artifacts) for row in interactions)
    lines = [
        f"Hartman Scholar daily report for {report_date}",
        "",
        f"Total interactions: {len(interactions)}",
        f"Unique users: {len(unique_users)}",
        f"Failures or delivery issues: {len(failures)}",
        f"Generated artifacts tracked: {artifact_count}",
    ]
    if failures:
        lines.append("")
        lines.append("Interactions with issues:")
        for row in failures[: settings.manager_report_max_digest_items]:
            lines.append(
                f"- {row.created_at}: {row.conversation_id} / {row.activity_id}"
                f" [{row.intent or 'unknown'}] {row.error_details[:180]}"
            )
    return "\n".join(lines).strip()


def _render_detail_markdown(report_date: str, interactions: list[InteractionAuditRecord]) -> str:
    lines = [
        f"# Hartman Scholar Daily Report",
        "",
        f"- Report date: `{report_date}`",
        f"- Generated at: `{_utc_now_iso()}`",
        f"- Total interactions: `{len(interactions)}`",
        f"- Unique users: `{len({row.user_aad_id for row in interactions if row.user_aad_id})}`",
        "",
    ]
    if not interactions:
        lines.append("No interactions were recorded for this date.")
        return "\n".join(lines)

    for index, row in enumerate(interactions, start=1):
        lines.extend(
            [
                f"## Interaction {index}",
                "",
                f"- Time: `{row.created_at}`",
                f"- Conversation: `{row.conversation_id}`",
                f"- Activity: `{row.activity_id}`",
                f"- Sender: `{row.user_display_name or 'unknown'}`",
                f"- Sender ID: `{row.from_user_id or 'unknown'}`",
                f"- User: `{row.user_aad_id or 'unknown'}`",
                f"- Tenant: `{row.tenant_id or 'unknown'}`",
                f"- Channel: `{row.channel_id or 'unknown'}`",
                f"- Intent: `{row.intent or 'unknown'}`",
                f"- Status before: `{row.session_status_before or 'unknown'}`",
                f"- Status after: `{row.session_status_after or 'unknown'}`",
                f"- Response delivery: `{row.response_delivery_status or 'unknown'}`",
                "",
            ]
        )
        if row.inbound_attachments:
            lines.append("### Inbound Attachments")
            lines.append("")
            for attachment in row.inbound_attachments:
                lines.append(
                    f"- `{attachment.name or 'unnamed'}` "
                    f"(content_type=`{attachment.content_type or 'unknown'}`, "
                    f"file_type=`{attachment.file_type or 'unknown'}`, "
                    f"content_url={attachment.has_content_url}, "
                    f"download_url={attachment.has_download_url})"
                )
            lines.append("")
        if row.resolved_documents:
            lines.append("### Resolved Documents")
            lines.append("")
            for document in row.resolved_documents:
                lines.append(
                    f"- `{document.filename}` via `{document.input_method or 'unknown'}` "
                    f"(`{document.file_type or 'unknown'}`, {document.size_bytes:,} bytes)"
                )
            lines.append("")
        if row.output_artifacts:
            lines.append("### Output Artifacts")
            lines.append("")
            for artifact in row.output_artifacts:
                location = f", location=`{artifact.location}`" if artifact.location else ""
                recipient = f", recipient=`{artifact.recipient}`" if artifact.recipient else ""
                lines.append(
                    f"- `{artifact.filename or artifact.artifact_kind}` via `{artifact.delivery_method or 'unknown'}` "
                    f"status=`{artifact.status or 'unknown'}` ({artifact.size_bytes:,} bytes{recipient}{location})"
                )
            lines.append("")
        lines.extend(
            [
                "### User Prompt",
                "",
                "```text",
                row.user_prompt or "",
                "```",
                "",
                "### Assistant Response",
                "",
                "```text",
                row.assistant_response or "",
                "```",
                "",
            ]
        )
        if row.error_details:
            lines.extend(
                [
                    "### Error Details",
                    "",
                    "```text",
                    row.error_details,
                    "```",
                    "",
                ]
            )
    return "\n".join(lines)


async def compile_daily_manager_report(report_date: str) -> DailyManagerReport:
    """Compile a daily manager report from durable interaction audit rows."""
    interactions = await _query_interactions_for_date(report_date)
    summary_text = _render_report_summary(report_date, interactions)
    detail_markdown = _render_detail_markdown(report_date, interactions)
    unique_users = {row.user_aad_id for row in interactions if row.user_aad_id}
    failure_count = sum(
        1 for row in interactions if row.error_details or row.response_delivery_status.endswith("failed")
    )
    report = DailyManagerReport(
        id=f"manager-report:{report_date}",
        report_date=report_date,
        status=ManagerReportStatus.running,
        recipient_email=settings.manager_report_recipient_email,
        total_interactions=len(interactions),
        unique_users=len(unique_users),
        failure_count=failure_count,
        compiled_at=_utc_now_iso(),
        summary_text=summary_text,
        detail_markdown=detail_markdown,
        interaction_ids=[row.id for row in interactions],
    )
    report.ttl = settings.manager_reports_ttl_seconds
    return report


async def deliver_daily_manager_report(report: DailyManagerReport) -> DailyManagerReport:
    """Send the manager digest email and archive the detailed report file."""
    from src.common.graph_mail import send_email, upload_file_to_drive

    archive_filename = f"hartman-scholar-daily-report-{report.report_date}.md"
    await send_email(
        recipient_email=settings.manager_report_recipient_email,
        subject=f"Hartman Scholar daily report for {report.report_date}",
        body_text=report.summary_text,
    )
    report.email_sent_at = _utc_now_iso()
    report.archived_report_filename = archive_filename

    archive_url = await upload_file_to_drive(
        drive_user_id=settings.manager_report_archive_user_id,
        folder_path=settings.manager_report_archive_folder,
        filename=archive_filename,
        content_bytes=report.detail_markdown.encode("utf-8"),
        content_type="text/markdown",
    )
    report.archive_saved_at = _utc_now_iso()
    report.archived_report_url = archive_url
    report.status = ManagerReportStatus.completed
    return report


def _report_worker_ready() -> bool:
    return bool(
        settings.manager_reports_delivery_enabled
        and settings.manager_report_recipient_email
        and settings.manager_report_archive_user_id
    )


async def run_pending_daily_manager_report() -> None:
    """Compile and deliver the prior day's manager report when due."""
    if not _report_worker_ready():
        return

    now = _utc_now()
    if now.hour < settings.manager_report_send_hour_utc:
        return

    report_date = (now.date() - timedelta(days=1)).isoformat()
    existing = await _load_daily_report(report_date)
    if existing and existing.status == ManagerReportStatus.completed:
        return
    if existing and existing.status == ManagerReportStatus.running:
        try:
            age_seconds = (_utc_now() - datetime.fromisoformat(existing.updated_at)).total_seconds()
        except ValueError:
            age_seconds = 0
        if age_seconds < 3600:
            return

    report = existing or DailyManagerReport(
        id=f"manager-report:{report_date}",
        report_date=report_date,
        recipient_email=settings.manager_report_recipient_email,
    )
    report.status = ManagerReportStatus.running
    report.last_error = ""
    await _save_daily_report(report)

    try:
        compiled = await compile_daily_manager_report(report_date)
        compiled = await deliver_daily_manager_report(compiled)
        await _save_daily_report(compiled)
        logger.info(
            "manager_report_completed",
            report_date=report_date,
            total_interactions=compiled.total_interactions,
            archive_url=compiled.archived_report_url,
        )
    except Exception as exc:
        report.status = ManagerReportStatus.failed
        report.last_error = str(exc)[:4000]
        await _save_daily_report(report)
        logger.exception("manager_report_failed", report_date=report_date)


async def _manager_report_worker_loop() -> None:
    logger.info("manager_report_worker_started")
    while True:
        try:
            await run_pending_daily_manager_report()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("manager_report_worker_iteration_failed")
        await asyncio.sleep(settings.manager_report_poll_seconds)


def start_manager_report_worker() -> asyncio.Task[None] | None:
    """Start the daily manager report worker once per process."""
    global _MANAGER_REPORT_TASK

    if not _report_worker_ready():
        logger.info(
            "manager_report_worker_disabled",
            enabled=settings.manager_reports_delivery_enabled,
            has_recipient=bool(settings.manager_report_recipient_email),
            has_archive_user=bool(settings.manager_report_archive_user_id),
        )
        return None
    if _MANAGER_REPORT_TASK is not None and not _MANAGER_REPORT_TASK.done():
        return _MANAGER_REPORT_TASK
    _MANAGER_REPORT_TASK = asyncio.create_task(_manager_report_worker_loop(), name="manager-report-worker")
    return _MANAGER_REPORT_TASK


async def stop_manager_report_worker() -> None:
    """Stop the manager report worker during shutdown."""
    global _MANAGER_REPORT_TASK

    if _MANAGER_REPORT_TASK is None:
        return
    _MANAGER_REPORT_TASK.cancel()
    with suppress(asyncio.CancelledError):
        await _MANAGER_REPORT_TASK
    _MANAGER_REPORT_TASK = None

