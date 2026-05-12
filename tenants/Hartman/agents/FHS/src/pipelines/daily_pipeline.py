"""FHS daily operations pipeline — non-interactive entry point.

Designed to run unattended from an Azure Container Apps Job (or any other
cron). Reuses the same `build_report` / render / save / send_report_email
code as the interactive `scripts/daily_audit_report.py` so the artifacts are
identical, then layers automation on top:

1. Apply the H1\u2013H6 + H0 heuristics.
2. Open / re-comment GitHub issues for critical findings (with dedup).
3. Splice a row into `reports/REGISTRY.md`.
4. Commit the report files + REGISTRY in a single atomic commit.
5. Email a summary to the operator using the existing Graph send path.

All mutating actions are gated by env vars: `GITHUB_AUTO_ISSUES`,
`GITHUB_TOKEN`, `PIPELINE_EMAIL_TO`, `PIPELINE_DRY_RUN`. With nothing set,
the pipeline simply generates report files locally and exits 0.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(override=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.daily_audit_report import (  # noqa: E402  (import after sys.path edit)
    build_report,
    render_markdown_report,
    render_text_report,
    report_stem,
    save_report_files,
    send_report_email,
)
from src.common.azure_clients import close_azure_clients  # noqa: E402
from src.pipelines.config import PipelineConfig, load_config_from_env  # noqa: E402
from src.pipelines.github_client import (  # noqa: E402
    GitHubClient,
    GitHubIssueRef,
)
from src.pipelines.heuristics import (  # noqa: E402
    HeuristicSummary,
    IssueCandidate,
    run_all_heuristics,
    summarize,
)
from src.pipelines.registry_writer import (  # noqa: E402
    OpenIssueRow,
    ReportRow,
    append_open_issue_row,
    append_report_row,
)

logger = logging.getLogger("fhs.pipelines.daily")


def _build_report_args(config: PipelineConfig) -> argparse.Namespace:
    """Construct an argparse.Namespace shaped exactly like daily_audit_report's."""
    return argparse.Namespace(
        days_back=config.days_back,
        tenant_id=None,
        user_id=None,
        user_name=None,
        conversation_id=None,
        limit=500,
        json=False,
        output_dir=config.output_dir,
        email_to=[],
        email_from=None,
    )


