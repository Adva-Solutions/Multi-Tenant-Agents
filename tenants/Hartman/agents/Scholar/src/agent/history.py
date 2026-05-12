"""Conversation context extraction and history management.

Extracts prior conversation context when the Scholar Agent is invoked
mid-conversation (e.g., in a Teams group chat).

Also provides a CosmosHistoryProvider that integrates with the Agent Framework's
ContextProvider pattern for session-based history persistence.

Supported context sources:
  1. Structured payload in activity.value.conversationHistory
  2. Persisted session history already stored in Cosmos-backed session state
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import structlog

from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports

try:
    from agent_framework import HistoryProvider, Message
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework._sessions import HistoryProvider
    from agent_framework._types import Message

from src.common.config import settings

logger = structlog.get_logger()

MAX_CONTEXT_CHARS = 3000
MAX_MESSAGES = 10


def _message_content_blocks(message: dict[str, Any]) -> list[Any]:
    content = message.get("content")
    if content is None:
        content = message.get("contents")
    return content if isinstance(content, list) else []


def _message_with_content_blocks(message: dict[str, Any], blocks: list[Any]) -> dict[str, Any]:
    updated = dict(message)
    if "content" in updated:
        updated["content"] = blocks
    if "contents" in updated:
        updated["contents"] = blocks
    return updated


def _tool_use_ids(message: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for block in _message_content_blocks(message):
        if isinstance(block, dict) and block.get("type") == "tool_use":
            tool_id = str(block.get("id") or "").strip()
            if tool_id:
                ids.add(tool_id)
    return ids


def _sanitize_raw_messages_for_anthropic(raw_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove orphan Anthropic tool_result blocks from persisted history.

    Anthropic requires each `tool_result` block to correspond to a `tool_use`
    block in the immediately previous message. Agent Framework may persist a
    partial tool exchange if a run fails mid-turn; replaying that history causes
    every later turn to fail with a 400. Keep valid tool exchanges and normal
    text, but discard orphan tool_result blocks.
    """
    sanitized: list[dict[str, Any]] = []
    previous_tool_use_ids: set[str] = set()

    for message in raw_messages:
        if not isinstance(message, dict):
            continue
        blocks = _message_content_blocks(message)
        if not blocks:
            sanitized.append(message)
            previous_tool_use_ids = _tool_use_ids(message)
            continue

        kept_blocks: list[Any] = []
        removed_orphan = False
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                kept_blocks.append(block)
                continue
            tool_use_id = str(block.get("tool_use_id") or "").strip()
            if tool_use_id and tool_use_id in previous_tool_use_ids:
                kept_blocks.append(block)
            else:
                removed_orphan = True

        if kept_blocks:
            sanitized_message = _message_with_content_blocks(message, kept_blocks)
            sanitized.append(sanitized_message)
            previous_tool_use_ids = _tool_use_ids(sanitized_message)
        else:
            previous_tool_use_ids = set()

        if removed_orphan:
            logger.warning("orphan_tool_result_dropped_from_history")

    return sanitized


async def extract_conversation_context(
    activity: dict,
    service_url: str = "",
    conversation_id: str = "",
) -> str:
    """Extract conversation context from activity payload or persisted session state.

    Priority:
      1. Structured context in activity.value.conversationHistory
      2. Load from persisted session messages / external context
    """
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
    """Load prior context from persisted session state when available."""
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


class CosmosHistoryProvider(HistoryProvider):
    """History provider that persists conversation messages to Cosmos DB.

    Integrates with the Agent Framework's ContextProvider pattern.
    Replaces the manual load_session/save_session approach with a provider
    that the Agent session system can use.
    """

    def __init__(self, source_id: str = "cosmos-history") -> None:
        super().__init__(source_id)

    async def get_messages(
        self,
        session_id: str | None,
        *,
        state: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> list[Message]:
        """Load conversation messages from Cosmos DB."""
        if not session_id:
            return []

        try:
            from src.common.azure_clients import get_sessions_container
            container = await get_sessions_container()
            if container is None:
                return []

            item = await container.read_item(item=session_id, partition_key=session_id)
            raw_messages = item.get("messages", [])
            limit = max(int(getattr(settings, "workflow_history_max_messages", 30)), 1)
            raw_messages = _sanitize_raw_messages_for_anthropic(raw_messages[-limit:])
            return [Message.from_dict(message) for message in raw_messages]
        except Exception as e:
            if "NotFound" in str(type(e).__name__) or "404" in str(e):
                return []
            logger.warning("history_load_failed", session_id=session_id, error=str(e))
            return []

    async def save_messages(
        self,
        session_id: str | None,
        messages: Sequence[Message],
        *,
        state: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Save conversation messages to Cosmos DB session document."""
        if not session_id or not messages:
            return

        try:
            from src.common.azure_clients import get_sessions_container
            container = await get_sessions_container()
            if container is None:
                return

            try:
                item = await container.read_item(item=session_id, partition_key=session_id)
            except Exception:
                item = {"id": session_id, "conversation_id": session_id}

            existing = item.get("messages", [])
            existing.extend([message.to_dict() for message in messages])
            limit = max(int(getattr(settings, "workflow_history_max_messages", 30)), 1)
            item["messages"] = existing[-limit:]

            from datetime import UTC, datetime
            item["updated_at"] = datetime.now(UTC).isoformat()

            await container.upsert_item(item)
            logger.info("history_saved", session_id=session_id, count=len(messages))
        except Exception:
            logger.exception("history_save_failed", session_id=session_id)
