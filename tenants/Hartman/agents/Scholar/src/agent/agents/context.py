"""Per-turn execution context for the agentic workflow.

Tools decorated with `@tool` are stateless functions that don't receive the
session object. We bridge that gap with a `contextvars.ContextVar` that the
bot layer populates before invoking the workflow. Each tool reads the active
scholar / project / session from the contextvar.

This module is deliberately tiny so it can be imported anywhere without cycles.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from src.documents.resolver import DocumentInput


@dataclass
class TurnContext:
    """Mutable per-turn state visible to all agent tools."""

    scholar_id: str = ""
    active_project_id: str = ""
    conversation_id: str = ""
    display_name: str = ""
    tenant_id: str = ""
    user_graph_token: str = ""
    user_channel_id: str = ""
    channel_id: str = ""
    attachments: list[DocumentInput] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)

    def set_active_project(self, project_id: str) -> None:
        self.active_project_id = project_id


_TURN_CONTEXT: ContextVar[TurnContext | None] = ContextVar(
    "scholar_turn_context", default=None
)


def get_turn_context() -> TurnContext:
    """Return the active TurnContext or a fresh empty one."""
    ctx = _TURN_CONTEXT.get()
    if ctx is None:
        ctx = TurnContext()
        _TURN_CONTEXT.set(ctx)
    return ctx


def set_turn_context(ctx: TurnContext):
    """Install a TurnContext for the current async context. Returns the token."""
    return _TURN_CONTEXT.set(ctx)


def reset_turn_context(token) -> None:
    _TURN_CONTEXT.reset(token)


@contextmanager
def turn_context(ctx: TurnContext):
    """Context manager that installs `ctx` for the duration of the block."""
    token = set_turn_context(ctx)
    try:
        yield ctx
    finally:
        reset_turn_context(token)


__all__ = [
    "TurnContext",
    "get_turn_context",
    "set_turn_context",
    "reset_turn_context",
    "turn_context",
]
