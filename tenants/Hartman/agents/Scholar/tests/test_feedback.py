from __future__ import annotations

import pytest

from src.agent.bot import _build_feedback_attachments, handle_activity
from src.agent.feedback import (
    build_feedback_token,
    parse_feedback_submission,
    parse_feedback_token,
)
from src.agent.manager_reports import record_interaction_feedback
from src.api.routes.feedback import record_feedback
from src.common.models import InteractionAuditRecord, UserFeedbackAudit


def test_build_feedback_attachments_requires_targeted_junction() -> None:
    assert _build_feedback_attachments({"audit_record_id": "conv:act", "audit_date": "2026-04-14"}) is None

    attachments = _build_feedback_attachments(
        {
            "feedback_junction": "plan",
            "audit_record_id": "conv:act",
            "audit_date": "2026-04-14",
        }
    )

    assert isinstance(attachments, list)
    assert attachments[0]["content"]["actions"][0]["data"]["feedback_junction"] == "plan"


def test_parse_feedback_submission_reads_card_message_payload() -> None:
    submission = parse_feedback_submission(
        {
            "value": {
                "action": "user_feedback",
                "audit_record_id": "conv-1:act-1",
                "audit_date": "2026-04-14",
                "feedback_junction": "error",
                "feedback_sentiment": "negative",
                "feedback_note": "Need more detail",
                "feedback_source": "bot_card",
            },
            "replyToId": "reply-1",
        }
    )

    assert submission is not None
    assert submission.junction == "error"
    assert submission.sentiment == "negative"
    assert submission.note == "Need more detail"
    assert submission.related_reply_activity_id == "reply-1"


def test_feedback_token_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.agent.feedback.settings.bot_app_password", "secret")

    token = build_feedback_token(
        audit_record_id="conv-1:act-1",
        audit_date="2026-04-14",
        junction="delivery",
        sentiment="positive",
    )
    submission = parse_feedback_token(token)

    assert submission is not None
    assert submission.audit_record_id == "conv-1:act-1"
    assert submission.junction == "delivery"
    assert submission.sentiment == "positive"
    assert submission.source == "email_link"


@pytest.mark.asyncio
async def test_record_interaction_feedback_updates_existing_record(monkeypatch: pytest.MonkeyPatch) -> None:
    record = InteractionAuditRecord(
        id="conv-1:act-1",
        audit_date="2026-04-14",
        conversation_id="conv-1",
        activity_id="act-1",
        feedback=UserFeedbackAudit(junction="plan", sentiment="positive", note="Earlier note"),
    )
    saved: list[InteractionAuditRecord] = []

    async def fake_load(audit_record_id: str, audit_date: str) -> InteractionAuditRecord | None:
        assert audit_record_id == "conv-1:act-1"
        assert audit_date == "2026-04-14"
        return record

    async def fake_save(updated: InteractionAuditRecord) -> None:
        saved.append(updated)

    monkeypatch.setattr("src.agent.manager_reports._load_interaction_audit", fake_load)
    monkeypatch.setattr("src.agent.manager_reports.save_interaction_audit", fake_save)

    updated = await record_interaction_feedback(
        audit_record_id="conv-1:act-1",
        audit_date="2026-04-14",
        junction="plan",
        sentiment="negative",
        source="bot_card",
        related_reply_activity_id="reply-1",
    )

    assert updated is record
    assert updated.feedback is not None
    assert updated.feedback.sentiment == "negative"
    assert updated.feedback.note == "Earlier note"
    assert updated.feedback.source == "bot_card"
    assert updated.feedback.related_reply_activity_id == "reply-1"
    assert saved == [record]


@pytest.mark.asyncio
async def test_handle_activity_records_feedback_message_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    replies: list[str] = []

    async def fake_record_interaction_feedback(**kwargs):
        captured.update(kwargs)
        return object()

    async def fake_send_reply(service_url: str, conversation_id: str, activity_id: str, text: str, **kwargs) -> str:
        replies.append(text)
        return "reply-id"

    monkeypatch.setattr("src.agent.bot.record_interaction_feedback", fake_record_interaction_feedback)
    monkeypatch.setattr("src.agent.bot._send_reply", fake_send_reply)

    result = await handle_activity(
        {
            "type": "message",
            "id": "activity-1",
            "serviceUrl": "https://example.test",
            "channelId": "msteams",
            "conversation": {"id": "conv-1", "tenantId": "tenant-1"},
            "from": {"id": "29:user-1", "aadObjectId": "user-1", "name": "User One"},
            "value": {
                "action": "user_feedback",
                "audit_record_id": "conv-1:activity-1",
                "audit_date": "2026-04-14",
                "feedback_junction": "plan",
                "feedback_sentiment": "positive",
                "feedback_note": "Looks good",
                "feedback_source": "bot_card",
            },
        }
    )

    assert result is None
    assert captured["junction"] == "plan"
    assert captured["sentiment"] == "positive"
    assert replies == ["Thank you for your feedback."]


@pytest.mark.asyncio
async def test_handle_activity_records_feedback_invoke(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_record_interaction_feedback(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("src.agent.bot.record_interaction_feedback", fake_record_interaction_feedback)

    result = await handle_activity(
        {
            "type": "invoke",
            "name": "message/submitAction",
            "id": "activity-2",
            "serviceUrl": "https://example.test",
            "channelId": "msteams",
            "conversation": {"id": "conv-2", "tenantId": "tenant-1"},
            "from": {"id": "29:user-2", "aadObjectId": "user-2", "name": "User Two"},
            "value": {
                "actionName": "feedback",
                "audit_record_id": "conv-2:activity-2",
                "audit_date": "2026-04-14",
                "feedback_junction": "delivery",
                "reaction": "like",
                "feedback_source": "native",
            },
        }
    )

    assert result == {"status": 200, "body": {}}
    assert captured["junction"] == "delivery"
    assert captured["sentiment"] == "positive"
    assert captured["source"] == "native"


@pytest.mark.asyncio
async def test_feedback_route_records_email_feedback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.agent.feedback.settings.bot_app_password", "secret")
    recorded: dict[str, object] = {}

    async def fake_record_interaction_feedback(**kwargs):
        recorded.update(kwargs)
        return object()

    monkeypatch.setattr("src.api.routes.feedback.record_interaction_feedback", fake_record_interaction_feedback)
    token = build_feedback_token(
        audit_record_id="conv-1:act-1",
        audit_date="2026-04-14",
        junction="delivery",
        sentiment="negative",
    )

    response = await record_feedback(token=token)

    assert response.status_code == 200
    assert recorded["junction"] == "delivery"
    assert recorded["sentiment"] == "negative"
