"""Generate a daily audit report from the FHS Cosmos audit log."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

load_dotenv(override=True)

from src.common.azure_clients import close_azure_clients
from src.common.graph_client import get_graph_token, lookup_user_display_name
from src.mcp_server import (
    get_conversation_history,
    get_user_feedback,
    list_tenants,
    list_users,
    query_audit_log,
)


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Generate a daily audit report from the FHS audit log.",
    )
    parser.add_argument(
        "--days-back",
        type=int,
        default=1,
        help="Look back this many days from now (default: 1).",
    )
    parser.add_argument(
        "--tenant-id",
        help="Restrict the report to a single tenant.",
    )
    parser.add_argument(
        "--user-id",
        help="Restrict the report to a single user.",
    )
    parser.add_argument(
        "--user-name",
        help="Filter audit events by user display name substring.",
    )
    parser.add_argument(
        "--conversation-id",
        help="Show history for this conversation instead of the latest matching one.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=500,
        help="Maximum audit events to fetch (default: 500, max: 500).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the full report as JSON.",
    )
    parser.add_argument(
        "--output-dir",
        default="reports",
        help="Directory where report files will be saved (default: reports).",
    )
    parser.add_argument(
        "--email-to",
        action="append",
        default=[],
        help="Email recipient. Repeat for multiple recipients.",
    )
    parser.add_argument(
        "--email-from",
        help="Mailbox address used as the Graph sender, e.g. bot@tenant.org.",
    )
    return parser.parse_args()


def current_month_utc() -> str:
    """Return the current UTC month partition key."""
    return datetime.now(timezone.utc).strftime("%Y-%m")


def average(values: list[int]) -> int:
    """Return the integer average for a list of values."""
    return sum(values) // len(values) if values else 0


def latest_non_empty(events: list[dict[str, Any]], key: str) -> str:
    """Return the first non-empty field value from newest-first events."""
    for event in events:
        value = event.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def latest_non_empty_for_user(
    events: list[dict[str, Any]],
    *,
    user_id: str,
    key: str,
) -> str:
    """Return the first non-empty field value for a specific user."""
    if not user_id:
        return ""

    for event in events:
        if event.get("user_id") != user_id:
            continue
        value = event.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def build_top_queries(events: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
    """Return the most recent query prompts in the window."""
    top_queries: list[dict[str, Any]] = []
    for event in events:
        if event.get("event_type") != "query":
            continue
        query = (event.get("query") or "").strip()
        if not query:
            continue
        top_queries.append(
            {
                "timestamp": event.get("timestamp", ""),
                "query": query,
                "conversation_id": event.get("conversation_id", ""),
                "duration_ms": event.get("duration_ms", 0),
                "citations_count": event.get("citations_count", 0),
            },
        )
        if len(top_queries) >= limit:
            break
    return top_queries


def _is_empty_feedback_note_event(event: dict[str, Any]) -> bool:
    """Return True for feedback_note events that do not contain an actual note."""
    return (
        event.get("event_type") == "feedback_note"
        and not str(event.get("feedback_note") or "").strip()
    )


def _filter_summary_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop noisy audit events that should not inflate the summary."""
    return [event for event in events if not _is_empty_feedback_note_event(event)]


def _filter_focus_events(
    events: list[dict[str, Any]],
    *,
    tenant_id: str,
    user_id: str,
) -> list[dict[str, Any]]:
    """Return only events relevant to the focus tenant/user."""
    filtered: list[dict[str, Any]] = []
    for event in events:
        if tenant_id and event.get("tenant_id") != tenant_id:
            continue
        if user_id and event.get("user_id") != user_id:
            continue
        filtered.append(event)
    return filtered


def _select_focus_conversation_id(
    *,
    args: argparse.Namespace,
    events: list[dict[str, Any]],
    feedback: list[dict[str, Any]],
) -> str:
    """Choose the conversation to highlight in the report."""
    if args.conversation_id:
        return args.conversation_id

    negative_feedback = [
        item
        for item in feedback
        if item.get("feedback_value") == "negative" and item.get("conversation_id")
    ]
    if negative_feedback:
        negative_feedback.sort(key=lambda item: str(item.get("timestamp") or ""), reverse=True)
        return str(negative_feedback[0]["conversation_id"])

    return latest_non_empty(events, "conversation_id")


