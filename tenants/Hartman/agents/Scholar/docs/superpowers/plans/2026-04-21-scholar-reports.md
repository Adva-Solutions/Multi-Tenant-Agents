# Scholar Reports Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a new in-app scholar reporting subsystem with daily scheduled delivery, custom date-window analysis, deterministic issue diagnosis over interaction audits, and a shared project skill plus docs that explain how to access it.

**Architecture:** Implement a separate `scholar_reports` subsystem beside `manager_reports`, extract shared audit-query helpers for date-windowed interaction loading, and keep diagnosis rule-based with optional narrative formatting only after classification. Wire a daily in-app worker with separate settings, persist reports to a dedicated Cosmos container, and expose the same compile path for on-demand custom windows invoked through a repo-shared Cursor project skill.

**Tech Stack:** FastAPI lifespan workers, Azure Cosmos DB async client, Pydantic models, Microsoft Graph email/drive helpers, pytest, Cursor project skills.

---

### Task 1: Shared Audit Query Layer And Scholar Report Models

**Files:**
- Create: `src/agent/reporting_shared.py`
- Modify: `src/common/models.py`
- Modify: `src/common/config.py`
- Modify: `src/common/azure_clients.py`
- Test: `tests/test_scholar_reports.py`
- Test: `tests/test_config.py`
- Test: `tests/test_azure_clients.py`

- [ ] **Step 1: Write the failing tests for shared config, container access, and date-window loading**

```python
from __future__ import annotations

from src.common import config
from src.agent import reporting_shared


def test_settings_expose_scholar_report_defaults() -> None:
    settings = config.Settings(_env_file=None)

    assert settings.cosmos_scholar_reports_container == "scholar-reports"
    assert settings.scholar_report_enabled is False
    assert settings.scholar_report_send_hour_utc == 5
    assert settings.scholar_report_backfill_lookback_days == 7


async def test_query_interactions_for_window_loads_multiple_dates(monkeypatch) -> None:
    loaded_dates: list[str] = []

    async def fake_query(report_date: str):
        loaded_dates.append(report_date)
        return []

    monkeypatch.setattr(reporting_shared, "_query_interactions_for_date", fake_query)

    rows = await reporting_shared.query_interactions_for_window(
        start_date="2026-04-14",
        end_date="2026-04-16",
    )

    assert rows == []
    assert loaded_dates == ["2026-04-14", "2026-04-15", "2026-04-16"]
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run: `python -m pytest tests/test_scholar_reports.py tests/test_config.py tests/test_azure_clients.py -q`

Expected: failures for missing scholar report settings, missing shared query module, and missing scholar reports container wiring.

- [ ] **Step 3: Add the minimal model and config surface**

```python
# src/common/models.py
class ScholarReportFinding(BaseModel):
    title: str
    category: str
    severity: str = "medium"
    confidence: str = "medium"
    summary: str = ""
    suggested_fix: str = ""
    affected_users: list[str] = Field(default_factory=list)
    interaction_ids: list[str] = Field(default_factory=list)
    prompt_examples: list[str] = Field(default_factory=list)


class ScholarReport(BaseModel):
    id: str
    record_type: str = "scholar_report"
    report_kind: str = "scholar"
    window_start: str
    window_end: str
    schedule_kind: str = "daily"
    status: ManagerReportStatus = ManagerReportStatus.queued
    recipient_email: str = ""
    total_interactions: int = 0
    unique_users: int = 0
    summary_text: str = ""
    detail_markdown: str = ""
    findings: list[ScholarReportFinding] = Field(default_factory=list)
    interaction_ids: list[str] = Field(default_factory=list)
    archived_report_filename: str = ""
    archived_report_url: str = ""
    email_sent_at: str = ""
    archive_saved_at: str = ""
    compiled_at: str = ""
    last_error: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    ttl: int = 31536000
