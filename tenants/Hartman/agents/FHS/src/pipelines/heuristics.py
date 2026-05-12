"""Issue-detection heuristics for the FHS daily audit report.

Mirrors the rules documented in
`.claude/skills/fhs-daily-ops/references/issue-heuristics.md` so the
interactive triage skill and the unattended pipeline use the exact same
classifier. Pure functions over event dicts; no I/O.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

Severity = Literal["critical", "warning", "info"]


@dataclass(frozen=True)
class IssueCandidate:
    """A single classifier hit, ready to become a GitHub issue or REGISTRY note."""

    rule_id: str
    severity: Severity
    title: str
    summary: str
    evidence: dict[str, Any]
    suggested_owner_skill: str
    dedup_key: str

    def to_summary_line(self) -> str:
        """One-line representation for triage block / email body."""
        return f"[{self.severity.upper()}] ({self.rule_id}) {self.title}"


_GREETING_PHRASES = {"hi", "hello", "hey", "thanks", "thank you", "ok", "okay"}

_FRUSTRATION_PHRASES = (
    "try again",
    "more recent",
    "that's wrong",
    "thats wrong",
    "that is wrong",
    "not what i asked",
    "no, i meant",
    "no i meant",
    "you're wrong",
    "youre wrong",
)

_FACTUAL_QUESTION_PREFIXES = (
    "who",
    "what",
    "when",
    "where",
    "which",
    "how",
    "did",
    "does",
    "is",
    "are",
    "can",
    "do",
    "was",
    "were",
)


def _hash_key(*parts: str) -> str:
    """Stable short hex digest used to deduplicate candidates."""
    joined = "||".join(part.strip().lower() for part in parts)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:10]


def _excerpt(text: str | None, limit: int = 60) -> str:
    """Single-line truncated excerpt suitable for an issue title."""
    if not text:
        return ""
    cleaned = " ".join(text.split())
    return cleaned[:limit]


def _parse_ts(raw: object) -> datetime | None:
    """Parse an ISO-8601 timestamp, returning None on any failure."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_greeting_query(text: str) -> bool:
    """True if the query is a short greeting/acknowledgement (not factual)."""
    cleaned = text.strip().lower().rstrip("!?.")
    return cleaned in _GREETING_PHRASES


def _looks_factual(text: str) -> bool:
    """Heuristic: contains '?' or starts with a wh-/aux-verb word."""
    cleaned = text.strip().lower()
    if not cleaned or _is_greeting_query(cleaned):
        return False
    if "?" in cleaned:
        return True
    first = cleaned.split(maxsplit=1)[0]
    return first in _FACTUAL_QUESTION_PREFIXES


def _matches_frustration(text: str) -> bool:
    """True if the user's text contains a known retry/correction phrase."""
    lowered = text.lower()
    return any(phrase in lowered for phrase in _FRUSTRATION_PHRASES)


def _by_event_type(
    events: Iterable[dict[str, Any]],
    event_type: str,
) -> list[dict[str, Any]]:
    """All events of a given type, preserving input order."""
    return [event for event in events if event.get("event_type") == event_type]


