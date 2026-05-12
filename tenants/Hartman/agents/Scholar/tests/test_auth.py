from __future__ import annotations

import pytest

from src.agent.auth import (
    build_token_lookup_activity,
    build_oauth_card_attachment,
    cache_graph_user_token,
    clear_graph_user_token,
    extract_graph_user_token,
    get_graph_user_token_by_code,
    get_stored_graph_user_token_for_identity,
)


def _activity() -> dict:
    return {
        "conversation": {"id": "conv-1", "tenantId": "tenant-1"},
        "from": {"id": "29:user", "aadObjectId": "user-1"},
        "channelData": {"tenant": {"id": "tenant-1"}},
    }


def test_extract_graph_user_token_reads_known_activity_locations() -> None:
    activity = _activity()
    activity["value"] = {"authentication": {"token": "Bearer delegated-token"}}

    token = extract_graph_user_token(activity)

    assert token == "delegated-token"


def test_cached_graph_user_token_is_reused_for_following_message() -> None:
    activity = _activity()
    cache_graph_user_token(activity, "delegated-token")

    token = extract_graph_user_token(_activity())

    assert token == "delegated-token"
    clear_graph_user_token(activity)


def test_build_oauth_card_attachment_uses_sign_in_resource() -> None:
    attachment = build_oauth_card_attachment(
        "GraphDelegated",
        {
            "signInLink": "https://signin.test/link",
            "tokenExchangeResource": {"id": "abc", "uri": "api://botid-test"},
        },
    )

    assert attachment["contentType"] == "application/vnd.microsoft.card.oauth"
    assert attachment["content"]["connectionName"] == "GraphDelegated"
    assert attachment["content"]["buttons"][0]["value"] == "https://signin.test/link"


class _DummyResponse:
    def __init__(self, payload: dict | None = None, status_code: int = 200) -> None:
        self._payload = payload or {}
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise AssertionError("unexpected error response")

    def json(self) -> dict:
        return self._payload


class _DummyClient:
    def __init__(self, calls: list[dict]) -> None:
        self.calls = calls

    async def __aenter__(self) -> _DummyClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def get(self, url: str, *, params: dict, headers: dict, timeout: float) -> _DummyResponse:
        self.calls.append(
            {
                "url": url,
                "params": params,
                "headers": headers,
                "timeout": timeout,
            }
        )
        return _DummyResponse({"token": "Bearer delegated-token"})


@pytest.mark.asyncio
async def test_get_graph_user_token_by_code_redeems_magic_code(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def fake_get_bot_token() -> str:
        return "bot-token"

    monkeypatch.setattr("src.agent.auth.get_bot_token", fake_get_bot_token)
    monkeypatch.setattr("src.agent.auth.httpx.AsyncClient", lambda base_url: _DummyClient(calls))

    token = await get_graph_user_token_by_code(_activity(), "123456", "GraphDelegated")

    assert token == "delegated-token"
    assert calls[0]["url"] == "api/usertoken/GetToken"
    assert calls[0]["params"]["code"] == "123456"
    assert calls[0]["params"]["connectionName"] == "GraphDelegated"


def test_build_token_lookup_activity_includes_identity_fields() -> None:
    activity = build_token_lookup_activity(
        user_id="29:user",
        channel_id="msteams",
        tenant_id="tenant-1",
        conversation_id="conv-1",
    )

    assert activity["from"]["id"] == "29:user"
    assert activity["channelId"] == "msteams"
    assert activity["conversation"]["tenantId"] == "tenant-1"


@pytest.mark.asyncio
async def test_get_stored_graph_user_token_for_identity_builds_lookup_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def fake_get_stored_graph_user_token(activity: dict, connection_name: str = "") -> str:
        captured["activity"] = activity
        captured["connection_name"] = connection_name
        return "delegated-token"

    monkeypatch.setattr("src.agent.auth.get_stored_graph_user_token", fake_get_stored_graph_user_token)

    token = await get_stored_graph_user_token_for_identity(
        user_id="29:user",
        channel_id="msteams",
        connection_name="GraphDelegated",
        tenant_id="tenant-1",
        conversation_id="conv-1",
    )

    assert token == "delegated-token"
    assert captured["connection_name"] == "GraphDelegated"
    activity = captured["activity"]
    assert isinstance(activity, dict)
    assert activity["from"]["id"] == "29:user"
    assert activity["channelId"] == "msteams"
