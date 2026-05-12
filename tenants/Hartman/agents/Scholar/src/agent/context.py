"""Conversation context extraction utilities.

Separated from Agent Framework session/history providers so document-processing
flows can use these helpers without importing the heavier provider stack.
"""

from __future__ import annotations

import structlog

logger = structlog.get_logger()

MAX_CONTEXT_CHARS = 3000
MAX_MESSAGES = 10


async def extract_conversation_context(
    activity: dict,
    service_url: str = "",
    conversation_id: str = "",
) -> str:
    """Extract conversation context from supported payload and session sources."""
    context = _extract_from_payload(activity)
    if context:
        logger.info("external_context_from_payload", length=len(context))
        return context

    if conversation_id:
        context = await _fetch_from_session_state(conversation_id)
        if context:
            logger.info("external_context_from_session", length=len(context))
            return context

    return ""


def _extract_from_payload(activity: dict) -> str | None:
    """Extract context from activity.value.conversationHistory if present."""
    value = activity.get("value")
    if not isinstance(value, dict):
        return None

    history = value.get("conversationHistory")
    if not history:
        return None

    try:
        if isinstance(history, str):
            return history[:MAX_CONTEXT_CHARS]

        if isinstance(history, list):
            messages: list[str] = []
            total_chars = 0
            for msg in history[-MAX_MESSAGES:]:
                role = (
                    msg.get("role")
                    or msg.get("from", {}).get("name", "")
                    or "Unknown"
                )
                text = msg.get("text") or msg.get("content") or ""
                if not text:
                    continue
                line = f"{role}: {text[:500]}"
                if total_chars + len(line) > MAX_CONTEXT_CHARS:
                    break
                messages.append(line)
                total_chars += len(line)
            return "\n\n".join(messages) if messages else None
    except Exception:
        logger.warning("payload_context_parse_failed")
        return None

    return None


async def _fetch_from_session_state(conversation_id: str) -> str | None:
    """Load prior context from the persisted session state when available."""
    try:
        from src.agent.conversation import load_session

        session = await load_session(conversation_id)
        if session is None:
            return None

        if session.messages:
            messages: list[str] = []
            total_chars = 0
            for act in session.messages[-MAX_MESSAGES:]:
                text = act.content.strip()
                if not text:
                    continue
                from_name = act.role or "Unknown"
                line = f"{from_name}: {text[:500]}"
                if total_chars + len(line) > MAX_CONTEXT_CHARS:
                    break
                messages.append(line)
                total_chars += len(line)
            if messages:
                return "\n\n".join(messages)

        if session.external_context:
            return session.external_context[:MAX_CONTEXT_CHARS]

    except Exception:
        logger.warning("conversation_history_session_failed", exc_info=True)
        return None
