"""Email notifications for episode processing failures."""

from __future__ import annotations

import httpx

from src.common.graph_client import get_graph_token
from src.common.models import EpisodeProcessingResult

DEFAULT_FAILURE_EMAIL = "noam@advas.ai"


def build_failure_email_subject(*, failed_count: int, successful_count: int) -> str:
    """Build a concise subject line for processing failure emails."""
    return f"FHS ingestion failures | failed={failed_count} succeeded={successful_count}"


def render_failure_email(
    *,
    failed_results: list[EpisodeProcessingResult],
    successful_results: list[EpisodeProcessingResult],
) -> str:
    """Render a plain-text summary of ingestion outcomes."""
    lines = [
        "FHS episode processing summary",
        "",
        f"Successful episodes: {len(successful_results)}",
        f"Failed episodes: {len(failed_results)}",
        "",
    ]

    if successful_results:
        lines.append("Successful")
        for result in successful_results:
            lines.append(f"- {result.episode.title} [{result.episode.youtube_id}] | chunks={result.chunk_count}")
        lines.append("")

    lines.append("Failed")
    for result in failed_results:
        lines.append(f"- {result.episode.title} [{result.episode.youtube_id}]")
        lines.append(f"  Error: {result.error_details or '<no details>'}")

    return "\n".join(lines)


async def send_failure_email(
    *,
    failed_results: list[EpisodeProcessingResult],
    successful_results: list[EpisodeProcessingResult],
    sender: str = DEFAULT_FAILURE_EMAIL,
    recipients: list[str] | None = None,
) -> None:
    """Send a processing failure summary through Microsoft Graph."""
    recipient_list = recipients or [DEFAULT_FAILURE_EMAIL]
    token = await get_graph_token()
    payload = {
        "message": {
            "subject": build_failure_email_subject(
                failed_count=len(failed_results),
                successful_count=len(successful_results),
            ),
            "body": {
                "contentType": "Text",
                "content": render_failure_email(
                    failed_results=failed_results,
                    successful_results=successful_results,
                ),
            },
            "toRecipients": [
                {"emailAddress": {"address": recipient}}
                for recipient in recipient_list
            ],
        },
        "saveToSentItems": True,
    }

    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            f"https://graph.microsoft.com/v1.0/users/{sender}/sendMail",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()
