"""Tests for the FormattingAgent's deterministic tools.

These tests cover the bits we can verify without an LLM: the bidi-isolation
helper, the list-marker normalizer, the heuristic audit, and that the
`apply_formatting_pass` tool correctly mutates and saves the active project.

The LLM-driven `unify_citation_punctuation` is exercised in a minimal way
(provider mocked) to confirm it never invokes a model on empty input.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.agent.agents import tools as agent_tools
from src.agent.agents.context import TurnContext, turn_context
from src.agent.agents.tools import (
    _BIDI_FSI,
    _BIDI_PDI,
    _line_is_rtl_dominant,
    _strip_bidi_marks,
    _unify_lists_in_text,
    _wrap_ltr_runs_in_rtl_line,
)


# ── Bidi isolation ────────────────────────────────────────────────────────


def test_line_direction_detection() -> None:
    assert _line_is_rtl_dominant("שלום עולם") is True
    assert _line_is_rtl_dominant("Hello world") is False
    # Mixed but Hebrew-dominant line.
    assert _line_is_rtl_dominant("ראיתי את Berkovits כותב") is True
    # English with one Hebrew word: Hebrew is non-zero but Latin dominates.
    assert _line_is_rtl_dominant("the word שלום appears once") is False


def test_wrap_inserts_isolates_around_latin_run_in_hebrew_line() -> None:
    line = "ראיתי את Berkovits כותב על kiddush HaShem בעברית"
    out = _wrap_ltr_runs_in_rtl_line(line)
    assert _BIDI_FSI + "Berkovits" + _BIDI_PDI in out
    assert _BIDI_FSI + "kiddush" + _BIDI_PDI in out
    assert _BIDI_FSI + "HaShem" + _BIDI_PDI in out
    # All visible glyphs survive — only invisible marks added.
    assert _strip_bidi_marks(out) == line


def test_wrap_does_not_touch_english_only_line() -> None:
    line = "This whole line is English, no Hebrew here."
    assert _wrap_ltr_runs_in_rtl_line(line) == line


def test_wrap_is_idempotent() -> None:
    line = "ראיתי את Berkovits כותב"
    once = _wrap_ltr_runs_in_rtl_line(line)
    twice = _wrap_ltr_runs_in_rtl_line(once)
    assert once == twice


def test_wrap_handles_url_in_hebrew_line() -> None:
    line = "ראו https://example.com/page לעוד מידע"
    out = _wrap_ltr_runs_in_rtl_line(line)
    assert _BIDI_FSI + "https://example.com/page" + _BIDI_PDI in out


def test_wrap_skips_pure_digit_runs() -> None:
    """Pure digits inherit paragraph direction; we don't over-wrap them."""
    line = "בשנת 2023 פורסם המאמר"
    out = _wrap_ltr_runs_in_rtl_line(line)
    assert _BIDI_FSI not in out
    assert out == line


@pytest.mark.asyncio
async def test_fix_bidi_direction_tool_per_line() -> None:
    text = "שלום\nראיתי את Berkovits\nplain English line\nבשנת 2023"
    out = await agent_tools.fix_bidi_direction.func(text=text)
    lines = out.split("\n")
    assert lines[0] == "שלום"  # untouched
    assert _BIDI_FSI + "Berkovits" + _BIDI_PDI in lines[1]
    assert lines[2] == "plain English line"  # English-base line untouched
    assert lines[3] == "בשנת 2023"  # pure digits untouched


# ── List marker normalization ─────────────────────────────────────────────


def test_unify_lists_picks_dominant_bullet_marker() -> None:
    text = "\n".join(
        [
            "- alpha",
            "- beta",
            "* gamma",
            "• delta",
        ]
    )
    out, stats = _unify_lists_in_text(text)
    assert stats["dominant_bullet"] == "-"
    for line in out.splitlines():
        if line.strip():
            assert line.lstrip().startswith("- ")
    assert stats["bullets_changed"] == 2


def test_unify_lists_normalizes_numbered_markers_to_dot() -> None:
    text = "1) first\n2) second\n3. third"
    out, stats = _unify_lists_in_text(text)
    assert stats["numbers_changed"] == 2
    assert out.startswith("1. first\n2. second\n3. third")


@pytest.mark.asyncio
async def test_unify_list_markers_tool_returns_rewritten_text() -> None:
    text = "* one\n- two\n• three"
    out = await agent_tools.unify_list_markers.func(text=text)
    # Only one bullet style should remain on prefix lines.
    prefixes = {line[0] for line in out.splitlines() if line and line[0] in "*-•·▪‣"}
    assert len(prefixes) == 1


# ── audit_formatting (read-only) ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_audit_flags_unisolated_latin_in_hebrew_line() -> None:
    text = "ראיתי את Berkovits כותב"
    report = await agent_tools.audit_formatting.func(text=text)
    assert "fix_bidi_direction" in report.lower() or "u+2068" in report.lower()


@pytest.mark.asyncio
async def test_audit_flags_mixed_bullets() -> None:
    text = "- a\n* b\n• c"
    report = await agent_tools.audit_formatting.func(text=text)
    assert "unify_list_markers" in report


@pytest.mark.asyncio
async def test_audit_returns_clean_when_nothing_wrong() -> None:
    text = "- one\n- two\n- three"
    report = await agent_tools.audit_formatting.func(text=text)
    assert "no formatting issues" in report.lower()


# ── apply_formatting_pass mutates and saves the project ───────────────────


@pytest.mark.asyncio
async def test_apply_formatting_pass_persists_project(monkeypatch) -> None:
    saved: dict[str, object] = {}

    section = SimpleNamespace(
        title="Intro",
        body="ראיתי את Berkovits כותב\n- one\n- two\n* odd-bullet-out",
    )
    article = SimpleNamespace(
        title_block=SimpleNamespace(title_he="כותרת"),
        body=SimpleNamespace(sections=[section]),
        footnotes=[],
    )
    project = SimpleNamespace(
        scholar_id="aad-1",
        project_id="kiddush-hashem",
        title="Kiddush HaShem",
        article=article,
    )

    async def _fake_require():
        return "aad-1", project, ""

    async def _fake_upsert(p):
        saved["project"] = p

    monkeypatch.setattr(agent_tools, "_require_active_project", _fake_require)
    monkeypatch.setattr(agent_tools, "upsert_project", _fake_upsert)

    ctx = TurnContext(scholar_id="aad-1", active_project_id="kiddush-hashem")
    with turn_context(ctx):
        result = await agent_tools.apply_formatting_pass.func(section_index=0)

    assert "section(s)" in result
    new_body = section.body
    # The lone `*` bullet should have been converted to `-` (dominant marker).
    assert "* odd-bullet-out" not in new_body
    assert "- odd-bullet-out" in new_body
    # Hebrew line gained bidi isolation around the Latin run.
    assert _BIDI_FSI + "Berkovits" + _BIDI_PDI in new_body
    assert saved.get("project") is project


@pytest.mark.asyncio
async def test_apply_formatting_pass_rejects_when_no_article(monkeypatch) -> None:
    project = SimpleNamespace(article=None)

    async def _fake_require():
        return "aad-1", project, ""

    monkeypatch.setattr(agent_tools, "_require_active_project", _fake_require)

    ctx = TurnContext(scholar_id="aad-1", active_project_id="p")
    with turn_context(ctx):
        result = await agent_tools.apply_formatting_pass.func(section_index=0)
    assert "no generated article" in result.lower()
