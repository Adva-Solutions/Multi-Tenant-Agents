# Weekly Scholar Reports Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a Sunday-morning weekly scholar report, plus REST and CLI on-demand triggers for global and per-user reports, with an Opus-powered LLM analyzer over durable interaction-audit rows.

**Architecture:** Add a separate `scholar_reports` subsystem beside the existing daily `manager_reports` subsystem. Reuse the existing interaction-audit source, Graph email/drive helpers, FastAPI lifespan worker pattern, Cosmos client pattern, and `src/llm` provider abstraction. Keep report compilation, delivery, routing, CLI, prompt, and docs in focused files with mocked LLM tests.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, Azure Cosmos async client, Microsoft Graph helpers, existing Foundry/Claude LLM abstraction, pytest, structlog.

---

## File Structure

- Create `src/agent/reporting_shared.py` for date-window resolution and multi-day audit loading shared by reports.
- Create `src/agent/scholar_reports.py` for report compilation, LLM analysis, markdown rendering, delivery, storage, and worker orchestration.
- Create `src/api/routes/scholar_reports.py` for admin-token-protected REST endpoints.
- Create `scripts/run_scholar_report.py` for local/operator execution.
- Create `prompts/scholar-report-analyzer.md` for the Opus analyzer prompt.
- Create `.cursor/skills/scholar-reporting/SKILL.md` for agent-facing discoverability.
- Create `docs/scholar-reports.md` for operator documentation.
- Modify `src/common/models.py`, `src/common/config.py`, `src/common/azure_clients.py`, `src/agent/app.py`, `.env.example`, `infrastructure/main.bicep`, `CLAUDE.md`, and `docs/scholar-agent-quick-start.md`.
- Add `tests/test_scholar_reports.py` and `tests/test_scholar_reports_routes.py`; extend `tests/test_config.py` and `tests/test_azure_clients.py`.

Execution note: do not create git commits during execution unless the user explicitly asks for commits.

---

### Task 1: Shared Window And Audit Query Helpers

**Files:**
- Create: `src/agent/reporting_shared.py`
- Test: `tests/test_scholar_reports.py`

- [ ] **Step 1: Add failing tests for Sunday-week windows and multi-day loading**

Create `tests/test_scholar_reports.py` with:

```python
from __future__ import annotations

from datetime import date

import pytest

from src.common.models import InteractionAuditRecord


def _row(*, row_id: str, audit_date: str, user_aad_id: str = "user-1") -> InteractionAuditRecord:
    return InteractionAuditRecord(
        id=row_id,
        audit_date=audit_date,
        conversation_id=row_id.split(":")[0],
        activity_id=row_id.split(":")[1],
        user_display_name="User One",
        user_aad_id=user_aad_id,
        user_prompt="Write a report",
        assistant_response="Done",
        response_delivery_status="sent",
        created_at=f"{audit_date}T09:00:00+00:00",
    )


def test_iter_report_dates_inclusive() -> None:
    from src.agent.reporting_shared import iter_report_dates

    assert iter_report_dates("2026-04-19", "2026-04-21") == [
        "2026-04-19",
        "2026-04-20",
        "2026-04-21",
    ]


def test_iter_report_dates_rejects_reversed_window() -> None:
    from src.agent.reporting_shared import iter_report_dates

    with pytest.raises(ValueError, match="end_date"):
        iter_report_dates("2026-04-21", "2026-04-19")


def test_resolve_window_last_week_returns_prior_sun_sat() -> None:
    from src.agent.reporting_shared import resolve_window

    window = resolve_window("last_week", today=date(2026, 4, 29))

    assert window.start_date == "2026-04-20"
    assert window.end_date == "2026-04-26"
    assert window.label == "last_week"


def test_resolve_window_handles_today_yesterday_this_week_last_7_days() -> None:
    from src.agent.reporting_shared import resolve_window

    today = date(2026, 4, 29)

    assert resolve_window("today", today=today).as_tuple() == ("2026-04-29", "2026-04-29")
    assert resolve_window("yesterday", today=today).as_tuple() == ("2026-04-28", "2026-04-28")
    assert resolve_window("this_week", today=today).as_tuple() == ("2026-04-26", "2026-04-29")
    assert resolve_window("last_7_days", today=today).as_tuple() == ("2026-04-22", "2026-04-28")


async def test_query_interactions_for_window_loads_multiple_dates(monkeypatch) -> None:
    from src.agent import reporting_shared

    loaded_dates: list[str] = []

    async def fake_query(report_date: str):
        loaded_dates.append(report_date)
        return [_row(row_id=f"conv-{report_date}:act", audit_date=report_date)]

    monkeypatch.setattr(reporting_shared, "_query_interactions_for_date", fake_query)

    rows = await reporting_shared.query_interactions_for_window("2026-04-19", "2026-04-21")

    assert loaded_dates == ["2026-04-19", "2026-04-20", "2026-04-21"]
    assert [row.audit_date for row in rows] == ["2026-04-19", "2026-04-20", "2026-04-21"]
```

- [ ] **Step 2: Run tests and verify they fail because the module does not exist**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py -q
```

Expected: import failure for `src.agent.reporting_shared`.

- [ ] **Step 3: Implement shared helper module**

Create `src/agent/reporting_shared.py`:

```python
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
    # Python Monday=0 ... Sunday=6. We want Sunday as the first day of the week.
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
```

- [ ] **Step 4: Run focused tests and verify pass**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py -q
```

Expected: PASS.

---

### Task 2: Config, Models, And Cosmos Container Wiring

**Files:**
- Modify: `src/common/config.py`
- Modify: `src/common/models.py`
- Modify: `src/common/azure_clients.py`
- Modify: `.env.example`
- Test: `tests/test_config.py`
- Test: `tests/test_azure_clients.py`
- Test: `tests/test_scholar_reports.py`

- [ ] **Step 1: Add failing config and Azure client tests**

Append to `tests/test_config.py`:

```python
def test_scholar_report_defaults_are_configured(monkeypatch):
    for env_name in (
        "COSMOS_SCHOLAR_REPORTS_CONTAINER",
        "SCHOLAR_REPORTS_TTL_SECONDS",
        "SCHOLAR_REPORT_ENABLED",
        "SCHOLAR_REPORT_SEND_HOUR_UTC",
        "SCHOLAR_REPORT_BACKFILL_LOOKBACK_WEEKS",
        "SCHOLAR_REPORT_LLM_MODEL",
        "SCHOLAR_REPORT_LLM_MAX_INTERACTIONS",
        "SCHOLAR_REPORT_ADMIN_TOKEN",
    ):
        monkeypatch.delenv(env_name, raising=False)

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.cosmos_scholar_reports_container == "scholar-reports"
    assert settings.scholar_reports_ttl_seconds == 31536000
    assert settings.scholar_report_enabled is False
    assert settings.scholar_report_send_hour_utc == 6
    assert settings.scholar_report_backfill_lookback_weeks == 4
    assert settings.scholar_report_llm_model == "claude-opus-4-6"
    assert settings.scholar_report_llm_max_interactions == 250
    assert settings.scholar_report_admin_token == ""
    assert settings.scholar_reports_delivery_enabled is False
```

