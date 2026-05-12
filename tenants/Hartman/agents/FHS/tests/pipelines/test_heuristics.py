"""Tests for `src.pipelines.heuristics`.

Each detector is exercised with the smallest synthetic event list that
should make it fire, plus a counter-example that should NOT fire. Together
the suite locks the public contract of the H0\u2013H6 detectors against
accidental drift from `.claude/skills/fhs-daily-ops/references/issue-heuristics.md`.
"""

from __future__ import annotations

from src.pipelines.heuristics import (
    detect_h1_negative_feedback,
    detect_h2_frustration_retry,
    detect_h3_zero_citation_factual,
    detect_h4_slow_response,
    detect_h5_errors,
    detect_h6_repeated_queries,
    detect_h_no_traffic,
    run_all_heuristics,
    summarize,
)


def _query_event(**overrides: object) -> dict[str, object]:
    """Default-shape query event used across tests."""
    base: dict[str, object] = {
        "event_type": "query",
        "timestamp": "2026-04-21T10:00:00+00:00",
        "query": "what was the most recent episode?",
        "conversation_id": "conv-1",
        "tenant_id": "tenant-1",
        "user_id": "user-1",
        "user_name": "Test User",
        "duration_ms": 5_000,
        "citations_count": 2,
        "response_preview": "It was the April 15 episode.",
    }
    base.update(overrides)
    return base


class TestH0NoTraffic:
    def test_fires_on_empty_window(self) -> None:
        candidates = detect_h_no_traffic([], days_back=1)
        assert len(candidates) == 1
        assert candidates[0].rule_id == "H0"
        assert candidates[0].severity == "critical"

    def test_does_not_fire_when_events_present(self) -> None:
        candidates = detect_h_no_traffic([_query_event()], days_back=1)
        assert candidates == []


class TestH1NegativeFeedback:
    def test_fires_on_not_helpful_with_note(self) -> None:
        events = [
            _query_event(timestamp="2026-04-21T09:59:00+00:00"),
            {
                "event_type": "feedback",
                "timestamp": "2026-04-21T10:01:00+00:00",
                "feedback_value": "not_helpful",
                "feedback_note": "wrong episode title",
                "conversation_id": "conv-1",
                "tenant_id": "tenant-1",
                "user_id": "user-1",
                "user_name": "Test User",
            },
        ]
        candidates = detect_h1_negative_feedback(events)
        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate.rule_id == "H1"
        assert candidate.severity == "critical"
        assert "wrong episode title" in candidate.title
        assert candidate.evidence["preceding_query"] == "what was the most recent episode?"

    def test_skips_negative_feedback_without_note(self) -> None:
        events = [
            {
                "event_type": "feedback",
                "feedback_value": "not_helpful",
                "feedback_note": "  ",
            },
        ]
        assert detect_h1_negative_feedback(events) == []

    def test_skips_positive_feedback(self) -> None:
        events = [
            {
                "event_type": "feedback",
                "feedback_value": "helpful",
                "feedback_note": "great answer",
            },
        ]
        assert detect_h1_negative_feedback(events) == []


class TestH2FrustrationRetry:
    def test_fires_on_try_again_after_prior_query(self) -> None:
        events = [
            _query_event(timestamp="2026-04-21T10:00:00+00:00", query="what was the latest"),
            _query_event(
                timestamp="2026-04-21T10:01:00+00:00",
                query="there are more recent episodes - try again",
            ),
        ]
        candidates = detect_h2_frustration_retry(events)
        assert len(candidates) == 1
        assert candidates[0].rule_id == "H2"
        assert candidates[0].evidence["prior_query"] == "what was the latest"

    def test_does_not_fire_on_first_turn(self) -> None:
        events = [
            _query_event(query="try again"),
        ]
        assert detect_h2_frustration_retry(events) == []

    def test_does_not_fire_without_phrase(self) -> None:
        events = [
            _query_event(timestamp="2026-04-21T10:00:00+00:00", query="hi"),
            _query_event(timestamp="2026-04-21T10:01:00+00:00", query="another normal query"),
        ]
        assert detect_h2_frustration_retry(events) == []


class TestH3ZeroCitationFactual:
    def test_fires_on_factual_query_with_zero_citations(self) -> None:
        events = [_query_event(citations_count=0, query="who is the host?")]
        candidates = detect_h3_zero_citation_factual(events)
        assert len(candidates) == 1
        assert candidates[0].rule_id == "H3"
        assert candidates[0].severity == "warning"

    def test_skips_greeting(self) -> None:
        events = [_query_event(citations_count=0, query="hi")]
        assert detect_h3_zero_citation_factual(events) == []

    def test_skips_when_citations_present(self) -> None:
        events = [_query_event(citations_count=2, query="who is the host?")]
        assert detect_h3_zero_citation_factual(events) == []

    def test_skips_non_factual_statement(self) -> None:
        events = [_query_event(citations_count=0, query="thanks for the help")]
        assert detect_h3_zero_citation_factual(events) == []


