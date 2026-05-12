"""Environment-driven configuration for the FHS daily operations pipeline."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool) -> bool:
    """Parse a boolean env var (truthy: 1/true/yes/on, case-insensitive)."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    """Parse an int env var, falling back to default on missing/invalid input."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_list(name: str) -> list[str]:
    """Parse a comma-separated env var into a list of trimmed non-empty strings."""
    raw = os.environ.get(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class PipelineConfig:
    """All knobs the daily pipeline reads from environment variables.

    Designed so the same Azure Container Apps Job image can be re-used across
    different schedules / tenants by overriding env vars at job-revision level.
    """

    days_back: int
    output_dir: str
    dry_run: bool

    github_token: str
    github_repo: str
    github_branch: str
    github_auto_issues: bool

    email_from: str
    email_to: list[str]

    @property
    def has_github(self) -> bool:
        """True when both a token and a repo slug are present."""
        return bool(self.github_token) and bool(self.github_repo)

    @property
    def has_email(self) -> bool:
        """True when both a sender and at least one recipient are present."""
        return bool(self.email_from) and bool(self.email_to)


def load_config_from_env() -> PipelineConfig:
    """Build a PipelineConfig from process env vars (dotenv already loaded)."""
    return PipelineConfig(
        days_back=_env_int("PIPELINE_DAYS_BACK", 1),
        output_dir=os.environ.get("PIPELINE_OUTPUT_DIR", "reports"),
        dry_run=_env_bool("PIPELINE_DRY_RUN", False),
        github_token=os.environ.get("GITHUB_TOKEN", "").strip(),
        github_repo=os.environ.get("GITHUB_REPO", "").strip(),
        github_branch=os.environ.get("GITHUB_BRANCH", "main").strip() or "main",
        github_auto_issues=_env_bool("GITHUB_AUTO_ISSUES", True),
        email_from=os.environ.get("PIPELINE_EMAIL_FROM", "").strip(),
        email_to=_env_list("PIPELINE_EMAIL_TO"),
    )