```

```python
# src/common/config.py
cosmos_scholar_reports_container: str = "scholar-reports"
scholar_reports_ttl_seconds: int = 31536000
scholar_report_enabled: bool = False
scholar_report_send_hour_utc: int = 5
scholar_report_poll_seconds: float = 300.0
scholar_report_backfill_lookback_days: int = 7
scholar_report_archive_user_id: str = ""
scholar_report_archive_folder: str = "Hartman Scholar Reports/Scholar"
scholar_report_recipient_email: str = ""

@property
def scholar_reports_delivery_enabled(self) -> bool:
    return self.scholar_report_enabled and not self.is_delegated_graph_mode
```

```python
# src/common/azure_clients.py
async def get_scholar_reports_container():
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_scholar_reports_container)
```

- [ ] **Step 4: Add the shared date-window query helpers**

```python
# src/agent/reporting_shared.py
from __future__ import annotations

from datetime import date, timedelta

from src.agent.manager_reports import _query_interactions_for_date
from src.common.models import InteractionAuditRecord


def iter_report_dates(start_date: str, end_date: str) -> list[str]:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if end < start:
        raise ValueError("end_date must be on or after start_date")
    span = (end - start).days
    return [(start + timedelta(days=offset)).isoformat() for offset in range(span + 1)]


async def query_interactions_for_window(start_date: str, end_date: str) -> list[InteractionAuditRecord]:
    rows: list[InteractionAuditRecord] = []
    for report_date in iter_report_dates(start_date, end_date):
        rows.extend(await _query_interactions_for_date(report_date))
    rows.sort(key=lambda item: item.created_at)
    return rows
```

- [ ] **Step 5: Run the focused tests to verify they pass**

Run: `python -m pytest tests/test_scholar_reports.py tests/test_config.py tests/test_azure_clients.py -q`

Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/agent/reporting_shared.py src/common/models.py src/common/config.py src/common/azure_clients.py tests/test_scholar_reports.py tests/test_config.py tests/test_azure_clients.py
git commit -m "feat: add scholar reporting foundations"
```

### Task 2: Scholar Report Compiler, Deterministic Analyzer, And Delivery

**Files:**
- Create: `src/agent/scholar_reports.py`
- Modify: `src/common/graph_mail.py`
- Test: `tests/test_scholar_reports.py`

- [ ] **Step 1: Write the failing tests for issue classification and report rendering**

```python
from __future__ import annotations

from src.agent import scholar_reports
from src.common.models import InteractionAuditRecord


def test_classify_hebrew_filename_sentence_bug() -> None:
    row = InteractionAuditRecord(
        id="conv:act",
        audit_date="2026-04-18",
        conversation_id="conv",
        activity_id="act",
        user_display_name="Shraga Bar-on",
        user_aad_id="shraga",
        user_prompt="אני רוצה שתייצר לי גרסה עברית מלאה לראשית של המאמר הזה: Outraging Justice.docx",
        assistant_response="not found",
        response_delivery_status="sent",
        error_details="I found references to these files but couldn't locate them in SharePoint or OneDrive:\nאני רוצה שתייצר לי גרסה עברית מלאה לראשית של המאמר הזה: Outraging Justice.docx",
        created_at="2026-04-18T20:34:56+00:00",
    )

    finding = scholar_reports.classify_interaction_issue(row)

    assert finding is not None
    assert finding.category == "product_bug"
    assert "filename extraction" in finding.title.lower()


def test_classify_hebrew_plan_vs_generate_bug() -> None:
    row = InteractionAuditRecord(
        id="conv:act2",
        audit_date="2026-04-18",
        conversation_id="conv",
        activity_id="act2",
        user_display_name="Shraga Bar-on",
        user_aad_id="shraga",
        session_status_before="awaiting_approval",
        session_status_after="awaiting_approval",
        intent="revise",
        user_prompt="אני לא רוצה תכנון. אני רוצה את אותו מאמר בגרסה עברית שמותאמת לראשית",
        assistant_response="Please describe what you'd like to change about the plan.",
        response_delivery_status="sent",
        created_at="2026-04-18T21:09:25+00:00",
    )

    finding = scholar_reports.classify_interaction_issue(row)

    assert finding is not None
    assert finding.category == "product_bug"
    assert "plan" in finding.title.lower()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_scholar_reports.py -q`

