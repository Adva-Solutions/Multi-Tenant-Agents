"""ScholarProfileProvider — injects per-scholar persistent context into agents.

The provider reads the scholar id from the workflow session state, looks up the
ScholarProfile in Cosmos, and injects a "SCHOLAR PROFILE" instruction block.
The block is small by design (low token overhead) and stays the same across all
specialist agents so each one can address the scholar by name and respect
language / register preferences.
"""

from __future__ import annotations

from typing import Any

import structlog

from src.agent.repository import get_or_create_scholar_profile, load_scholar_profile
from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports
from src.common.models import ScholarProfile

try:
    from agent_framework import ContextProvider
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework._sessions import ContextProvider

logger = structlog.get_logger()


def render_scholar_profile_block(profile: ScholarProfile | None) -> str:
    """Render the persistent block used in every agent's system instructions."""
    if profile is None:
        return (
            "SCHOLAR PROFILE:\n"
            "(No persisted profile yet — this is a new or unidentified scholar.)"
        )
    parts = ["SCHOLAR PROFILE:"]
    if profile.display_name:
        parts.append(f"- Name: {profile.display_name}")
    if profile.preferred_language:
        parts.append(f"- Preferred conversation language: {profile.preferred_language}")
    if profile.working_languages:
        parts.append(
            f"- Working languages: {', '.join(profile.working_languages)}"
        )
    if profile.scholarly_interests:
        parts.append(
            f"- Scholarly interests: {', '.join(profile.scholarly_interests[:8])}"
        )
    if profile.known_recurring_themes:
        parts.append(
            f"- Recurring themes: {', '.join(profile.known_recurring_themes[:8])}"
        )
    if profile.last_active_project_id:
        parts.append(f"- Last active project id: {profile.last_active_project_id}")
    if len(parts) == 1:
        parts.append("- (Profile exists but is empty; use the conversation to learn more.)")
    return "\n".join(parts)


class ScholarProfileProvider(ContextProvider):
    """Inject the scholar's persistent profile as a system-instruction prefix."""

    def __init__(self, source_id: str = "scholar-profile") -> None:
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
        if not scholar_id:
            context.extend_instructions(
                self.source_id,
                render_scholar_profile_block(None),
            )
            return

        cached = state.get("profile")
        if isinstance(cached, ScholarProfile):
            profile = cached
        else:
            display_name = (session.state or {}).get("display_name", "")
            try:
                profile = await get_or_create_scholar_profile(
                    scholar_id, display_name=display_name
                )
            except Exception:
                logger.warning("scholar_profile_lookup_failed", scholar_id=scholar_id)
                profile = await load_scholar_profile(scholar_id)
            state["profile"] = profile

        context.extend_instructions(
            self.source_id,
            render_scholar_profile_block(profile),
        )
