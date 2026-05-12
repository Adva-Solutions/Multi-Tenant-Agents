from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import pytest


def _load_daily_audit_report_module():
    module_path = Path(__file__).resolve().parents[2] / "scripts" / "daily_audit_report.py"
    spec = importlib.util.spec_from_file_location("daily_audit_report", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


daily_audit_report = _load_daily_audit_report_module()


@pytest.mark.asyncio
async def test_build_report_prefers_feedback_conversation_and_user_scoped_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [
        {
            "event_type": "query",
            "timestamp": "2026-04-20T11:55:19.571145+00:00",
            "tenant_id": "tenant-a",
            "user_id": "focus-user",
            "user_name": "Focus User",
            "conversation_id": "conversation-newest",
            "query": "how does this podcast perceive democracy and jewish values?",
            "duration_ms": 20345,
            "citations_count": 6,
        },
        {
            "event_type": "feedback",
            "timestamp": "2026-04-20T11:47:04.538936+00:00",
            "tenant_id": "tenant-a",
            "user_id": "focus-user",
            "user_name": "Focus User",
            "conversation_id": "conversation-feedback",
            "feedback_value": "negative",
        },
        {
            "event_type": "query",
            "timestamp": "2026-04-20T11:46:44.768168+00:00",
            "tenant_id": "tenant-a",
            "user_id": "focus-user",
            "user_name": "Focus User",
            "conversation_id": "conversation-feedback",
            "query": "there are more recent episodes - try again",
            "duration_ms": 11173,
            "citations_count": 3,
        },
        {
            "event_type": "query",
            "timestamp": "2026-04-20T11:45:25.700743+00:00",
            "tenant_id": "tenant-b",
            "user_id": "other-user",
            "user_name": "Other User",
            "conversation_id": "conversation-other-user",
            "query": "unrelated",
            "duration_ms": 500,
            "citations_count": 1,
        },
    ]

    feedback = [
        {
            "timestamp": "2026-04-20T11:47:04.538936+00:00",
            "user_id": "focus-user",
            "user_name": "Focus User",
            "tenant_id": "tenant-a",
            "conversation_id": "conversation-feedback",
            "feedback_value": "negative",
            "feedback_note": "",
            "related_activity_id": "",
        }
    ]

    async def fake_query_audit_log(**kwargs) -> str:
        return json.dumps(events)

    async def fake_list_tenants(month: str) -> str:
        return json.dumps([])

    async def fake_list_users(month: str, tenant_id: str | None = None) -> str:
        return json.dumps(
            [
                {
                    "user_id": "focus-user",
                    "user_name": "Focus User",
                    "tenant_id": "tenant-a",
                    "query_count": 2,
                    "feedback_count": 1,
                    "last_active": "2026-04-20T11:55:19.571145+00:00",
                }
            ]
        )

    async def fake_enrich_user_names(users):
        return users

    async def fake_get_user_feedback(**kwargs) -> str:
        return json.dumps(feedback)

    async def fake_get_conversation_history(conversation_id: str) -> str:
        return json.dumps(
            {
                "conversation_id": conversation_id,
                "turn_count": 2,
                "messages": [
                    {"role": "user", "content": "there are more recent episodes - try again"},
                    {"role": "assistant", "content": "You're absolutely right."},
                ],
                "error": "",
            }
        )

    async def fake_lookup_user_display_name(user_id: str, tenant_id: str | None = None) -> str:
        return "Focus User"

    monkeypatch.setattr(daily_audit_report, "query_audit_log", fake_query_audit_log)
    monkeypatch.setattr(daily_audit_report, "list_tenants", fake_list_tenants)
    monkeypatch.setattr(daily_audit_report, "list_users", fake_list_users)
    monkeypatch.setattr(daily_audit_report, "enrich_user_names", fake_enrich_user_names)
    monkeypatch.setattr(daily_audit_report, "get_user_feedback", fake_get_user_feedback)
    monkeypatch.setattr(daily_audit_report, "get_conversation_history", fake_get_conversation_history)
    monkeypatch.setattr(daily_audit_report, "lookup_user_display_name", fake_lookup_user_display_name)

    report = await daily_audit_report.build_report(
        argparse.Namespace(
            days_back=1,
            tenant_id="",
            user_id="",
            user_name="",
            conversation_id="",
            limit=500,
            json=False,
            output_dir="reports",
            email_to=[],
            email_from=None,
        )
    )

    assert report["focus"]["conversation_count"] == 2
    assert set(report["focus"]["conversations"]) == {"conversation-newest", "conversation-feedback"}
    assert report["focus"]["latest_conversation"]["conversation_id"] == "conversation-feedback"


@pytest.mark.asyncio
async def test_build_report_ignores_empty_feedback_note_events_in_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [
        {
            "event_type": "query",
            "timestamp": "2026-04-20T11:55:19.571145+00:00",
            "tenant_id": "tenant-a",
            "user_id": "focus-user",
            "user_name": "Focus User",
            "conversation_id": "conversation-1",
            "query": "what was the most recent episode",
            "duration_ms": 1026,
            "citations_count": 0,
        },
        {
            "event_type": "feedback",
            "timestamp": "2026-04-20T11:47:04.538936+00:00",
            "tenant_id": "tenant-a",
            "user_id": "focus-user",
            "user_name": "Focus User",
            "conversation_id": "conversation-1",
            "feedback_value": "negative",
        },
        {
            "event_type": "feedback_note",
            "timestamp": "2026-04-20T11:47:04.538936+00:00",
            "tenant_id": "tenant-a",
            "user_id": "focus-user",
            "user_name": "Focus User",
            "conversation_id": "conversation-1",
            "feedback_note": "",
        },
    ]

    async def fake_query_audit_log(**kwargs) -> str:
        return json.dumps(events)

    async def fake_list_tenants(month: str) -> str:
        return json.dumps([])

    async def fake_list_users(month: str, tenant_id: str | None = None) -> str:
        return json.dumps([])

    async def fake_enrich_user_names(users):
        return users

    async def fake_get_user_feedback(**kwargs) -> str:
        return json.dumps([])

    async def fake_get_conversation_history(conversation_id: str) -> str:
        return json.dumps({"conversation_id": conversation_id, "turn_count": 0, "messages": [], "error": ""})

    monkeypatch.setattr(daily_audit_report, "query_audit_log", fake_query_audit_log)
    monkeypatch.setattr(daily_audit_report, "list_tenants", fake_list_tenants)
    monkeypatch.setattr(daily_audit_report, "list_users", fake_list_users)
    monkeypatch.setattr(daily_audit_report, "enrich_user_names", fake_enrich_user_names)
    monkeypatch.setattr(daily_audit_report, "get_user_feedback", fake_get_user_feedback)
    monkeypatch.setattr(daily_audit_report, "get_conversation_history", fake_get_conversation_history)

    report = await daily_audit_report.build_report(
        argparse.Namespace(
            days_back=1,
            tenant_id="",
            user_id="",
            user_name="",
            conversation_id="",
            limit=500,
            json=False,
            output_dir="reports",
            email_to=[],
            email_from=None,
        )
    )

    assert report["daily_summary"]["event_counts"] == {
        "query": 1,
        "feedback": 1,
    }


@pytest.mark.asyncio
async def test_build_report_derives_focus_tenant_and_user_from_same_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [
        {
            "event_type": "query",
            "timestamp": "2026-04-20T11:55:19.571145+00:00",
            "tenant_id": "tenant-a",
            "user_id": "",
            "user_name": "",
            "conversation_id": "conversation-tenant-only",
            "query": "tenant-only event",
            "duration_ms": 1000,
            "citations_count": 1,
        },
        {
            "event_type": "query",
            "timestamp": "2026-04-20T11:54:19.571145+00:00",
            "tenant_id": "tenant-b",
            "user_id": "focus-user",
            "user_name": "Focus User",
            "conversation_id": "conversation-focus",
            "query": "focus event",
            "duration_ms": 1000,
            "citations_count": 1,
        },
    ]

    async def fake_query_audit_log(**kwargs) -> str:
        return json.dumps(events)

    async def fake_list_tenants(month: str) -> str:
        return json.dumps([])

    async def fake_list_users(month: str, tenant_id: str | None = None) -> str:
        return json.dumps([])

    async def fake_enrich_user_names(users):
        return users

    async def fake_get_user_feedback(**kwargs) -> str:
        assert kwargs["tenant_id"] == "tenant-b"
        assert kwargs["user_id"] == "focus-user"
        return json.dumps([])

    async def fake_get_conversation_history(conversation_id: str) -> str:
        return json.dumps({"conversation_id": conversation_id, "turn_count": 0, "messages": [], "error": ""})

    monkeypatch.setattr(daily_audit_report, "query_audit_log", fake_query_audit_log)
    monkeypatch.setattr(daily_audit_report, "list_tenants", fake_list_tenants)
    monkeypatch.setattr(daily_audit_report, "list_users", fake_list_users)
    monkeypatch.setattr(daily_audit_report, "enrich_user_names", fake_enrich_user_names)
    monkeypatch.setattr(daily_audit_report, "get_user_feedback", fake_get_user_feedback)
    monkeypatch.setattr(daily_audit_report, "get_conversation_history", fake_get_conversation_history)

    report = await daily_audit_report.build_report(
        argparse.Namespace(
            days_back=1,
            tenant_id="",
            user_id="",
            user_name="",
            conversation_id="",
            limit=500,
            json=False,
            output_dir="reports",
            email_to=[],
            email_from=None,
        )
    )

    assert report["focus"]["tenant_id"] == "tenant-b"
    assert report["focus"]["user_id"] == "focus-user"
