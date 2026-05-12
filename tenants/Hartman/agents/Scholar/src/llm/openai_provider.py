"""OpenAI Responses API provider used as an optional fallback."""

from __future__ import annotations

import json

import structlog
from pydantic import BaseModel

from src.common.config import settings
from src.llm.base import LLMProvider, LLMRefusalError

logger = structlog.get_logger()


class OpenAIProvider(LLMProvider):
    """Minimal OpenAI Responses API adapter for text and JSON completions."""

    def __init__(
        self,
        *,
        model: str = "",
        api_key: str = "",
        context_limit_override: int = 0,
    ) -> None:
        self._model = model or settings.openai_model
        self._api_key = api_key or settings.openai_api_key
        self._context_limit = context_limit_override or settings.openai_context_limit
        if not self._api_key:
            raise ValueError("OPENAI_API_KEY is required for OpenAI fallback.")
        self._client = self._create_client()

    def _create_client(self):
        from openai import AsyncOpenAI

        return AsyncOpenAI(api_key=self._api_key)

    async def complete(
        self,
        system_prompt: str,
        user_message: str,
        response_format: str = "json",
        max_tokens: int = 4096,
        temperature: float = 0.3,
        response_model: type[BaseModel] | None = None,
    ) -> dict | str:
        logger.info(
            "llm_request",
            provider=self.name,
            model=self._model,
            max_tokens=max_tokens,
            system_len=len(system_prompt),
            user_len=len(user_message),
            structured_output=bool(response_model),
        )
        instructions = system_prompt
        if response_format == "json":
            instructions = f"{system_prompt}\n\nReturn only valid JSON."

        response = await self._client.responses.create(
            model=self._model,
            instructions=instructions,
            input=user_message,
            max_output_tokens=max_tokens,
            reasoning={"effort": settings.openai_reasoning_effort},
            text={"verbosity": settings.openai_text_verbosity},
        )
        text = (getattr(response, "output_text", "") or "").strip()
        if response_format != "json":
            return text

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            if "{" not in text:
                raise LLMRefusalError(text) from None
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                return json.loads(text[start : end + 1])
            raise
        if isinstance(parsed, dict):
            return parsed
        raise json.JSONDecodeError("Expected a JSON object from OpenAI response", text[:100], 0)

    def count_tokens(self, text: str) -> int:
        return max(1, len(text) // 4)

    @property
    def context_limit(self) -> int:
        return self._context_limit

    @property
    def name(self) -> str:
        return "openai"
