"""Weekly and on-demand scholar diagnostic reports."""

from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

from src.agent.reporting_shared import query_interactions_for_window, resolve_window
from src.common.config import settings
from src.common.models import (
    InteractionAuditRecord,
    ManagerReportStatus,
    PerUserBreakdown,
    ScholarReport,
    ScholarReportFinding,
    ScholarReportLLMOutput,
)
from src.llm.factory import create_provider

logger = structlog.get_logger()

_SCHOLAR_REPORT_TASK: asyncio.Task[None] | None = None
_PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "scholar-report-analyzer.md"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _report_id(start_date: str, end_date: str, user_aad_id: str = "") -> str:
    base = f"scholar-report:{start_date}:{end_date}"
    return f"{base}:user:{user_aad_id}" if user_aad_id else base


def _is_test_traffic(row: InteractionAuditRecord) -> bool:
    return row.user_aad_id.startswith("e2e-user-") or "live-feedback-" in row.conversation_id


def _matches_user_filter(
    row: InteractionAuditRecord,
    *,
    user_aad_id: str = "",
    user_display_name: str = "",
) -> bool:
    if user_aad_id and row.user_aad_id != user_aad_id:
        return False
    return not (user_display_name and row.user_display_name.strip().lower() != user_display_name.strip().lower())


def _failure_count(rows: list[InteractionAuditRecord]) -> int:
    return sum(1 for row in rows if row.error_details or row.response_delivery_status.endswith("failed"))


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _normalize_interaction(row: InteractionAuditRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "created_at": row.created_at,
        "user_display_name": row.user_display_name,
        "user_aad_id": row.user_aad_id,
        "intent": row.intent,
        "session_status_before": row.session_status_before,
        "session_status_after": row.session_status_after,
        "response_delivery_status": row.response_delivery_status,
        "user_prompt": _truncate(row.user_prompt or "", 1500),
        "assistant_response": _truncate(row.assistant_response or "", 1500),
        "error_details": _truncate(row.error_details or "", 2000),
        "resolved_documents": [
            {"filename": item.filename, "file_type": item.file_type}
            for item in row.resolved_documents
        ],
        "output_artifacts": [
            {"artifact_kind": item.artifact_kind, "status": item.status}
            for item in row.output_artifacts
        ],
    }


def _chunks(items: list[InteractionAuditRecord], size: int) -> list[list[InteractionAuditRecord]]:
    if size <= 0:
        raise ValueError("chunk size must be positive")
    return [items[index : index + size] for index in range(0, len(items), size)]


def _payload_chunks(
    items: list[InteractionAuditRecord],
    *,
    max_items: int,
    max_chars: int = 18000,
) -> list[list[InteractionAuditRecord]]:
    if max_items <= 0:
        raise ValueError("chunk size must be positive")
    chunks: list[list[InteractionAuditRecord]] = []
    current: list[InteractionAuditRecord] = []
    current_chars = 0
    for item in items:
        item_chars = len(json.dumps(_normalize_interaction(item), ensure_ascii=False))
        if current and (len(current) >= max_items or current_chars + item_chars > max_chars):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(item)
        current_chars += item_chars
    if current:
        chunks.append(current)
    return chunks


def _merge_llm_outputs(outputs: list[ScholarReportLLMOutput]) -> ScholarReportLLMOutput:
    summaries = [output.executive_summary for output in outputs if output.executive_summary]
    merged_notes: dict[str, str] = {}
    merged: dict[tuple[str, str], ScholarReportFinding] = {}
    for output in outputs:
        merged_notes.update(output.per_user_notes)
        for finding in output.findings:
            if not finding.interaction_ids:
                continue
            key = (finding.category, finding.title)
            existing = merged.get(key)
            if existing is None:
                merged[key] = finding
                continue
            existing.affected_users = list(dict.fromkeys([*existing.affected_users, *finding.affected_users]))
            existing.affected_user_ids = list(dict.fromkeys([*existing.affected_user_ids, *finding.affected_user_ids]))
            existing.interaction_ids = list(dict.fromkeys([*existing.interaction_ids, *finding.interaction_ids]))
            existing.prompt_examples = list(dict.fromkeys([*existing.prompt_examples, *finding.prompt_examples]))[:5]
            existing.evidence = "\n".join(value for value in (existing.evidence, finding.evidence) if value)
    return ScholarReportLLMOutput(
        executive_summary=" ".join(summaries).strip(),
        findings=list(merged.values()),
        per_user_notes=merged_notes,
    )


