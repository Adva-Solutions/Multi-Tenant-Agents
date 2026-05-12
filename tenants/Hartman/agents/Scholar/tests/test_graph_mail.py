from __future__ import annotations

import base64

import pytest

from src.common.graph_mail import GraphMailbox, send_docx_email


class _DummyResponse:
    def raise_for_status(self) -> None:
        return None


class _DummyClient:
    def __init__(self, calls: list[dict]) -> None:
        self.calls = calls

    async def __aenter__(self) -> _DummyClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def post(self, url: str, *, headers: dict, json: dict) -> _DummyResponse:
        self.calls.append({"url": url, "headers": headers, "json": json})
        return _DummyResponse()


@pytest.mark.asyncio
async def test_send_docx_email_uses_delegated_me_send_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def fake_resolve_mailbox_for_user_token(user_graph_token: str) -> GraphMailbox:
        assert user_graph_token == "delegated-token"
        return GraphMailbox(user_id="user-1", display_name="User One", email="user@example.com")

    monkeypatch.setattr("src.common.graph_mail.resolve_mailbox_for_user_token", fake_resolve_mailbox_for_user_token)
    monkeypatch.setattr("src.common.graph_mail.httpx.AsyncClient", lambda timeout=60.0: _DummyClient(calls))
    monkeypatch.setattr("src.common.graph_mail.settings.graph_auth_mode", "delegated")
    monkeypatch.setattr("src.common.graph_mail.settings.docx_email_additional_recipient", "archive@example.com")

    recipient_summary = await send_docx_email(
        recipient_user_id="user-aad-id",
        filename="article.docx",
        docx_bytes=b"docx-bytes",
        subject="Subject",
        body_text="Body",
        user_graph_token="delegated-token",
    )

    assert recipient_summary == "user@example.com,archive@example.com"
    assert calls[0]["url"] == "https://graph.microsoft.com/v1.0/me/sendMail"
    assert calls[0]["headers"]["Authorization"] == "Bearer delegated-token"
    recipients = calls[0]["json"]["message"]["toRecipients"]
    assert [entry["emailAddress"]["address"] for entry in recipients] == [
        "user@example.com",
        "archive@example.com",
    ]
    attachment = calls[0]["json"]["message"]["attachments"][0]
    assert attachment["name"] == "article.docx"
    assert base64.b64decode(attachment["contentBytes"]) == b"docx-bytes"


@pytest.mark.asyncio
async def test_send_docx_email_uses_html_body_when_provided(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def fake_resolve_mailbox_for_user_token(user_graph_token: str) -> GraphMailbox:
        return GraphMailbox(user_id="user-1", display_name="User One", email="user@example.com")

    monkeypatch.setattr("src.common.graph_mail.resolve_mailbox_for_user_token", fake_resolve_mailbox_for_user_token)
    monkeypatch.setattr("src.common.graph_mail.httpx.AsyncClient", lambda timeout=60.0: _DummyClient(calls))
    monkeypatch.setattr("src.common.graph_mail.settings.graph_auth_mode", "delegated")

    await send_docx_email(
        recipient_user_id="user-aad-id",
        filename="article.docx",
        docx_bytes=b"docx-bytes",
        subject="Subject",
        body_text="Fallback text",
        body_html="<p>HTML body</p>",
        user_graph_token="delegated-token",
    )

    body = calls[0]["json"]["message"]["body"]
    assert body["contentType"] == "HTML"
    assert body["content"] == "<p>HTML body</p>"
