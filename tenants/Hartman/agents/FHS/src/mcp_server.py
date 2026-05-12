"""MCP server exposing the FHS Podcast Agent's audit logs, feedback, and conversation history.

Run locally (stdio, for Cursor / Claude Code):
    python -m src.mcp_server

Run remotely (streamable-http, for other agents):
    python -m src.mcp_server --transport streamable-http --port 9100
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.common.azure_clients import get_cosmos_client, get_conversations_container
from src.common.config import settings

AUDIT_CONTAINER = "fhs-audit-log"

mcp = FastMCP(
    "fhs-logs",
    instructions=(
        "FHS Podcast Agent logging server. Provides access to the audit log "
        "(user queries, responses, errors), user feedback with notes, "
        "conversation history, and live container logs. "
        "All data comes from the Hartman FHS Podcast Agent's Cosmos DB."
    ),
)


# ── Helpers ──────────────────────────────────────────────────────────────────


async def _get_audit_container() -> Any:
    client = get_cosmos_client()
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(AUDIT_CONTAINER)


def _partition_keys_for_window(days_back: int) -> list[str]:
    """Return the YYYY-MM partition keys covering the last N days."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days_back)
    months: set[str] = set()
    current = cutoff.replace(day=1)
    while current <= now:
        months.add(current.strftime("%Y-%m"))
        if current.month == 12:
            current = current.replace(year=current.year + 1, month=1)
        else:
            current = current.replace(month=current.month + 1)
    return sorted(months)


def _strip_cosmos_meta(doc: dict) -> dict:
    for key in ("_rid", "_self", "_etag", "_attachments", "_ts"):
        doc.pop(key, None)
    return doc


async def _query_audit(
    *,
    days_back: int,
    conditions: list[str],
    params: list[dict],
    limit: int,
) -> list[dict]:
    container = await _get_audit_container()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days_back)).isoformat()
    conditions.append("c.timestamp >= @cutoff")
    params.append({"name": "@cutoff", "value": cutoff})

    where = " AND ".join(conditions)
    sql = f"SELECT * FROM c WHERE {where} ORDER BY c.timestamp DESC OFFSET 0 LIMIT {limit}"

    results: list[dict] = []
    for pk in _partition_keys_for_window(days_back):
        query_params = params + [{"name": "@pk", "value": pk}]
        full_sql = sql.replace("WHERE ", "WHERE c.partition_key = @pk AND ", 1)
        async for item in container.query_items(query=full_sql, parameters=query_params):
            results.append(_strip_cosmos_meta(item))

    results.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    return results[:limit]


# ── Tools ────────────────────────────────────────────────────────────────────


@mcp.tool()
async def query_audit_log(
    days_back: int = 7,
    event_type: str | None = None,
    tenant_id: str | None = None,
    user_id: str | None = None,
    user_name: str | None = None,
    search_text: str | None = None,
    limit: int = 50,
) -> str:
    """Search the audit log for user interactions with flexible filters.

    Returns matching audit events (queries, greetings, feedback, errors)
    sorted newest-first. Each result includes timestamp, event_type, query,
    tenant_id, user_id, user_name, duration_ms, citations_count,
    feedback_value, feedback_note, and error.
    """
    limit = min(max(limit, 1), 500)
    conditions: list[str] = []
    params: list[dict] = []

    if event_type:
        conditions.append("c.event_type = @event_type")
        params.append({"name": "@event_type", "value": event_type})
    if tenant_id:
        conditions.append("c.tenant_id = @tenant_id")
        params.append({"name": "@tenant_id", "value": tenant_id})
    if user_id:
        conditions.append("c.user_id = @user_id")
        params.append({"name": "@user_id", "value": user_id})
    if user_name:
        conditions.append("CONTAINS(LOWER(c.user_name), LOWER(@user_name))")
        params.append({"name": "@user_name", "value": user_name})
    if search_text:
        conditions.append("CONTAINS(LOWER(c.query), LOWER(@search_text))")
        params.append({"name": "@search_text", "value": search_text})

    results = await _query_audit(
        days_back=days_back, conditions=conditions, params=params, limit=limit,
    )
    return json.dumps(results, ensure_ascii=False, indent=2)


