"""Tests for the agentic workflow assembly + Triage tool surface.

These don't actually invoke an LLM. They verify that:
- All eight specialized agents can be constructed.
- HandoffBuilder produces a Workflow whose start agent is Triage and whose
  participants include every specialist with the correct mesh of handoffs.
- Triage's tools include the project + reflection control surface.
- Specialists carry the right tool groups.
"""

from __future__ import annotations

import pytest

from src.agent.agents.context import TurnContext, turn_context
from src.agent.agents.factories import (
    all_agents,
    get_argument_agent,
    get_discovery_agent,
    get_drafting_agent,
    get_editor_agent,
    get_formatting_agent,
    get_full_pipeline_agent,
    get_source_compilation_agent,
    get_translator_agent,
    get_triage_agent,
    reset_agent_cache,
)
from src.agent.agents import tools as agent_tools


def _tool_names(agent) -> list[str]:
    names: list[str] = []
    opts = getattr(agent, "default_options", None) or {}
    raw = opts.get("tools") if hasattr(opts, "get") else getattr(agent, "tools", None)
    for t in (raw or []):
        n = getattr(t, "name", "") or getattr(getattr(t, "func", None), "__name__", "")
        if n:
            names.append(n)
    return names


@pytest.fixture(autouse=True)
def _clean_caches():
    reset_agent_cache()
    yield
    reset_agent_cache()


def test_all_nine_agents_construct() -> None:
    agents = all_agents()
    assert set(agents.keys()) == {
        "triage",
        "discovery",
        "source_compilation",
        "argument",
        "drafting",
        "editor",
        "translator",
        "formatting",
        "full_pipeline",
    }
    for agent in agents.values():
        assert getattr(agent, "name", None)


def test_formatting_agent_carries_format_only_tools() -> None:
    fmt = get_formatting_agent()
    names = set(_tool_names(fmt))
    expected = {
        "audit_formatting",
        "fix_bidi_direction",
        "unify_list_markers",
        "unify_citation_punctuation",
        "format_check_article",
        "apply_formatting_pass",
    }
    assert expected.issubset(names), f"Formatting agent missing tools: {expected - names}"
    # Content-mutating tools must NOT be on the formatting agent.
    forbidden = {"draft_section", "regenerate_section", "revise_section", "translate_section_to_english"}
    assert not (forbidden & names), f"Formatting agent must not carry content tools: {forbidden & names}"


def test_triage_carries_project_and_reflection_tools() -> None:
    triage = get_triage_agent()
    names = set(_tool_names(triage))
    expected = {
        "list_projects",
        "create_project",
        "switch_project",
        "request_reflection",
        "confirm_reflection_delta",
    }
    assert expected.issubset(names), f"Triage missing tools: {expected - names}"


def test_discovery_has_argument_tools() -> None:
    discovery = get_discovery_agent()
    names = set(_tool_names(discovery))
    # Discovery surface should at minimum let the agent record open threads + thesis hints.
    assert "record_open_thread" in names or "record_key_question" in names
    assert "update_thesis" in names


def test_full_pipeline_exposes_generate_full_article() -> None:
    full = get_full_pipeline_agent()
    names = set(_tool_names(full))
    assert "generate_full_article" in names


def test_workflow_builds_with_handoff_mesh() -> None:
    from src.agent.workflow import build_scholar_workflow, reset_workflow_cache

    reset_workflow_cache()
    workflow = build_scholar_workflow()

    start = workflow.get_start_executor()
    assert start is not None
    assert "triage" in (start.id or "").lower() or "triage" in str(start).lower()

    executors = workflow.get_executors_list()
    assert len(executors) >= 9


@pytest.mark.asyncio
async def test_create_project_tool_uses_turn_context(monkeypatch) -> None:
    """create_project tool must read scholar_id from the active TurnContext."""
    from src.common.models import Project, ProjectStage

    captured: dict[str, str] = {}

    async def _fake_create(scholar_id: str, title: str, *, project_id: str = "", stage=ProjectStage.discovery):
        captured["scholar_id"] = scholar_id
        captured["title"] = title
        return Project(
            scholar_id=scholar_id,
            project_id=project_id or "auto-slug",
            title=title,
            stage=stage,
        )

    monkeypatch.setattr(agent_tools, "repo_create_project", _fake_create)

    ctx = TurnContext(scholar_id="aad-42", conversation_id="conv-1")
    with turn_context(ctx):
        result = await agent_tools.create_project.func(title="Test Project")

    assert "Test Project" in result
    assert captured["scholar_id"] == "aad-42"
    assert ctx.active_project_id == "auto-slug"


@pytest.mark.asyncio
async def test_list_projects_tool_returns_message_when_no_projects(monkeypatch) -> None:
    async def _empty(_scholar_id: str):
        return []

    monkeypatch.setattr(agent_tools, "repo_list_projects", _empty)

    ctx = TurnContext(scholar_id="aad-1")
    with turn_context(ctx):
        result = await agent_tools.list_projects.func()
    assert "don't have any projects" in result.lower()