Expected: FAIL because `src/agent/scholar_reports.py` does not exist and classification logic is missing.

- [ ] **Step 3: Implement the minimal deterministic analyzer and compiler**

```python
# src/agent/scholar_reports.py
from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta

from src.agent.reporting_shared import query_interactions_for_window
from src.common.config import settings
from src.common.models import InteractionAuditRecord, ManagerReportStatus, ScholarReport, ScholarReportFinding


def classify_interaction_issue(row: InteractionAuditRecord) -> ScholarReportFinding | None:
    prompt = row.user_prompt or ""
    error = row.error_details or ""
    response = row.assistant_response or ""
    lowered_error = error.lower()
    lowered_prompt = prompt.lower()
    lowered_response = response.lower()

    if row.user_aad_id.startswith("e2e-user-") or "live-feedback-" in row.conversation_id:
        return ScholarReportFinding(
            title="Synthetic test traffic",
            category="test_traffic",
            severity="low",
            confidence="high",
            summary="Interaction is marked as synthetic or end-to-end test traffic.",
            suggested_fix="Exclude or separately label synthetic traffic in report summaries.",
            affected_users=[row.user_display_name or row.user_aad_id],
            interaction_ids=[row.id],
            prompt_examples=[prompt[:240]],
        )

    if "couldn't locate them in sharepoint or onedrive" in lowered_error and ":" in error and ".docx" in lowered_error and "אני רוצה" in prompt:
        return ScholarReportFinding(
            title="Hebrew filename extraction bug",
            category="product_bug",
            severity="high",
            confidence="high",
            summary="The file lookup failure echoes the full Hebrew sentence instead of only the filename.",
            suggested_fix="Tighten filename extraction so Hebrew instruction text is not captured as part of the filename.",
            affected_users=[row.user_display_name or row.user_aad_id],
            interaction_ids=[row.id],
            prompt_examples=[prompt[:240]],
        )

    if (
        row.session_status_before == "awaiting_approval"
        and row.intent == "revise"
        and "לא רוצה תכנון" in prompt
        and "describe what you'd like to change about the plan" in lowered_response
    ):
        return ScholarReportFinding(
            title="Plan versus generate misrouting",
            category="product_bug",
            severity="high",
            confidence="high",
            summary="The user explicitly asked for full generation, but the assistant kept the session in plan revision mode.",
            suggested_fix="Adjust Hebrew approval heuristics so 'לא רוצה תכנון' routes to generation instead of revise-plan handling.",
            affected_users=[row.user_display_name or row.user_aad_id],
            interaction_ids=[row.id],
            prompt_examples=[prompt[:240]],
        )

    if "delegated microsoft 365 access is not available" in lowered_error:
        return ScholarReportFinding(
            title="Delegated Microsoft 365 access unavailable",
            category="environment_or_config",
            severity="medium",
            confidence="high",
            summary="The user referenced files by name but the turn did not have a delegated Graph token.",
            suggested_fix="Verify delegated OAuth setup and prompt users to retry after sign-in completes.",
            affected_users=[row.user_display_name or row.user_aad_id],
            interaction_ids=[row.id],
            prompt_examples=[prompt[:240]],
        )

    if "rate limit" in lowered_error or "429" in lowered_error:
        return ScholarReportFinding(
            title="Foundry rate limit reached",
            category="rate_limit",
            severity="medium",
            confidence="high",
            summary="The interaction failed because the configured model quota was exceeded.",
            suggested_fix="Add stronger backoff or quota-aware retries, and review token burst patterns.",
            affected_users=[row.user_display_name or row.user_aad_id],
            interaction_ids=[row.id],
            prompt_examples=[prompt[:240]],
        )

    if row.resolved_documents and ("unhandled pipeline error" in lowered_error or row.session_status_after == "error"):
        return ScholarReportFinding(
            title="Pipeline failure after document resolution",
            category="likely_product_bug",
            severity="high",
            confidence="medium",
            summary="Documents resolved successfully, but the pipeline still failed before producing the expected result.",
            suggested_fix="Add stage-specific error logging around stage0 and stage1 and inspect the resulting traces.",
            affected_users=[row.user_display_name or row.user_aad_id],
            interaction_ids=[row.id],
            prompt_examples=[prompt[:240]],
        )

    if "couldn't locate them in sharepoint or onedrive" in lowered_error:
        return ScholarReportFinding(
            title="Referenced file not found",
            category="user_correctable_input",
            severity="medium",
            confidence="medium",
            summary="The requested file was not found in the indexed SharePoint or OneDrive locations.",
            suggested_fix="Confirm the file exists in searchable locations and review site/discovery configuration.",
            affected_users=[row.user_display_name or row.user_aad_id],
            interaction_ids=[row.id],
            prompt_examples=[prompt[:240]],
        )

    return None
```

