from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.common.config import settings
from src.llm.openai_provider import OpenAIProvider


@pytest.mark.asyncio
async def test_openai_provider_uses_responses_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    monkeypatch.setattr(settings, "openai_reasoning_effort", "low")
    monkeypatch.setattr(settings, "openai_text_verbosity", "medium")
    seen: dict[str, object] = {}

    class _Responses:
        async def create(self, **kwargs):
            seen.update(kwargs)
            return SimpleNamespace(output_text="translated text")

    class _Client:
        responses = _Responses()

    monkeypatch.setattr(OpenAIProvider, "_create_client", lambda _self: _Client())

    provider = OpenAIProvider(model="gpt-5.5")
    result = await provider.complete(
        system_prompt="Translate carefully.",
        user_message="שלום",
        response_format="text",
        max_tokens=100,
        temperature=0.2,
    )

    assert result == "translated text"
    assert seen["model"] == "gpt-5.5"
    assert seen["instructions"] == "Translate carefully."
    assert seen["input"] == "שלום"
    assert seen["reasoning"] == {"effort": "low"}
    assert seen["text"] == {"verbosity": "medium"}