def _events_for_heuristics(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Reconstruct the event list the heuristics need from the report dict.

    `build_report` already aggregated the raw events. We use the slice that
    appears in `daily_summary.top_queries` plus the focus user's feedback +
    conversation messages. For unattended runs that's enough signal for the
    H1\u2013H6 detectors; deeper history is fetched directly from the audit log
    when the operator drills into a specific issue.
    """
    events: list[dict[str, Any]] = []
    for query in report.get("daily_summary", {}).get("top_queries", []) or []:
        events.append(
            {
                "event_type": "query",
                "timestamp": query.get("timestamp", ""),
                "query": query.get("query", ""),
                "conversation_id": query.get("conversation_id", ""),
                "duration_ms": int(query.get("duration_ms") or 0),
                "citations_count": int(query.get("citations_count") or 0),
                "tenant_id": "",
                "user_id": "",
                "response_preview": "",
            },
        )
    focus = report.get("focus", {}) or {}
    focus_tenant = str(focus.get("tenant_id") or "")
    focus_user = str(focus.get("user_id") or "")
    for feedback in focus.get("feedback", []) or []:
        events.append(
            {
                "event_type": "feedback",
                "timestamp": feedback.get("timestamp", ""),
                "feedback_value": feedback.get("feedback_value", ""),
                "feedback_note": feedback.get("feedback_note", ""),
                "conversation_id": feedback.get("conversation_id", ""),
                "tenant_id": feedback.get("tenant_id", focus_tenant),
                "user_id": feedback.get("user_id", focus_user),
                "user_name": feedback.get("user_name", focus.get("user_name", "")),
            },
        )
    return events


def _render_issue_body(candidate: IssueCandidate, *, report_link: str, dedup_marker: str) -> str:
    """Build the GitHub issue body from the templates/issue-body.md skeleton."""
    evidence_lines = [f"- **{key}**: {value}" for key, value in candidate.evidence.items()]
    evidence_block = "\n".join(evidence_lines) if evidence_lines else "- (no evidence captured)"
    return (
        f"## Symptom\n\n{candidate.summary}\n\n"
        f"## Audit evidence\n\n{evidence_block}\n\n"
        "## Affected users / tenants\n\n"
        f"See evidence above. Tenant: `{candidate.evidence.get('tenant_id', '') or 'n/a'}`. "
        f"User: `{candidate.evidence.get('user_id', '') or 'n/a'}`.\n\n"
        "## Suggested fix\n\n"
        f"Hand to the `{candidate.suggested_owner_skill}` skill. Heuristic that fired: "
        f"`{candidate.rule_id}` (see "
        "`.claude/skills/fhs-daily-ops/references/issue-heuristics.md`).\n\n"
        "## Linked report\n\n"
        f"- Report: `{report_link}`\n"
        f"- REGISTRY row date: `{datetime.now(UTC).strftime('%Y-%m-%d')}`\n\n"
        "---\n\n"
        f"_Auto-detected by `src.pipelines.daily_pipeline`._\n\n"
        f"{dedup_marker}\n"
    )


def _render_recurrence_comment(
    candidate: IssueCandidate,
    *,
    report_link: str,
) -> str:
    """Build a comment body posted on existing issues when a candidate re-fires."""
    timestamp = candidate.evidence.get("timestamp", "") or datetime.now(UTC).isoformat()
    return (
        f"Re-occurred on `{timestamp}` (rule `{candidate.rule_id}`).\n\n"
        f"Linked report: `{report_link}`."
    )


async def _sync_github_issues(
    candidates: list[IssueCandidate],
    *,
    config: PipelineConfig,
    report_link: str,
) -> dict[str, GitHubIssueRef]:
    """Open or re-comment GitHub issues for critical candidates.

    Returns a map from each candidate's dedup_key to the resulting
    GitHubIssueRef (newly created OR pre-existing). Non-critical candidates
    are intentionally not auto-opened; the operator can promote them via
    the interactive `fhs-daily-ops` skill.
    """
    critical = [candidate for candidate in candidates if candidate.severity == "critical"]
    if not critical or not config.has_github or not config.github_auto_issues:
        return {}

    results: dict[str, GitHubIssueRef] = {}
    async with GitHubClient(
        token=config.github_token,
        repo=config.github_repo,
        branch=config.github_branch,
    ) as github:
        existing = await github.list_open_audit_issues()
        existing_by_key = {ref.dedup_key: ref for ref in existing if ref.dedup_key}

        for candidate in critical:
            existing_ref = existing_by_key.get(candidate.dedup_key)
            if existing_ref:
                logger.info(
                    "github_issue_reoccurrence dedup_key=%s number=%s",
                    candidate.dedup_key,
                    existing_ref.number,
                )
                if not config.dry_run:
                    await github.comment_on_issue(
                        number=existing_ref.number,
                        body=_render_recurrence_comment(candidate, report_link=report_link),
                    )
                results[candidate.dedup_key] = existing_ref
                continue

            if config.dry_run:
                logger.info(
                    "github_issue_create_dry_run dedup_key=%s title=%s",
                    candidate.dedup_key,
                    candidate.title,
                )
                continue

            body = _render_issue_body(
                candidate,
                report_link=report_link,
                dedup_marker=f"<!-- fhs-pipeline-dedup-key: {candidate.dedup_key} -->",
            )
            new_ref = await github.create_issue(title=candidate.title, body=body)
            logger.info(
                "github_issue_created dedup_key=%s number=%s",
                candidate.dedup_key,
                new_ref.number,
            )
            results[candidate.dedup_key] = new_ref

    return results


def _build_report_row(
    *,
    report: dict[str, Any],
    saved: dict[str, str],
    summary: HeuristicSummary,
    issues_by_key: dict[str, GitHubIssueRef],
    candidates: list[IssueCandidate],
    config: PipelineConfig,
) -> ReportRow:
    """Render the one Reports-table row that this pipeline run will append."""
    md_path = Path(saved["markdown"]).name
    focus = report.get("focus", {}) or {}
    tenant = focus.get("tenant_id") or "all"
    if summary.total == 0:
        issues_text = "none"
        status = "closed"
    else:
        opened = [
            f"#{issues_by_key[c.dedup_key].number}"
            for c in candidates
            if c.dedup_key in issues_by_key
        ]
        critical_titles = [c.title for c in candidates if c.severity == "critical"][:2]
        joined_titles = "; ".join(critical_titles) or "see report"
        issues_text = (
            f"{summary.critical} critical, {summary.warning} warning, {summary.info} info "
            f"({joined_titles})"
        )
        status = "open"
        if opened:
            issues_text = f"{issues_text} \u2014 GH " + ", ".join(opened)
    return ReportRow(
        date=datetime.now(UTC).strftime("%Y-%m-%d"),
        report_link_label=md_path,
        report_link_target=md_path,
        days_back=config.days_back,
        tenant=str(tenant),
        issues_found=issues_text,
        gh_issues=", ".join(
            f"#{issues_by_key[c.dedup_key].number}"
            for c in candidates
            if c.dedup_key in issues_by_key
        )
        or "-",
        status=status,
    )


def _augmented_email_markdown(
    base_markdown: str,
    *,
    summary: HeuristicSummary,
    candidates: list[IssueCandidate],
    issues_by_key: dict[str, GitHubIssueRef],
) -> str:
    """Prepend a pipeline-summary block to the standard markdown report."""
    if summary.total == 0:
        intro = "Pipeline triage: no actionable issues detected.\n\n"
        return intro + base_markdown

    lines = [
        "Pipeline triage:",
        f"- Total: {summary.total}",
        f"- Critical: {summary.critical}",
        f"- Warning: {summary.warning}",
        f"- Info: {summary.info}",
        "",
        "Top findings:",
    ]
    for candidate in candidates[:10]:
        gh = issues_by_key.get(candidate.dedup_key)
        gh_suffix = f" \u2192 GH #{gh.number} ({gh.url})" if gh else ""
        lines.append(f"- {candidate.to_summary_line()}{gh_suffix}")
    lines.append("")
    return "\n".join(lines) + "\n" + base_markdown


def _build_email_subject(
    report: dict[str, Any],
    summary: HeuristicSummary,
) -> str:
    """Build the pipeline email subject (distinct from the manual report subject)."""
    focus = report.get("focus", {}) or {}
    tenant = focus.get("tenant_id") or "all-tenants"
    if summary.total == 0:
        return f"FHS daily pipeline | {tenant} | clean"
    return (
        f"FHS daily pipeline | {tenant} | "
        f"{summary.critical} critical / {summary.warning} warn / {summary.info} info"
    )


async def _commit_to_github(
    *,
    config: PipelineConfig,
    saved: dict[str, str],
    registry_text: str,
    summary: HeuristicSummary,
) -> str | None:
    """Commit report files + the updated REGISTRY.md in one atomic commit."""
    if not config.has_github or config.dry_run:
        return None

    files: dict[str, bytes] = {}
    for kind in ("json", "markdown", "text"):
        path = Path(saved[kind])
        files[f"reports/{path.name}"] = path.read_bytes()
    files["reports/REGISTRY.md"] = registry_text.encode("utf-8")

    message = (
        f"audit: daily report {datetime.now(UTC).strftime('%Y-%m-%d')} "
        f"({summary.critical} critical, {summary.warning} warn, {summary.info} info)"
    )
    async with GitHubClient(
        token=config.github_token,
        repo=config.github_repo,
        branch=config.github_branch,
    ) as github:
        return await github.commit_files(files, message=message)


async def _read_registry_md(config: PipelineConfig) -> str:
    """Load the current REGISTRY.md from local disk first, then GitHub.

    Local takes precedence so dev/dry-run cycles work without touching the
    network. In the deployed Container Apps Job there is no persistent local
    `reports/REGISTRY.md`, so we fall back to fetching it from GitHub.
    """
    local_path = Path(config.output_dir) / "REGISTRY.md"
    if local_path.exists():
        return local_path.read_text(encoding="utf-8")
    if config.has_github:
        async with GitHubClient(
            token=config.github_token,
            repo=config.github_repo,
            branch=config.github_branch,
        ) as github:
            content = await github.get_file_text("reports/REGISTRY.md")
            if content is not None:
                return content
    raise FileNotFoundError(
        "Could not find reports/REGISTRY.md locally or on GitHub. "
        "Seed it first via the fhs-registry skill."
    )


async def _run() -> int:
    """Top-level orchestrator. Returns the process exit code."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("azure").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    config = load_config_from_env()
    logger.info(
        "pipeline_start days_back=%s output_dir=%s github=%s auto_issues=%s email=%s dry_run=%s",
        config.days_back,
        config.output_dir,
        config.has_github,
        config.github_auto_issues,
        config.has_email,
        config.dry_run,
    )

    args = _build_report_args(config)
    report = await build_report(args)
    text = render_text_report(report)
    markdown = render_markdown_report(report)
    saved = save_report_files(
        report,
        output_dir=config.output_dir,
        text_report=text,
        markdown_report=markdown,
    )
    logger.info("report_saved stem=%s files=%s", report_stem(report), list(saved.keys()))

    events = _events_for_heuristics(report)
    candidates = run_all_heuristics(events, days_back=config.days_back)
    summary = summarize(candidates)
    logger.info(
        "heuristics_done total=%s critical=%s warning=%s info=%s",
        summary.total,
        summary.critical,
        summary.warning,
        summary.info,
    )

    md_path = Path(saved["markdown"]).name
    issues_by_key = await _sync_github_issues(
        candidates,
        config=config,
        report_link=f"reports/{md_path}",
    )

    registry_text = await _read_registry_md(config)
    report_row = _build_report_row(
        report=report,
        saved=saved,
        summary=summary,
        issues_by_key=issues_by_key,
        candidates=candidates,
        config=config,
    )
    registry_text = append_report_row(registry_text, report_row)

    for candidate in candidates:
        if candidate.severity != "critical":
            continue
        ref = issues_by_key.get(candidate.dedup_key)
        if ref is None:
            continue
        registry_text = append_open_issue_row(
            registry_text,
            OpenIssueRow(
                opened=datetime.now(UTC).strftime("%Y-%m-%d"),
                title=candidate.title,
                gh_url=ref.url,
                gh_number=ref.number,
                linked_report=f"reports/{md_path}",
                status="open",
            ),
        )

    local_registry = Path(config.output_dir) / "REGISTRY.md"
    if not config.dry_run:
        local_registry.parent.mkdir(parents=True, exist_ok=True)
        local_registry.write_text(registry_text, encoding="utf-8")

    commit_sha = await _commit_to_github(
        config=config,
        saved=saved,
        registry_text=registry_text,
        summary=summary,
    )
    if commit_sha:
        logger.info("github_commit sha=%s", commit_sha)

    if config.has_email and not config.dry_run:
        email_markdown = _augmented_email_markdown(
            markdown,
            summary=summary,
            candidates=candidates,
            issues_by_key=issues_by_key,
        )
        await send_report_email(
            report={**report, "_pipeline_subject": _build_email_subject(report, summary)},
            sender=config.email_from,
            recipients=config.email_to,
            markdown_report=email_markdown,
            saved_paths=saved,
        )
        logger.info(
            "email_sent from=%s to=%s",
            config.email_from,
            ",".join(config.email_to),
        )

    logger.info(
        "pipeline_done critical=%s opened=%s commit=%s",
        summary.critical,
        len(issues_by_key),
        commit_sha or "-",
    )
    return 0


async def _main() -> int:
    """Run the orchestrator with guaranteed Azure client cleanup."""
    try:
        return await _run()
    finally:
        with contextlib.suppress(Exception):
            await close_azure_clients()


def main() -> None:
    """Sync entry point for `python -m src.pipelines.daily_pipeline`."""
    exit_code = asyncio.run(_main())
    sys.exit(exit_code)


if __name__ == "__main__":
    main()


__all__ = ["main"]


# Keep dotted-name JSON imports happy (unused at runtime but referenced by
# external tooling that introspects the module surface).
_ = json