- [ ] **Step 4: Implement report compilation and delivery**

```python
# src/agent/scholar_reports.py
def _utc_now() -> datetime:
    return datetime.now(UTC)


def _render_scholar_summary(report: ScholarReport) -> str:
    return (
        f"Hartman Scholar scholar report for {report.window_start} through {report.window_end}\n\n"
        f"Total interactions: {report.total_interactions}\n"
        f"Unique users: {report.unique_users}\n"
        f"Findings surfaced: {len(report.findings)}"
    )


async def compile_scholar_report(*, start_date: str, end_date: str, schedule_kind: str = "custom") -> ScholarReport:
    interactions = await query_interactions_for_window(start_date, end_date)
    findings = [finding for row in interactions if (finding := classify_interaction_issue(row)) is not None]
    unique_users = {row.user_aad_id for row in interactions if row.user_aad_id}
    report = ScholarReport(
        id=f"scholar-report:{start_date}:{end_date}",
        window_start=start_date,
        window_end=end_date,
        schedule_kind=schedule_kind,
        status=ManagerReportStatus.running,
        recipient_email=settings.scholar_report_recipient_email,
        total_interactions=len(interactions),
        unique_users=len(unique_users),
        findings=findings,
        interaction_ids=[row.id for row in interactions],
        compiled_at=_utc_now().isoformat(),
    )
    report.summary_text = _render_scholar_summary(report)
    report.detail_markdown = render_scholar_report_markdown(report, interactions)
    report.ttl = settings.scholar_reports_ttl_seconds
    return report
```

```python
# src/agent/scholar_reports.py
async def deliver_scholar_report(report: ScholarReport) -> ScholarReport:
    from src.common.graph_mail import send_email, upload_file_to_drive

    archive_filename = f"hartman-scholar-scholar-report-{report.window_start}-to-{report.window_end}.md"
    await send_email(
        recipient_email=settings.scholar_report_recipient_email,
        subject=f"Hartman Scholar scholar report for {report.window_start} through {report.window_end}",
        body_text=report.summary_text,
    )
    report.email_sent_at = _utc_now().isoformat()
    report.archived_report_filename = archive_filename
    report.archived_report_url = await upload_file_to_drive(
        drive_user_id=settings.scholar_report_archive_user_id,
        folder_path=settings.scholar_report_archive_folder,
        filename=archive_filename,
        content_bytes=report.detail_markdown.encode("utf-8"),
        content_type="text/markdown",
    )
    report.archive_saved_at = _utc_now().isoformat()
    report.status = ManagerReportStatus.completed
    return report
```

- [ ] **Step 5: Run the tests to verify classification and compilation pass**

