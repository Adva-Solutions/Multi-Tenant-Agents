"""Cached Agent Framework chat agent for conversational Scholar flows."""

from __future__ import annotations

from functools import lru_cache

from src.agent.history import CosmosHistoryProvider
from src.agent.middleware import StructlogMiddleware, TimingMiddleware
from src.agent.providers import (
    ActiveProjectProvider,
    ReflectionProvider,
    ScholarProfileProvider,
)
from src.llm.factory import create_provider
from src.llm.foundry import FoundryProvider
from src.pipeline.prompts import load_conversation_prompt


@lru_cache(maxsize=1)
def get_scholar_chat_agent():
    """Create a cached single-agent conversational fallback (legacy mode).

    The agentic workflow uses build_scholar_workflow() in src/agent/workflow.py;
    this single-agent path is kept as the rollback target behind the
    `workflow_mode == "legacy"` feature flag.
    """
    provider = create_provider(stage="conversation")
    if not isinstance(provider, FoundryProvider):
        raise TypeError("Configured provider must be FoundryProvider-compatible for scholar chat agent")

    return provider.client.as_agent(
        id="scholar-chat-agent",
        name="ScholarAgent",
        instructions=load_conversation_prompt().replace(
            "{session_context}",
            "Session context is injected by the configured context providers.",
        ),
        context_providers=[
            ScholarProfileProvider(),
            ActiveProjectProvider(),
            ReflectionProvider(),
            CosmosHistoryProvider(),
        ],
        middleware=[
            TimingMiddleware(),
            StructlogMiddleware(),
        ],
        default_options={
            "max_tokens": 2000,
            "temperature": 0.4,
        },
    )