@mcp.tool()
async def get_user_feedback(
    days_back: int = 30,
    tenant_id: str | None = None,
    user_id: str | None = None,
    feedback_value: str | None = None,
    limit: int = 100,
) -> str:
    """Retrieve user feedback events (helpful / not_helpful) with optional filters.

    Returns feedback documents with timestamp, user_id, user_name, tenant_id,
    conversation_id, feedback_value, feedback_note, and related_activity_id.
    """
    limit = min(max(limit, 1), 500)
    conditions: list[str] = ["c.event_type = 'feedback'"]
    params: list[dict] = []

    if tenant_id:
        conditions.append("c.tenant_id = @tenant_id")
        params.append({"name": "@tenant_id", "value": tenant_id})
    if user_id:
        conditions.append("c.user_id = @user_id")
        params.append({"name": "@user_id", "value": user_id})
    if feedback_value:
        conditions.append("c.feedback_value = @feedback_value")
        params.append({"name": "@feedback_value", "value": feedback_value})

    results = await _query_audit(
        days_back=days_back, conditions=conditions, params=params, limit=limit,
    )
    feedback_fields = [
        "timestamp", "user_id", "user_name", "tenant_id", "conversation_id",
        "feedback_value", "feedback_note", "related_activity_id",
    ]
    trimmed = [{k: r.get(k, "") for k in feedback_fields} for r in results]
    return json.dumps(trimmed, ensure_ascii=False, indent=2)


@mcp.tool()
async def list_users(
    month: str = "",
    tenant_id: str | None = None,
) -> str:
    """List distinct users who interacted with the bot in a given month.

    Returns user_id, user_name, tenant_id, query_count, feedback_count,
    and last_active timestamp for each user. Month format: YYYY-MM
    (defaults to current month).
    """
    if not month:
        month = datetime.now(timezone.utc).strftime("%Y-%m")

    container = await _get_audit_container()
    conditions = ["c.partition_key = @month", "c.user_id != ''"]
    params: list[dict] = [{"name": "@month", "value": month}]

    if tenant_id:
        conditions.append("c.tenant_id = @tenant_id")
        params.append({"name": "@tenant_id", "value": tenant_id})

    where = " AND ".join(conditions)
    sql = (
        f"SELECT c.user_id, c.user_name, c.tenant_id, c.event_type, c.timestamp "
        f"FROM c WHERE {where}"
    )

    users: dict[str, dict] = {}
    async for item in container.query_items(query=sql, parameters=params):
        uid = item["user_id"]
        if uid not in users:
            users[uid] = {
                "user_id": uid,
                "user_name": item.get("user_name", ""),
                "tenant_id": item.get("tenant_id", ""),
                "query_count": 0,
                "feedback_count": 0,
                "last_active": "",
            }
        entry = users[uid]
        if item.get("event_type") == "feedback":
            entry["feedback_count"] += 1
        else:
            entry["query_count"] += 1
        ts = item.get("timestamp", "")
        if ts > entry["last_active"]:
            entry["last_active"] = ts
        if item.get("user_name") and not entry["user_name"]:
            entry["user_name"] = item["user_name"]

    result = sorted(users.values(), key=lambda u: u["last_active"], reverse=True)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
