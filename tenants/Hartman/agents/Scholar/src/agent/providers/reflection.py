"""ReflectionProvider — periodically summarizes understanding back to the scholar.

Two triggers:
  1. **Auto** — every N turns (default 5) the provider runs a small LLM call
     in `after_run` to compute a structured ReflectionDelta about the active
     project, stashes it on the session as a "pending_reflection", and the
     next Triage turn surfaces it for the scholar to confirm or correct.
  2. **Scholar-initiated** — Triage's `request_reflection` tool calls
     `compute_reflection_delta()` directly (see src/agent/agents/tools.py).

Reflections are append-only on `project.reflections_log`. The project doc itself
is only mutated when the scholar confirms via Triage's `confirm_reflection_delta`.
"""

from __future__ import annotations

from typing import Any

import structlog

from src.agent.providers.active_project import render_active_project_block
from src.agent.repository import load_project
from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports
from src.common.config import settings
from src.common.models import Project, ReflectionDelta, SourceRef

try:
    from agent_framework import ContextProvider
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework._sessions import ContextProvider

logger = structlog.get_logger()


REFLECTION_TURN_INTERVAL = 5


REFLECTION_SYSTEM_PROMPT = """You distill an ongoing scholarly conversation into a structured "understanding delta".
You are NOT writing for the scholar; you are producing a JSON object that the
agent layer will surface back to the scholar for confirmation.

Output a JSON object matching this schema strictly:
{
  "summary_for_scholar": "1-3 sentence summary of where the project is right now, in Hebrew if the project is in Hebrew otherwise English",
  "proposed_stage": "discovery | sources | argument | drafting | editing | translating | finalized | ''",
  "proposed_thesis": "updated thesis if you can hear a clearer one, otherwise ''",
  "proposed_title": "updated working title if mentioned, otherwise ''",
  "new_sources": [{"filename": "...", "sharepoint_url": "", "role": "source|reference", "status": "pending", "doc_id": "", "note": ""}],
  "new_open_threads": [{"id": "thread-<short-slug>", "note": "..."}],
  "resolved_thread_ids": ["..."],
  "new_key_questions": ["..."]
}

Rules:
- Only propose a stage change if the conversation makes it obvious.
- Empty strings and empty arrays are valid — do not invent updates.
- Do not echo the existing thesis verbatim; only return one if it materially changed.
"""


async def compute_reflection_delta(
    project: Project | None,
    recent_dialog: str,
    *,
    provider=None,
) -> ReflectionDelta:
    """Run a small LLM call to extract a ReflectionDelta from recent dialog.

    Returns an empty delta if anything goes wrong; this path must never crash a turn.
    """
    if project is None or not recent_dialog.strip():
        return ReflectionDelta()
    try:
        if provider is None:
            from src.llm.factory import create_provider
            provider = create_provider(stage="conversation")
        project_block = render_active_project_block(project)
        user_message = (
            f"{project_block}\n\n"
            f"RECENT CONVERSATION (most recent last):\n{recent_dialog}\n\n"
            "Return only the JSON delta described in the system prompt."
        )
        result = await provider.complete(
            system_prompt=REFLECTION_SYSTEM_PROMPT,
            user_message=user_message,
            response_format="json",
            max_tokens=900,
            temperature=0.1,
            response_model=ReflectionDelta,
        )
        if isinstance(result, dict):
            try:
                return ReflectionDelta(**result)
            except Exception:
                # Fall back to a delta whose only field is a free-text summary.
                summary = str(result.get("summary_for_scholar", ""))[:600]
                return ReflectionDelta(summary_for_scholar=summary)
        if isinstance(result, str):
            return ReflectionDelta(summary_for_scholar=result[:600])
    except Exception as exc:
        logger.warning("reflection_delta_failed", error=str(exc))
    return ReflectionDelta()


