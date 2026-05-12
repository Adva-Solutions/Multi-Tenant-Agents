"""Tests for the reflection loop — provider, delta computation, and triage tools."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from src.agent.providers.reflection import (
    REFLECTION_TURN_INTERVAL,
    ReflectionProvider,
    compute_reflection_delta,
)
from src.common.models import (
    Project,
    ProjectStage,
    ReflectionDelta,
    SourceRef,
)


class _FakeProvider:
    """Stand-in for the LLM provider used in compute_reflection_delta."""

    def __init__(self, payload: dict | str) -> None:
        self._payload = payload
        self.calls: list[dict] = []

    async def complete(self, **kwargs: Any) -> dict | str:
        self.calls.append(kwargs)
        return self._payload


class _FakeContext:
    def __init__(self, messages: list[Any] | None = None) -> None:
        self.messages = messages or []
        self.instructions: list[tuple[str, str]] = []

    def extend_instructions(self, source_id: str, text: str) -> None:
        self.instructions.append((source_id, text))


class _FakeSession:
    def __init__(self, state: dict | None = None) -> None:
        self.state = state if state is not None else {}


@pytest.mark.asyncio
async def test_compute_reflection_delta_returns_empty_when_no_dialog() -> None:
    project = Project(scholar_id="aad-1", project_id="p1", title="P1")
    delta = await compute_reflection_delta(project, "")
    assert isinstance(delta, ReflectionDelta)
    assert delta.summary_for_scholar == ""


@pytest.mark.asyncio
async def test_compute_reflection_delta_parses_llm_dict() -> None:
    project = Project(scholar_id="aad-1", project_id="p1", title="P1")
    payload = {
        "summary_for_scholar": "We are pivoting toward sources.",
        "proposed_stage": "sources",
        "proposed_thesis": "",
        "proposed_title": "",
        "new_sources": [
            {"filename": "ramban.pdf", "role": "source", "status": "pending"}
        ],
        "new_open_threads": [],
        "resolved_thread_ids": [],
        "new_key_questions": [],
    }
    provider = _FakeProvider(payload)
    delta = await compute_reflection_delta(
        project, "user: I want to focus on sources.", provider=provider
    )
    assert delta.summary_for_scholar == "We are pivoting toward sources."
    assert delta.proposed_stage == "sources"
    assert len(delta.new_sources) == 1
    assert delta.new_sources[0].filename == "ramban.pdf"


@pytest.mark.asyncio
async def test_compute_reflection_delta_falls_back_to_summary_only_on_bad_payload() -> None:
    project = Project(scholar_id="aad-1", project_id="p1", title="P1")

    class _BoomProvider:
        async def complete(self, **_kwargs):
            raise RuntimeError("LLM unreachable")

    delta = await compute_reflection_delta(
        project, "user: anything", provider=_BoomProvider()
    )
    assert isinstance(delta, ReflectionDelta)
    assert delta.summary_for_scholar == ""


@pytest.mark.asyncio
async def test_reflection_provider_surfaces_pending_reflection() -> None:
    provider = ReflectionProvider()
    session = _FakeSession(
        state={
            "pending_reflection": {
                "summary_for_scholar": "I think your thesis is X.",
                "proposed_stage": "argument",
                "proposed_thesis": "X clarified",
                "new_sources": [],
                "new_open_threads": [],
            }
        }
    )
    context = _FakeContext()

    await provider.before_run(
        agent=None, session=session, context=context, state={}
    )

    assert context.instructions, "pending reflection should be injected as an instruction"
    source_id, text = context.instructions[-1]
    assert source_id == "reflection"
    assert "PENDING REFLECTION" in text
    assert "argument" in text


@pytest.mark.asyncio
async def test_reflection_provider_skips_when_no_active_project() -> None:
    provider = ReflectionProvider(turn_interval=1)
    session = _FakeSession(
        state={
            "scholar_id": "aad-1",
            "active_project_id": "",
            "agentic_turn_index": 1,
        }
    )
    context = _FakeContext(messages=[SimpleNamespace(role="user", text="hi")])

    await provider.after_run(
        agent=None, session=session, context=context, state={}
    )

    assert "pending_reflection" not in session.state


@pytest.mark.asyncio
async def test_reflection_provider_only_triggers_at_turn_interval(monkeypatch) -> None:
    """ReflectionProvider should only run once every N turns when conditions are met."""

    project = Project(
        scholar_id="aad-1",
        project_id="p1",
        title="Project",
        stage=ProjectStage.argument,
        source_inventory=[SourceRef(filename="a.pdf", role="source")],
    )

    async def _fake_load_project(_scholar, _project):
        return project

    monkeypatch.setattr(
        "src.agent.providers.reflection.load_project", _fake_load_project
    )

    captured: list[bool] = []

    async def _fake_compute(_project, _dialog, *, provider=None):
        captured.append(True)
        return ReflectionDelta(
            summary_for_scholar="Snapshot of where we are.",
            proposed_stage="",
        )

    monkeypatch.setattr(
        "src.agent.providers.reflection.compute_reflection_delta", _fake_compute
    )

    provider = ReflectionProvider(turn_interval=2)

    for turn in range(1, 5):
        session = _FakeSession(
            state={
                "scholar_id": "aad-1",
                "active_project_id": "p1",
                "agentic_turn_index": turn,
            }
        )
        context = _FakeContext(
            messages=[SimpleNamespace(role="user", text=f"turn {turn}")]
        )
        await provider.after_run(
            agent=None, session=session, context=context, state={}
        )

    # turn_interval=2 means turns 2 and 4 should fire; turns 1 and 3 should not.
    assert len(captured) == 2


def test_reflection_turn_interval_default_is_five() -> None:
    assert REFLECTION_TURN_INTERVAL == 5
