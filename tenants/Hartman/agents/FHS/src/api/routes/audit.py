"""Audit log API — query interaction history for reporting and debugging."""

from __future__ import annotations

from fastapi import APIRouter, Query

from src.common.azure_clients import get_cosmos_client
from src.common.config import settings

router = APIRouter()

AUDIT_CONTAINER = "fhs-audit-log"


@router.get("/audit")
async def get_audit_logs(
    month: str = Query(..., description="Partition key, e.g. 2026-04"),
    event_type: str | None = Query(None, description="Filter: query, greeting, feedback, welcome, error"),
    user_name: str | None = Query(None, description="Filter by user display name (substring)"),
    limit: int = Query(50, ge=1, le=500),
) -> list[dict]:
    """Return audit log entries for a given month, newest first."""
    client = get_cosmos_client()
    database = client.get_database_client(settings.cosmos_database)
    container = database.get_container_client(AUDIT_CONTAINER)

    conditions = ["c.partition_key = @month"]
    params = [{"name": "@month", "value": month}]

    if event_type:
        conditions.append("c.event_type = @event_type")
        params.append({"name": "@event_type", "value": event_type})

    if user_name:
        conditions.append("CONTAINS(LOWER(c.user_name), LOWER(@user_name))")
        params.append({"name": "@user_name", "value": user_name})

    where = " AND ".join(conditions)
    sql = f"SELECT * FROM c WHERE {where} ORDER BY c.timestamp DESC OFFSET 0 LIMIT {limit}"

    items = []
    async for item in container.query_items(query=sql, parameters=params):
        item.pop("_rid", None)
        item.pop("_self", None)
        item.pop("_etag", None)
        item.pop("_attachments", None)
        item.pop("_ts", None)
        items.append(item)

    return items


@router.get("/audit/stats")
async def get_audit_stats(
    month: str = Query(..., description="Partition key, e.g. 2026-04"),
) -> dict:
    """Return summary stats for a given month."""
    client = get_cosmos_client()
    database = client.get_database_client(settings.cosmos_database)
    container = database.get_container_client(AUDIT_CONTAINER)

    params = [{"name": "@month", "value": month}]
    sql = "SELECT c.event_type, c.duration_ms, c.user_id FROM c WHERE c.partition_key = @month"

    raw: dict[str, dict] = {}
    user_ids: set[str] = set()
    async for row in container.query_items(query=sql, parameters=params):
        et = row.get("event_type", "unknown")
        if et not in raw:
            raw[et] = {"count": 0, "total_duration_ms": 0}
        raw[et]["count"] += 1
        raw[et]["total_duration_ms"] += row.get("duration_ms") or 0
        uid = row.get("user_id", "")
        if uid:
            user_ids.add(uid)

    stats = {}
    for et, data in raw.items():
        stats[et] = {
            "count": data["count"],
            "avg_duration_ms": data["total_duration_ms"] // data["count"] if data["count"] else 0,
        }

    return {
        "month": month,
        "events": stats,
        "unique_users": len(user_ids),
    }
