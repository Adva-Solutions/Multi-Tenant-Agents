from __future__ import annotations

import pytest

from src.llm.foundry import FoundryProvider, _strip_unsupported_anthropic_message_kwargs


class _RetryableError(Exception):
    def __init__(self, status_code: int = 429, retry_after: str | None = None) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.response = type(
            "_DummyResponse",
            (),
            {
                "status_code": status_code,
                "headers": {"Retry-After": retry_after} if retry_after is not None else {},
            },
        )()


def _make_provider() -> FoundryProvider:
    provider = FoundryProvider.__new__(FoundryProvider)
    provider._model = "test-model"
    provider._retry_max_attempts = None
    provider._retry_budget_seconds = None
    return provider


@pytest.mark.asyncio
async def test_with_retry_stops_after_configured_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _make_provider()
    sleeps: list[float] = []
    attempts = 0

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def always_fail():
        nonlocal attempts
        attempts += 1
        raise _RetryableError(429)

    monkeypatch.setattr("src.llm.foundry.asyncio.sleep", fake_sleep)
    monkeypatch.setattr("src.llm.foundry.settings.llm_retry_max_attempts", 3)
    monkeypatch.setattr("src.llm.foundry.settings.llm_retry_base_delay_seconds", 1.0)
    monkeypatch.setattr("src.llm.foundry.settings.llm_retry_max_delay_seconds", 8.0)
    monkeypatch.setattr("src.llm.foundry.settings.llm_retry_budget_seconds", 30.0)

    with pytest.raises(_RetryableError):
        await provider._with_retry(request_kind="structured_completion", request_callable=always_fail)

    assert attempts == 3
    assert len(sleeps) == 2


@pytest.mark.asyncio
async def test_with_retry_honors_retry_after_header(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _make_provider()
    sleeps: list[float] = []
    attempts = 0

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def fail_once_then_succeed():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _RetryableError(429, retry_after="3")
        return {"ok": True}

    monkeypatch.setattr("src.llm.foundry.asyncio.sleep", fake_sleep)
    monkeypatch.setattr("src.llm.foundry.random.uniform", lambda _a, _b: 0.0)
    monkeypatch.setattr("src.llm.foundry.settings.llm_retry_max_attempts", 3)
    monkeypatch.setattr("src.llm.foundry.settings.llm_retry_base_delay_seconds", 1.0)
    monkeypatch.setattr("src.llm.foundry.settings.llm_retry_max_delay_seconds", 8.0)
    monkeypatch.setattr("src.llm.foundry.settings.llm_retry_budget_seconds", 30.0)

    result = await provider._with_retry(
        request_kind="structured_completion",
        request_callable=fail_once_then_succeed,
    )

    assert result == {"ok": True}
    assert attempts == 2
    assert sleeps == [3.0]


def test_extract_json_handles_fenced_json_with_wrapper_text() -> None:
    text = """
    Here is the corrected payload:

    ```json
    {
      "role": "source",
      "language": "hebrew",
      "summary": {
        "main_argument": "test",
        "key_claims": ["a"],
        "sources_cited": [],
        "sections": ["intro"]
      }
    }
    ```

    No other changes were made.
    """

    parsed = FoundryProvider._extract_json(text)

    assert isinstance(parsed, dict)
    assert parsed["role"] == "source"
    assert parsed["summary"]["sections"] == ["intro"]


@pytest.mark.asyncio
async def test_agent_framework_anthropic_client_drops_unsupported_store_kwarg() -> None:
    seen_kwargs: dict[str, object] = {}

    class _Messages:
        async def create(self, *, model: str, messages: list[dict], max_tokens: int, stream: bool = False):
            seen_kwargs.update(
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                stream=stream,
            )
            return {"ok": True}

    class _Beta:
        messages = _Messages()

    class _AnthropicClient:
        beta = _Beta()

    class _AgentFrameworkClient:
        anthropic_client = _AnthropicClient()

    client = _AgentFrameworkClient()
    _strip_unsupported_anthropic_message_kwargs(client)

    result = await client.anthropic_client.beta.messages.create(
        model="claude-test",
        messages=[],
        max_tokens=10,
        stream=False,
        store=False,
    )

    assert result == {"ok": True}
    assert "store" not in seen_kwargs


@pytest.mark.asyncio
async def test_agent_framework_anthropic_client_drops_trailing_assistant_prefill() -> None:
    seen_kwargs: dict[str, object] = {}

    class _Messages:
        async def create(self, *, model: str, messages: list[dict], max_tokens: int, stream: bool = False):
            seen_kwargs.update(
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                stream=stream,
            )
            return {"ok": True}

    class _Beta:
        messages = _Messages()

    class _AnthropicClient:
        beta = _Beta()

    class _AgentFrameworkClient:
        anthropic_client = _AnthropicClient()

    client = _AgentFrameworkClient()
    _strip_unsupported_anthropic_message_kwargs(client)

    result = await client.anthropic_client.beta.messages.create(
        model="claude-test",
        messages=[
            {"role": "user", "content": "Translate this."},
            {"role": "assistant", "content": ""},
        ],
        max_tokens=10,
        stream=False,
    )

    assert result == {"ok": True}
    assert seen_kwargs["messages"] == [{"role": "user", "content": "Translate this."}]


@pytest.mark.asyncio
async def test_with_retry_honors_provider_specific_attempt_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _make_provider()
    provider._retry_max_attempts = 1
    attempts = 0

    async def fake_sleep(_delay: float) -> None:
        raise AssertionError("single-attempt provider should not sleep")

    async def always_fail():
        nonlocal attempts
        attempts += 1
        raise _RetryableError(429)

    monkeypatch.setattr("src.llm.foundry.asyncio.sleep", fake_sleep)

    with pytest.raises(_RetryableError):
        await provider._with_retry(request_kind="text_completion", request_callable=always_fail)

    assert attempts == 1