def _select_focus_identity(
    events: list[dict[str, Any]],
    *,
    tenant_id: str,
    user_id: str,
    conversation_id: str,
) -> tuple[str, str]:
    """Choose a consistent tenant/user pair from the same most-relevant event."""
    if conversation_id:
        matching_events = [
            event for event in events if event.get("conversation_id") == conversation_id
        ]
        tenant_from_event = latest_non_empty(matching_events, "tenant_id")
        user_from_event = latest_non_empty(matching_events, "user_id")
        return tenant_id or tenant_from_event, user_id or user_from_event

    filtered_events = events
    if tenant_id:
        filtered_events = [event for event in filtered_events if event.get("tenant_id") == tenant_id]
    if user_id:
        filtered_events = [event for event in filtered_events if event.get("user_id") == user_id]

    preferred_event = next(
        (
            event
            for event in filtered_events
            if str(event.get("tenant_id") or "").strip() and str(event.get("user_id") or "").strip()
        ),
        None,
    )
    if preferred_event is None:
        preferred_event = next(iter(filtered_events), None)

    if preferred_event is None:
        return tenant_id, user_id

    return (
        tenant_id or str(preferred_event.get("tenant_id") or ""),
        user_id or str(preferred_event.get("user_id") or ""),
    )


async def enrich_user_names(users: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill in missing user names from Graph when available."""
    resolved_names: dict[tuple[str, str], str] = {}
    for user in users:
        user_id = str(user.get("user_id") or "")
        tenant_id = str(user.get("tenant_id") or "")
        if user.get("user_name") or not user_id:
            continue
        cache_key = (tenant_id, user_id)
        if cache_key not in resolved_names:
            resolved_names[cache_key] = await lookup_user_display_name(
                user_id,
                tenant_id=tenant_id or None,
            )
        if resolved_names[cache_key]:
            user["user_name"] = resolved_names[cache_key]
    return users


def safe_slug(value: str) -> str:
    """Convert a string into a filesystem-friendly slug."""
    chars = [ch.lower() if ch.isalnum() else "-" for ch in value]
    slug = "".join(chars).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "all"


def report_stem(report: dict[str, Any]) -> str:
    """Build a stable output filename stem for the report."""
    generated = report["report_generated_at"][:10]
    focus = report["focus"]
    tenant = safe_slug(focus.get("tenant_id", ""))
    user = safe_slug(focus.get("user_id", ""))
    return f"daily-audit-{generated}-{tenant}-{user}"


def render_text_report(report: dict[str, Any]) -> str:
    """Render the report as plain text."""
    summary = report["daily_summary"]
    filters = report["filters"]
    focus = report["focus"]

    lines = [
        "FHS Daily Audit Report",
        "=" * 22,
        f"Generated: {report['report_generated_at']}",
        f"Window: last {report['window']['days_back']} day(s)",
    ]
    if any(filters.values()):
        lines.append("Filters:")
        for key, value in filters.items():
            if value:
                lines.append(f"  - {key}: {value}")
    lines.extend(
        [
            "",
            "Summary",
            f"  Total events: {summary['total_events']}",
        ],
    )
    for event_type, count in sorted(summary["event_counts"].items()):
        lines.append(f"  {event_type}: {count}")
    lines.extend(
        [
            f"  Unique tenants: {summary['unique_tenants']}",
            f"  Unique users: {summary['unique_users']}",
            f"  Avg query duration: {summary['avg_query_duration_ms']} ms",
            f"  Avg greeting duration: {summary['avg_greeting_duration_ms']} ms",
            "",
            "Active Tenants",
        ],
    )
    for tenant_id, count in summary["active_tenants_last_24h"].items():
        lines.append(f"  {tenant_id}: {count} events")
    if not summary["active_tenants_last_24h"]:
        lines.append("  No tenant activity in this window.")
    lines.append("")
    lines.append("Top Queries")
    for item in summary["top_queries"]:
        lines.append(f"  - {item['timestamp']} | {item['query']}")
    if not summary["top_queries"]:
        lines.append("  No query events in this window.")
    lines.extend(
        [
            "",
            "Focus User",
            f"  Tenant: {focus['tenant_id'] or '<unknown>'}",
            f"  User ID: {focus['user_id'] or '<unknown>'}",
            f"  User Name: {focus['user_name'] or '<unknown>'}",
            f"  Conversations in window: {focus['conversation_count']}",
            "",
            "Feedback",
        ],
    )
    for item in focus["feedback"]:
        note = item.get("feedback_note") or "<no note>"
        lines.append(f"  - {item['timestamp']} | {item['feedback_value']} | {note}")
    if not focus["feedback"]:
        lines.append("  No feedback for the selected focus user.")
    latest_conversation = focus["latest_conversation"]
    lines.extend(
        [
            "",
            "Latest Conversation",
            f"  Conversation ID: {latest_conversation['conversation_id'] or '<none>'}",
            f"  Turn count: {latest_conversation['turn_count']}",
        ],
    )
    if latest_conversation["error"]:
        lines.append(f"  Error: {latest_conversation['error']}")
    for message in latest_conversation["messages"]:
        content = message["content"].replace("\n", " ")
        if len(content) > 180:
            content = f"{content[:177]}..."
        lines.append(f"  - {message['role']}: {content}")
    return "\n".join(lines)


def render_markdown_report(report: dict[str, Any]) -> str:
    """Render the report as markdown for saved files and email."""
    summary = report["daily_summary"]
    filters = report["filters"]
    focus = report["focus"]
    latest_conversation = focus["latest_conversation"]

    lines = [
        "# FHS Daily Audit Report",
        "",
        f"- Generated: `{report['report_generated_at']}`",
        f"- Window: last `{report['window']['days_back']}` day(s)",
    ]
    if any(filters.values()):
        lines.append("- Filters:")
        for key, value in filters.items():
            if value:
                lines.append(f"  - `{key}`: `{value}`")
    lines.extend(
        [
            "",
            "## Summary",
            f"- Total events: `{summary['total_events']}`",
        ],
    )
    for event_type, count in sorted(summary["event_counts"].items()):
        lines.append(f"- `{event_type}`: `{count}`")
    lines.extend(
        [
            f"- Unique tenants: `{summary['unique_tenants']}`",
            f"- Unique users: `{summary['unique_users']}`",
            f"- Avg query duration: `{summary['avg_query_duration_ms']} ms`",
            f"- Avg greeting duration: `{summary['avg_greeting_duration_ms']} ms`",
            "",
            "## Active Tenants",
        ],
    )
    if summary["active_tenants_last_24h"]:
        for tenant_id, count in summary["active_tenants_last_24h"].items():
            lines.append(f"- `{tenant_id}`: `{count}` events")
    else:
        lines.append("- No tenant activity in this window.")
    lines.extend(["", "## Top Queries"])
    if summary["top_queries"]:
        for item in summary["top_queries"]:
            lines.append(f"- `{item['timestamp']}`: {item['query']}")
    else:
        lines.append("- No query events in this window.")
    lines.extend(
        [
            "",
            "## Focus User",
            f"- Tenant: `{focus['tenant_id'] or '<unknown>'}`",
            f"- User ID: `{focus['user_id'] or '<unknown>'}`",
            f"- User Name: `{focus['user_name'] or '<unknown>'}`",
            f"- Conversations in window: `{focus['conversation_count']}`",
            "",
            "## Feedback",
        ],
    )
    if focus["feedback"]:
        for item in focus["feedback"]:
            note = item.get("feedback_note") or "<no note>"
            lines.append(f"- `{item['timestamp']}` | `{item['feedback_value']}` | {note}")
    else:
        lines.append("- No feedback for the selected focus user.")
    lines.extend(
        [
            "",
            "## Latest Conversation",
            f"- Conversation ID: `{latest_conversation['conversation_id'] or '<none>'}`",
            f"- Turn count: `{latest_conversation['turn_count']}`",
        ],
    )
    if latest_conversation["error"]:
        lines.append(f"- Error: `{latest_conversation['error']}`")
    for message in latest_conversation["messages"]:
        content = message["content"].replace("\n", " ")
        if len(content) > 280:
            content = f"{content[:277]}..."
        lines.append(f"- **{message['role']}**: {content}")
    return "\n".join(lines)


def save_report_files(
    report: dict[str, Any],
    *,
    output_dir: str,
    text_report: str,
    markdown_report: str,
) -> dict[str, str]:
    """Save JSON and Markdown copies of the report."""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    stem = report_stem(report)
    json_path = output_path / f"{stem}.json"
    md_path = output_path / f"{stem}.md"
    txt_path = output_path / f"{stem}.txt"

    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(markdown_report, encoding="utf-8")
    txt_path.write_text(text_report, encoding="utf-8")

    return {
        "json": str(json_path),
        "markdown": str(md_path),
        "text": str(txt_path),
    }


def build_email_subject(report: dict[str, Any]) -> str:
    """Build the report email subject."""
    focus = report["focus"]
    tenant = focus.get("tenant_id") or "all-tenants"
    user = focus.get("user_name") or focus.get("user_id") or "all-users"
    return f"FHS daily audit report | {tenant} | {user}"


async def send_report_email(
    *,
    report: dict[str, Any],
    sender: str,
    recipients: list[str],
    markdown_report: str,
    saved_paths: dict[str, str],
) -> None:
    """Send the report through Microsoft Graph."""
    token = await get_graph_token()
    attachment_paths = [saved_paths["markdown"], saved_paths["json"]]
    attachments = []
    for path_str in attachment_paths:
        path = Path(path_str)
        attachments.append(
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": path.name,
                "contentBytes": base64.b64encode(path.read_bytes()).decode("ascii"),
                "contentType": "application/json" if path.suffix == ".json" else "text/markdown",
            },
        )

    payload = {
        "message": {
            "subject": build_email_subject(report),
            "body": {
                "contentType": "Text",
                "content": markdown_report,
            },
            "toRecipients": [
                {
                    "emailAddress": {"address": recipient},
                }
                for recipient in recipients
            ],
            "attachments": attachments,
        },
        "saveToSentItems": True,
    }

    url = f"https://graph.microsoft.com/v1.0/users/{sender}/sendMail"
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()


async def build_report(args: argparse.Namespace) -> dict[str, Any]:
    """Build the report data structure."""
    events = json.loads(
        await query_audit_log(
            days_back=args.days_back,
            tenant_id=args.tenant_id,
            user_id=args.user_id,
            user_name=args.user_name,
            limit=min(max(args.limit, 1), 500),
        ),
    )
    summary_events = _filter_summary_events(events)
    month = current_month_utc()
    tenants = json.loads(await list_tenants(month=month))
    users = json.loads(await list_users(month=month, tenant_id=args.tenant_id))
    users = await enrich_user_names(users)

    event_counts = Counter(event.get("event_type") or "unknown" for event in summary_events)
    tenant_counts = Counter(event.get("tenant_id") or "<empty>" for event in summary_events)
    user_counts = Counter(event.get("user_id") or "<empty>" for event in summary_events)
    query_durations = [
        int(event.get("duration_ms") or 0)
        for event in summary_events
        if event.get("event_type") == "query" and event.get("duration_ms")
    ]
    greeting_durations = [
        int(event.get("duration_ms") or 0)
        for event in summary_events
        if event.get("event_type") == "greeting" and event.get("duration_ms")
    ]

    focus_tenant_id, focus_user_id = _select_focus_identity(
        events,
        tenant_id=args.tenant_id or "",
        user_id=args.user_id or "",
        conversation_id=args.conversation_id or "",
    )

    feedback: list[dict[str, Any]] = []
    if focus_tenant_id or focus_user_id:
        feedback = json.loads(
            await get_user_feedback(
                days_back=args.days_back,
                tenant_id=focus_tenant_id or None,
                user_id=focus_user_id or None,
                limit=100,
            ),
        )

    focus_events = _filter_focus_events(
        events,
        tenant_id=focus_tenant_id,
        user_id=focus_user_id,
    )
    conversation_counts = Counter(event.get("conversation_id") or "<empty>" for event in focus_events)
    focus_conversation_id = _select_focus_conversation_id(
        args=args,
        events=focus_events,
        feedback=feedback,
    )

    conversation_history: dict[str, Any] = {}
    if focus_conversation_id:
        conversation_history = json.loads(await get_conversation_history(focus_conversation_id))

    focus_user_name = latest_non_empty_for_user(
        events,
        user_id=focus_user_id,
        key="user_name",
    )
    if not focus_user_name and focus_user_id:
        focus_user_name = next(
            (
                item.get("user_name", "")
                for item in feedback
                if item.get("user_id") == focus_user_id and item.get("user_name")
            ),
            "",
        )
    if not focus_user_name and focus_user_id:
        focus_user_name = next(
            (
                item.get("user_name", "")
                for item in users
                if item.get("user_id") == focus_user_id and item.get("user_name")
            ),
            "",
        )
    if not focus_user_name and focus_user_id:
        focus_user_name = await lookup_user_display_name(
            focus_user_id,
            tenant_id=focus_tenant_id or None,
        )

    messages = conversation_history.get("messages", [])
    trimmed_messages = [
        {
            "role": message.get("role", ""),
            "content": (message.get("content") or "").strip(),
        }
        for message in messages
    ]

    return {
        "report_generated_at": datetime.now(timezone.utc).isoformat(),
        "window": {
            "days_back": args.days_back,
            "month_partition": month,
        },
        "filters": {
            "tenant_id": args.tenant_id or "",
            "user_id": args.user_id or "",
            "user_name": args.user_name or "",
            "conversation_id": args.conversation_id or "",
        },
        "daily_summary": {
            "total_events": len(summary_events),
            "event_counts": dict(event_counts),
            "unique_tenants": len([tenant for tenant in tenant_counts if tenant != "<empty>"]),
            "unique_users": len([user for user in user_counts if user != "<empty>"]),
            "avg_query_duration_ms": average(query_durations),
            "avg_greeting_duration_ms": average(greeting_durations),
            "active_tenants_last_24h": dict(tenant_counts),
            "top_queries": build_top_queries(summary_events),
        },
        "month_tenants": tenants,
        "month_users": users,
        "focus": {
            "tenant_id": focus_tenant_id,
            "user_id": focus_user_id,
            "user_name": focus_user_name,
            "conversation_count": len([cid for cid in conversation_counts if cid != "<empty>"]),
            "conversations": dict(conversation_counts),
            "feedback": feedback,
            "latest_conversation": {
                "conversation_id": focus_conversation_id,
                "turn_count": conversation_history.get("turn_count", 0),
                "messages": trimmed_messages,
                "error": conversation_history.get("error", ""),
            },
        },
    }


async def main() -> None:
    """Entry point."""
    args = parse_args()
    logging.getLogger("azure").setLevel(logging.WARNING)
    logging.getLogger("azure.identity").setLevel(logging.WARNING)
    logging.getLogger("azure.cosmos").setLevel(logging.WARNING)

    try:
        report = await build_report(args)
        text_report = render_text_report(report)
        markdown_report = render_markdown_report(report)
        saved_paths = save_report_files(
            report,
            output_dir=args.output_dir,
            text_report=text_report,
            markdown_report=markdown_report,
        )

        if args.email_to and not args.email_from:
            raise RuntimeError("--email-from is required when using --email-to")
        if args.email_from and not args.email_to:
            raise RuntimeError("Provide at least one --email-to recipient with --email-from")

        if args.email_to:
            await send_report_email(
                report=report,
                sender=args.email_from,
                recipients=args.email_to,
                markdown_report=markdown_report,
                saved_paths=saved_paths,
            )

        if args.json:
            output = dict(report)
            output["saved_files"] = saved_paths
            output["email_sent"] = bool(args.email_to)
            output["email_recipients"] = args.email_to
            print(json.dumps(output, ensure_ascii=False, indent=2))
        else:
            print(text_report)
            print()
            print("Saved Files")
            print(f"  JSON: {saved_paths['json']}")
            print(f"  Markdown: {saved_paths['markdown']}")
            print(f"  Text: {saved_paths['text']}")
            if args.email_to:
                print()
                print("Email")
                print(f"  Sent via Graph from: {args.email_from}")
                print(f"  To: {', '.join(args.email_to)}")
    finally:
        await close_azure_clients()


if __name__ == "__main__":
    asyncio.run(main())
