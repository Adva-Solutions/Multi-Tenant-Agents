"""ActiveProjectProvider — injects the currently selected project into agents.

The provider reads `(scholar_id, active_project_id)` from session state and,
if both are present, fetches the project doc and renders a structured
"CURRENT PROJECT STATE" block (stage, thesis, source counts, plan summary,
open threads). Agents use this as their working memory of where the scholar
is in their writing process.
"""

from __future__ import annotations

from typing import Any

import structlog

from src.agent.repository import load_project
from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports
from src.common.models import Project

try:
    from agent_framework import ContextProvider
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework._sessions import ContextProvider

logger = structlog.get_logger()


def render_active_project_block(project: Project | None) -> str:
    """Render the structured project block for agent system instructions."""
    if project is None:
        return (
            "CURRENT PROJECT STATE:\n"
            "- No active project. Ask the scholar which project they want to work on, "
            "or create a new one before doing substantive work."
        )
    parts = [
        "CURRENT PROJECT STATE:",
        f"- Project id: {project.project_id}",
        f"- Title: {project.title or '(untitled)'}",
        f"- Stage: {project.stage.value}",
    ]
    if project.thesis_draft:
        thesis = project.thesis_draft.strip().replace("\n", " ")
        parts.append(f"- Thesis (draft): {thesis[:600]}")
    else:
        parts.append("- Thesis (draft): (none yet)")

    source_total = len(project.source_inventory)
    source_read = sum(1 for s in project.source_inventory if s.status in ("read", "summarized", "cited"))
    ref_total = len(project.reference_inventory)
    parts.append(
        f"- Sources: {source_total} logged ({source_read} read), "
        f"{ref_total} reference works"
    )

    if project.key_questions:
        questions = "; ".join(q.strip() for q in project.key_questions[:5])
        parts.append(f"- Key questions: {questions}")

    if project.plan is not None:
        parts.append(
            f"- Plan: {len(project.plan.sections)} sections planned"
            + (f" — '{project.plan.title_proposal.title_he}'" if project.plan.title_proposal.title_he else "")
        )
    if project.article is not None:
        parts.append(
            f"- Article: drafted with {len(project.article.body.sections)} sections "
            f"and {len(project.article.footnotes)} footnotes"
        )
    open_threads = [t for t in project.open_threads if not t.resolved]
    if open_threads:
        thread_text = "; ".join(t.note[:120] for t in open_threads[:5])
        parts.append(f"- Open threads: {thread_text}")
    if project.reflections_log:
        last = project.reflections_log[-1]
        parts.append(
            f"- Last reflection ({last.timestamp[:10]}, "
            f"{'confirmed' if last.confirmed_by_scholar else 'pending'}): "
            f"{(last.summary or '')[:300]}"
        )
    return "\n".join(parts)


class ActiveProjectProvider(ContextProvider):
    """Inject the active project's state into the agent on every turn."""

    def __init__(self, source_id: str = "active-project") -> None:
        super().__init__(source_id)

    async def before_run(
        self,
        *,
        agent,
        session,
        context,
        state: dict[str, Any],
    ) -> None:
        scholar_id = (session.state or {}).get("scholar_id", "")
        active_project_id = (session.state or {}).get("active_project_id", "")

        project: Project | None = None
        if scholar_id and active_project_id:
            cached = state.get("project")
            cached_key = state.get("project_key")
            project_key = f"{scholar_id}::{active_project_id}"
            if isinstance(cached, Project) and cached_key == project_key:
                project = cached
            else:
                try:
                    project = await load_project(scholar_id, active_project_id)
                except Exception:
                    logger.warning(
                        "active_project_lookup_failed",
                        scholar_id=scholar_id,
                        project_id=active_project_id,
                    )
                state["project"] = project
                state["project_key"] = project_key

        # Make the project available to tools via session.state for cross-provider access.
        if session.state is not None:
            session.state["__active_project_cached"] = project

        context.extend_instructions(
            self.source_id,
            render_active_project_block(project),
        )
