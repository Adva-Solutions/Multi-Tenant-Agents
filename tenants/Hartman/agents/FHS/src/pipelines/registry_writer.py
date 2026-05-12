"""Append rows into the Reports / UI QA / Open issues tables of REGISTRY.md.

Pure string transforms. No I/O — the orchestrator is responsible for reading
the file (locally or via GitHub Contents API) and writing it back.

The append-only rules from `.claude/skills/fhs-registry/SKILL.md` are
enforced here: existing rows are never mutated, only the table sections
have new rows spliced into them.
"""

from __future__ import annotations

from dataclasses import dataclass

REPORTS_HEADER = "## Reports"
UI_QA_HEADER = "## UI QA runs"
OPEN_ISSUES_HEADER = "## Open issues"


@dataclass(frozen=True)
class ReportRow:
    """One row to append to the Reports table."""

    date: str
    report_link_label: str
    report_link_target: str
    days_back: int
    tenant: str
    issues_found: str
    gh_issues: str
    status: str

    def render(self) -> str:
        """Render as a pipe-table row matching the seeded REGISTRY.md format."""
        link = f"[{self.report_link_label}]({self.report_link_target})"
        return (
            f"| {self.date} | {link} | {self.days_back} | "
            f"{self.tenant} | {self.issues_found} | {self.gh_issues} | {self.status} |"
        )


@dataclass(frozen=True)
class OpenIssueRow:
    """One row to append to the Open issues table."""

    opened: str
    title: str
    gh_url: str
    gh_number: int
    linked_report: str
    status: str

    def render(self) -> str:
        """Render as a pipe-table row matching the Open-issues table format."""
        gh = f"[#{self.gh_number}]({self.gh_url})" if self.gh_url else "-"
        return (
            f"| {self.opened} | {self.title} | {gh} | {self.linked_report} | {self.status} |"
        )


def _split_into_sections(content: str) -> list[tuple[str, list[str]]]:
    """Split a markdown document into (header_or_empty, body_lines) sections.

    The first section's header is the empty string, holding everything before
    the first H2. Subsequent sections start with their `## ...` line.
    """
    sections: list[tuple[str, list[str]]] = []
    current_header = ""
    current_body: list[str] = []
    for line in content.splitlines():
        if line.startswith("## "):
            sections.append((current_header, current_body))
            current_header = line
            current_body = []
        else:
            current_body.append(line)
    sections.append((current_header, current_body))
    return sections


def _join_sections(sections: list[tuple[str, list[str]]]) -> str:
    """Inverse of `_split_into_sections`."""
    parts: list[str] = []
    for index, (header, body) in enumerate(sections):
        if index == 0 and not header:
            parts.append("\n".join(body))
            continue
        parts.append(header)
        if body:
            parts.append("\n".join(body))
    joined = "\n".join(part for part in parts if part != "")
    if not joined.endswith("\n"):
        joined += "\n"
    return joined


def _append_row_in_table(
    body_lines: list[str],
    new_row: str,
    *,
    placeholder_substring: str | None = None,
) -> list[str]:
    """Append `new_row` after the last existing pipe-table row in `body_lines`.

    Strategy: find the last non-empty line that begins with '|'. Insert the new
    row immediately after it. If the section contains a placeholder line (e.g.
    `_None currently open._`), drop that placeholder.

    If no table is found in the section, return body unchanged — the caller
    is responsible for providing a properly seeded REGISTRY.md.
    """
    cleaned = list(body_lines)

    if placeholder_substring:
        cleaned = [line for line in cleaned if placeholder_substring not in line]

    last_table_index = -1
    for index, line in enumerate(cleaned):
        if line.lstrip().startswith("|"):
            last_table_index = index

    if last_table_index < 0:
        cleaned.append(new_row)
        return cleaned

    cleaned.insert(last_table_index + 1, new_row)
    return cleaned


def append_report_row(content: str, row: ReportRow) -> str:
    """Return REGISTRY.md content with one new row in the Reports table."""
    sections = _split_into_sections(content)
    updated: list[tuple[str, list[str]]] = []
    appended = False
    for header, body in sections:
        if header == REPORTS_HEADER and not appended:
            updated.append((header, _append_row_in_table(body, row.render())))
            appended = True
        else:
            updated.append((header, body))
    if not appended:
        raise ValueError(f"Section '{REPORTS_HEADER}' not found in REGISTRY.md content")
    return _join_sections(updated)


def append_ui_qa_row(content: str, *, date: str, image_tag: str, manifest: str,
                     prompts_run: str, result: str, notes: str) -> str:
    """Return REGISTRY.md content with one new row in the UI QA runs table."""
    new_row = (
        f"| {date} | {image_tag} | {manifest} | {prompts_run} | {result} | {notes} |"
    )
    sections = _split_into_sections(content)
    updated: list[tuple[str, list[str]]] = []
    appended = False
    for header, body in sections:
        if header == UI_QA_HEADER and not appended:
            updated.append((header, _append_row_in_table(body, new_row)))
            appended = True
        else:
            updated.append((header, body))
    if not appended:
        raise ValueError(f"Section '{UI_QA_HEADER}' not found in REGISTRY.md content")
    return _join_sections(updated)


def append_open_issue_row(content: str, row: OpenIssueRow) -> str:
    """Return REGISTRY.md content with one new row in the Open issues table.

    Drops the `_None currently open._` placeholder if present.
    """
    sections = _split_into_sections(content)
    updated: list[tuple[str, list[str]]] = []
    appended = False
    for header, body in sections:
        if header == OPEN_ISSUES_HEADER and not appended:
            ensured = _ensure_open_issues_table(body)
            updated.append(
                (
                    header,
                    _append_row_in_table(
                        ensured,
                        row.render(),
                        placeholder_substring="_None currently open._",
                    ),
                ),
            )
            appended = True
        else:
            updated.append((header, body))
    if not appended:
        raise ValueError(f"Section '{OPEN_ISSUES_HEADER}' not found in REGISTRY.md content")
    return _join_sections(updated)


_OPEN_ISSUES_TABLE_HEADER = (
    "| Opened | Title | GH | Linked report | Status |\n"
    "|--------|-------|----|---------------|--------|"
)


def _ensure_open_issues_table(body_lines: list[str]) -> list[str]:
    """Insert the Open issues table header if the section has only the placeholder."""
    has_table = any(line.lstrip().startswith("|") for line in body_lines)
    if has_table:
        return body_lines

    cleaned: list[str] = []
    blank_seen = False
    inserted = False
    for line in body_lines:
        if not inserted and not line.strip() and blank_seen:
            for header_line in _OPEN_ISSUES_TABLE_HEADER.splitlines():
                cleaned.append(header_line)
            cleaned.append(line)
            inserted = True
            continue
        if not blank_seen and not line.strip():
            blank_seen = True
        cleaned.append(line)

    if not inserted:
        cleaned.append("")
        for header_line in _OPEN_ISSUES_TABLE_HEADER.splitlines():
            cleaned.append(header_line)

    return cleaned


__all__ = [
    "OPEN_ISSUES_HEADER",
    "OpenIssueRow",
    "REPORTS_HEADER",
    "ReportRow",
    "UI_QA_HEADER",
    "append_open_issue_row",
    "append_report_row",
    "append_ui_qa_row",
]