Modify `tests/test_azure_clients.py` imports and assertions:

```python
from src.common.azure_clients import (
    get_cosmos_client,
    get_interaction_audit_container,
    get_manager_reports_container,
    get_scholar_reports_container,
)


# inside test_reporting_container_helpers_use_configured_names:
monkeypatch.setattr(settings, "cosmos_scholar_reports_container", "scholar-reports")

assert await get_scholar_reports_container() == {"container": "scholar-reports"}
```

Append to `tests/test_scholar_reports.py`:

```python
def test_scholar_report_models_accept_llm_output() -> None:
    from src.common.models import ScholarReport, ScholarReportFinding, ScholarReportLLMOutput

    output = ScholarReportLLMOutput(
        executive_summary="One issue affected one user.",
        findings=[
            ScholarReportFinding(
                title="Delivery failed",
                category="delivery_failure",
                severity="high",
                confidence="high",
                summary="Email delivery failed.",
                evidence="Interaction conv-1:act-1 had response_delivery_status=delivery_failed.",
                affected_users=["User One"],
                affected_user_ids=["user-1"],
                interaction_ids=["conv-1:act-1"],
                prompt_examples=["Email it to me"],
                suggested_fix="Inspect Graph mail permissions.",
            )
        ],
        per_user_notes={"user-1": "One failed delivery."},
    )
    report = ScholarReport(
        id="scholar-report:2026-04-19:2026-04-25",
        window_start="2026-04-19",
        window_end="2026-04-25",
        executive_summary=output.executive_summary,
        findings=output.findings,
    )

    assert report.record_type == "scholar_report"
    assert report.findings[0].category == "delivery_failure"
```

- [ ] **Step 2: Run tests and verify they fail**

Run:

```powershell
uv run pytest tests/test_config.py tests/test_azure_clients.py tests/test_scholar_reports.py -q
```

Expected: failures for missing settings, missing models, and missing `get_scholar_reports_container`.

- [ ] **Step 3: Add settings**

In `src/common/config.py`, add near the other Cosmos settings:

```python
cosmos_scholar_reports_container: str = "scholar-reports"
```

Add near manager-report settings:

```python
scholar_reports_ttl_seconds: int = 31536000
scholar_report_enabled: bool = False
scholar_report_send_hour_utc: int = 6
scholar_report_poll_seconds: float = 300.0
scholar_report_backfill_lookback_weeks: int = 4
scholar_report_archive_user_id: str = ""
scholar_report_archive_folder: str = "Hartman Scholar Reports/Weekly"
scholar_report_recipient_email: str = ""
scholar_report_llm_model: str = "claude-opus-4-6"
scholar_report_llm_max_interactions: int = 250
scholar_report_admin_token: str = ""
```

Add property after `manager_reports_delivery_enabled`:

```python
@property
def scholar_reports_delivery_enabled(self) -> bool:
    """Scholar report delivery depends on app-only Graph mail and drive access."""
    return self.scholar_report_enabled and not self.is_delegated_graph_mode
```

- [ ] **Step 4: Add Pydantic models**

In `src/common/models.py`, add after `DailyManagerReport`:

```python
class ScholarReportFinding(BaseModel):
    """One LLM-diagnosed issue or notable pattern in a scholar report."""

    title: str
    category: str
    severity: str = "medium"
    confidence: str = "medium"
    summary: str = ""
    evidence: str = ""
    affected_users: list[str] = Field(default_factory=list)
    affected_user_ids: list[str] = Field(default_factory=list)
    interaction_ids: list[str] = Field(default_factory=list)
    prompt_examples: list[str] = Field(default_factory=list)
    suggested_fix: str = ""


class PerUserBreakdown(BaseModel):
    """Per-scholar weekly activity summary included in global reports."""

    display_name: str = ""
    user_aad_id: str = ""
    interaction_count: int = 0
    intents: dict[str, int] = Field(default_factory=dict)
    failure_count: int = 0
    llm_note: str = ""
    finding_indices: list[int] = Field(default_factory=list)


class ScholarReportLLMOutput(BaseModel):
    """Structured output expected from the scholar report analyzer."""

    executive_summary: str = ""
    findings: list[ScholarReportFinding] = Field(default_factory=list)
    per_user_notes: dict[str, str] = Field(default_factory=dict)


class ScholarReport(BaseModel):
    """Weekly or on-demand scholar diagnostic report."""

    id: str
    record_type: str = "scholar_report"
    schedule_kind: str = "custom"
    window_start: str
    window_end: str
    user_filter_aad_id: str = ""
    user_filter_display_name: str = ""
    status: ManagerReportStatus = ManagerReportStatus.queued
    recipient_email: str = ""
    total_interactions: int = 0
    unique_users: int = 0
    total_test_traffic: int = 0
    executive_summary: str = ""
    findings: list[ScholarReportFinding] = Field(default_factory=list)
    per_user_breakdowns: list[PerUserBreakdown] = Field(default_factory=list)
    summary_text: str = ""
    detail_markdown: str = ""
    interaction_ids: list[str] = Field(default_factory=list)
    archived_report_filename: str = ""
    archived_report_url: str = ""
    email_sent_at: str = ""
    archive_saved_at: str = ""
    compiled_at: str = ""
    llm_model: str = ""
    llm_calls: int = 0
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    last_error: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    ttl: int = 31536000
```

- [ ] **Step 5: Add Cosmos helper and container spec**

In `src/common/azure_clients.py`, add after `get_manager_reports_container`:

```python
async def get_scholar_reports_container():
    """Get the Cosmos DB container for compiled scholar reports."""
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_scholar_reports_container)
```

In `ensure_cosmos_containers`, add a container spec after `manager-reports`:

```python
{
    "id": settings.cosmos_scholar_reports_container,
    "partition_key": PartitionKey(path="/window_start"),
    "default_ttl": settings.scholar_reports_ttl_seconds,
},
```

- [ ] **Step 6: Update `.env.example`**

Add under Cosmos:

```env
COSMOS_SCHOLAR_REPORTS_CONTAINER=scholar-reports
```

Add near manager report settings:

```env
SCHOLAR_REPORT_ENABLED=false
SCHOLAR_REPORTS_TTL_SECONDS=31536000
SCHOLAR_REPORT_RECIPIENT_EMAIL=
SCHOLAR_REPORT_ARCHIVE_USER_ID=
SCHOLAR_REPORT_ARCHIVE_FOLDER=Hartman Scholar Reports/Weekly
SCHOLAR_REPORT_SEND_HOUR_UTC=6
SCHOLAR_REPORT_POLL_SECONDS=300
SCHOLAR_REPORT_BACKFILL_LOOKBACK_WEEKS=4
SCHOLAR_REPORT_LLM_MODEL=claude-opus-4-6
SCHOLAR_REPORT_LLM_MAX_INTERACTIONS=250
SCHOLAR_REPORT_ADMIN_TOKEN=
```

