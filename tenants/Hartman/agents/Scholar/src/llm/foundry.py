"""Claude via Microsoft Foundry.

Uses Anthropic's official SDK directly against the Foundry Anthropic-compatible
endpoint for stable runtime behavior in production. Agent Framework client
access is retained lazily for optional conversational flows, but pipeline
generation no longer depends on that import path.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import random
import re
from time import monotonic

import structlog
from anthropic import AsyncAnthropic
from pydantic import BaseModel

from src.common.config import settings
from src.llm.base import LLMProvider, LLMRefusalError, is_retryable_llm_error

logger = structlog.get_logger()


def _strip_unsupported_anthropic_message_kwargs(client: object) -> None:
    """Remove Agent Framework options unsupported by the Foundry Anthropic API."""

    try:
        messages = client.anthropic_client.beta.messages  # type: ignore[attr-defined]
        create = messages.create
        parameters = inspect.signature(create).parameters
    except Exception:
        return

    unsupported = {"store"} - set(parameters)
    if getattr(messages, "_hartman_kwargs_patched", False):
        return

    async def _create_without_unsupported_kwargs(*args, **kwargs):
        for key in unsupported:
            kwargs.pop(key, None)
        message_list = kwargs.get("messages")
        if isinstance(message_list, list):
            # Agent Framework can emit an assistant prefill at the end of a
            # handoff conversation; Foundry's Anthropic endpoint requires the
            # request to end with a user message.
            while message_list and message_list[-1].get("role") == "assistant":
                message_list = message_list[:-1]
            kwargs["messages"] = message_list
        return await create(*args, **kwargs)

    messages.create = _create_without_unsupported_kwargs
    messages._hartman_kwargs_patched = True


class FoundryProvider(LLMProvider):
    """Claude via Microsoft Foundry using Agent Framework's client."""

    def __init__(
        self,
        resource_name: str = "",
        model: str = "",
        context_limit_override: int = 0,
        repair_model: str = "",
        retry_max_attempts: int | None = None,
        retry_budget_seconds: float | None = None,
    ) -> None:
        self._resource_name = resource_name or settings.resolved_foundry_resource_name
        self._model = model or settings.claude_model
        self._repair_model = repair_model or settings.model_for_stage("repair") or self._model
        self._context_limit = context_limit_override or settings.context_limit
        self._retry_max_attempts = retry_max_attempts
        self._retry_budget_seconds = retry_budget_seconds
        self._sdk_client = self._create_sdk_client()
        self._agent_client = None

    def _create_sdk_client(self) -> AsyncAnthropic:
        """Create the Anthropic SDK client.

        For Foundry, Anthropic's SDK talks directly to the Anthropic-compatible
        endpoint on the Foundry resource. For direct Anthropic, it uses the
        public Anthropic API.
        """
        if self._resource_name and self._resource_name != "placeholder":
            logger.info("llm_client_created", provider="foundry", resource=self._resource_name)
            if not settings.foundry_api_key:
                raise ValueError(
                    "FOUNDRY_API_KEY is required for the direct Foundry Anthropic SDK path."
                )
            return AsyncAnthropic(
                api_key=settings.foundry_api_key,
                base_url=f"https://{self._resource_name}.services.ai.azure.com/anthropic",
            )

        logger.info("llm_client_created", provider="anthropic_direct")
        return AsyncAnthropic(
            api_key=settings.anthropic_api_key or None,
        )

    def _create_agent_framework_client(self):
        """Create the optional Agent Framework client lazily when needed."""
        from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports

        bootstrap_agent_framework_root_exports()

        if self._resource_name and self._resource_name != "placeholder":
            from agent_framework.anthropic import AnthropicFoundryClient

            kwargs: dict[str, object] = {
                "model": self._model,
                "resource": self._resource_name,
            }
            if settings.foundry_api_key:
                kwargs["api_key"] = settings.foundry_api_key
            client = AnthropicFoundryClient(**kwargs)
            _strip_unsupported_anthropic_message_kwargs(client)
            return client

        from agent_framework.anthropic import AnthropicClient

        client = AnthropicClient(
            model=self._model,
            api_key=settings.anthropic_api_key or None,
        )
        _strip_unsupported_anthropic_message_kwargs(client)
        return client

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

        if response_format == "json":
            if response_model is not None:
                return await self._complete_structured(
                    system_prompt=system_prompt,
                    user_message=user_message,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    response_model=response_model,
                )
            text = await self._complete_text(
                system_prompt=system_prompt,
                user_message=user_message,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            parsed = self._extract_json(text)
            if isinstance(parsed, dict):
                return parsed
            repaired = await self._repair_json_response(text, max_tokens=max_tokens)
            parsed = self._extract_json(repaired)
            if isinstance(parsed, dict):
                logger.info("json_repair_succeeded", provider=self.name)
                return parsed
            logger.error(
                "json_extraction_failed",
                text_start=text[:300],
                text_end=text[-300:] if len(text) > 300 else "",
                text_len=len(text),
            )
            if "{" not in text:
                raise LLMRefusalError(text)
            raise json.JSONDecodeError("Could not extract JSON from LLM response", text[:100], 0)

        return await self._complete_text(
            system_prompt=system_prompt,
            user_message=user_message,
            max_tokens=max_tokens,
            temperature=temperature,
        )

    async def _with_retry(self, *, request_kind: str, request_callable):
        max_attempts = max(self._retry_max_attempts or settings.llm_retry_max_attempts, 1)
        max_delay = max(settings.llm_retry_max_delay_seconds, 0.0)
        total_budget = max(self._retry_budget_seconds or settings.llm_retry_budget_seconds, 0.0)
        started = monotonic()

        for attempt in range(1, max_attempts + 1):
            try:
                return await request_callable()
            except Exception as exc:
                if not self._is_retryable_error(exc):
                    raise

                if attempt >= max_attempts:
                    logger.warning(
                        "llm_retry_exhausted",
                        provider=self.name,
                        model=self._model,
                        request_kind=request_kind,
                        attempts=attempt,
                        error_type=type(exc).__name__,
                        error=str(exc),
                    )
                    raise

                elapsed = monotonic() - started
                remaining_budget = total_budget - elapsed
                if remaining_budget <= 0:
                    logger.warning(
                        "llm_retry_budget_exhausted",
                        provider=self.name,
                        model=self._model,
                        request_kind=request_kind,
                        attempts=attempt,
                        elapsed_seconds=round(elapsed, 2),
                        error_type=type(exc).__name__,
                    )
                    raise

                retry_after = self._retry_after_seconds(exc)
                delay = retry_after if retry_after is not None else min(
                    settings.llm_retry_base_delay_seconds * (2 ** (attempt - 1)),
                    max_delay,
                )
                if delay < 0:
                    delay = 0
                jitter_cap = min(max(delay * 0.25, 0.0), 0.5)
                delay += random.uniform(0.0, jitter_cap)
                sleep_for = min(delay, remaining_budget)
                if sleep_for <= 0:
                    raise

                logger.warning(
                    "llm_retry_scheduled",
                    provider=self.name,
                    model=self._model,
                    request_kind=request_kind,
                    attempt=attempt,
                    max_attempts=max_attempts,
                    delay_seconds=round(sleep_for, 2),
                    retry_after_seconds=retry_after,
                    error_type=type(exc).__name__,
                    error=str(exc),
                )
                await asyncio.sleep(sleep_for)

    @staticmethod
    def _retry_after_seconds(exc: Exception) -> float | None:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        if headers is None:
            headers = getattr(exc, "headers", None)
        if headers is None:
            return None
        raw_value = None
        if hasattr(headers, "get"):
            raw_value = headers.get("retry-after") or headers.get("Retry-After")
        if raw_value in (None, ""):
            return None
        try:
            return max(float(raw_value), 0.0)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        return is_retryable_llm_error(exc)

    async def _complete_text(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float,
    ) -> str:
        async def _request() -> str:
            async with self._sdk_client.messages.stream(
                model=self._model,
                system=system_prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                messages=[{"role": "user", "content": user_message}],
                timeout=None,
            ) as stream:
                return (await stream.get_final_text()).strip()

        text = await self._with_retry(request_kind="text_completion", request_callable=_request)

        logger.info(
            "llm_response",
            provider=self.name,
            response_len=len(text),
        )
        return text

    async def _complete_structured(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float,
        response_model: type[BaseModel],
    ) -> dict:
        try:
            async def _request():
                return await self._sdk_client.messages.parse(
                    model=self._model,
                    system=system_prompt,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    messages=[{"role": "user", "content": user_message}],
                    output_format=response_model,
                    timeout=None,
                )

            message = await self._with_retry(
                request_kind="structured_completion",
                request_callable=_request,
            )
        except Exception as exc:
            logger.warning(
                "structured_output_failed",
                provider=self.name,
                model=self._model,
                response_model=response_model.__name__,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            text = await self._complete_text(
                system_prompt=system_prompt,
                user_message=user_message,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            parsed = self._extract_json(text)
            if isinstance(parsed, dict):
                return parsed
            repaired = await self._repair_json_response(text, max_tokens=max_tokens)
            parsed = self._extract_json(repaired)
            if isinstance(parsed, dict):
                logger.info("json_repair_succeeded", provider=self.name)
                return parsed
            if "{" not in text:
                raise LLMRefusalError(text) from exc
            raise json.JSONDecodeError("Could not extract JSON from LLM response", text[:100], 0) from exc

        text = self._extract_text_from_message(message)
        logger.info(
            "llm_response",
            provider=self.name,
            response_len=len(text),
            stop_reason=getattr(message, "stop_reason", ""),
        )

        if getattr(message, "stop_reason", None) == "refusal":
            raise LLMRefusalError(text)
        if getattr(message, "stop_reason", None) == "max_tokens":
            raise json.JSONDecodeError("Structured output truncated by max_tokens", text[:100], 0)

        for block in getattr(message, "content", []):
            parsed_output = getattr(block, "parsed_output", None)
            if isinstance(parsed_output, BaseModel):
                return parsed_output.model_dump(exclude_none=True)

        logger.error(
            "structured_output_missing_parsed_payload",
            provider=self.name,
            model=self._model,
            response_model=response_model.__name__,
            text_start=text[:300],
            text_end=text[-300:] if len(text) > 300 else "",
        )
        if text:
            parsed = self._extract_json(text)
            if isinstance(parsed, dict):
                return parsed
        raise json.JSONDecodeError("Structured output response did not include a parsed payload", text[:100], 0)

    @staticmethod
    def _extract_text_from_message(message: object) -> str:
        chunks: list[str] = []
        for block in getattr(message, "content", []):
            text = getattr(block, "text", "")
            if isinstance(text, str) and text:
                chunks.append(text)
        return "".join(chunks).strip()

    async def _repair_json_response(self, broken_text: str, max_tokens: int) -> str:
        """Ask the model to rewrite malformed JSON as valid JSON only."""
        async def _request() -> str:
            async with self._sdk_client.messages.stream(
                model=self._repair_model,
                system=(
                    "You repair malformed JSON. "
                    "Rewrite the provided content as valid JSON only. "
                    "Preserve the original meaning and values. "
                    "Do not add commentary or code fences."
                ),
                max_tokens=min(max(max_tokens, 512), 4096),
                temperature=0,
                messages=[
                    {
                        "role": "user",
                        "content": (
                            "Repair this malformed JSON-like content and return only valid JSON:\n\n"
                            f"{broken_text}"
                        ),
                    }
                ],
                timeout=None,
            ) as stream:
                return (await stream.get_final_text()).strip()

        return await self._with_retry(request_kind="json_repair", request_callable=_request)

    @staticmethod
    def _extract_json(text: str) -> dict | list | None:
        """Robustly extract JSON from LLM output.

        Handles markdown code fences, explanatory text wrapping the JSON,
        and control characters inside string values.
        """
        def _repair_json_like(candidate: str) -> str:
            # Some model responses omit the colon after a quoted key, e.g.
            # `"sources_cited [],` instead of `"sources_cited": [],`.
            return re.sub(
                r'([{\s,])"([^"\n]+)"\s+(?=(?:\[|\{|"|-?\d|true|false|null))',
                r'\1"\2": ',
                candidate,
            )

        def _try_parse(candidate: str) -> dict | list | None:
            candidate = candidate.strip()
            if not candidate:
                return None
            try:
                return json.loads(candidate, strict=False)
            except (json.JSONDecodeError, ValueError):
                pass
            repaired = _repair_json_like(candidate)
            try:
                return json.loads(repaired, strict=False)
            except (json.JSONDecodeError, ValueError):
                pass
            start = candidate.find("{")
            end = candidate.rfind("}")
            if start >= 0 and end > start:
                inner = candidate[start : end + 1]
                try:
                    return json.loads(inner, strict=False)
                except (json.JSONDecodeError, ValueError):
                    pass
                try:
                    return json.loads(_repair_json_like(inner), strict=False)
                except (json.JSONDecodeError, ValueError):
                    pass
            return None

        cleaned = text.strip()
        fence_matches = re.findall(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.IGNORECASE | re.DOTALL)
        candidates: list[str] = [cleaned]
        candidates.extend(match.strip() for match in fence_matches if match.strip())

        if cleaned.startswith("```json"):
            candidates.append(cleaned[7:].strip())
        if cleaned.startswith("```"):
            candidates.append(cleaned[3:].strip())
        if cleaned.endswith("```"):
            candidates.append(cleaned[:-3].strip())

        seen: set[str] = set()
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            parsed = _try_parse(candidate)
            if parsed is not None:
                return parsed

        return None

    def count_tokens(self, text: str) -> int:
        """Conservative token estimate for Claude.

        Hebrew tokenizes at roughly ~2 chars/token on Claude.
        English is ~4 chars/token. Mixed content is ~3 chars/token.
        We use 2.5 as a safe middle ground that slightly overestimates.
        """
        if not text:
            return 0
        hebrew_chars = sum(1 for c in text if "\u0590" <= c <= "\u05FF" or "\uFB1D" <= c <= "\uFB4F")
        total_chars = len(text)
        if total_chars == 0:
            return 0

        hebrew_ratio = hebrew_chars / total_chars
        chars_per_token = 2.0 if hebrew_ratio > 0.3 else 3.5
        return int(total_chars / chars_per_token)

    @property
    def context_limit(self) -> int:
        return self._context_limit

    @property
    def name(self) -> str:
        return "foundry"

    @property
    def model(self) -> str:
        return self._model

    @property
    def client(self):
        """Expose a lazily created Agent Framework client for optional agent flows."""
        if self._agent_client is None:
            self._agent_client = self._create_agent_framework_client()
        return self._agent_client
