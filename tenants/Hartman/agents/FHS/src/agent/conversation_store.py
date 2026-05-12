"""Cosmos DB-backed conversation history — survives deployments and scale-to-zero."""

from __future__ import annotations

from datetime import datetime

import structlog

from src.common.azure_clients import get_conversations_container

logger = structlog.get_logger()

MAX_HISTORY_TURNS = 10


async def load_history(conversation_id: str) -> list[dict]:
    """Return the stored message list for this conversation, or [] if none."""
    try:
        container = await get_conversations_container()
        item = await container.read_item(item=conversation_id, partition_key=conversation_id)
        return item.get("messages", [])
    except Exception:
        return []


async def save_history(conversation_id: str, messages: list[dict]) -> None:
    """Upsert conversation history trimmed to MAX_HISTORY_TURNS."""
    trimmed = messages[-MAX_HISTORY_TURNS:]
    try:
        container = await get_conversations_container()
        await container.upsert_item({
            "id": conversation_id,
            "messages": trimmed,
            "updated_at": datetime.utcnow().isoformat(),
        })
        logger.debug("conversation_saved", conversation_id=conversation_id[:20], turns=len(trimmed))
    except Exception:
        logger.exception("conversation_save_failed", conversation_id=conversation_id[:20])