- [ ] **Step 7: Run focused tests**

Run:

```powershell
uv run pytest tests/test_config.py tests/test_azure_clients.py tests/test_scholar_reports.py -q
```

Expected: PASS.

---

### Task 3: Scholar Report Compiler Without Real LLM Calls

**Files:**
- Create: `src/agent/scholar_reports.py`
- Modify: `tests/test_scholar_reports.py`

- [ ] **Step 1: Add failing compile tests with mocked analyzer**

Append to `tests/test_scholar_reports.py`:

```python
async def test_compile_excludes_test_traffic_before_llm(monkeypatch) -> None:
    from src.agent import scholar_reports
    from src.common.models import ScholarReportLLMOutput

    rows = [
        _row(row_id="conv-1:act-1", audit_date="2026-04-19", user_aad_id="user-1"),
        _row(row_id="live-feedback-1:act-2", audit_date="2026-04-19", user_aad_id="e2e-user-1"),
    ]
    seen_rows = []

    async def fake_query(start_date: str, end_date: str):
        return rows

    async def fake_analyze(interactions, *, user_focus: str = ""):
        seen_rows.extend(interactions)
        return ScholarReportLLMOutput(executive_summary="No issues.", findings=[], per_user_notes={}), {
            "calls": 1,
            "input_tokens": 10,
            "output_tokens": 5,
            "model": "claude-opus-4-6",
        }

    monkeypatch.setattr(scholar_reports, "query_interactions_for_window", fake_query)
    monkeypatch.setattr(scholar_reports, "analyze_interactions_with_llm", fake_analyze)

    report = await scholar_reports.compile_scholar_report(
        start_date="2026-04-19",
        end_date="2026-04-25",
        schedule_kind="weekly",
    )

    assert report.total_interactions == 2
    assert report.total_test_traffic == 1
    assert [row.id for row in seen_rows] == ["conv-1:act-1"]


async def test_compile_with_user_filter_only_includes_matching_rows(monkeypatch) -> None:
    from src.agent import scholar_reports
    from src.common.models import ScholarReportLLMOutput

    rows = [
        _row(row_id="conv-1:act-1", audit_date="2026-04-19", user_aad_id="user-1"),
        _row(row_id="conv-2:act-2", audit_date="2026-04-19", user_aad_id="user-2"),
    ]
    rows[1].user_display_name = "User Two"
    seen_rows = []

    async def fake_query(start_date: str, end_date: str):
        return rows

    async def fake_analyze(interactions, *, user_focus: str = ""):
        seen_rows.extend(interactions)
        return ScholarReportLLMOutput(executive_summary="Scoped.", findings=[], per_user_notes={}), {
            "calls": 1,
            "input_tokens": 8,
            "output_tokens": 4,
            "model": "claude-opus-4-6",
        }

    monkeypatch.setattr(scholar_reports, "query_interactions_for_window", fake_query)
    monkeypatch.setattr(scholar_reports, "analyze_interactions_with_llm", fake_analyze)

    report = await scholar_reports.compile_scholar_report(
        start_date="2026-04-19",
        end_date="2026-04-25",
        user_aad_id="user-2",
    )

    assert report.id == "scholar-report:2026-04-19:2026-04-25:user:user-2"
    assert report.total_interactions == 1
    assert [row.id for row in seen_rows] == ["conv-2:act-2"]


async def test_user_filter_zero_rows_returns_no_activity_report(monkeypatch) -> None:
    from src.agent import scholar_reports

    async def fake_query(start_date: str, end_date: str):
        return [_row(row_id="conv-1:act-1", audit_date="2026-04-19", user_aad_id="user-1")]

    monkeypatch.setattr(scholar_reports, "query_interactions_for_window", fake_query)

    report = await scholar_reports.compile_scholar_report(
        start_date="2026-04-19",
        end_date="2026-04-25",
        user_aad_id="missing-user",
    )

    assert report.total_interactions == 0
    assert "No interactions" in report.summary_text
    assert report.llm_calls == 0
```

