"""Tests for ScholarProfile model and Cosmos-backed repository helpers."""

from __future__ import annotations

import pytest

from src.agent import repository as repo
from src.common.models import ScholarProfile


class _FakeContainer:
    """Tiny in-memory stand-in for an azure.cosmos AsyncContainer."""

    def __init__(self, items: dict | None = None) -> None:
        self.items: dict[str, dict] = items or {}
        self.upserts: list[dict] = []
        self.reads: list[tuple[str, str]] = []

    async def read_item(self, item: str, partition_key: str) -> dict:
        self.reads.append((item, partition_key))
        if item not in self.items:
            from azure.cosmos.exceptions import CosmosResourceNotFoundError

            raise CosmosResourceNotFoundError(message="not found")
        return self.items[item]

    async def upsert_item(self, body: dict) -> dict:
        self.upserts.append(body)
        self.items[body["id"]] = body
        return body


def test_scholar_profile_defaults() -> None:
    p = ScholarProfile(scholar_id="aad-1")
    assert p.scholar_id == "aad-1"
    assert p.profile_version == 1
    assert p.project_ids == []
    assert p.created_at and p.updated_at


def test_scholar_profile_roundtrip() -> None:
    p = ScholarProfile(
        scholar_id="aad-7",
        display_name="Dr. Maeir",
        preferred_language="he",
        working_languages=["he", "en"],
        scholarly_interests=["modern Jewish thought"],
        project_ids=["proj-a", "proj-b"],
        last_active_project_id="proj-a",
    )
    data = p.model_dump()
    restored = ScholarProfile(**data)
    assert restored.display_name == "Dr. Maeir"
    assert restored.last_active_project_id == "proj-a"
    assert restored.working_languages == ["he", "en"]


@pytest.mark.asyncio
async def test_get_or_create_scholar_profile_creates_when_missing(monkeypatch) -> None:
    fake = _FakeContainer()

    async def _fake_container():
        return fake

    monkeypatch.setattr(repo, "get_scholars_container", _fake_container)

    profile = await repo.get_or_create_scholar_profile(
        scholar_id="aad-new",
        display_name="New Scholar",
    )

    assert profile.scholar_id == "aad-new"
    assert profile.display_name == "New Scholar"
    assert fake.upserts, "should have written a new profile to Cosmos"
    written = fake.upserts[-1]
    assert written["scholar_id"] == "aad-new"


@pytest.mark.asyncio
async def test_load_scholar_profile_returns_existing(monkeypatch) -> None:
    existing = ScholarProfile(
        scholar_id="aad-1",
        display_name="Existing",
        project_ids=["proj-x"],
    ).model_dump()
    existing["id"] = "aad-1"
    fake = _FakeContainer({"aad-1": existing})

    async def _fake_container():
        return fake

    monkeypatch.setattr(repo, "get_scholars_container", _fake_container)

    profile = await repo.load_scholar_profile("aad-1")
    assert profile is not None
    assert profile.display_name == "Existing"
    assert profile.project_ids == ["proj-x"]


@pytest.mark.asyncio
async def test_repository_no_op_when_cosmos_disabled(monkeypatch) -> None:
    async def _none_container():
        return None

    monkeypatch.setattr(repo, "get_scholars_container", _none_container)

    profile = await repo.load_scholar_profile("aad-anything")
    assert profile is None
