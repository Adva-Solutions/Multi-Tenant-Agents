from __future__ import annotations

import pytest

from src.agent.context import extract_conversation_context
from src.common.models import ChatMessage, SessionState


@pytest.mark.asyncio
async def test_extract_conversation_context_prefers_payload_history() -> None:
    activity = {
        "value": {
            "conversationHistory": [
                {"role": "user", "text": "Earlier question"},
                {"role": "assistant", "text": "Earlier answer"},
            ]
        }
    }

    context = await extract_conversation_context(activity, conversation_id="conv-1")

    assert "user: Earlier question" in context
    assert "assistant: Earlier answer" in context


@pytest.mark.asyncio
async def test_extract_conversation_context_uses_session_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SessionState(
        id="conv-2",
        conversation_id="conv-2",
        messages=[
            ChatMessage(role="user", content="Persisted question"),
            ChatMessage(role="assistant", content="Persisted answer"),
        ],
    )

    async def fake_load_session(conversation_id: str) -> SessionState:
        assert conversation_id == "conv-2"
        return session

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)

    context = await extract_conversation_context({}, conversation_id="conv-2")

    assert "user: Persisted question" in context
    assert "assistant: Persisted answer" in context


@pytest.mark.asyncio
async def test_extract_conversation_context_falls_back_to_persisted_external_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = SessionState(
        id="conv-3",
        conversation_id="conv-3",
        external_context="Persisted external context",
    )

    async def fake_load_session(conversation_id: str) -> SessionState:
        assert conversation_id == "conv-3"
        return session

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)

    context = await extract_conversation_context({}, conversation_id="conv-3")

    assert context == "Persisted external context"
