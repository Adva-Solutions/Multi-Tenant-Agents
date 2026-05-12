from __future__ import annotations

import pytest

from src.agent.channel import send_reply, send_typing


class _DummyResponse:
    def __init__(self, *, status_code: int = 201, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {"id": "sent-activity-id"}
        self.content = b"{}"
        self.text = "{}"

    @property
    def is_error(self) -> bool:
        return self.status_code >= 400

    def raise_for_status(self) -> None:
        if self.is_error:
            raise AssertionError("response should not be treated as success")

    def json(self) -> dict:
        return self._payload


class _DummyClient:
    def __init__(self, calls: list[dict]) -> None:
        self.calls = calls

    async def __aenter__(self) -> _DummyClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def post(self, url: str, *, headers: dict, json: dict, timeout: float) -> _DummyResponse:
        self.calls.append(
            {
                "url": url,
                "headers": headers,
                "json": json,
                "timeout": timeout,
            }
        )
        return _DummyResponse()


@pytest.mark.asyncio
async def test_send_reply_uses_reply_endpoint_without_attachments(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def fake_get_bot_token() -> str:
        return "bot-token"

    monkeypatch.setattr("src.agent.channel.get_bot_token", fake_get_bot_token)
    monkeypatch.setattr("src.agent.channel.httpx.AsyncClient", lambda: _DummyClient(calls))

    activity_id = await send_reply(
        "https://example.test",
        "conv-1",
        "reply-1",
        "hello",
    )

    assert activity_id == "sent-activity-id"
    assert calls[0]["url"] == "https://example.test/v3/conversations/conv-1/activities/reply-1"
    assert calls[0]["json"]["replyToId"] == "reply-1"


@pytest.mark.asyncio
async def test_send_reply_uses_conversation_endpoint_with_attachments(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def fake_get_bot_token() -> str:
        return "bot-token"

    monkeypatch.setattr("src.agent.channel.get_bot_token", fake_get_bot_token)
    monkeypatch.setattr("src.agent.channel.httpx.AsyncClient", lambda: _DummyClient(calls))

    activity_id = await send_reply(
        "https://example.test",
        "conv-2",
        "reply-2",
        "please sign in",
        attachments=[{"contentType": "application/vnd.microsoft.card.oauth", "content": {}}],
        recipient={"id": "29:user-2", "name": "User Two"},
    )

    assert activity_id == "sent-activity-id"
    assert calls[0]["url"] == "https://example.test/v3/conversations/conv-2/activities"
    assert calls[0]["json"]["replyToId"] == "reply-2"
    assert calls[0]["json"]["attachments"][0]["contentType"] == "application/vnd.microsoft.card.oauth"
    assert calls[0]["json"]["recipient"]["id"] == "29:user-2"


@pytest.mark.asyncio
async def test_send_typing_includes_conversation_and_recipient(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def fake_get_bot_token() -> str:
        return "bot-token"

    monkeypatch.setattr("src.agent.channel.get_bot_token", fake_get_bot_token)
    monkeypatch.setattr("src.agent.channel.httpx.AsyncClient", lambda: _DummyClient(calls))
    monkeypatch.setattr("src.agent.channel.settings.bot_app_id", "bot-app-id")

    await send_typing(
        "https://example.test",
        "conv-3",
        activity_id="reply-3",
        user_id="29:user-3",
        user_name="User Three",
        user_aad_id="aad-user-3",
    )

    assert calls[0]["url"] == "https://example.test/v3/conversations/conv-3/activities"
    assert calls[0]["json"]["type"] == "typing"
    assert calls[0]["json"]["conversation"]["id"] == "conv-3"
    assert calls[0]["json"]["from"]["id"] == "bot-app-id"
    assert calls[0]["json"]["replyToId"] == "reply-3"
    assert calls[0]["json"]["recipient"]["id"] == "29:user-3"
    assert calls[0]["json"]["recipient"]["aadObjectId"] == "aad-user-3"
