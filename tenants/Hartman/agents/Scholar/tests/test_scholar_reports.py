from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from src.common.models import InteractionAuditRecord


def _row(*, row_id: str, audit_date: str, user_aad_id: str = "user-1") -> InteractionAuditRecord:
    conversation_id, activity_id = row_id.split(":", maxsplit=1)
    return InteractionAuditRecord(
        id=row_id,
        audit_date=audit_date,
        conversation_id=conversation_id,
        activity_id=activity_id,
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

    assert window.start_date == "2026-04-19"
    assert window.end_date == "2026-04-25"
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


async def test_run_pending_weekly_only_fires_on_sunday_after_send_hour(monkeypatch) -> None:
    from src.agent import scholar_reports
    from src.common.models import ScholarReport

    compiled_windows: list[tuple[str, str]] = []

    async def fake_load(start_date: str, end_date: str, user_aad_id: str = ""):
        return None

    async def fake_save(report):
        return None

    async def fake_compile(**kwargs):
        compiled_windows.append((kwargs["start_date"], kwargs["end_date"]))
        return ScholarReport(
            id=f"scholar-report:{kwargs['start_date']}:{kwargs['end_date']}",
            window_start=kwargs["start_date"],
            window_end=kwargs["end_date"],
        )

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