def _render_recent_dialog(messages: list[Any], *, limit: int = 10) -> str:
    """Render the last N messages (MAF Message objects or dicts) as plain text."""
    rendered: list[str] = []
    for msg in messages[-limit:]:
        role = getattr(msg, "role", None) or (isinstance(msg, dict) and msg.get("role")) or "user"
        text = ""
        contents = getattr(msg, "contents", None) or (isinstance(msg, dict) and msg.get("contents")) or []
        if contents:
            for c in contents:
                t = getattr(c, "text", None)
                if isinstance(t, str):
                    text += t
                elif isinstance(c, dict) and isinstance(c.get("text"), str):
                    text += c["text"]
        if not text:
            text = getattr(msg, "text", "") or (isinstance(msg, dict) and msg.get("text", "")) or ""
        text = (text or "").strip()
        if not text:
            continue
        role_str = role.value if hasattr(role, "value") else str(role)
        rendered.append(f"{role_str}: {text[:600]}")
    return "\n\n".join(rendered)


class ReflectionProvider(ContextProvider):
    """Periodically compute a project-state reflection and stash it for Triage."""

    def __init__(
        self,
        source_id: str = "reflection",
        *,
        turn_interval: int = REFLECTION_TURN_INTERVAL,
    ) -> None:
        super().__init__(source_id)
        self._turn_interval = max(turn_interval, 1)

    async def before_run(
        self,
        *,
        agent,
        session,
        context,
        state: dict[str, Any],
    ) -> None:
        # If a pending reflection is queued, surface it as an instruction so the
        # next agent (typically Triage) is prompted to ask the scholar to confirm.
        pending = (session.state or {}).get("pending_reflection")
        if isinstance(pending, dict) and pending.get("summary_for_scholar"):
            context.extend_instructions(
                self.source_id,
                (
                    "PENDING REFLECTION (the agent should surface this to the scholar "
                    "and call confirm_reflection_delta or discard_pending_reflection):\n"
                    f"{pending.get('summary_for_scholar', '')}\n"
                    f"(Stage proposal: {pending.get('proposed_stage', '') or 'no change'}; "
                    f"Thesis proposal: {(pending.get('proposed_thesis', '') or 'no change')[:200]}; "
                    f"New sources: {len(pending.get('new_sources', []))}, "
                    f"New open threads: {len(pending.get('new_open_threads', []))})"
                ),
            )

    async def after_run(
        self,
        *,
        agent,
        session,
        context,
        state: dict[str, Any],
    ) -> None:
        if not getattr(settings, "reflection_loop_enabled", True):
            return

        scholar_id = (session.state or {}).get("scholar_id", "")
        active_project_id = (session.state or {}).get("active_project_id", "")
        if not scholar_id or not active_project_id:
            return

        # Only the *workflow's* terminal agent emission should drive the auto-reflection
        # — guard against running on every internal handoff by counting on session state
        # bumped by the bot layer.
        turns = int((session.state or {}).get("agentic_turn_index", 0))
        if turns <= 0 or turns % self._turn_interval != 0:
            return

        # Skip if there is already a pending reflection awaiting scholar input.
        if (session.state or {}).get("pending_reflection"):
            return

        try:
            project = await load_project(scholar_id, active_project_id)
        except Exception:
            project = None
        if project is None:
            return

        history = list(getattr(context, "messages", []) or [])
        recent = _render_recent_dialog(history)
        delta = await compute_reflection_delta(project, recent)
        if not delta.summary_for_scholar and not delta.proposed_stage and not delta.new_sources:
            return

        if session.state is not None:
            session.state["pending_reflection"] = delta.model_dump(mode="json")
            logger.info(
                "reflection_queued",
                scholar_id=scholar_id,
                project_id=active_project_id,
                proposed_stage=delta.proposed_stage,
                new_sources=len(delta.new_sources),
            )


__all__ = [
    "ReflectionProvider",
    "compute_reflection_delta",
    "REFLECTION_TURN_INTERVAL",
    "REFLECTION_SYSTEM_PROMPT",
]
