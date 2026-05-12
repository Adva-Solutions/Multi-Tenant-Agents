"""Shared report window and interaction-audit query helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from src.agent.manager_reports import _query_interactions_for_date
from src.common.models import InteractionAuditRecord


@dataclass(frozen=True, slots=True)
class ReportWindow:
    start_date: str
    end_date: str
    label: str = "custom"

    def as_tuple(self) -> tuple[str, str]:
        return self.start_date, self.end_date


def iter_report_dates(start_date: str, end_date: str) -> list[str]:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if end < start:
        raise ValueError("end_date must be on or after start_date")
    return [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]


def _current_utc_date() -> date:
    return datetime.now(UTC).date()


def _week_start_sunday(value: date) -> date:
    # Python Monday=0 ... Sunday=6. Reports use Sunday as the first day.
    days_since_sunday = (value.weekday() + 1) % 7
    return value - timedelta(days=days_since_sunday)


def resolve_window(name: str, *, today: date | None = None) -> ReportWindow:
    normalized = name.strip().lower()
    current = today or _current_utc_date()

    if normalized == "today":
        return ReportWindow(current.isoformat(), current.isoformat(), label="today")
    if normalized == "yesterday":
        yesterday = current - timedelta(days=1)
        return ReportWindow(yesterday.isoformat(), yesterday.isoformat(), label="yesterday")
    if normalized == "this_week":
        start = _week_start_sunday(current)
        return ReportWindow(start.isoformat(), current.isoformat(), label="this_week")
    if normalized == "last_7_days":
        end = current - timedelta(days=1)
        start = end - timedelta(days=6)
        return ReportWindow(start.isoformat(), end.isoformat(), label="last_7_days")
    if normalized == "last_week":
        this_week_start = _week_start_sunday(current)
        end = this_week_start - timedelta(days=1)
        start = end - timedelta(days=6)
        return ReportWindow(start.isoformat(), end.isoformat(), label="last_week")

    raise ValueError(f"Unknown report window: {name}")


async def query_interactions_for_window(start_date: str, end_date: str) -> list[InteractionAuditRecord]:
    rows: list[InteractionAuditRecord] = []
    for report_date in iter_report_dates(start_date, end_date):
        rows.extend(await _query_interactions_for_date(report_date))
    rows.sort(key=lambda item: item.created_at)
    return rows
