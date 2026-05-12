"""Tests for `src.pipelines.registry_writer`.

Locks the append-only invariant from `.claude/skills/fhs-registry/SKILL.md`:
- existing rows must be byte-identical after a write
- the closed table must be untouched
- the header sections must be preserved
- new rows land in the right table, in the right place
"""

from __future__ import annotations

import textwrap

from src.pipelines.registry_writer import (
    OpenIssueRow,
    ReportRow,
    append_open_issue_row,
    append_report_row,
    append_ui_qa_row,
)


def _seed_registry() -> str:
    """A minimal but realistic REGISTRY.md matching the live seed format."""
    return textwrap.dedent(
        """\
        # FHS Ops Registry

        Single index for daily audit reports, live UI QA runs, and open issues.

        ## Reports

        | Date | Report file | Days back | Tenant | Issues found | GH issues | Status |
        |------|-------------|-----------|--------|--------------|-----------|--------|
        | 2026-04-21 | [old.md](old.md) | 7 | all | none | - | closed |

        ## UI QA runs

        | Date | Image tag | Manifest | Prompts run | Result | Notes |
        |------|-----------|----------|-------------|--------|-------|
        | 2026-04-21 | v31 | 2.0.13 | 3/3 | pass | seeded |

        ## Open issues

        _None currently open._

        ## Closed issues

        | Closed date | Title | GH | Linked report | Verified by UI QA |
        |-------------|-------|----|---------------|-------------------|
        | 2026-04-21 | Old fix | - | reports/old.md | yes |

        ## Status legend

        - `open` \u2014 discovered, not yet started
        """,
    )


class TestAppendReportRow:
    def test_inserts_after_last_existing_report_row(self) -> None:
        row = ReportRow(
            date="2026-04-22",
            report_link_label="new.md",
            report_link_target="new.md",
            days_back=1,
            tenant="all",
            issues_found="1 critical",
            gh_issues="#5",
            status="open",
        )
        result = append_report_row(_seed_registry(), row)
        lines = [line for line in result.splitlines() if line.startswith("| 2026-")]
        assert lines[0].startswith("| 2026-04-21 | [old.md]"), "old reports row preserved"
        assert any(line.startswith("| 2026-04-22 | [new.md]") for line in lines)

    def test_does_not_touch_closed_section(self) -> None:
        row = ReportRow(
            date="2026-04-22",
            report_link_label="new.md",
            report_link_target="new.md",
            days_back=1,
            tenant="all",
            issues_found="none",
            gh_issues="-",
            status="closed",
        )
        before = _seed_registry()
        result = append_report_row(before, row)
        assert "| 2026-04-21 | Old fix | - | reports/old.md | yes |" in result

    def test_preserves_status_legend_header(self) -> None:
        row = ReportRow(
            date="2026-04-22",
            report_link_label="new.md",
            report_link_target="new.md",
            days_back=1,
            tenant="all",
            issues_found="none",
            gh_issues="-",
            status="closed",
        )
        result = append_report_row(_seed_registry(), row)
        assert "## Status legend" in result


class TestAppendUiQaRow:
    def test_inserts_into_ui_qa_table(self) -> None:
        result = append_ui_qa_row(
            _seed_registry(),
            date="2026-04-22",
            image_tag="v32",
            manifest="2.0.13",
            prompts_run="3/3",
            result="pass",
            notes="post-pipeline run",
        )
        assert "| 2026-04-22 | v32 | 2.0.13 | 3/3 | pass | post-pipeline run |" in result
        assert "| 2026-04-21 | v31 | 2.0.13 | 3/3 | pass | seeded |" in result


class TestAppendOpenIssueRow:
    def test_drops_placeholder_and_creates_table(self) -> None:
        row = OpenIssueRow(
            opened="2026-04-22",
            title="bug X",
            gh_url="https://github.com/owner/name/issues/9",
            gh_number=9,
            linked_report="reports/new.md",
            status="open",
        )
        result = append_open_issue_row(_seed_registry(), row)
        assert "_None currently open._" not in result
        assert "| Opened | Title | GH | Linked report | Status |" in result
        assert "| 2026-04-22 | bug X | [#9](https://github.com/owner/name/issues/9) |" in result

    def test_appends_to_existing_open_table(self) -> None:
        seed = _seed_registry().replace(
            "_None currently open._",
            "| Opened | Title | GH | Linked report | Status |\n"
            "|--------|-------|----|---------------|--------|\n"
            "| 2026-04-20 | first | - | reports/x.md | open |",
        )
        row = OpenIssueRow(
            opened="2026-04-22",
            title="second",
            gh_url="",
            gh_number=10,
            linked_report="reports/y.md",
            status="open",
        )
        result = append_open_issue_row(seed, row)
        assert "| 2026-04-20 | first | - | reports/x.md | open |" in result
        assert "| 2026-04-22 | second | - | reports/y.md | open |" in result