- [ ] **Step 2: Run tests and verify they fail**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py -q
```

Expected: import failure for `src.agent.scholar_reports`.

- [ ] **Step 3: Implement minimal compiler, renderers, and analyzer stub**

Create `src/agent/scholar_reports.py` with:

```python
"""Weekly and on-demand scholar diagnostic reports."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from contextlib import suppress
from datetime import UTC, datetime, timedelta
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

logger = structlog.get_logger()

_SCHOLAR_REPORT_TASK: asyncio.Task[None] | None = None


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
    if user_display_name and row.user_display_name.strip().lower() != user_display_name.strip().lower():
        return False
    return True


def _failure_count(rows: list[InteractionAuditRecord]) -> int:
    return sum(1 for row in rows if row.error_details or row.response_delivery_status.endswith("failed"))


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
        scope = f" for {report.user_filter_display_name or report.user_filter_aad_id}" if report.user_filter_aad_id else ""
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
    return "\n".join(lines).strip()


def _render_markdown(report: ScholarReport, interactions: list[InteractionAuditRecord]) -> str:
    lines = [
        "# Hartman Scholar Weekly Report",
        "",
        f"- Window: `{report.window_start}` through `{report.window_end}`",
        f"- Schedule kind: `{report.schedule_kind}`",
        f"- Generated at: `{report.compiled_at}`",
        f"- User filter: `{report.user_filter_display_name or report.user_filter_aad_id or 'global'}`",
        f"- LLM: `{report.llm_model}` ({report.llm_calls} calls, {report.llm_input_tokens} input tokens, {report.llm_output_tokens} output tokens)",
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
        lines.append("### Intents")
        lines.append("")
        for intent, count in intent_counts.most_common():
            lines.append(f"- `{intent}`: `{count}`")
        lines.append("")

    lines.append("## Findings")
    lines.append("")
    if not report.findings:
        lines.append("No findings were produced.")
        lines.append("")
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

    if not report.user_filter_aad_id:
        lines.extend(["## Per-User Breakdown", ""])
        for item in report.per_user_breakdowns:
            lines.extend(
                [
                    f"### {item.display_name or item.user_aad_id}",
                    "",
                    f"- User AAD ID: `{item.user_aad_id}`",
                    f"- Interactions: `{item.interaction_count}`",
                    f"- Failures: `{item.failure_count}`",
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
                    "",
                ]
            )

    lines.extend(["## Appendix: Raw Interaction IDs", ""])
    for interaction_id in report.interaction_ids:
        lines.append(f"- `{interaction_id}`")
    lines.append("")
    return "\n".join(lines)


async def analyze_interactions_with_llm(
    interactions: list[InteractionAuditRecord],
    *,
    user_focus: str = "",
) -> tuple[ScholarReportLLMOutput, dict[str, int | str]]:
    return ScholarReportLLMOutput(executive_summary="Analyzer not yet implemented."), {
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "model": settings.scholar_report_llm_model,
    }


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

    report = ScholarReport(
        id=_report_id(start_date, end_date, user_aad_id),
        schedule_kind=schedule_kind,
        window_start=start_date,
        window_end=end_date,
        user_filter_aad_id=user_aad_id,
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
        user_filter=user_aad_id or user_display_name,
        total_rows=len(scoped_rows),
    )
    logger.info("scholar_report_pre_filter", kept_count=len(llm_rows), test_traffic_count=len(test_rows))

    output, usage = await analyze_interactions_with_llm(
        llm_rows,
        user_focus=user_display_name or user_aad_id,
    )
    report.executive_summary = output.executive_summary
    report.findings = output.findings
    report.llm_calls = int(usage.get("calls", 0))
    report.llm_input_tokens = int(usage.get("input_tokens", 0))
    report.llm_output_tokens = int(usage.get("output_tokens", 0))
    report.llm_model = str(usage.get("model", settings.scholar_report_llm_model))
    report.per_user_breakdowns = _build_per_user_breakdowns(llm_rows, report.findings, output.per_user_notes)
    report.summary_text = _render_summary(report)
    report.detail_markdown = _render_markdown(report, llm_rows)
    return report
```

- [ ] **Step 4: Run focused tests**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py -q
```

Expected: PASS.

---

### Task 4: Opus LLM Analyzer, Chunking, Merge, And Degraded Reports

**Files:**
- Modify: `src/agent/scholar_reports.py`
- Create: `prompts/scholar-report-analyzer.md`
- Modify: `tests/test_scholar_reports.py`

- [ ] **Step 1: Add failing tests for chunking, merge, invalid JSON fallback, and token accounting**

Append to `tests/test_scholar_reports.py`:

```python
async def test_compile_chunks_when_over_max_interactions(monkeypatch) -> None:
    from src.agent import scholar_reports

    rows = [_row(row_id=f"conv-{index}:act", audit_date="2026-04-19", user_aad_id=f"user-{index}") for index in range(3)]

    class FakeProvider:
        name = "fake-opus"

        async def complete(self, *args, **kwargs):
            return {
                "executive_summary": "Chunk summary.",
                "findings": [],
                "per_user_notes": {},
            }

        def count_tokens(self, text: str) -> int:
            return max(1, len(text) // 4)

        @property
        def context_limit(self) -> int:
            return 200000

    async def fake_query(start_date: str, end_date: str):
        return rows

    monkeypatch.setattr(scholar_reports, "query_interactions_for_window", fake_query)
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_llm_max_interactions", 2)
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_llm_model", "claude-opus-4-6")
    monkeypatch.setattr(scholar_reports, "create_provider", lambda stage="", model="": FakeProvider())

    report = await scholar_reports.compile_scholar_report(start_date="2026-04-19", end_date="2026-04-25")

    assert report.llm_calls == 2
    assert report.llm_input_tokens > 0
    assert report.llm_output_tokens > 0


async def test_compile_merges_chunked_findings_dedupe_by_title_and_category(monkeypatch) -> None:
    from src.agent import scholar_reports

    rows = [_row(row_id=f"conv-{index}:act", audit_date="2026-04-19", user_aad_id=f"user-{index}") for index in range(2)]
    responses = [
        {
            "executive_summary": "First chunk.",
            "findings": [
                {
                    "title": "Graph delivery issue",
                    "category": "delivery_failure",
                    "severity": "high",
                    "confidence": "high",
                    "summary": "Delivery failed.",
                    "evidence": "conv-0:act failed.",
                    "affected_users": ["User One"],
                    "affected_user_ids": ["user-0"],
                    "interaction_ids": ["conv-0:act"],
                    "prompt_examples": ["Email it"],
                    "suggested_fix": "Check Graph.",
                }
            ],
            "per_user_notes": {"user-0": "Delivery failed."},
        },
        {
            "executive_summary": "Second chunk.",
            "findings": [
                {
                    "title": "Graph delivery issue",
                    "category": "delivery_failure",
                    "severity": "high",
                    "confidence": "medium",
                    "summary": "Delivery also failed later.",
                    "evidence": "conv-1:act failed.",
                    "affected_users": ["User Two"],
                    "affected_user_ids": ["user-1"],
                    "interaction_ids": ["conv-1:act"],
                    "prompt_examples": ["Send the DOCX"],
                    "suggested_fix": "Check Graph.",
                }
            ],
            "per_user_notes": {"user-1": "Delivery failed."},
        },
    ]

    class FakeProvider:
        name = "fake-opus"

        async def complete(self, *args, **kwargs):
            return responses.pop(0)

        def count_tokens(self, text: str) -> int:
            return 1

        @property
        def context_limit(self) -> int:
            return 200000

    async def fake_query(start_date: str, end_date: str):
        return rows

    monkeypatch.setattr(scholar_reports, "query_interactions_for_window", fake_query)
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_llm_max_interactions", 1)
    monkeypatch.setattr(scholar_reports, "create_provider", lambda stage="", model="": FakeProvider())

    report = await scholar_reports.compile_scholar_report(start_date="2026-04-19", end_date="2026-04-25")

    assert len(report.findings) == 1
    assert report.findings[0].interaction_ids == ["conv-0:act", "conv-1:act"]
    assert sorted(report.findings[0].affected_user_ids) == ["user-0", "user-1"]


async def test_compile_handles_invalid_json_then_retry_then_degraded(monkeypatch) -> None:
    from src.agent import scholar_reports

    class FakeProvider:
        name = "fake-opus"

        async def complete(self, *args, **kwargs):
            raise ValueError("invalid json")

        def count_tokens(self, text: str) -> int:
            return 1

        @property
        def context_limit(self) -> int:
            return 200000

    async def fake_query(start_date: str, end_date: str):
        return [_row(row_id="conv-1:act-1", audit_date="2026-04-19")]

    monkeypatch.setattr(scholar_reports, "query_interactions_for_window", fake_query)
    monkeypatch.setattr(scholar_reports, "create_provider", lambda stage="", model="": FakeProvider())

    report = await scholar_reports.compile_scholar_report(start_date="2026-04-19", end_date="2026-04-25")

    assert report.findings == []
    assert "invalid json" in report.last_error
    assert "degraded" in report.executive_summary.lower()
```

- [ ] **Step 2: Run tests and verify failures**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py -q
```

Expected: failures because `analyze_interactions_with_llm` is still a stub.

- [ ] **Step 3: Create analyzer prompt**

Create `prompts/scholar-report-analyzer.md`:

```markdown
# Scholar Report Analyzer

You analyze weekly audit rows for the Hartman Scholar Agent, a Microsoft 365 Copilot Custom Engine Agent that helps scholars plan, draft, revise, translate, and deliver scholarly writing for Reshit.

The audit rows are structured interaction logs. They may include Hebrew prompts and errors. Preserve Hebrew verbatim. Do not transliterate. Diagnose what likely happened from the rows only.

Return JSON only matching this shape:

{
  "executive_summary": "one concise paragraph",
  "findings": [
    {
      "title": "short title",
      "category": "product_bug | likely_product_bug | environment_or_config | user_correctable_input | delivery_failure | rate_limit | unknown",
      "severity": "high | medium | low",
      "confidence": "high | medium | low",
      "summary": "one or two sentences",
      "evidence": "specific evidence with interaction ids and brief prompt/error quotes",
      "affected_users": ["display names"],
      "affected_user_ids": ["aad ids"],
      "interaction_ids": ["interaction ids"],
      "prompt_examples": ["short prompt excerpts, Hebrew preserved"],
      "suggested_fix": "specific operator or code action"
    }
  ],
  "per_user_notes": {
    "aad id": "one-line summary of that user's week"
  }
}

Rules:
- Every finding must include at least one interaction id. If there is no specific evidence, omit the finding.
- Group repeated symptoms into one finding when the same likely cause appears across users.
- Separate product bugs from configuration issues and user-correctable input issues.
- Delivery failures include email, DOCX, Drive/archive, and response-send failures.
- Rate limits include 429, quota, overloaded, or retry-exhausted model calls.
- Do not invent source documents, user identities, or root causes beyond the logs.
- If the rows show normal successful usage, return an empty findings array and a useful executive summary.
```

- [ ] **Step 4: Implement real analyzer**

In `src/agent/scholar_reports.py`, add imports:

```python
import json
from pathlib import Path

from src.llm.factory import create_provider
```

Replace `analyze_interactions_with_llm` with a real implementation and add helpers:

```python
_PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "scholar-report-analyzer.md"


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


async def _analyze_chunk(provider, chunk: list[InteractionAuditRecord], *, user_focus: str = "") -> ScholarReportLLMOutput:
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
        max_tokens=4096,
        temperature=0.1,
        response_model=ScholarReportLLMOutput,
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
    chunks = _chunks(interactions, settings.scholar_report_llm_max_interactions)
    outputs: list[ScholarReportLLMOutput] = []
    input_tokens = 0
    output_tokens = 0
    last_error = ""

    for index, chunk in enumerate(chunks):
        normalized_payload = json.dumps([_normalize_interaction(row) for row in chunk], ensure_ascii=False)
        input_tokens += provider.count_tokens(normalized_payload)
        try:
            output = await _analyze_chunk(provider, chunk, user_focus=user_focus)
        except Exception as exc:
            last_error = str(exc)
            logger.warning("scholar_report_llm_retry", chunk_index=index, attempt=2, reason=last_error)
            try:
                output = await _analyze_chunk(provider, chunk, user_focus=user_focus)
            except Exception as second_exc:
                degraded = ScholarReportLLMOutput(
                    executive_summary=f"Degraded report: analyzer failed after retry ({second_exc}).",
                    findings=[],
                    per_user_notes={},
                )
                return degraded, {
                    "calls": index + 2,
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
        "calls": len(chunks),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model": settings.scholar_report_llm_model,
        "last_error": last_error,
    }
```

In `compile_scholar_report`, after setting LLM usage fields, add:

```python
report.last_error = str(usage.get("last_error", ""))
```

- [ ] **Step 5: Run focused tests**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py -q
```

Expected: PASS.

---

### Task 5: Storage, Delivery, Weekly Worker, And App Wiring

**Files:**
- Modify: `src/agent/scholar_reports.py`
- Modify: `src/agent/app.py`
- Modify: `tests/test_scholar_reports.py`

- [ ] **Step 1: Add failing tests for delivery and weekly worker**

Append to `tests/test_scholar_reports.py`:

```python
async def test_run_pending_weekly_only_fires_on_sunday_after_send_hour(monkeypatch) -> None:
    from datetime import UTC, datetime
    from src.agent import scholar_reports

    compiled_windows: list[tuple[str, str]] = []

    async def fake_load(start_date: str, end_date: str, user_aad_id: str = ""):
        return None

    async def fake_save(report):
        return None

    async def fake_compile(*, start_date: str, end_date: str, schedule_kind: str = "custom", user_aad_id: str = "", user_display_name: str = ""):
        compiled_windows.append((start_date, end_date))
        from src.common.models import ScholarReport
        return ScholarReport(id=f"scholar-report:{start_date}:{end_date}", window_start=start_date, window_end=end_date)

    async def fake_deliver(report):
        report.status = "completed"
        return report

    monkeypatch.setattr(scholar_reports.settings, "scholar_report_enabled", True)
    monkeypatch.setattr(scholar_reports.settings, "graph_auth_mode", "app")
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_recipient_email", "ops@example.com")
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_archive_user_id", "archive-user")
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_send_hour_utc", 6)
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_backfill_lookback_weeks", 1)
    monkeypatch.setattr(scholar_reports, "_utc_now", lambda: datetime(2026, 5, 3, 7, 0, tzinfo=UTC))
    monkeypatch.setattr(scholar_reports, "_load_scholar_report", fake_load)
    monkeypatch.setattr(scholar_reports, "_save_scholar_report", fake_save)
    monkeypatch.setattr(scholar_reports, "compile_scholar_report", fake_compile)
    monkeypatch.setattr(scholar_reports, "deliver_scholar_report", fake_deliver)

    await scholar_reports.run_pending_weekly_scholar_report()

    assert compiled_windows == [("2026-04-26", "2026-05-02")]


async def test_run_pending_weekly_idempotent_when_completed_record_exists(monkeypatch) -> None:
    from datetime import UTC, datetime
    from src.agent import scholar_reports
    from src.common.models import ManagerReportStatus, ScholarReport

    async def fake_load(start_date: str, end_date: str, user_aad_id: str = ""):
        return ScholarReport(
            id=f"scholar-report:{start_date}:{end_date}",
            window_start=start_date,
            window_end=end_date,
            status=ManagerReportStatus.completed,
        )

    async def fail_compile(**kwargs):
        raise AssertionError("should not compile completed report")

    monkeypatch.setattr(scholar_reports.settings, "scholar_report_enabled", True)
    monkeypatch.setattr(scholar_reports.settings, "graph_auth_mode", "app")
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_recipient_email", "ops@example.com")
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_archive_user_id", "archive-user")
    monkeypatch.setattr(scholar_reports.settings, "scholar_report_backfill_lookback_weeks", 1)
    monkeypatch.setattr(scholar_reports, "_utc_now", lambda: datetime(2026, 5, 3, 7, 0, tzinfo=UTC))
    monkeypatch.setattr(scholar_reports, "_load_scholar_report", fake_load)
    monkeypatch.setattr(scholar_reports, "compile_scholar_report", fail_compile)

    await scholar_reports.run_pending_weekly_scholar_report()
```

- [ ] **Step 2: Run tests and verify failures**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py -q
```

Expected: missing worker/storage/delivery functions.

- [ ] **Step 3: Implement storage, delivery, and worker**

Append to `src/agent/scholar_reports.py`:

```python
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
        report = existing or ScholarReport(id=_report_id(start_date, end_date), window_start=start_date, window_end=end_date)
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
```

- [ ] **Step 4: Wire worker into app lifespan**

In `src/agent/app.py`, add import:

```python
from src.agent.scholar_reports import start_scholar_report_worker, stop_scholar_report_worker
```

After `start_manager_report_worker()`:

```python
start_scholar_report_worker()
```

In shutdown after `await stop_manager_report_worker()`:

```python
await stop_scholar_report_worker()
```

- [ ] **Step 5: Run focused tests**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py -q
```

Expected: PASS.

---

### Task 6: REST API And Admin Token Guard

**Files:**
- Create: `src/api/routes/scholar_reports.py`
- Modify: `src/agent/app.py`
- Create: `tests/test_scholar_reports_routes.py`

- [ ] **Step 1: Add route tests**

Create `tests/test_scholar_reports_routes.py`:

```python
from __future__ import annotations

from fastapi.testclient import TestClient

from src.agent.app import app
from src.common.models import ScholarReport


def test_run_endpoint_requires_admin_token(monkeypatch) -> None:
    monkeypatch.setattr("src.api.routes.scholar_reports.settings.scholar_report_admin_token", "secret")

    client = TestClient(app)
    response = client.post("/api/reports/scholar/run", json={"window": "last_week"})

    assert response.status_code == 401


def test_run_endpoint_503_when_admin_token_unset(monkeypatch) -> None:
    monkeypatch.setattr("src.api.routes.scholar_reports.settings.scholar_report_admin_token", "")

    client = TestClient(app)
    response = client.post("/api/reports/scholar/run", json={"window": "last_week"})

    assert response.status_code == 503


def test_run_endpoint_with_window_last_week_returns_report(monkeypatch) -> None:
    async def fake_compile(**kwargs):
        return ScholarReport(
            id="scholar-report:2026-04-19:2026-04-25",
            window_start="2026-04-19",
            window_end="2026-04-25",
            summary_text="summary",
        )

    monkeypatch.setattr("src.api.routes.scholar_reports.settings.scholar_report_admin_token", "secret")
    monkeypatch.setattr("src.api.routes.scholar_reports.compile_scholar_report", fake_compile)

    client = TestClient(app)
    response = client.post(
        "/api/reports/scholar/run",
        headers={"Authorization": "Bearer secret"},
        json={"window": "last_week"},
    )

    assert response.status_code == 200
    assert response.json()["id"] == "scholar-report:2026-04-19:2026-04-25"


def test_run_endpoint_deliver_true_invokes_delivery(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_compile(**kwargs):
        return ScholarReport(id="scholar-report:2026-04-19:2026-04-25", window_start="2026-04-19", window_end="2026-04-25")

    async def fake_deliver(report):
        calls.append(report.id)
        return report

    monkeypatch.setattr("src.api.routes.scholar_reports.settings.scholar_report_admin_token", "secret")
    monkeypatch.setattr("src.api.routes.scholar_reports.compile_scholar_report", fake_compile)
    monkeypatch.setattr("src.api.routes.scholar_reports.deliver_scholar_report", fake_deliver)

    client = TestClient(app)
    response = client.post(
        "/api/reports/scholar/run",
        headers={"Authorization": "Bearer secret"},
        json={"window": "last_week", "deliver": True},
    )

    assert response.status_code == 200
    assert calls == ["scholar-report:2026-04-19:2026-04-25"]
```

- [ ] **Step 2: Run route tests and verify failure**

Run:

```powershell
uv run pytest tests/test_scholar_reports_routes.py -q
```

Expected: route import/path failures.

- [ ] **Step 3: Implement route module**

Create `src/api/routes/scholar_reports.py`:

```python
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from src.agent.reporting_shared import resolve_window
from src.agent.scholar_reports import (
    _load_scholar_report,
    compile_scholar_report,
    deliver_scholar_report,
)
from src.common.config import settings

router = APIRouter(prefix="/api/reports/scholar")
_requests_by_token: dict[str, deque[float]] = defaultdict(deque)


class ScholarReportRunRequest(BaseModel):
    window: str = ""
    start_date: str = ""
    end_date: str = ""
    user_aad_id: str = ""
    user_display_name: str = ""
    deliver: bool = False
    reuse_existing: bool = False


def _require_admin(authorization: str) -> None:
    if not settings.scholar_report_admin_token:
        raise HTTPException(status_code=503, detail="Scholar report admin token is not configured.")
    expected = f"Bearer {settings.scholar_report_admin_token}"
    if authorization != expected:
        raise HTTPException(status_code=401, detail="Unauthorized")
    now = time.time()
    bucket = _requests_by_token[settings.scholar_report_admin_token]
    while bucket and bucket[0] < now - 60:
        bucket.popleft()
    if len(bucket) >= 5:
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    bucket.append(now)


def _resolve_request_window(request: ScholarReportRunRequest) -> tuple[str, str]:
    if request.start_date and request.end_date:
        return request.start_date, request.end_date
    if request.window:
        return resolve_window(request.window).as_tuple()
    raise HTTPException(status_code=400, detail="Provide either window or start_date/end_date.")


@router.post("/run")
async def run_scholar_report(
    request: ScholarReportRunRequest,
    authorization: str = Header(default=""),
):
    _require_admin(authorization)
    start_date, end_date = _resolve_request_window(request)
    if request.reuse_existing:
        existing = await _load_scholar_report(start_date, end_date, request.user_aad_id)
        if existing is not None:
            return existing
    report = await compile_scholar_report(
        start_date=start_date,
        end_date=end_date,
        schedule_kind="custom",
        user_aad_id=request.user_aad_id,
        user_display_name=request.user_display_name,
    )
    if request.deliver:
        report = await deliver_scholar_report(report)
    return report


@router.get("/{report_id}")
async def get_scholar_report(report_id: str, authorization: str = Header(default="")):
    _require_admin(authorization)
    parts = report_id.split(":")
    if len(parts) < 3:
        raise HTTPException(status_code=400, detail="Invalid report id.")
    start_date = parts[1]
    end_date = parts[2]
    user_aad_id = parts[4] if len(parts) >= 5 and parts[3] == "user" else ""
    report = await _load_scholar_report(start_date, end_date, user_aad_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found.")
    return report
```

- [ ] **Step 4: Mount router**

In `src/agent/app.py`, change:

```python
from src.api.routes import feedback, health
```

to:

```python
from src.api.routes import feedback, health, scholar_reports
```

Then add after the feedback router:

```python
app.include_router(scholar_reports.router, tags=["scholar-reports"])
```

- [ ] **Step 5: Run route tests**

Run:

```powershell
uv run pytest tests/test_scholar_reports_routes.py -q
```

Expected: PASS.

---

### Task 7: CLI And Smoke Script

**Files:**
- Create: `scripts/run_scholar_report.py`
- Create: `scripts/smoke_scholar_analyzer.py`

- [ ] **Step 1: Create CLI script**

Create `scripts/run_scholar_report.py`:

```python
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import load_dotenv

load_dotenv(override=False)

from src.agent.reporting_shared import resolve_window
from src.agent.scholar_reports import compile_scholar_report, deliver_scholar_report


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a Hartman Scholar report.")
    parser.add_argument("--window", default="", choices=["last_week", "this_week", "last_7_days", "today", "yesterday"])
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    parser.add_argument("--user", default="", help="Exact user_display_name or user_aad_id from interaction audit rows.")
    parser.add_argument("--deliver", action="store_true", help="Email and archive the report.")
    parser.add_argument("--out", default="", help="Optional markdown output path.")
    return parser.parse_args()


async def _main() -> None:
    args = _parse_args()
    if args.start and args.end:
        start_date, end_date = args.start, args.end
    elif args.window:
        start_date, end_date = resolve_window(args.window).as_tuple()
    else:
        raise SystemExit("Provide --window or --start/--end.")

    user_aad_id = args.user if args.user and "-" in args.user else ""
    user_display_name = "" if user_aad_id else args.user
    report = await compile_scholar_report(
        start_date=start_date,
        end_date=end_date,
        schedule_kind="custom",
        user_aad_id=user_aad_id,
        user_display_name=user_display_name,
    )
    if args.deliver:
        report = await deliver_scholar_report(report)

    if args.out:
        out_path = Path(args.out)
        out_path.write_text(report.detail_markdown, encoding="utf-8")
    else:
        with NamedTemporaryFile("w", suffix=".md", prefix="scholar-report-", delete=False, encoding="utf-8") as handle:
            handle.write(report.detail_markdown)
            out_path = Path(handle.name)

    print(report.summary_text)
    print()
    print(f"Markdown written to: {out_path}")
    if report.archived_report_url:
        print(f"Archived report URL: {report.archived_report_url}")


if __name__ == "__main__":
    asyncio.run(_main())
```

- [ ] **Step 2: Create manual smoke script**

Create `scripts/smoke_scholar_analyzer.py`:

```python
from __future__ import annotations

import argparse
import asyncio

from dotenv import load_dotenv

load_dotenv(override=False)

from src.agent.reporting_shared import resolve_window
from src.agent.scholar_reports import compile_scholar_report


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the real Opus scholar analyzer without delivery.")
    parser.add_argument("--window", default="last_week", choices=["last_week", "this_week", "last_7_days", "today", "yesterday"])
    return parser.parse_args()


async def _main() -> None:
    args = _parse_args()
    start_date, end_date = resolve_window(args.window).as_tuple()
    report = await compile_scholar_report(start_date=start_date, end_date=end_date, schedule_kind="smoke")
    print(report.summary_text)
    print()
    print(report.detail_markdown[:4000])


if __name__ == "__main__":
    asyncio.run(_main())
```

- [ ] **Step 3: Run syntax check**

Run:

```powershell
uv run python -m py_compile scripts/run_scholar_report.py scripts/smoke_scholar_analyzer.py
```

Expected: no output and exit code 0.

---

### Task 8: Infrastructure And Documentation

**Files:**
- Modify: `infrastructure/main.bicep`
- Modify: `CLAUDE.md`
- Modify: `docs/scholar-agent-quick-start.md`
- Create: `docs/scholar-reports.md`
- Create: `.cursor/skills/scholar-reporting/SKILL.md`

- [ ] **Step 1: Update infrastructure parameters and app env**

In `infrastructure/main.bicep`, add parameters near manager report parameters:

```bicep
@description('Enable weekly scholar reports')
param scholarReportEnabled bool = false

@description('Scholar report recipient email')
param scholarReportRecipientEmail string = ''

@description('User ID or UPN whose drive stores archived scholar reports')
param scholarReportArchiveUserId string = ''

@description('Drive folder path for archived scholar reports')
param scholarReportArchiveFolder string = 'Hartman Scholar Reports/Weekly'

@description('UTC hour on Sunday when the scholar report worker may send')
param scholarReportSendHourUtc int = 6

@secure()
@description('Bearer token used to protect scholar report admin endpoints')
param scholarReportAdminToken string = ''
```

Add matching environment variables to the container app env list using the style already present for manager reports:

```bicep
{
  name: 'COSMOS_SCHOLAR_REPORTS_CONTAINER'
  value: 'scholar-reports'
}
{
  name: 'SCHOLAR_REPORT_ENABLED'
  value: string(scholarReportEnabled)
}
{
  name: 'SCHOLAR_REPORT_RECIPIENT_EMAIL'
  value: scholarReportRecipientEmail
}
{
  name: 'SCHOLAR_REPORT_ARCHIVE_USER_ID'
  value: scholarReportArchiveUserId
}
{
  name: 'SCHOLAR_REPORT_ARCHIVE_FOLDER'
  value: scholarReportArchiveFolder
}
{
  name: 'SCHOLAR_REPORT_SEND_HOUR_UTC'
  value: string(scholarReportSendHourUtc)
}
{
  name: 'SCHOLAR_REPORT_ADMIN_TOKEN'
  secureValue: scholarReportAdminToken
}
```

- [ ] **Step 2: Create operator guide**

Create `docs/scholar-reports.md`:

```markdown
# Scholar Reports

Scholar reports are weekly and on-demand diagnostics over the app's durable interaction audit rows. They are intended for operators who need to understand what users did, what failed, and what likely needs attention.

## Scheduled Weekly Report

When `SCHOLAR_REPORT_ENABLED=true`, the app worker runs every Sunday after `SCHOLAR_REPORT_SEND_HOUR_UTC`. It reports on the prior Sunday through Saturday window.

The report is emailed to `SCHOLAR_REPORT_RECIPIENT_EMAIL`, archived as markdown under `SCHOLAR_REPORT_ARCHIVE_FOLDER`, and stored in the `scholar-reports` Cosmos container.

## Manual CLI

Preview last week without sending email:

```powershell
uv run python scripts/run_scholar_report.py --window last_week
```

Run a custom window and write markdown locally:

```powershell
uv run python scripts/run_scholar_report.py --start 2026-04-19 --end 2026-04-25 --out .tmp-scholar-report.md
```

Run a per-user investigation:

```powershell
uv run python scripts/run_scholar_report.py --window last_7_days --user "Shraga Bar-on"
```

Email and archive the report:

```powershell
uv run python scripts/run_scholar_report.py --window last_week --deliver
```

## Manual REST

Set `SCHOLAR_REPORT_ADMIN_TOKEN` in the deployment. Then call:

```powershell
curl -X POST https://<app-host>/api/reports/scholar/run ^
  -H "Authorization: Bearer <token>" ^
  -H "Content-Type: application/json" ^
  -d "{\"window\":\"last_week\",\"deliver\":false}"
```

Per-user REST:

```powershell
curl -X POST https://<app-host>/api/reports/scholar/run ^
  -H "Authorization: Bearer <token>" ^
  -H "Content-Type: application/json" ^
  -d "{\"window\":\"last_7_days\",\"user_display_name\":\"Shraga Bar-on\",\"deliver\":false}"
```

## What The Report Shows

- Executive summary from the Opus analyzer
- Interaction and user counts
- Findings by severity and category
- Evidence with interaction ids and prompt/error excerpts
- Suggested fixes
- Per-user weekly activity breakdown
- LLM token usage and call count

## Finding Categories

- `product_bug`: likely app behavior bug
- `likely_product_bug`: suspicious app behavior that needs inspection
- `environment_or_config`: deployment, Graph, Foundry, or permission issue
- `user_correctable_input`: bad filename, missing file, or unclear user input
- `delivery_failure`: email, DOCX, Drive, or chat delivery failure
- `rate_limit`: model quota or overload
- `unknown`: real issue without enough evidence for a stronger label

## Troubleshooting

- No weekly email: confirm `SCHOLAR_REPORT_ENABLED=true`, recipient/archive settings are populated, and the app is not in delegated Graph mode.
- REST returns 503: set `SCHOLAR_REPORT_ADMIN_TOKEN`.
- Report is degraded: the Opus analyzer failed twice; inspect `last_error` on the stored report.
- No per-user results: use the exact `user_display_name` or `user_aad_id` found in audit rows.
```

- [ ] **Step 3: Create project skill**

Create `.cursor/skills/scholar-reporting/SKILL.md`:

```markdown
---
name: scholar-reporting
description: Use when the user asks for a weekly scholar report, scholar report, usage report, last-week interaction analysis, app monitoring report, issue diagnosis from user interactions, or a per-user history/follow-up report.
---

# Scholar Reporting

Use the in-app scholar report pathway. Do not create ad-hoc one-off shell summaries unless the report subsystem is unavailable.

## Preferred Access

1. For local/operator use, run `uv run python scripts/run_scholar_report.py`.
2. For remote/manual use, call `POST /api/reports/scholar/run` with `Authorization: Bearer <SCHOLAR_REPORT_ADMIN_TOKEN>`.
3. For a specific scholar, pass `--user "<display name or aad id>"` or REST `user_display_name` / `user_aad_id`.

## Common Requests

- "weekly report" means `--window last_week`.
- "last 7 days" means `--window last_7_days`.
- "follow user X" means run a per-user report with that user filter.
- "send it" or "archive it" means use `--deliver` or REST `deliver=true`.

## Report Interpretation

Return the executive summary, top findings, affected users, suggested fixes, and the markdown/archive location. Preserve Hebrew excerpts exactly.
```

- [ ] **Step 4: Update quick-start and CLAUDE.md**

In `docs/scholar-agent-quick-start.md`, append:

```markdown
## Accessing Scholar Reports

Operators can use weekly scholar reports to monitor app health and user interactions. The scheduled report runs Sunday morning for the prior Sunday-Saturday window when `SCHOLAR_REPORT_ENABLED=true`.

For manual or per-user reports, see `docs/scholar-reports.md`.
```

In `CLAUDE.md`, add the `scholar-reports` container row to the Cosmos table:

```markdown
| `scholar-reports` | `/window_start` | Weekly and on-demand diagnostic reports over interaction-audit rows |
```

Add a deployment note:

```markdown
Weekly scholar reports use `SCHOLAR_REPORT_ENABLED`, `SCHOLAR_REPORT_RECIPIENT_EMAIL`, `SCHOLAR_REPORT_ARCHIVE_USER_ID`, `SCHOLAR_REPORT_ARCHIVE_FOLDER`, `SCHOLAR_REPORT_SEND_HOUR_UTC`, `SCHOLAR_REPORT_LLM_MODEL`, and `SCHOLAR_REPORT_ADMIN_TOKEN`.
```

- [ ] **Step 5: Manual doc discovery check**

Run:

```powershell
uv run python -c "from pathlib import Path; print(Path('docs/scholar-reports.md').exists(), Path('.cursor/skills/scholar-reporting/SKILL.md').exists())"
```

Expected output:

```text
True True
```

---

### Task 9: End-To-End Verification

**Files:**
- No new files expected

- [ ] **Step 1: Run focused test suite**

Run:

```powershell
uv run pytest tests/test_scholar_reports.py tests/test_scholar_reports_routes.py tests/test_config.py tests/test_azure_clients.py -q
```

Expected: PASS.

- [ ] **Step 2: Run existing manager report tests to confirm no regression**

Run:

```powershell
uv run pytest tests/test_manager_reports.py tests/test_feedback.py -q
```

Expected: PASS.

- [ ] **Step 3: Run full tests**

Run:

```powershell
uv run pytest -q
```

Expected: PASS, or only unrelated pre-existing failures. If failures appear in files touched by this plan, fix them before proceeding.

- [ ] **Step 4: Run lints on changed files**

Run:

```powershell
uv run ruff check src/agent/reporting_shared.py src/agent/scholar_reports.py src/api/routes/scholar_reports.py src/common/config.py src/common/models.py src/common/azure_clients.py scripts/run_scholar_report.py scripts/smoke_scholar_analyzer.py tests/test_scholar_reports.py tests/test_scholar_reports_routes.py tests/test_config.py tests/test_azure_clients.py
```

Expected: PASS.

- [ ] **Step 5: Optional real Opus smoke test**

Only run when live Foundry config is present and the operator approves token spend:

```powershell
uv run python scripts/smoke_scholar_analyzer.py --window last_7_days
```

Expected: a summary and first 4000 markdown characters print without exception.

## Self-Review

- Spec coverage: the plan covers Sunday weekly cadence, prior Sun-Sat windowing, backfill, on-demand REST and CLI, per-user manual reports, Opus analyzer, chunking, degraded output, token accounting, storage, delivery, app wiring, docs, and project skill.
- Placeholder scan: no plan step depends on unspecified future work; all files, functions, tests, commands, and expected outcomes are named.
- Type consistency: model names, function signatures, environment variables, and id formats match the approved spec.

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-04-29-weekly-scholar-reports.md`. Two execution options:

**1. Subagent-Driven (recommended)** - dispatch a fresh subagent per task, review between tasks, fast iteration.

**2. Inline Execution** - execute tasks in this session using executing-plans, batch execution with checkpoints.

Which approach?