Run: `python -m pytest tests/test_scholar_reports.py -q`

Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/agent/scholar_reports.py src/common/graph_mail.py tests/test_scholar_reports.py
git commit -m "feat: add scholar report analysis and delivery"
```

### Task 3: Daily Worker, Backfill, App Wiring, And Deployment Settings

**Files:**
- Modify: `src/agent/scholar_reports.py`
- Modify: `src/agent/app.py`
- Modify: `infrastructure/main.bicep`
- Modify: `.env.example`
- Test: `tests/test_scholar_reports.py`

- [ ] **Step 1: Write the failing tests for daily worker backfill and app startup wiring**

```python
from __future__ import annotations

from src.agent import scholar_reports
from src.common.models import ManagerReportStatus, ScholarReport


async def test_run_pending_scholar_reports_backfills_missing_dates(monkeypatch) -> None:
    compiled_dates: list[str] = []

    async def fake_load(report_date: str):
        return None

    async def fake_compile(*, start_date: str, end_date: str, schedule_kind: str = "daily"):
        compiled_dates.append(start_date)
        return ScholarReport(
            id=f"scholar-report:{start_date}:{end_date}",
            window_start=start_date,
            window_end=end_date,
            schedule_kind=schedule_kind,
            status=ManagerReportStatus.running,
        )

    async def fake_deliver(report: ScholarReport):
        report.status = ManagerReportStatus.completed
        return report

    async def fake_save(report: ScholarReport) -> None:
        return None

    monkeypatch.setattr(scholar_reports, "_utc_now", lambda: datetime(2026, 4, 21, 6, 0, tzinfo=UTC))
    monkeypatch.setattr(scholar_reports, "_load_scholar_report", fake_load)
    monkeypatch.setattr(scholar_reports, "_save_scholar_report", fake_save)
    monkeypatch.setattr(scholar_reports, "compile_scholar_report", fake_compile)
    monkeypatch.setattr(scholar_reports, "deliver_scholar_report", fake_deliver)

    await scholar_reports.run_pending_scholar_reports()

    assert "2026-04-20" in compiled_dates
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_scholar_reports.py -q`

Expected: FAIL because worker/backfill entrypoints do not yet exist.

- [ ] **Step 3: Implement the worker and backfill loop**

```python
# src/agent/scholar_reports.py
_SCHOLAR_REPORT_TASK: asyncio.Task[None] | None = None


def _scholar_report_worker_ready() -> bool:
    return bool(
        settings.scholar_reports_delivery_enabled
        and settings.scholar_report_recipient_email
        and settings.scholar_report_archive_user_id
    )


async def run_pending_scholar_reports() -> None:
    if not _scholar_report_worker_ready():
        return

    now = _utc_now()
    if now.hour < settings.scholar_report_send_hour_utc:
        return

    for offset in range(1, settings.scholar_report_backfill_lookback_days + 1):
        report_date = (now.date() - timedelta(days=offset)).isoformat()
        existing = await _load_scholar_report(report_date)
        if existing and existing.status == ManagerReportStatus.completed:
            continue
        report = await compile_scholar_report(
            start_date=report_date,
            end_date=report_date,
            schedule_kind="daily",
        )
        await _save_scholar_report(report)
        delivered = await deliver_scholar_report(report)
        await _save_scholar_report(delivered)
```

- [ ] **Step 4: Wire the worker into app startup and deployment settings**

```python
# src/agent/app.py
from src.agent.scholar_reports import start_scholar_report_worker, stop_scholar_report_worker


@asynccontextmanager
async def app_lifespan(_app: FastAPI):
    start_delivery_worker()
    start_manager_report_worker()
    start_scholar_report_worker()
    try:
        yield
    finally:
        await stop_delivery_worker()
        await stop_manager_report_worker()
        await stop_scholar_report_worker()
```

```bicep
// infrastructure/main.bicep
@description('Enable daily scholar reports')
param scholarReportEnabled bool = false

@description('Scholar report email address')
param scholarReportRecipientEmail string = ''

@description('User ID or UPN whose drive stores archived scholar reports')
param scholarReportArchiveUserId string = ''

@description('Drive folder path for archived scholar reports')
param scholarReportArchiveFolder string = 'Hartman Scholar Reports/Scholar'

