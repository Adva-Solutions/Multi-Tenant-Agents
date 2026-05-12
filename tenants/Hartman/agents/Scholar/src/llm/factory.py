"""Provider factory — creates the right LLM provider based on config."""

from __future__ import annotations

from src.common.config import settings
from src.llm.base import LLMProvider


def create_provider(
    provider_type: str = "",
    *,
    stage: str = "default",
    model: str = "",
) -> LLMProvider:
    """Create an LLM provider based on config or explicit type.

    Args:
        provider_type: Override provider type. If empty, uses settings.llm_provider.
        stage: Optional stage key for per-stage model routing.
        model: Optional explicit model override.
    """
    ptype = provider_type or settings.llm_provider
    resolved_model = model or settings.model_for_stage(stage)

    if ptype == "foundry":
        from src.llm.foundry import FoundryProvider
        if not settings.has_foundry_config:
            raise ValueError(
                "LLM_PROVIDER is set to 'foundry' but no Foundry resource is configured. "
                "Set FOUNDRY_RESOURCE_NAME, ANTHROPIC_FOUNDRY_RESOURCE, or AZURE_AI_PROJECT_ENDPOINT."
            )
        retry_kwargs = {}
        if stage == "conversation":
            retry_kwargs = {
                "retry_max_attempts": settings.conversation_llm_retry_max_attempts,
                "retry_budget_seconds": settings.conversation_llm_retry_budget_seconds,
            }
        return FoundryProvider(model=resolved_model, **retry_kwargs)

    if ptype == "anthropic":
        from src.llm.foundry import FoundryProvider
        # Direct Anthropic uses the same provider class with no Foundry resource.
        retry_kwargs = {}
        if stage == "conversation":
            retry_kwargs = {
                "retry_max_attempts": settings.conversation_llm_retry_max_attempts,
                "retry_budget_seconds": settings.conversation_llm_retry_budget_seconds,
            }
        return FoundryProvider(resource_name="placeholder", model=resolved_model, **retry_kwargs)

    if ptype == "openai":
        from src.llm.openai_provider import OpenAIProvider
        return OpenAIProvider(model=resolved_model or settings.openai_model)

    raise ValueError(f"Unknown LLM provider: {ptype}. Supported: foundry, anthropic, openai")


def create_stage0_fallback_provider(primary_model: str = "") -> LLMProvider | None:
    """Create a stronger Stage 0 fallback provider when configured."""
    candidate_model = (
        settings.stage0_strong_fallback_claude_model
        or settings.stage1_claude_model
        or settings.claude_model
    )
    if not candidate_model or candidate_model == primary_model:
        return None
    try:
        return create_provider(stage="stage1", model=candidate_model)
    except TypeError:
        # Test doubles may monkeypatch create_provider with a narrower signature.
        return create_provider(stage="stage1")