async def get_audit_stats(month: str = "") -> str:
    """Aggregate usage statistics for a month (defaults to current month).

    Returns event counts by type, average duration, unique user count,
    and feedback breakdown (helpful vs not_helpful).
    """
    if not month:
        month = datetime.now(timezone.utc).strftime("%Y-%m")

    container = await _get_audit_container()
    params: list[dict] = [{"name": "@month", "value": month}]

    # Fetch all events for the month and compute aggregates in Python.
    # Cosmos SDK <=4.x doesn't support GROUP BY with multiple aggregates
    # via the gateway, so we avoid server-side aggregation.
    sql = "SELECT c.event_type, c.duration_ms, c.user_id, c.feedback_value FROM c WHERE c.partition_key = @month"

    stats: dict[str, dict] = {}
    user_ids: set[str] = set()
    feedback: dict[str, int] = {}

    async for row in container.query_items(query=sql, parameters=params):
        et = row.get("event_type", "unknown")
        if et not in stats:
            stats[et] = {"count": 0, "total_duration_ms": 0}
        stats[et]["count"] += 1
        stats[et]["total_duration_ms"] += row.get("duration_ms") or 0

        uid = row.get("user_id", "")
        if uid:
            user_ids.add(uid)

        if et == "feedback":
            fv = row.get("feedback_value", "unknown") or "unknown"
            feedback[fv] = feedback.get(fv, 0) + 1

    events_out = {}
    for et, data in stats.items():
        events_out[et] = {
            "count": data["count"],
            "avg_duration_ms": data["total_duration_ms"] // data["count"] if data["count"] else 0,
        }

    result = {
        "month": month,
        "events": events_out,
        "unique_users": len(user_ids),
        "feedback": feedback,
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
async def get_conversation_history(conversation_id: str) -> str:
    """Retrieve the stored message history for a conversation thread.

    Each conversation thread in Teams/Copilot has a unique conversation_id.
    Returns the list of user/assistant message pairs.
    """
    try:
        container = await get_conversations_container()
        item = await container.read_item(
            item=conversation_id, partition_key=conversation_id,
        )
        messages = item.get("messages", [])
        return json.dumps({
            "conversation_id": conversation_id,
            "turn_count": len(messages),
            "messages": messages,
        }, ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps({
            "conversation_id": conversation_id,
            "error": f"Not found or inaccessible: {exc}",
        })


@mcp.tool()
async def get_container_logs(tail: int = 100) -> str:
    """Tail recent logs from the Azure Container App (hartman-fhs).

    Runs `az containerapp logs show` via the local Azure CLI.
    Requires the Azure CLI to be installed and authenticated.
    """
    tail = min(max(tail, 1), 500)
    try:
        proc = await asyncio.create_subprocess_exec(
            "az", "containerapp", "logs", "show",
            "--name", "hartman-fhs",
            "--resource-group", "rg-agents-payg",
            "--tail", str(tail),
            "--format", "text",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        output = stdout.decode("utf-8", errors="replace")
        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace")
            return json.dumps({"error": f"az CLI failed (exit {proc.returncode}): {err}"})
        return output
    except FileNotFoundError:
        return json.dumps({"error": "Azure CLI (az) not found. Install it to use this tool."})
    except asyncio.TimeoutError:
        return json.dumps({"error": "az CLI timed out after 30 seconds."})


@mcp.tool()
async def list_tenants(month: str = "") -> str:
    """List all distinct tenants that have interacted with the bot in a given month.

    Returns tenant_id, query_count, and last_active for each tenant.
    Month format: YYYY-MM (defaults to current month).
    """
    if not month:
        month = datetime.now(timezone.utc).strftime("%Y-%m")

    container = await _get_audit_container()
    params: list[dict] = [{"name": "@month", "value": month}]

    sql = (
        "SELECT c.tenant_id, c.event_type, c.timestamp FROM c "
        "WHERE c.partition_key = @month"
    )
    tenants: dict[str, dict] = {}
    async for item in container.query_items(query=sql, parameters=params):
        tid = item.get("tenant_id", "") or "<empty>"
        if tid not in tenants:
            tenants[tid] = {"tenant_id": tid, "query_count": 0, "last_active": ""}
        if item.get("event_type") in ("query", "greeting"):
            tenants[tid]["query_count"] += 1
        ts = item.get("timestamp", "")
        if ts > tenants[tid]["last_active"]:
            tenants[tid]["last_active"] = ts

    result = sorted(tenants.values(), key=lambda t: t["query_count"], reverse=True)
    return json.dumps(result, ensure_ascii=False, indent=2)


# ── Resources ────────────────────────────────────────────────────────────────


@mcp.resource("audit://recent")
async def recent_queries() -> str:
    """Last 24 hours of user queries — quick snapshot of recent activity."""
    return await query_audit_log(days_back=1, event_type="query", limit=100)


@mcp.resource("audit://{month}/stats")
async def monthly_stats(month: str) -> str:
    """Usage statistics for a given month (e.g. audit://2026-04/stats)."""
    return await get_audit_stats(month=month)


# ── Entrypoint ───────────────────────────────────────────────────────────────


def main() -> None:
    transport = "stdio"
    port = 9100

    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--transport" and i + 1 < len(args):
            transport = args[i + 1]
            i += 2
        elif args[i] == "--port" and i + 1 < len(args):
            port = int(args[i + 1])
            i += 2
        else:
            i += 1

    if transport == "streamable-http":
        mcp.run(transport="streamable-http", host="0.0.0.0", port=port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