def _finding_sort_key(finding: ScholarReportFinding) -> tuple[int, int]:
    severity_weight = {"high": 3, "medium": 2, "low": 1}.get(finding.severity, 0)
    return severity_weight, len(finding.interaction_ids)


async def _analyze_chunk(
    provider: Any,
    chunk: list[InteractionAuditRecord],
    *,
    user_focus: str = "",
) -> ScholarReportLLMOutput:
    system_prompt = _PROMPT_PATH.read_text(encoding="utf-8")
    payload = {
        "user_focus": user_focus,
        "interactions": [_normalize_interaction(row) for row in chunk],
    }
    user_message = json.dumps(payload, ensure_ascii=False, indent=2)
    raw = await provider.complete(
        system_prompt=system_prompt,
        user_message=user_message,
        response_format="json",
        max_tokens=8192,
        temperature=0.1,
    )
    if isinstance(raw, ScholarReportLLMOutput):
        return raw
    if isinstance(raw, dict):
        return ScholarReportLLMOutput.model_validate(raw)
    return ScholarReportLLMOutput.model_validate_json(str(raw))


async def analyze_interactions_with_llm(
    interactions: list[InteractionAuditRecord],
    *,
    user_focus: str = "",
) -> tuple[ScholarReportLLMOutput, dict[str, int | str]]:
    if not interactions:
        return ScholarReportLLMOutput(executive_summary="No non-test interactions to analyze."), {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "model": settings.scholar_report_llm_model,
        }

    provider = create_provider(stage="stage1", model=settings.scholar_report_llm_model)
    chunks = _payload_chunks(interactions, max_items=settings.scholar_report_llm_max_interactions)
    outputs: list[ScholarReportLLMOutput] = []
    input_tokens = 0
    output_tokens = 0
    call_count = 0
    last_error = ""

    for index, chunk in enumerate(chunks):
        normalized_payload = json.dumps([_normalize_interaction(row) for row in chunk], ensure_ascii=False)
        input_tokens += provider.count_tokens(normalized_payload)
        try:
            call_count += 1
            output = await _analyze_chunk(provider, chunk, user_focus=user_focus)
        except Exception as exc:
            last_error = str(exc)
            logger.warning("scholar_report_llm_retry", chunk_index=index, attempt=2, reason=last_error)
            try:
                call_count += 1
                output = await _analyze_chunk(provider, chunk, user_focus=user_focus)
            except Exception as second_exc:
                degraded = ScholarReportLLMOutput(
                    executive_summary=f"Degraded report: analyzer failed after retry ({second_exc}).",
                    findings=[],
                    per_user_notes={},
                )
                return degraded, {
                    "calls": call_count,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "model": settings.scholar_report_llm_model,
                    "last_error": str(second_exc),
                }
        output_tokens += provider.count_tokens(output.model_dump_json())
        outputs.append(output)
        logger.info(
            "scholar_report_llm_call",
            chunk_index=index,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    merged = _merge_llm_outputs(outputs)
    merged.findings.sort(key=_finding_sort_key, reverse=True)
    return merged, {
        "calls": call_count,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model": settings.scholar_report_llm_model,
        "last_error": last_error,
    }


def _build_per_user_breakdowns(
    rows: list[InteractionAuditRecord],
    findings: list[ScholarReportFinding],
    per_user_notes: dict[str, str],
) -> list[PerUserBreakdown]:
    grouped: dict[str, list[InteractionAuditRecord]] = defaultdict(list)
    for row in rows:
        grouped[row.user_aad_id or "unknown"].append(row)

    breakdowns: list[PerUserBreakdown] = []
    for user_aad_id, user_rows in grouped.items():
        finding_indices = [
            index
            for index, finding in enumerate(findings)
            if user_aad_id in finding.affected_user_ids
        ]
        breakdowns.append(
            PerUserBreakdown(
                display_name=user_rows[0].user_display_name,
                user_aad_id=user_aad_id,
                interaction_count=len(user_rows),
                intents=dict(Counter(row.intent or "unknown" for row in user_rows)),
                failure_count=_failure_count(user_rows),
                llm_note=per_user_notes.get(user_aad_id, ""),
                finding_indices=finding_indices,
            )
        )
    breakdowns.sort(key=lambda item: item.interaction_count, reverse=True)
    return breakdowns


def _render_summary(report: ScholarReport) -> str:
    if report.total_interactions == 0:
        scope = (
            f" for {report.user_filter_display_name or report.user_filter_aad_id}"
            if report.user_filter_aad_id
            else ""
        )
        return f"No interactions recorded{scope} from {report.window_start} through {report.window_end}."

    lines = [
        f"Hartman Scholar weekly report for {report.window_start} through {report.window_end}",
        "",
        report.executive_summary or "Report compiled.",
        "",
        f"Total interactions: {report.total_interactions}",
        f"Unique users: {report.unique_users}",
        f"Findings: {len(report.findings)}",
        f"Test traffic excluded from LLM: {report.total_test_traffic}",
        f"LLM: {report.llm_model or settings.scholar_report_llm_model} ({report.llm_calls} calls, "
        f"{report.llm_input_tokens} input tokens, {report.llm_output_tokens} output tokens)",
    ]
    if report.findings:
        lines.append("")
        lines.append("Top findings:")
        for finding in report.findings[:3]:
            lines.append(f"- {finding.title}: {finding.summary}")
    if report.archived_report_url:
        lines.extend(["", f"Archived report: {report.archived_report_url}"])
    return "\n".join(lines).strip()


def _render_markdown(report: ScholarReport, interactions: list[InteractionAuditRecord]) -> str:
    lines = [
        "# Hartman Scholar Weekly Report",
        "",
        f"- Window: `{report.window_start}` through `{report.window_end}`",
        f"- Schedule kind: `{report.schedule_kind}`",
        f"- Generated at: `{report.compiled_at}`",
        f"- User filter: `{report.user_filter_display_name or report.user_filter_aad_id or 'global'}`",
        (
            f"- LLM: `{report.llm_model}` ({report.llm_calls} calls, "
            f"{report.llm_input_tokens} input tokens, {report.llm_output_tokens} output tokens)"
        ),
        "",
        "## Executive Summary",
        "",
        report.executive_summary or "No analyzer summary was produced.",
        "",
        "## Headline Counts",
        "",
        f"- Total interactions: `{report.total_interactions}`",
        f"- Unique users: `{report.unique_users}`",
        f"- Findings: `{len(report.findings)}`",
        f"- Test traffic excluded from LLM: `{report.total_test_traffic}`",
        "",
    ]
    intent_counts = Counter(row.intent or "unknown" for row in interactions)
    if intent_counts:
        lines.extend(["### Intents", ""])
        for intent, count in intent_counts.most_common():
            lines.append(f"- `{intent}`: `{count}`")
        lines.append("")

    category_counts = Counter(finding.category for finding in report.findings)
    if category_counts:
        lines.extend(["### Finding Categories", ""])
        for category, count in category_counts.most_common():
            lines.append(f"- `{category}`: `{count}`")
        lines.append("")

    lines.extend(["## Findings", ""])
    if not report.findings:
        lines.extend(["No findings were produced.", ""])
    for index, finding in enumerate(report.findings, start=1):
        lines.extend(
            [
                f"### {index}. {finding.title}",
                "",
                f"- Category: `{finding.category}`",
                f"- Severity: `{finding.severity}`",
                f"- Confidence: `{finding.confidence}`",
                f"- Affected users: `{', '.join(finding.affected_users) or 'unknown'}`",
                f"- Interaction ids: `{', '.join(finding.interaction_ids)}`",
                "",
                finding.summary,
                "",
                "**Evidence:**",
                "",
                finding.evidence or "No evidence supplied.",
                "",
                "**Suggested fix:**",
                "",
                finding.suggested_fix or "No suggested fix supplied.",
                "",
            ]
        )

    lines.extend(["## Incident Table", ""])
    if report.findings:
        lines.extend(["| User | What happened | Category | Likely fix |", "|---|---|---|---|"])
        for finding in report.findings:
            users = ", ".join(finding.affected_users) or "unknown"
            lines.append(
                f"| {users} | {finding.summary.replace('|', '/')} | `{finding.category}` | "
                f"{finding.suggested_fix.replace('|', '/')} |"
            )
        lines.append("")
    else:
        lines.extend(["No incidents to tabulate.", ""])

    if not report.user_filter_aad_id and not report.user_filter_display_name:
        lines.extend(["## Per-User Breakdown", ""])
        for item in report.per_user_breakdowns:
            lines.extend(
                [
                    f"### {item.display_name or item.user_aad_id}",
                    "",
                    f"- User AAD ID: `{item.user_aad_id}`",
                    f"- Interactions: `{item.interaction_count}`",
                    f"- Failures: `{item.failure_count}`",
                    f"- Intents: `{item.intents}`",
                    f"- LLM note: {item.llm_note or 'No note.'}",
                    "",
                ]
            )
    else:
        lines.extend(["## User Stats", ""])
        for item in report.per_user_breakdowns:
            lines.extend(
                [
                    f"- Display name: `{item.display_name}`",
                    f"- User AAD ID: `{item.user_aad_id}`",
                    f"- Interactions: `{item.interaction_count}`",
                    f"- Failures: `{item.failure_count}`",
                    f"- Intents: `{item.intents}`",
                    "",
                ]
            )

    lines.extend(["## Appendix: Raw Interaction IDs", ""])
    for interaction_id in report.interaction_ids:
        lines.append(f"- `{interaction_id}`")
    lines.append("")
    return "\n".join(lines)


async def compile_scholar_report(
    *,
    start_date: str,
    end_date: str,
    schedule_kind: str = "custom",
    user_aad_id: str = "",
    user_display_name: str = "",
) -> ScholarReport:
    all_rows = await query_interactions_for_window(start_date, end_date)
    scoped_rows = [
        row
        for row in all_rows
        if _matches_user_filter(row, user_aad_id=user_aad_id, user_display_name=user_display_name)
    ]
    test_rows = [row for row in scoped_rows if _is_test_traffic(row)]
    llm_rows = [row for row in scoped_rows if not _is_test_traffic(row)]
    unique_users = {row.user_aad_id for row in scoped_rows if row.user_aad_id}
    resolved_user_aad_id = user_aad_id or (scoped_rows[0].user_aad_id if user_display_name and scoped_rows else "")

    report = ScholarReport(
        id=_report_id(start_date, end_date, resolved_user_aad_id),
        schedule_kind=schedule_kind,
        window_start=start_date,
        window_end=end_date,
        user_filter_aad_id=resolved_user_aad_id,
        user_filter_display_name=user_display_name,
        status=ManagerReportStatus.running,
        recipient_email=settings.scholar_report_recipient_email,
        total_interactions=len(scoped_rows),
        unique_users=len(unique_users),
        total_test_traffic=len(test_rows),
        interaction_ids=[row.id for row in scoped_rows],
        compiled_at=_utc_now_iso(),
        llm_model=settings.scholar_report_llm_model,
        ttl=settings.scholar_reports_ttl_seconds,
    )

    if not scoped_rows:
        report.executive_summary = "No interactions were recorded for this window."
        report.summary_text = _render_summary(report)
        report.detail_markdown = _render_markdown(report, [])
        return report

    logger.info(
        "scholar_report_started",
        window_start=start_date,
        window_end=end_date,
        schedule_kind=schedule_kind,
        user_filter=resolved_user_aad_id or user_display_name,
        total_rows=len(scoped_rows),
    )
    logger.info("scholar_report_pre_filter", kept_count=len(llm_rows), test_traffic_count=len(test_rows))

    output, usage = await analyze_interactions_with_llm(
        llm_rows,
        user_focus=user_display_name or resolved_user_aad_id,
    )
    report.executive_summary = output.executive_summary
    report.findings = output.findings
    report.llm_calls = int(usage.get("calls", 0))
    report.llm_input_tokens = int(usage.get("input_tokens", 0))
    report.llm_output_tokens = int(usage.get("output_tokens", 0))
    report.llm_model = str(usage.get("model", settings.scholar_report_llm_model))
    report.last_error = str(usage.get("last_error", ""))
    report.per_user_breakdowns = _build_per_user_breakdowns(llm_rows, report.findings, output.per_user_notes)
    report.summary_text = _render_summary(report)
    report.detail_markdown = _render_markdown(report, llm_rows)
    return report


async def _load_scholar_report(start_date: str, end_date: str, user_aad_id: str = "") -> ScholarReport | None:
    from src.common.azure_clients import get_scholar_reports_container

    container = await get_scholar_reports_container()
    if container is None:
        return None
    try:
        item = await container.read_item(item=_report_id(start_date, end_date, user_aad_id), partition_key=start_date)
        return ScholarReport.model_validate(item)
    except Exception as exc:
        if "NotFound" in str(type(exc).__name__) or "404" in str(exc):
            return None
        logger.warning("scholar_report_load_failed", window_start=start_date, window_end=end_date, error=str(exc))
        return None


async def _save_scholar_report(report: ScholarReport) -> None:
    from src.common.azure_clients import get_scholar_reports_container

    container = await get_scholar_reports_container()
    if container is None:
        return
    report.updated_at = _utc_now_iso()
    report.ttl = settings.scholar_reports_ttl_seconds
    await container.upsert_item(report.model_dump())


async def deliver_scholar_report(report: ScholarReport) -> ScholarReport:
    from src.common.graph_mail import send_email, upload_file_to_drive

    archive_suffix = f"-user-{report.user_filter_aad_id}" if report.user_filter_aad_id else ""
    archive_filename = f"hartman-scholar-weekly-report-{report.window_start}-to-{report.window_end}{archive_suffix}.md"
    await send_email(
        recipient_email=settings.scholar_report_recipient_email,
        subject=f"Hartman Scholar weekly report for {report.window_start} through {report.window_end}",
        body_text=report.summary_text,
        sender_user_id=settings.scholar_report_archive_user_id or settings.graph_mail_sender_user_id,
    )
    report.email_sent_at = _utc_now_iso()
    report.archived_report_filename = archive_filename
    report.archived_report_url = await upload_file_to_drive(
        drive_user_id=settings.scholar_report_archive_user_id,
        folder_path=settings.scholar_report_archive_folder,
        filename=archive_filename,
        content_bytes=report.detail_markdown.encode("utf-8"),
        content_type="text/markdown; charset=utf-8",
    )
    report.archive_saved_at = _utc_now_iso()
    report.status = ManagerReportStatus.completed
    report.summary_text = _render_summary(report)
    return report


def _scholar_report_worker_ready() -> bool:
    return bool(
        settings.scholar_reports_delivery_enabled
        and settings.scholar_report_recipient_email
        and settings.scholar_report_archive_user_id
    )


def _prior_sunday_saturday_windows(now: datetime) -> list[tuple[str, str]]:
    current_week = resolve_window("this_week", today=now.date())
    current_start = datetime.fromisoformat(current_week.start_date).date()
    windows: list[tuple[str, str]] = []
    for offset in range(settings.scholar_report_backfill_lookback_weeks):
        end = current_start - timedelta(days=1 + offset * 7)
        start = end - timedelta(days=6)
        windows.append((start.isoformat(), end.isoformat()))
    return windows


def _running_record_is_fresh(report: ScholarReport) -> bool:
    if report.status != ManagerReportStatus.running:
        return False
    try:
        return (_utc_now() - datetime.fromisoformat(report.updated_at)).total_seconds() < 3600
    except ValueError:
        return False


async def run_pending_weekly_scholar_report() -> None:
    if not _scholar_report_worker_ready():
        return
    now = _utc_now()
    if now.weekday() != 6 or now.hour < settings.scholar_report_send_hour_utc:
        return

    for start_date, end_date in _prior_sunday_saturday_windows(now):
        existing = await _load_scholar_report(start_date, end_date)
        if existing and existing.status == ManagerReportStatus.completed:
            continue
        if existing and _running_record_is_fresh(existing):
            continue
        report = existing or ScholarReport(
            id=_report_id(start_date, end_date),
            window_start=start_date,
            window_end=end_date,
        )
        report.status = ManagerReportStatus.running
        report.last_error = ""
        await _save_scholar_report(report)
        try:
            compiled = await compile_scholar_report(start_date=start_date, end_date=end_date, schedule_kind="weekly")
            compiled = await deliver_scholar_report(compiled)
            await _save_scholar_report(compiled)
            logger.info(
                "scholar_report_completed",
                window_start=start_date,
                window_end=end_date,
                findings_count=len(compiled.findings),
                llm_input_tokens_total=compiled.llm_input_tokens,
                llm_output_tokens_total=compiled.llm_output_tokens,
                archive_url=compiled.archived_report_url,
            )
        except Exception as exc:
            report.status = ManagerReportStatus.failed
            report.last_error = str(exc)[:4000]
            await _save_scholar_report(report)
            logger.exception("scholar_report_failed", window_start=start_date, window_end=end_date)


async def _scholar_report_worker_loop() -> None:
    logger.info("scholar_report_worker_started")
    while True:
        try:
            await run_pending_weekly_scholar_report()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("scholar_report_worker_iteration_failed")
        await asyncio.sleep(settings.scholar_report_poll_seconds)


def start_scholar_report_worker() -> asyncio.Task[None] | None:
    global _SCHOLAR_REPORT_TASK

    if not _scholar_report_worker_ready():
        logger.info(
            "scholar_report_worker_disabled",
            enabled=settings.scholar_reports_delivery_enabled,
            has_recipient=bool(settings.scholar_report_recipient_email),
            has_archive_user=bool(settings.scholar_report_archive_user_id),
        )
        return None
    if _SCHOLAR_REPORT_TASK is not None and not _SCHOLAR_REPORT_TASK.done():
        return _SCHOLAR_REPORT_TASK
    _SCHOLAR_REPORT_TASK = asyncio.create_task(_scholar_report_worker_loop(), name="scholar-report-worker")
    return _SCHOLAR_REPORT_TASK


async def stop_scholar_report_worker() -> None:
    global _SCHOLAR_REPORT_TASK

    if _SCHOLAR_REPORT_TASK is None:
        return
    _SCHOLAR_REPORT_TASK.cancel()
    with suppress(asyncio.CancelledError):
        await _SCHOLAR_REPORT_TASK
    _SCHOLAR_REPORT_TASK = None