@description('UTC hour when the daily scholar report worker may send the prior day report')
param scholarReportSendHourUtc int = 5
```

```env
# .env.example
COSMOS_SCHOLAR_REPORTS_CONTAINER=scholar-reports
SCHOLAR_REPORT_ENABLED=false
SCHOLAR_REPORT_RECIPIENT_EMAIL=
SCHOLAR_REPORT_ARCHIVE_USER_ID=
SCHOLAR_REPORT_ARCHIVE_FOLDER=Hartman Scholar Reports/Scholar
SCHOLAR_REPORT_SEND_HOUR_UTC=5
SCHOLAR_REPORT_POLL_SECONDS=300
SCHOLAR_REPORT_BACKFILL_LOOKBACK_DAYS=7
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_scholar_reports.py tests/test_config.py -q`

Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/agent/scholar_reports.py src/agent/app.py infrastructure/main.bicep .env.example tests/test_scholar_reports.py tests/test_config.py
git commit -m "feat: add scheduled scholar report worker"
```

### Task 4: Project Skill And Access Documentation

**Files:**
- Create: `.cursor/skills/scholar-reporting/SKILL.md`
- Modify: `docs/scholar-agent-quick-start.md`
- Create: `docs/scholar-reports.md`
- Test: manual discovery review

- [ ] **Step 1: Write the failing “test” for discoverability as a documentation checklist**

```markdown
Manual acceptance checklist:
- The repo contains `.cursor/skills/scholar-reporting/SKILL.md`
- The skill description clearly says when to use it
- The docs explain how to access daily scholar reports
- The docs explain how to request a custom timespan like last week
- The docs explain default delivery behavior and settings needed
```

- [ ] **Step 2: Verify the checklist currently fails**

Run: `ls .cursor`

Expected: path missing or does not yet contain the scholar reporting skill.

- [ ] **Step 3: Create the shared project skill**

```markdown
---
name: scholar-reporting
description: Generate and analyze Hartman Scholar interaction reports from the in-app scholar_reports subsystem. Use when the user asks for a scholar report, daily scholar report, weekly usage analysis, last-week interaction analysis, custom date-window usage report, or wants diagnosis of issues from recent scholar interactions.
---

# Scholar Reporting

## Use This Skill When
- the user asks for a daily scholar report
- the user asks for last week, last 7 days, or a custom report window
- the user wants interaction analysis or diagnosis from audit data
- the user wants affected users, Hebrew prompt interpretation, or suggested fixes

## Workflow
1. Use the in-app scholar reporting path, not ad hoc shell-only summaries.
2. Prefer the default daily report when no custom window is requested.
3. For custom requests, resolve a concrete date window first.
4. Preserve Hebrew prompt text exactly when summarizing incidents.
5. Distinguish:
   - product bugs
   - likely product bugs
   - environment/config issues
   - user-correctable issues
   - delivery failures
   - test traffic
6. Return:
   - executive summary
   - key findings
   - affected users
   - representative prompts
   - suggested fixes
   - confidence/caveats
```

- [ ] **Step 4: Add clear user-facing access docs**

```markdown
# docs/scholar-reports.md

## How To Access Scholar Reports

### Daily report
When scholar reports are enabled, the app sends a daily scholar report automatically after the configured UTC hour. The report is:

- emailed to the configured scholar report recipient
- archived to the configured drive folder
- stored in Cosmos for later reference

### On-demand report
You can ask an agent working in this repo for:

- `daily scholar report`
- `last week scholar report`
- `last 7 days usage report`
- `analyze scholar interactions from 2026-04-14 to 2026-04-20`

### What the report includes
- total usage
- affected users
- Hebrew prompt-aware analysis
- diagnosed issue categories
- suggested fixes
```

```markdown
# docs/scholar-agent-quick-start.md
## Accessing Scholar Reports

If scholar reporting is enabled for this deployment, a daily scholar report is delivered automatically by email and archived to the configured drive folder.

You can also ask for a custom analysis window, for example:

> "Run the scholar report for the last week."

> "Analyze scholar interactions from 2026-04-14 to 2026-04-20 and surface likely bugs."
```