class TestH4SlowResponse:
    def test_fires_above_threshold(self) -> None:
        events = [_query_event(duration_ms=30_000)]
        candidates = detect_h4_slow_response(events)
        assert len(candidates) == 1
        assert candidates[0].rule_id == "H4"
        assert candidates[0].evidence["duration_ms"] == 30_000

    def test_skips_under_threshold(self) -> None:
        events = [_query_event(duration_ms=10_000)]
        assert detect_h4_slow_response(events) == []

    def test_threshold_is_configurable(self) -> None:
        events = [_query_event(duration_ms=12_000)]
        candidates = detect_h4_slow_response(events, threshold_ms=10_000)
        assert len(candidates) == 1


class TestH5Errors:
    def test_fires_on_error_event_type(self) -> None:
        events = [
            {
                "event_type": "error",
                "timestamp": "2026-04-21T10:05:00+00:00",
                "error": "Cosmos write failed",
            },
        ]
        candidates = detect_h5_errors(events)
        assert len(candidates) == 1
        assert candidates[0].rule_id == "H5"
        assert candidates[0].severity == "critical"

    def test_fires_on_query_with_error_field(self) -> None:
        events = [_query_event(error="downstream timeout")]
        candidates = detect_h5_errors(events)
        assert len(candidates) == 1
        assert candidates[0].evidence["error"] == "downstream timeout"


class TestH6RepeatedQueries:
    def test_fires_on_3_repeats_in_one_conversation(self) -> None:
        events = [
            _query_event(timestamp="2026-04-21T10:00:00+00:00", query="how does democracy work"),
            _query_event(timestamp="2026-04-21T10:00:30+00:00", query="how does democracy work"),
            _query_event(timestamp="2026-04-21T10:01:00+00:00", query="how does democracy work"),
        ]
        candidates = detect_h6_repeated_queries(events)
        assert len(candidates) == 1
        assert candidates[0].rule_id == "H6"
        assert candidates[0].evidence["occurrences"] == 3

    def test_fires_on_2_repeats_across_conversations_within_window(self) -> None:
        events = [
            _query_event(
                timestamp="2026-04-21T10:00:00+00:00",
                conversation_id="conv-A",
                query="how does democracy work",
            ),
            _query_event(
                timestamp="2026-04-21T10:05:00+00:00",
                conversation_id="conv-B",
                query="how does democracy work",
            ),
        ]
        candidates = detect_h6_repeated_queries(events)
        assert len(candidates) == 1

    def test_skips_2_repeats_in_same_conversation(self) -> None:
        events = [
            _query_event(timestamp="2026-04-21T10:00:00+00:00", query="x?"),
            _query_event(timestamp="2026-04-21T10:01:00+00:00", query="x?"),
        ]
        assert detect_h6_repeated_queries(events) == []

    def test_skips_repeats_outside_window(self) -> None:
        events = [
            _query_event(
                timestamp="2026-04-21T10:00:00+00:00",
                conversation_id="conv-A",
                query="how does democracy work",
            ),
            _query_event(
                timestamp="2026-04-21T11:00:00+00:00",
                conversation_id="conv-B",
                query="how does democracy work",
            ),
        ]
        assert detect_h6_repeated_queries(events) == []


class TestRunAllHeuristics:
    def test_dedups_overlapping_detectors(self) -> None:
        events = [
            _query_event(timestamp="2026-04-21T10:00:00+00:00", query="what was the latest"),
            _query_event(
                timestamp="2026-04-21T10:01:00+00:00",
                query="there are more recent episodes - try again",
            ),
        ]
        candidates = run_all_heuristics(events, days_back=1)
        keys = [candidate.dedup_key for candidate in candidates]
        assert len(keys) == len(set(keys))

    def test_orders_critical_before_warning_before_info(self) -> None:
        events = [
            _query_event(duration_ms=30_000, query="who is the host?"),
            {
                "event_type": "feedback",
                "timestamp": "2026-04-21T10:01:00+00:00",
                "feedback_value": "not_helpful",
                "feedback_note": "wrong",
                "conversation_id": "conv-1",
            },
        ]
        candidates = run_all_heuristics(events, days_back=1)
        severities = [candidate.severity for candidate in candidates]
        assert severities == sorted(severities, key={"critical": 0, "warning": 1, "info": 2}.__getitem__)


class TestSummarize:
    def test_counts_by_severity_and_rule(self) -> None:
        events = [
            _query_event(duration_ms=30_000, query="who is the host?"),
            {
                "event_type": "feedback",
                "timestamp": "2026-04-21T10:01:00+00:00",
                "feedback_value": "not_helpful",
                "feedback_note": "wrong",
                "conversation_id": "conv-1",
            },
        ]
        candidates = run_all_heuristics(events, days_back=1)
        summary = summarize(candidates)
        assert summary.total == len(candidates)
        assert summary.critical >= 1
        assert summary.by_rule.get("H1") == 1
