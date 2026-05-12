"""Abstract LLM provider — all pipeline code calls this interface."""

from __future__ import annotations

from abc import ABC, abstractmethod

from pydantic import BaseModel


class LLMRefusalError(Exception):
    """The LLM returned prose instead of the expected JSON — a deliberate refusal.

    Typically happens when the LLM judges the source material as unsuitable
    (e.g. a funder report instead of academic research).  Retrying is pointless.
    """

    def __init__(self, llm_text: str) -> None:
        self.llm_text = llm_text
        super().__init__("LLM refused to produce JSON output")


def iter_exception_chain(exc: BaseException):
    """Yield an exception and its chained causes/contexts."""
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def is_retryable_llm_error(exc: BaseException) -> bool:
    """Best-effort detection for transient LLM/provider failures."""
    for error in iter_exception_chain(exc):
        status_code = getattr(error, "status_code", None)
        if status_code in {408, 409, 425, 429, 500, 502, 503, 504, 529}:
            return True

        response = getattr(error, "response", None)
        response_status = getattr(response, "status_code", None)
        if response_status in {408, 409, 425, 429, 500, 502, 503, 504, 529}:
            return True

        text = f"{type(error).__name__} {error}".lower()
        if any(
            marker in text
            for marker in (
                "too many requests",
                "rate limit",
                "ratelimit",
                "temporarily unavailable",
                "service unavailable",
                "server overloaded",
                "overloaded",
                "timeout",
                "connection error",
                "connection reset",
            )
        ):
            return True
    return False


class LLMProvider(ABC):
    """Abstract LLM provider. Pipeline code calls complete() and context_limit — nothing else."""

    @abstractmethod
    async def complete(
        self,
        system_prompt: str,
        user_message: str,
        response_format: str = "json",
        max_tokens: int = 4096,
        temperature: float = 0.3,
        response_model: type[BaseModel] | None = None,
    ) -> dict | str:
        """Send a completion request.

        Args:
            system_prompt: System-level instructions.
            user_message: The user's input.
            response_format: "json" to parse response as JSON, "text" for raw string.
            max_tokens: Maximum output tokens.
            temperature: Sampling temperature.
            response_model: Optional Pydantic model for provider-native structured output.

        Returns:
            Parsed JSON dict if response_format="json", raw string if "text".
        """
        ...

    @abstractmethod
    def count_tokens(self, text: str) -> int:
        """Estimate token count for this provider's model."""
        ...

    @property
    @abstractmethod
    def context_limit(self) -> int:
        """Max input tokens for this provider."""
        ...

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider identifier for logging."""
        ...
