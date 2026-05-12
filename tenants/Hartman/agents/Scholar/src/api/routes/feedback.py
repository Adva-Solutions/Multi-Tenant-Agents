from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from src.agent.feedback import parse_feedback_token
from src.agent.manager_reports import record_interaction_feedback

router = APIRouter()


@router.get("/api/feedback", response_class=HTMLResponse)
async def record_feedback(token: str = Query(default="")) -> HTMLResponse:
    submission = parse_feedback_token(token)
    if submission is None:
        return HTMLResponse(
            content=(
                "<html><body style=\"font-family:Arial,sans-serif;max-width:640px;margin:40px auto;\">"
                "<h1>Feedback link unavailable</h1>"
                "<p>This feedback link is invalid or has expired.</p>"
                "</body></html>"
            ),
            status_code=400,
        )

    await record_interaction_feedback(
        audit_record_id=submission.audit_record_id,
        audit_date=submission.audit_date,
        junction=submission.junction,
        sentiment=submission.sentiment,
        note=submission.note,
        source=submission.source,
        related_reply_activity_id=submission.related_reply_activity_id,
    )
    sentiment_label = "helpful" if submission.sentiment == "positive" else "not helpful"
    return HTMLResponse(
        content=(
            "<html><body style=\"font-family:Arial,sans-serif;max-width:640px;margin:40px auto;\">"
            "<h1>Thank you</h1>"
            f"<p>Your feedback was recorded as <strong>{sentiment_label}</strong>.</p>"
            "<p>You can close this window.</p>"
            "</body></html>"
        ),
        status_code=200,
    )