def _by_conversation(events: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group events by conversation_id, sorted oldest-first within each group."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        conv = str(event.get("conversation_id") or "")
        if conv:
            grouped[conv].append(event)
    for items in grouped.values():
        items.sort(key=lambda item: str(item.get("timestamp") or ""))
    return grouped


def detect_h1_negative_feedback(events: list[dict[str, Any]]) -> list[IssueCandidate]:
    """H1 — Negative feedback events with a free-text note."""
    by_conv = _by_conversation(events)
    out: list[IssueCandidate] = []
    for event in events:
        if event.get("event_type") != "feedback":
            continue
        if event.get("feedback_value") not in {"not_helpful", "negative"}:
            continue
        note = str(event.get("feedback_note") or "").strip()
        if not note:
            continue
        conv_id = str(event.get("conversation_id") or "")
        prior_query = ""
        prior_response = ""
        for prior in by_conv.get(conv_id, []):
            if prior.get("event_type") == "query":
                prior_query = str(prior.get("query") or "")
                prior_response = str(prior.get("response_preview") or "")
        out.append(
            IssueCandidate(
                rule_id="H1",
                severity="critical",
                title=f"Negative feedback: {_excerpt(note)}",
                summary=note,
                evidence={
                    "timestamp": event.get("timestamp", ""),
                    "conversation_id": conv_id,
                    "tenant_id": event.get("tenant_id", ""),
                    "user_id": event.get("user_id", ""),
                    "user_name": event.get("user_name", ""),
                    "feedback_note": note,
                    "preceding_query": prior_query,
                    "preceding_response_preview": prior_response,
                },
                suggested_owner_skill="fhs-issue-implement",
                dedup_key=_hash_key("H1", note),
            ),
        )
    return out


def detect_h2_frustration_retry(events: list[dict[str, Any]]) -> list[IssueCandidate]:
    """H2 — Retry/correction phrases that follow a previous bot turn."""
    by_conv = _by_conversation(events)
    out: list[IssueCandidate] = []
    for conv_id, items in by_conv.items():
        queries = [item for item in items if item.get("event_type") == "query"]
        for index, event in enumerate(queries):
            text = str(event.get("query") or "")
            if not _matches_frustration(text):
                continue
            if index == 0:
                continue
            prior = queries[index - 1]
            out.append(
                IssueCandidate(
                    rule_id="H2",
                    severity="critical",
                    title=f"User frustration retry: {_excerpt(text)}",
                    summary=text,
                    evidence={
                        "timestamp": event.get("timestamp", ""),
                        "conversation_id": conv_id,
                        "tenant_id": event.get("tenant_id", ""),
                        "user_id": event.get("user_id", ""),
                        "user_name": event.get("user_name", ""),
                        "retry_query": text,
                        "prior_query": prior.get("query", ""),
                        "prior_response_preview": prior.get("response_preview", ""),
                    },
                    suggested_owner_skill="fhs-issue-implement",
                    dedup_key=_hash_key("H2", text),
                ),
            )
    return out


def detect_h3_zero_citation_factual(events: list[dict[str, Any]]) -> list[IssueCandidate]:
    """H3 — Factual queries that came back with zero citations."""
    out: list[IssueCandidate] = []
    for event in _by_event_type(events, "query"):
        if int(event.get("citations_count") or 0) > 0:
            continue
        text = str(event.get("query") or "")
        if not _looks_factual(text):
            continue
        out.append(
            IssueCandidate(
                rule_id="H3",
                severity="warning",
                title=f"Zero-citation factual query: {_excerpt(text)}",
                summary=text,
                evidence={
                    "timestamp": event.get("timestamp", ""),
                    "conversation_id": event.get("conversation_id", ""),
                    "tenant_id": event.get("tenant_id", ""),
                    "user_id": event.get("user_id", ""),
                    "query": text,
                    "response_preview": event.get("response_preview", ""),
                },
                suggested_owner_skill="fhs-debug",
                dedup_key=_hash_key("H3", text),
            ),
        )
    return out


def detect_h4_slow_response(
    events: list[dict[str, Any]],
    *,
    threshold_ms: int = 25_000,
) -> list[IssueCandidate]:
    """H4 — Queries whose duration exceeded the slow-response threshold."""
    out: list[IssueCandidate] = []
    for event in _by_event_type(events, "query"):
        duration = int(event.get("duration_ms") or 0)
        if duration <= threshold_ms:
            continue
        text = str(event.get("query") or "")
        out.append(
            IssueCandidate(
                rule_id="H4",
                severity="warning",
                title=f"Slow query ({duration}ms): {_excerpt(text)}",
                summary=text,
                evidence={
                    "timestamp": event.get("timestamp", ""),
                    "conversation_id": event.get("conversation_id", ""),
                    "duration_ms": duration,
                    "input_tokens": event.get("input_tokens", 0),
                    "output_tokens": event.get("output_tokens", 0),
                    "citations_count": event.get("citations_count", 0),
                    "query": text,
                    "response_preview": event.get("response_preview", ""),
                },
                suggested_owner_skill="fhs-debug",
                dedup_key=_hash_key("H4", text),
            ),
        )
    return out


def detect_h5_errors(events: list[dict[str, Any]]) -> list[IssueCandidate]:
    """H5 — Any event of type `error` or any event with a non-empty `error` field."""
    out: list[IssueCandidate] = []
    for event in events:
        error_text = str(event.get("error") or "").strip()
        is_error_event = event.get("event_type") == "error"
        if not error_text and not is_error_event:
            continue
        message = error_text or "error event with no message"
        out.append(
            IssueCandidate(
                rule_id="H5",
                severity="critical",
                title=f"Error: {_excerpt(message, limit=80)}",
                summary=message,
                evidence={
                    "timestamp": event.get("timestamp", ""),
                    "conversation_id": event.get("conversation_id", ""),
                    "tenant_id": event.get("tenant_id", ""),
                    "user_id": event.get("user_id", ""),
                    "error": message,
                    "event_type": event.get("event_type", ""),
                },
                suggested_owner_skill="fhs-debug",
                dedup_key=_hash_key("H5", message),
            ),
        )
    return out


def _normalize_query(text: str) -> str:
    """Lowercased, whitespace-collapsed, punctuation-stripped query for matching."""
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    return " ".join(cleaned.split())


def detect_h6_repeated_queries(
    events: list[dict[str, Any]],
    *,
    same_user_window: timedelta = timedelta(minutes=10),
    same_conversation_threshold: int = 3,
) -> list[IssueCandidate]:
    """H6 — Same user repeats the same (or near-identical) query."""
    queries = _by_event_type(events, "query")
    by_user: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in queries:
        user = str(event.get("user_id") or "")
        if user:
            by_user[user].append(event)

    out: list[IssueCandidate] = []
    seen_keys: set[str] = set()
    for user, items in by_user.items():
        norm_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for event in items:
            norm = _normalize_query(str(event.get("query") or ""))
            if norm:
                norm_groups[norm].append(event)

        for norm, group in norm_groups.items():
            if len(group) < 2:
                continue

            distinct_convs = {str(item.get("conversation_id") or "") for item in group}
            within_one_conv = len(distinct_convs) == 1
            if within_one_conv and len(group) < same_conversation_threshold:
                continue
            if not within_one_conv:
                timestamps = sorted(_parse_ts(item.get("timestamp")) for item in group)
                timestamps = [ts for ts in timestamps if ts is not None]
                if len(timestamps) < 2:
                    continue
                if (timestamps[-1] - timestamps[0]) > same_user_window:
                    continue

            sample = group[0]
            text = str(sample.get("query") or "")
            key = _hash_key("H6", user, norm)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            out.append(
                IssueCandidate(
                    rule_id="H6",
                    severity="warning",
                    title=f"Repeated query: {_excerpt(text)}",
                    summary=text,
                    evidence={
                        "user_id": user,
                        "occurrences": len(group),
                        "conversation_ids": sorted(distinct_convs),
                        "timestamps": [item.get("timestamp", "") for item in group],
                        "response_previews": [
                            item.get("response_preview", "") for item in group
                        ],
                    },
                    suggested_owner_skill="fhs-issue-implement",
                    dedup_key=key,
                ),
            )
    return out


def detect_h_no_traffic(
    events: list[dict[str, Any]],
    *,
    days_back: int,
) -> list[IssueCandidate]:
    """Synthetic critical: zero events at all in the audit window."""
    if events:
        return []
    return [
        IssueCandidate(
            rule_id="H0",
            severity="critical",
            title=f"No audit events in last {days_back} day(s) — verify bot reachability",
            summary=(
                f"The audit log returned zero events for the last {days_back} day(s). "
                "Either the bot received no traffic OR audit-log writes are broken "
                "OR the container app replica is down."
            ),
            evidence={"days_back": days_back, "event_count": 0},
            suggested_owner_skill="fhs-debug",
            dedup_key=_hash_key("H0", str(days_back)),
        ),
    ]


def run_all_heuristics(
    events: list[dict[str, Any]],
    *,
    days_back: int,
) -> list[IssueCandidate]:
    """Run every detector and return the deduplicated, severity-ordered list."""
    detectors = (
        detect_h_no_traffic(events, days_back=days_back),
        detect_h1_negative_feedback(events),
        detect_h2_frustration_retry(events),
        detect_h3_zero_citation_factual(events),
        detect_h4_slow_response(events),
        detect_h5_errors(events),
        detect_h6_repeated_queries(events),
    )

    seen: set[str] = set()
    deduped: list[IssueCandidate] = []
    for batch in detectors:
        for candidate in batch:
            if candidate.dedup_key in seen:
                continue
            seen.add(candidate.dedup_key)
            deduped.append(candidate)

    severity_order = {"critical": 0, "warning": 1, "info": 2}
    deduped.sort(key=lambda candidate: (severity_order[candidate.severity], candidate.rule_id))
    return deduped


@dataclass(frozen=True)
class HeuristicSummary:
    """Aggregate counts across a candidate list, for triage blocks and emails."""

    total: int
    critical: int
    warning: int
    info: int
    by_rule: dict[str, int] = field(default_factory=dict)


def summarize(candidates: list[IssueCandidate]) -> HeuristicSummary:
    """Build a HeuristicSummary from a candidate list."""
    by_rule: dict[str, int] = defaultdict(int)
    counts = {"critical": 0, "warning": 0, "info": 0}
    for candidate in candidates:
        counts[candidate.severity] += 1
        by_rule[candidate.rule_id] += 1
    return HeuristicSummary(
        total=len(candidates),
        critical=counts["critical"],
        warning=counts["warning"],
        info=counts["info"],
        by_rule=dict(by_rule),
    )


__all__ = [
    "HeuristicSummary",
    "IssueCandidate",
    "Severity",
    "detect_h1_negative_feedback",
    "detect_h2_frustration_retry",
    "detect_h3_zero_citation_factual",
    "detect_h4_slow_response",
    "detect_h5_errors",
    "detect_h6_repeated_queries",
    "detect_h_no_traffic",
    "run_all_heuristics",
    "summarize",
]


# Suppress unused-import-style lint for a typing-only re-export.
_ = (datetime, timezone)
