from __future__ import annotations

from src.common.models import Episode, IngestionStatus, ManifestEntry
from src.ingestion.latest_episode import (
    select_latest_unprocessed_episode,
    select_latest_unprocessed_episodes,
)


def _episode(youtube_id: str, upload_date: str) -> Episode:
    return Episode(
        youtube_id=youtube_id,
        title=f"Episode {youtube_id}",
        upload_date=upload_date,
    )


def _manifest(youtube_id: str, status: IngestionStatus) -> ManifestEntry:
    return ManifestEntry(
        id=f"fhs_{youtube_id}",
        youtube_id=youtube_id,
        episode_title=f"Episode {youtube_id}",
        upload_date="20240101",
        ingestion_status=status,
    )


async def test_select_latest_unprocessed_episode_skips_completed_newest() -> None:
    episodes = [
        _episode("older", "20240101"),
        _episode("newest", "20240301"),
        _episode("middle", "20240201"),
    ]
    manifests = {
        "fhs_newest": _manifest("newest", IngestionStatus.COMPLETED),
        "fhs_middle": _manifest("middle", IngestionStatus.PENDING),
    }

    async def get_entry(source_id: str) -> ManifestEntry | None:
        return manifests.get(source_id)

    selected = await select_latest_unprocessed_episode(episodes, get_entry=get_entry)

    assert selected is not None
    assert selected.youtube_id == "middle"


async def test_select_latest_unprocessed_episode_force_returns_completed_newest() -> None:
    episodes = [
        _episode("middle", "20240201"),
        _episode("newest", "20240301"),
    ]
    manifests = {
        "fhs_newest": _manifest("newest", IngestionStatus.COMPLETED),
    }

    async def get_entry(source_id: str) -> ManifestEntry | None:
        return manifests.get(source_id)

    selected = await select_latest_unprocessed_episode(episodes, get_entry=get_entry, force=True)

    assert selected is not None
    assert selected.youtube_id == "newest"


async def test_select_latest_unprocessed_episode_returns_none_when_all_completed() -> None:
    episodes = [
        _episode("older", "20240101"),
        _episode("newest", "20240301"),
    ]
    manifests = {
        "fhs_older": _manifest("older", IngestionStatus.COMPLETED),
        "fhs_newest": _manifest("newest", IngestionStatus.COMPLETED),
    }

    async def get_entry(source_id: str) -> ManifestEntry | None:
        return manifests.get(source_id)

    selected = await select_latest_unprocessed_episode(episodes, get_entry=get_entry)

    assert selected is None


async def test_select_latest_unprocessed_episode_returns_none_for_empty_input() -> None:
    async def get_entry(source_id: str) -> ManifestEntry | None:
        return None

    selected = await select_latest_unprocessed_episode([], get_entry=get_entry)

    assert selected is None


async def test_select_latest_unprocessed_episodes_returns_all_newest_pending_episodes() -> None:
    episodes = [
        _episode("older-complete", "20240101"),
        _episode("newest-pending", "20240302"),
        _episode("middle-pending", "20240301"),
        _episode("older-pending", "20240201"),
    ]
    manifests = {
        "fhs_older-complete": _manifest("older-complete", IngestionStatus.COMPLETED),
        "fhs_newest-pending": _manifest("newest-pending", IngestionStatus.PENDING),
        "fhs_middle-pending": _manifest("middle-pending", IngestionStatus.FAILED),
    }

    async def get_entry(source_id: str) -> ManifestEntry | None:
        return manifests.get(source_id)

    selected = await select_latest_unprocessed_episodes(episodes, get_entry=get_entry)

    assert [episode.youtube_id for episode in selected] == [
        "newest-pending",
        "middle-pending",
        "older-pending",
    ]


async def test_select_latest_unprocessed_episodes_force_returns_all_episodes() -> None:
    episodes = [
        _episode("older", "20240101"),
        _episode("newest", "20240301"),
    ]

    async def get_entry(source_id: str) -> ManifestEntry | None:
        return _manifest(source_id.removeprefix("fhs_"), IngestionStatus.COMPLETED)

    selected = await select_latest_unprocessed_episodes(episodes, get_entry=get_entry, force=True)

    assert [episode.youtube_id for episode in selected] == ["newest", "older"]
