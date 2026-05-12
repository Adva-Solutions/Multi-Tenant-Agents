"""Tests for Project model + Cosmos-backed project repository helpers."""

from __future__ import annotations

import pytest

from src.agent import repository as repo
from src.common.models import (
    OpenThread,
    Project,
    ProjectStage,
    SourceRef,
)


class _FakeContainer:
    def __init__(self, items: dict | None = None) -> None:
        self.items: dict[str, dict] = items or {}
        self.upserts: list[dict] = []

    async def read_item(self, item: str, partition_key: str) -> dict:
        if item not in self.items:
            from azure.cosmos.exceptions import CosmosResourceNotFoundError

            raise CosmosResourceNotFoundError(message="not found")
        return self.items[item]

    async def upsert_item(self, body: dict) -> dict:
        self.upserts.append(body)
        self.items[body["id"]] = body
        return body

    def query_items(self, query: str, parameters: list[dict]):
        sid = next((p["value"] for p in parameters if p["name"] == "@sid"), None)

        async def _gen():
            for value in self.items.values():
                if sid is None or value.get("scholar_id") == sid:
                    yield value

        return _gen()


def test_project_defaults() -> None:
    proj = Project(scholar_id="aad-1", project_id="my-project", title="My Project")
    assert proj.stage == ProjectStage.discovery
    assert proj.source_inventory == []
    assert proj.open_threads == []
    assert proj.created_at and proj.updated_at


def test_project_with_sources_and_threads() -> None:
    proj = Project(
        scholar_id="aad-1",
        project_id="kiddush-hashem",
        title="Kiddush HaShem",
        stage=ProjectStage.argument,
        thesis_draft="Civil religion vs sectarian martyrdom",
        source_inventory=[
            SourceRef(filename="ramban.pdf", role="source", status="read"),
            SourceRef(filename="leibowitz.docx", role="reference", status="pending"),
        ],
        open_threads=[OpenThread(id="t-1", note="Check Berkovits on civil religion")],
    )
    assert proj.stage == ProjectStage.argument
    assert proj.source_inventory[0].status == "read"
    assert "civil religion" in proj.open_threads[0].note.lower()


def test_slugify_project_id_handles_unicode() -> None:
    assert repo.slugify_project_id("Yom Kippur בעת העתיקה") != ""
    assert repo.slugify_project_id("") == ""
    slug = repo.slugify_project_id("My Long Title 2026!!!")
    assert slug == "my-long-title-2026"


def test_project_doc_id_format() -> None:
    assert repo.project_doc_id("aad-1", "proj-x") == "aad-1::proj-x"


@pytest.mark.asyncio
async def test_create_project_persists_and_links_profile(monkeypatch) -> None:
    proj_container = _FakeContainer()
    sch_container = _FakeContainer()

    async def _proj():
        return proj_container

    async def _sch():
        return sch_container

    monkeypatch.setattr(repo, "get_projects_container", _proj)
    monkeypatch.setattr(repo, "get_scholars_container", _sch)

    project = await repo.create_project(
        scholar_id="aad-1",
        title="A Modern Reading",
    )

    assert project.scholar_id == "aad-1"
    assert project.project_id == "a-modern-reading"
    assert project.title == "A Modern Reading"
    assert proj_container.upserts, "project doc should be persisted"
    assert sch_container.upserts, "scholar profile should be linked / created"

    profile_doc = sch_container.upserts[-1]
    assert "a-modern-reading" in profile_doc["project_ids"]
    assert profile_doc["last_active_project_id"] == "a-modern-reading"


@pytest.mark.asyncio
async def test_list_projects_filters_by_scholar(monkeypatch) -> None:
    items = {
        "aad-1::proj-a": Project(
            scholar_id="aad-1", project_id="proj-a", title="A"
        ).model_dump(mode="json"),
        "aad-1::proj-b": Project(
            scholar_id="aad-1", project_id="proj-b", title="B"
        ).model_dump(mode="json"),
        "aad-2::proj-c": Project(
            scholar_id="aad-2", project_id="proj-c", title="C"
        ).model_dump(mode="json"),
    }
    for k, v in items.items():
        v["id"] = k
    fake = _FakeContainer(items)

    async def _container():
        return fake

    monkeypatch.setattr(repo, "get_projects_container", _container)

    projects = await repo.list_projects("aad-1")
    titles = sorted(p.title for p in projects)
    assert titles == ["A", "B"]


@pytest.mark.asyncio
async def test_load_project_returns_none_when_missing(monkeypatch) -> None:
    fake = _FakeContainer()

    async def _container():
        return fake

    monkeypatch.setattr(repo, "get_projects_container", _container)

    project = await repo.load_project("aad-1", "missing")
    assert project is None