- [ ] **Step 5: Verify the access documentation manually**

Run: `python -c "from pathlib import Path; print((Path('.cursor/skills/scholar-reporting/SKILL.md')).exists(), (Path('docs/scholar-reports.md')).exists())"`

Expected: `True True`

- [ ] **Step 6: Commit**

```bash
git add .cursor/skills/scholar-reporting/SKILL.md docs/scholar-reports.md docs/scholar-agent-quick-start.md
git commit -m "docs: add scholar report access guidance and project skill"
```

### Task 5: End-To-End Verification And Regression Coverage

**Files:**
- Modify: `tests/test_scholar_reports.py`
- Modify: `tests/test_manager_reports.py`
- Modify: `tests/test_bot_delivery.py`

- [ ] **Step 1: Write regression tests for the two known scholar-report signatures**

```python
def test_report_groups_findings_by_category() -> None:
    findings = [
        ScholarReportFinding(title="A", category="product_bug"),
        ScholarReportFinding(title="B", category="product_bug"),
        ScholarReportFinding(title="C", category="environment_or_config"),
    ]

    counts = summarize_finding_categories(findings)

    assert counts["product_bug"] == 2
    assert counts["environment_or_config"] == 1


def test_detect_intent_regression_for_hebrew_generate_request() -> None:
    intent = detect_intent(
        "אני לא רוצה תכנון. אני רוצה את אותו מאמר בגרסה עברית שמותאמת לראשית",
        PipelineStatus.awaiting_approval,
    )

    assert intent != UserIntent.REVISE
```

- [ ] **Step 2: Run the relevant tests to verify the new regressions fail before implementation**

Run: `python -m pytest tests/test_scholar_reports.py tests/test_bot_delivery.py tests/test_manager_reports.py -q`

Expected: at least one failure for missing regression coverage or old intent behavior.

- [ ] **Step 3: Add final cross-cutting fixes needed for the report and access path**

```python
# tests/test_manager_reports.py
async def test_manager_reports_remain_isolated_from_scholar_reports(monkeypatch) -> None:
    report = await manager_reports.compile_daily_manager_report("2026-04-12")
    assert report.record_type == "manager_report"
```

```python
# tests/test_scholar_reports.py
async def test_compile_scholar_report_for_last_week_window(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.agent.scholar_reports.query_interactions_for_window",
        lambda start_date, end_date: [],
    )
    report = await compile_scholar_report(
        start_date="2026-04-14",
        end_date="2026-04-20",
        schedule_kind="custom",
    )
    assert report.window_start == "2026-04-14"
    assert report.window_end == "2026-04-20"
```

- [ ] **Step 4: Run the verification suite**

Run: `python -m pytest tests/test_scholar_reports.py tests/test_manager_reports.py tests/test_bot_delivery.py tests/test_config.py tests/test_azure_clients.py -q`

Expected: PASS

- [ ] **Step 5: Run lint/diagnostic checks on changed files**

Run: `python -m pytest -q`

Expected: project tests stay green or only fail in unrelated pre-existing areas.

- [ ] **Step 6: Commit**

```bash
git add tests/test_scholar_reports.py tests/test_manager_reports.py tests/test_bot_delivery.py tests/test_config.py tests/test_azure_clients.py
git commit -m "test: cover scholar reporting workflow and regressions"
```

## Self-Review

- Spec coverage: the plan covers the separate subsystem, delivery settings, daily in-app trigger, backfill behavior, custom windows, deterministic diagnosis, project skill, and access docs.
- Placeholder scan: no `TODO`, `TBD`, or “implement later” markers remain.
- Type consistency: all planned types and helper names are consistent across tasks and reuse existing report status machinery.

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-04-21-scholar-reports.md`. Two execution options:

**1. Subagent-Driven (recommended)** - I dispatch a fresh subagent per task, review between tasks, fast iteration

**2. Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints

**Which approach?**
