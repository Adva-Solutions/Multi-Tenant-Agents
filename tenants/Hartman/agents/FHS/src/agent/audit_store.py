"""Cosmos DB-backed audit log for all user interactions.

Every query, response, and feedback event is persisted as a separate document
for full observability and reporting. Partition key is the year-month (e.g. "2026-04")
to keep partitions manageable and enable time-range queries.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import structlog

from src.common.azure_clients import get_cosmos_client
from src.common.config import settings

logger = structlog.get_logger()

AUDIT_CONTAINER = "fhs-audit-log"


async def _get_audit_container():
    """Get or create the audit log container."""
    client = get_cosmos_client()
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(AUDIT_CONTAINER)


async def log_interaction(
    *,
    event_type: str,
    conversation_id: str,
    user_id: str = "",
    user_name: str = "",
    tenant_id: str = "",
    related_activity_id: str = "",
    query: str = "",
    intent: str = "",
    response_text: str = "",
    citations_count: int = 0,
    chunks_retrieved: int = 0,
    input_tokens: int = 0,
    output_tokens: int = 0,
    duration_ms: int = 0,
    feedback_value: str = "",
    feedback_note: str = "",
    error: str = "",
) -> None:
    """Persist an audit event to Cosmos DB.

    event_type values:
        - "query"       : user asked a question (search intent)
        - "greeting"    : non-search intent (hello, thanks, etc.)
        - "feedback"    : user clicked helpful/not helpful
        - "welcome"     : new conversation started
        - "error"       : pipeline failure
    """
    now = datetime.now(timezone.utc)
    partition_key = now.strftime("%Y-%m")

    doc = {
        "id": str(uuid.uuid4()),
        "partition_key": partition_key,
        "event_type": event_type,
        "timestamp": now.isoformat(),
        "conversation_id": conversation_id,
        "user_id": user_id,
        "user_name": user_name,
        "tenant_id": tenant_id,
        "related_activity_id": related_activity_id,
        "query": query,
        "intent": intent,
        "response_preview": response_text[:500] if response_text else "",
        "response_length": len(response_text),
        "citations_count": citations_count,
        "chunks_retrieved": chunks_retrieved,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "duration_ms": duration_ms,
        "feedback_value": feedback_value,
        "feedback_note": feedback_note,
        "error": error,
    }

    try:
        container = await _get_audit_container()
        await container.create_item(body=doc)
        logger.debug(
            "audit_logged",
            event_type=event_type,
            conversation_id=conversation_id[:20],
            tenant_id=tenant_id,
            user_id=user_id,
            related_activity_id=related_activity_id[:20] if related_activity_id else "",
        )
    except Exception:
        logger.exception("audit_log_failed", event_type=event_type)
