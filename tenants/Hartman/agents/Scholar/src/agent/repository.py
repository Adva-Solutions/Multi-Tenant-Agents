"""Cosmos-backed repositories for ScholarProfile and Project documents.

These helpers are deliberately small and async-only. They are imported by
context providers and agent tools, and they degrade gracefully when Cosmos
is not configured (returning None / no-ops) so the rest of the bot keeps
working in local-dev or unit-test environments.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import structlog

from src.common.azure_clients import (
    get_projects_container,
    get_scholars_container,
)
from src.common.models import (
    Project,
    ProjectStage,
    ScholarProfile,
)

logger = structlog.get_logger()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_not_found(exc: Exception) -> bool:
    name = type(exc).__name__
    return "NotFound" in name or "404" in str(exc)


def slugify_project_id(text: str) -> str:
    """Convert a free-form title into a stable url-safe project id."""
    if not text:
        return ""
    cleaned = re.sub(r"[^\w\u0590-\u05FF\-]+", "-", text.strip(), flags=re.UNICODE)
    cleaned = re.sub(r"-+", "-", cleaned).strip("-")
    return cleaned[:80].lower() or "project"


def project_doc_id(scholar_id: str, project_id: str) -> str:
    return f"{scholar_id}::{project_id}"


# ── ScholarProfile ───────────────────────────────────────────────────────


async def load_scholar_profile(scholar_id: str) -> ScholarProfile | None:
    """Load a scholar profile by AAD ID; return None if missing or Cosmos is off."""
    if not scholar_id:
        return None
    container = await get_scholars_container()
    if container is None:
        return None
    try:
        item = await container.read_item(item=scholar_id, partition_key=scholar_id)
        return ScholarProfile(**item)
    except Exception as exc:
        if _is_not_found(exc):
            return None
        logger.warning("scholar_profile_load_failed", scholar_id=scholar_id, error=str(exc))
        return None


async def upsert_scholar_profile(profile: ScholarProfile) -> ScholarProfile:
    """Persist a scholar profile. Bumps updated_at and version metadata."""
    if not profile.scholar_id:
        raise ValueError("ScholarProfile.scholar_id is required")
    if not profile.id:
        profile.id = profile.scholar_id
    profile.updated_at = _utc_now_iso()
    container = await get_scholars_container()
    if container is None:
        return profile
    try:
        await container.upsert_item(profile.model_dump(mode="json"))
    except Exception as exc:
        logger.warning(
            "scholar_profile_save_failed",
            scholar_id=profile.scholar_id,
            error=str(exc),
        )
    return profile


async def get_or_create_scholar_profile(
    scholar_id: str,
    *,
    display_name: str = "",
    preferred_language: str = "hebrew",
) -> ScholarProfile:
    """Fetch the profile for a scholar, lazily creating one if absent."""
    existing = await load_scholar_profile(scholar_id)
    if existing is not None:
        if display_name and not existing.display_name:
            existing.display_name = display_name
            await upsert_scholar_profile(existing)
        return existing
    profile = ScholarProfile(
        id=scholar_id,
        scholar_id=scholar_id,
        display_name=display_name,
        preferred_language=preferred_language,
    )
    return await upsert_scholar_profile(profile)


# ── Project ──────────────────────────────────────────────────────────────


async def load_project(scholar_id: str, project_id: str) -> Project | None:
    """Load a project doc; return None if missing or Cosmos is off."""
    if not scholar_id or not project_id:
        return None
    container = await get_projects_container()
    if container is None:
        return None
    try:
        item = await container.read_item(
            item=project_doc_id(scholar_id, project_id),
            partition_key=scholar_id,
        )
        return Project(**item)
    except Exception as exc:
        if _is_not_found(exc):
            return None
        logger.warning(
            "project_load_failed",
            scholar_id=scholar_id,
            project_id=project_id,
            error=str(exc),
        )
        return None


async def upsert_project(project: Project) -> Project:
    """Persist a project doc, normalizing id / scholar_id and timestamps."""
    if not project.scholar_id or not project.project_id:
        raise ValueError("Project requires both scholar_id and project_id")
    project.id = project_doc_id(project.scholar_id, project.project_id)
    project.updated_at = _utc_now_iso()
    if not project.last_active_at:
        project.last_active_at = project.updated_at
    container = await get_projects_container()
    if container is None:
        return project
    try:
        await container.upsert_item(project.model_dump(mode="json"))
    except Exception as exc:
        logger.warning(
            "project_save_failed",
            scholar_id=project.scholar_id,
            project_id=project.project_id,
            error=str(exc),
        )
    return project


async def list_projects(scholar_id: str) -> list[Project]:
    """List all projects for a scholar (partition scan)."""
    if not scholar_id:
        return []
    container = await get_projects_container()
    if container is None:
        return []
    projects: list[Project] = []
    try:
        query = "SELECT * FROM c WHERE c.scholar_id = @sid"
        params = [{"name": "@sid", "value": scholar_id}]
        async for item in container.query_items(query=query, parameters=params):
            try:
                projects.append(Project(**item))
            except Exception:
                continue
    except Exception as exc:
        logger.warning("project_list_failed", scholar_id=scholar_id, error=str(exc))
    return projects


async def create_project(
    scholar_id: str,
    title: str,
    *,
    project_id: str = "",
    stage: ProjectStage = ProjectStage.discovery,
) -> Project:
    """Create a new project for a scholar and link it on the profile."""
    if not scholar_id:
        raise ValueError("scholar_id is required to create a project")
    slug = project_id or slugify_project_id(title) or "project"
    existing = await load_project(scholar_id, slug)
    if existing is not None:
        return existing
    project = Project(
        scholar_id=scholar_id,
        project_id=slug,
        title=title or slug,
        stage=stage,
    )
    project = await upsert_project(project)

    profile = await get_or_create_scholar_profile(scholar_id)
    if slug not in profile.project_ids:
        profile.project_ids.append(slug)
    profile.last_active_project_id = slug
    await upsert_scholar_profile(profile)
    return project


async def touch_project(project: Project) -> Project:
    """Update last_active_at and persist."""
    project.last_active_at = _utc_now_iso()
    return await upsert_project(project)
