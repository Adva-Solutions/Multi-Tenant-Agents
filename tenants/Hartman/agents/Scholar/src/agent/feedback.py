"""Feedback helpers for bot cards and email links."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from html import escape
from urllib.parse import urlencode

from src.common.config import settings


@dataclass(slots=True)
class FeedbackSubmission:
    audit_record_id: str
    audit_date: str
    junction: str
    sentiment: str
    note: str = ""
    source: str = ""
    related_reply_activity_id: str = ""


_JUNCTION_LABELS = {
    "plan": "Was this article plan helpful?",
    "error": "Was this error message helpful?",
    "delivery": "Was this delivery update helpful?",
}


def _feedback_secret() -> bytes:
    secret = settings.bot_app_password or settings.bot_app_id or "hartman-scholar-feedback"
    return secret.encode("utf-8")


def _urlsafe_b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _urlsafe_b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(f"{value}{padding}")


def _normalize_sentiment(value: str) -> str:
    lowered = value.strip().lower()
    if lowered in {"positive", "like", "thumbsup", "up"}:
        return "positive"
    if lowered in {"negative", "dislike", "thumbsdown", "down"}:
        return "negative"
    return lowered


def build_feedback_card(*, junction: str, audit_record_id: str, audit_date: str) -> dict:
    """Adaptive Card attachment for targeted feedback collection."""
    prompt = _JUNCTION_LABELS.get(junction, "Was this response helpful?")
    return {
        "contentType": "application/vnd.microsoft.card.adaptive",
        "content": {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.5",
            "body": [
                {
                    "type": "TextBlock",
                    "text": prompt,
                    "weight": "Bolder",
                    "wrap": True,
                },
                {
                    "type": "TextBlock",
                    "text": "Your feedback helps us improve the key handoff points in this workflow.",
                    "size": "Small",
                    "isSubtle": True,
                    "wrap": True,
                },
                {
                    "type": "Input.ChoiceSet",
                    "id": "feedback_sentiment",
                    "style": "expanded",
                    "value": "positive",
                    "choices": [
                        {"title": "Helpful", "value": "positive"},
                        {"title": "Not helpful", "value": "negative"},
                    ],
                },
                {
                    "type": "Input.Text",
                    "id": "feedback_note",
                    "placeholder": "Optional note",
                    "isMultiline": True,
                    "maxLength": 500,
                },
            ],
            "actions": [
                {
                    "type": "Action.Submit",
                    "title": "Send feedback",
                    "data": {
                        "action": "user_feedback",
                        "feedback_source": "bot_card",
                        "feedback_junction": junction,
                        "audit_record_id": audit_record_id,
                        "audit_date": audit_date,
                    },
                }
            ],
        },
    }


def parse_feedback_submission(activity: dict) -> FeedbackSubmission | None:
    """Parse a feedback payload from a card submit message or invoke activity."""
    value = activity.get("value")
    if not isinstance(value, dict):
        return None

    data = value.get("data") if isinstance(value.get("data"), dict) else value
    if not isinstance(data, dict):
        return None

    action = str(data.get("action") or data.get("actionName") or "").strip().lower()
    if action not in {"user_feedback", "feedback"}:
        return None

    sentiment = _normalize_sentiment(
        str(
            value.get("feedback_sentiment")
            or data.get("feedback_sentiment")
            or value.get("reaction")
            or data.get("reaction")
            or ""
        )
    )
    audit_record_id = str(data.get("audit_record_id") or value.get("audit_record_id") or "").strip()
    audit_date = str(data.get("audit_date") or value.get("audit_date") or "").strip()
    junction = str(data.get("feedback_junction") or value.get("feedback_junction") or "").strip().lower()

    if not (audit_record_id and audit_date and junction and sentiment):
        return None

    return FeedbackSubmission(
        audit_record_id=audit_record_id,
        audit_date=audit_date,
        junction=junction,
        sentiment=sentiment,
        note=str(value.get("feedback_note") or data.get("feedback_note") or "").strip()[:500],
        source=str(data.get("feedback_source") or value.get("feedback_source") or "bot_card").strip(),
        related_reply_activity_id=str(activity.get("replyToId") or "").strip(),
    )


def build_feedback_token(*, audit_record_id: str, audit_date: str, junction: str, sentiment: str) -> str:
    """Build a signed email feedback token."""
    payload = {
        "audit_record_id": audit_record_id,
        "audit_date": audit_date,
        "feedback_junction": junction,
        "feedback_sentiment": _normalize_sentiment(sentiment),
        "feedback_source": "email_link",
    }
    raw_payload = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    signature = hmac.new(_feedback_secret(), raw_payload, hashlib.sha256).digest()
    return f"{_urlsafe_b64encode(raw_payload)}.{_urlsafe_b64encode(signature)}"


def parse_feedback_token(token: str) -> FeedbackSubmission | None:
    """Validate and decode an email feedback token."""
    try:
        encoded_payload, encoded_signature = token.split(".", 1)
        raw_payload = _urlsafe_b64decode(encoded_payload)
        signature = _urlsafe_b64decode(encoded_signature)
    except Exception:
        return None

    expected = hmac.new(_feedback_secret(), raw_payload, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected):
        return None

    try:
        payload = json.loads(raw_payload.decode("utf-8"))
    except Exception:
        return None

    audit_record_id = str(payload.get("audit_record_id") or "").strip()
    audit_date = str(payload.get("audit_date") or "").strip()
    junction = str(payload.get("feedback_junction") or "").strip().lower()
    sentiment = _normalize_sentiment(str(payload.get("feedback_sentiment") or ""))
    if not (audit_record_id and audit_date and junction and sentiment):
        return None

    return FeedbackSubmission(
        audit_record_id=audit_record_id,
        audit_date=audit_date,
        junction=junction,
        sentiment=sentiment,
        source=str(payload.get("feedback_source") or "email_link"),
    )


def build_email_feedback_block(*, audit_record_id: str, audit_date: str, junction: str) -> str:
    """Build a lightweight HTML feedback section for delivery emails."""
    base_url = settings.public_app_base_url.strip().rstrip("/")
    if not base_url or not audit_record_id or not audit_date:
        return ""

    helpful_token = build_feedback_token(
        audit_record_id=audit_record_id,
        audit_date=audit_date,
        junction=junction,
        sentiment="positive",
    )
    not_helpful_token = build_feedback_token(
        audit_record_id=audit_record_id,
        audit_date=audit_date,
        junction=junction,
        sentiment="negative",
    )
    helpful_url = f"{base_url}/api/feedback?{urlencode({'token': helpful_token})}"
    not_helpful_url = f"{base_url}/api/feedback?{urlencode({'token': not_helpful_token})}"
    prompt = escape(_JUNCTION_LABELS.get(junction, "Was this response helpful?"))
    return (
        "<hr style=\"margin:24px 0;border:none;border-top:1px solid #d1d5db;\">"
        "<div style=\"font-family:Arial,sans-serif;font-size:14px;color:#111827;\">"
        f"<p style=\"margin:0 0 12px;\"><strong>{prompt}</strong></p>"
        "<p style=\"margin:0 0 12px;color:#4b5563;\">"
        "Please tell us whether this handoff was useful."
        "</p>"
        f"<a href=\"{escape(helpful_url)}\" "
        "style=\"display:inline-block;margin-right:8px;padding:8px 12px;background:#2563eb;color:#ffffff;"
        "text-decoration:none;border-radius:6px;\">Helpful</a>"
        f"<a href=\"{escape(not_helpful_url)}\" "
        "style=\"display:inline-block;padding:8px 12px;background:#e5e7eb;color:#111827;"
        "text-decoration:none;border-radius:6px;\">Not helpful</a>"
        "</div>"
    )
