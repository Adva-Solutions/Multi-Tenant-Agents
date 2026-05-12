from __future__ import annotations

from src.agent.history import _sanitize_raw_messages_for_anthropic


def test_history_sanitizer_drops_leading_orphan_tool_result() -> None:
    raw_messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_orphan",
                    "content": "Logged source.",
                }
            ],
        },
        {"role": "user", "content": [{"type": "text", "text": "try again"}]},
    ]

    sanitized = _sanitize_raw_messages_for_anthropic(raw_messages)

    assert sanitized == [{"role": "user", "content": [{"type": "text", "text": "try again"}]}]


def test_history_sanitizer_keeps_matching_tool_use_and_result() -> None:
    raw_messages = [
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_ok",
                    "name": "add_source",
                    "input": {"filename": "source.docx"},
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_ok",
                    "content": "Logged source.",
                }
            ],
        },
    ]

    assert _sanitize_raw_messages_for_anthropic(raw_messages) == raw_messages


def test_history_sanitizer_removes_only_orphan_tool_result_block_from_mixed_message() -> None:
    raw_messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Please continue."},
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_orphan",
                    "content": "Logged source.",
                },
            ],
        }
    ]

    sanitized = _sanitize_raw_messages_for_anthropic(raw_messages)

    assert sanitized == [{"role": "user", "content": [{"type": "text", "text": "Please continue."}]}]
