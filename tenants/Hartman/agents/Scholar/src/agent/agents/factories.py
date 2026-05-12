"""Specialized agent factories for the conversational scholar workflow.

Each factory builds one Agent via `provider.client.as_agent(...)` with:
- a system prompt loaded from prompts/agents/<slug>.md
- a focused tool list from src.agent.agents.tools
- the four shared context providers (profile, project, history, reflection)
- common observability middleware

Factories are cached so repeated workflow construction reuses the same
Agent objects (HandoffBuilder requires stable participant identities).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Callable, Sequence

from src.agent.agents.tools import (
    ARGUMENT_TOOLS,
    DISCOVERY_TOOLS,
    DRAFTING_TOOLS,
    EDITOR_TOOLS,
    FORMATTING_TOOLS,
    FULL_PIPELINE_TOOLS,
    PROJECT_MANAGEMENT_TOOLS,
    REFLECTION_TOOLS,
    SOURCE_TOOLS,
    TRANSLATOR_TOOLS,
)
from src.agent.history import CosmosHistoryProvider
from src.agent.middleware import StructlogMiddleware, TimingMiddleware
from src.agent.providers import (
    ActiveProjectProvider,
    ReflectionProvider,
    ScholarProfileProvider,
)
from src.llm.factory import create_provider
from src.llm.foundry import FoundryProvider
from src.pipeline.prompts import load_agent_prompt


def _shared_context_providers() -> list[Any]:
    """The four providers attached to every specialist agent."""
    return [
        ScholarProfileProvider(),
        ActiveProjectProvider(),
        ReflectionProvider(),
        CosmosHistoryProvider(),
    ]


def _shared_middleware() -> list[Any]:
    return [TimingMiddleware(), StructlogMiddleware()]


def _build_agent(
    *,
    agent_id: str,
    name: str,
    prompt_slug: str,
    tools: Sequence[Any],
    description: str = "",
    max_tokens: int = 1800,
    temperature: float = 0.4,
):
    """Generic agent factory used by every specialist."""
    provider = create_provider(stage="conversation")
    if not isinstance(provider, FoundryProvider):
        raise TypeError(
            "Agentic workflow requires a FoundryProvider-compatible LLM client."
        )
    instructions = load_agent_prompt(prompt_slug)
    return provider.client.as_agent(
        id=agent_id,
        name=name,
        description=description or None,
        instructions=instructions,
        tools=list(tools),
        context_providers=_shared_context_providers(),
        middleware=_shared_middleware(),
        default_options={
            "max_tokens": max_tokens,
            "temperature": temperature,
        },
    )


# ── Individual cached factories ──────────────────────────────────────────


@lru_cache(maxsize=1)
def get_triage_agent():
    """The router. Owns project switching, reflection, and handoff decisions."""
    return _build_agent(
        agent_id="triage-agent",
        name="TriageAgent",
        prompt_slug="triage",
        tools=PROJECT_MANAGEMENT_TOOLS + REFLECTION_TOOLS,
        description="Routes the scholar to the right specialist and manages project state.",
        max_tokens=1400,
        temperature=0.3,
    )


@lru_cache(maxsize=1)
def get_discovery_agent():
    """Early-stage thinking: thesis, key questions, framing."""
    return _build_agent(
        agent_id="discovery-agent",
        name="DiscoveryAgent",
        prompt_slug="discovery",
        tools=DISCOVERY_TOOLS,
        description="Helps the scholar develop a thesis and frame the project.",
    )


@lru_cache(maxsize=1)
def get_source_compilation_agent():
    """Inventory management for source and reference documents."""
    return _build_agent(
        agent_id="source-compilation-agent",
        name="SourceCompilationAgent",
        prompt_slug="source-compilation",
        tools=SOURCE_TOOLS,
        description="Manages the project's source and reference document inventory.",
    )


@lru_cache(maxsize=1)
def get_argument_agent():
    """Argument construction, counterargument surfacing, source mapping."""
    return _build_agent(
        agent_id="argument-agent",
        name="ArgumentAgent",
        prompt_slug="argument",
        tools=ARGUMENT_TOOLS,
        description="Builds and stress-tests arguments and maps them to logged sources.",
    )


@lru_cache(maxsize=1)
def get_drafting_agent():
    """Section-by-section drafting in Reshit register."""
    return _build_agent(
        agent_id="drafting-agent",
        name="DraftingAgent",
        prompt_slug="drafting",
        tools=DRAFTING_TOOLS,
        description="Drafts individual article sections in Reshit register.",
        max_tokens=2400,
        temperature=0.4,
    )


@lru_cache(maxsize=1)
def get_editor_agent():
    """Targeted editing, footnote work, renumbering."""
    return _build_agent(
        agent_id="editor-agent",
        name="EditorAgent",
        prompt_slug="editor",
        tools=EDITOR_TOOLS,
        description="Refines drafted sections and manages footnotes.",
        max_tokens=2400,
        temperature=0.3,
    )


@lru_cache(maxsize=1)
def get_translator_agent():
    """Hebrew↔English translation of sections and citations."""
    return _build_agent(
        agent_id="translator-agent",
        name="TranslatorAgent",
        prompt_slug="translator",
        tools=TRANSLATOR_TOOLS,
        description="Translates sections and citations between Hebrew and English.",
        max_tokens=2400,
        temperature=0.2,
    )


@lru_cache(maxsize=1)
def get_formatting_agent():
    """Form-only pass: bidi isolation, list markers, citation punctuation. Never edits content."""
    return _build_agent(
        agent_id="formatting-agent",
        name="FormattingAgent",
        prompt_slug="formatting",
        tools=FORMATTING_TOOLS,
        description="Polishes form only — bidi alignment, list markers, citation punctuation. Never alters content.",
        max_tokens=2000,
        temperature=0.1,
    )


@lru_cache(maxsize=1)
def get_full_pipeline_agent():
    """Wraps run_stage0/1/2 as a single tool call."""
    return _build_agent(
        agent_id="full-pipeline-agent",
        name="FullPipelineAgent",
        prompt_slug="full-pipeline",
        tools=FULL_PIPELINE_TOOLS,
        description="Generates a complete Reshit article via the staged pipeline.",
        max_tokens=1200,
        temperature=0.2,
    )


def all_agents() -> dict[str, Any]:
    """Return a name → agent mapping for the full mesh used by HandoffBuilder."""
    return {
        "triage": get_triage_agent(),
        "discovery": get_discovery_agent(),
        "source_compilation": get_source_compilation_agent(),
        "argument": get_argument_agent(),
        "drafting": get_drafting_agent(),
        "editor": get_editor_agent(),
        "translator": get_translator_agent(),
        "formatting": get_formatting_agent(),
        "full_pipeline": get_full_pipeline_agent(),
    }


def reset_agent_cache() -> None:
    """Drop cached agent singletons. Used by tests to avoid cross-test bleed."""
    factories: list[Callable[..., Any]] = [
        get_triage_agent,
        get_discovery_agent,
        get_source_compilation_agent,
        get_argument_agent,
        get_drafting_agent,
        get_editor_agent,
        get_translator_agent,
        get_formatting_agent,
        get_full_pipeline_agent,
    ]
    for f in factories:
        f.cache_clear()


__all__ = [
    "get_triage_agent",
    "get_discovery_agent",
    "get_source_compilation_agent",
    "get_argument_agent",
    "get_drafting_agent",
    "get_editor_agent",
    "get_translator_agent",
    "get_formatting_agent",
    "get_full_pipeline_agent",
    "all_agents",
    "reset_agent_cache",
]
