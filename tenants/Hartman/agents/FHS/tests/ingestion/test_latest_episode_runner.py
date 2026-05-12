from __future__ import annotations

import pytest

from src.common.models import Episode
from src.discovery.youtube_downloader import DownloadSummary
from src.ingestion.latest_episode_runner import process_latest_episode
from src.ingestion.sharepoint_episode_source import SharePointEpisodeLoadResult
from src.ingestion.sharepoint_stage import UploadSummary


def _episode(youtube_id: str, upload_date: str = "20240101") -> Episode:
    return Episode(
        youtube_id=youtube_id,
        title=f"Episode {youtube_id}",
        upload_date=upload_date,
    )


def _download_summary(*, failed: int = 0) -> DownloadSummary:
    return DownloadSummary(
        playlist_count=1,
        private_count=0,
        pending_count=1,
        downloaded=1 - failed,
        failed=failed,
        elapsed_seconds=1.0,
    )


def _upload_summary(*, failed: int = 0) -> UploadSummary:
    return UploadSummary(
        uploaded=1 - failed,
        skipped=0,
        failed=failed,
        elapsed_seconds=1.0,
        total_files=1,
    )


async def test_process_latest_episode_stops_after_download_failures() -> None:
    async def upload_func(downloads_dir: str) -> UploadSummary:
        raise AssertionError("upload should not run after download failure")

    async def load_func() -> SharePointEpisodeLoadResult:
        raise AssertionError("load should not run after download failure")

    with pytest.raises(RuntimeError, match="download stage"):
        await process_latest_episode(
            downloads_dir="fhs_downloads",
            download_func=lambda downloads_dir: _download_summary(failed=1),
            upload_func=upload_func,
            load_func=load_func,
        )


async def test_process_latest_episode_stops_after_metadata_failures() -> None:
    async def upload_func(downloads_dir: str) -> UploadSummary:
        return _upload_summary()

    async def load_func() -> SharePointEpisodeLoadResult:
        return SharePointEpisodeLoadResult(
            episodes=[_episode("newest", "20240201")],
            metadata_file_count=2,
            failed_files=["broken.info.json"],
        )

    async def select_func(episodes: list[Episode], *, force: bool = False) -> Episode | None:
        return episodes[0]

    async def ingest_func(episode: Episode, *, force: bool = False) -> int:
        raise AssertionError("ingest should not run when metadata parsing fails")

    with pytest.raises(RuntimeError, match="metadata file"):
        await process_latest_episode(
            downloads_dir="fhs_downloads",
            download_func=lambda downloads_dir: _download_summary(),
            upload_func=upload_func,
            load_func=load_func,
            select_func=select_func,
            ingest_func=ingest_func,
        )


async def test_process_latest_episode_returns_selected_episode_on_dry_run() -> None:
    selected_episode = _episode("newest", "20240201")

    async def upload_func(downloads_dir: str) -> UploadSummary:
        return _upload_summary()

    async def load_func() -> SharePointEpisodeLoadResult:
        return SharePointEpisodeLoadResult(
            episodes=[selected_episode],
            metadata_file_count=1,
            failed_files=[],
        )

    async def select_func(episodes: list[Episode], *, force: bool = False) -> list[Episode]:
        return [episodes[0]]

    async def ingest_func(episode: Episode, *, force: bool = False) -> int:
        raise AssertionError("ingest should not run during dry run")

    result = await process_latest_episode(
        downloads_dir="fhs_downloads",
        dry_run=True,
        download_func=lambda downloads_dir: _download_summary(),
        upload_func=upload_func,
        load_func=load_func,
        select_func=select_func,
        ingest_func=ingest_func,
    )

    assert result.selected_episodes == [selected_episode]
    assert result.chunk_counts == []


async def test_process_latest_episode_returns_all_selected_episodes_on_dry_run() -> None:
    selected_episodes = [
        _episode("newest", "20240202"),
        _episode("middle", "20240201"),
    ]

    async def upload_func(downloads_dir: str) -> UploadSummary:
        return _upload_summary()

    async def load_func() -> SharePointEpisodeLoadResult:
        return SharePointEpisodeLoadResult(
            episodes=selected_episodes,
            metadata_file_count=2,
            failed_files=[],
        )

    async def select_func(episodes: list[Episode], *, force: bool = False) -> list[Episode]:
        return episodes

    async def ingest_func(episode: Episode, *, force: bool = False) -> int:
        raise AssertionError("ingest should not run during dry run")

    result = await process_latest_episode(
        downloads_dir="fhs_downloads",
        dry_run=True,
        download_func=lambda downloads_dir: _download_summary(),
        upload_func=upload_func,
        load_func=load_func,
        select_func=select_func,
        ingest_func=ingest_func,
    )

    assert result.selected_episodes == selected_episodes
    assert result.chunk_counts == []


async def test_process_latest_episode_ingests_all_selected_episodes() -> None:
    selected_episodes = [
        _episode("newest", "20240202"),
        _episode("middle", "20240201"),
    ]

    async def upload_func(downloads_dir: str) -> UploadSummary:
        return _upload_summary()

    async def load_func() -> SharePointEpisodeLoadResult:
        return SharePointEpisodeLoadResult(
            episodes=selected_episodes,
            metadata_file_count=2,
            failed_files=[],
        )

    async def select_func(episodes: list[Episode], *, force: bool = False) -> list[Episode]:
        return episodes

    ingested: list[str] = []

    async def ingest_func(episode: Episode, *, force: bool = False) -> int:
        ingested.append(episode.youtube_id)
        return 3 if episode.youtube_id == "newest" else 2

    result = await process_latest_episode(
        downloads_dir="fhs_downloads",
        download_func=lambda downloads_dir: _download_summary(),
        upload_func=upload_func,
        load_func=load_func,
        select_func=select_func,
        ingest_func=ingest_func,
    )

    assert ingested == ["newest", "middle"]
    assert [episode.youtube_id for episode in result.selected_episodes] == ["newest", "middle"]
    assert result.chunk_counts == [3, 2]


async def test_process_latest_episode_continues_after_episode_failure_and_notifies() -> None:
    selected_episodes = [
        _episode("fails", "20240202"),
        _episode("works", "20240201"),
    ]

    async def upload_func(downloads_dir: str) -> UploadSummary:
        return _upload_summary()

    async def load_func() -> SharePointEpisodeLoadResult:
        return SharePointEpisodeLoadResult(
            episodes=selected_episodes,
            metadata_file_count=2,
            failed_files=[],
        )

    async def select_func(episodes: list[Episode], *, force: bool = False) -> list[Episode]:
        return episodes

    async def ingest_func(episode: Episode, *, force: bool = False) -> int:
        if episode.youtube_id == "fails":
            raise RuntimeError("too large")
        return 7

    notifications: list[tuple[list[str], list[str]]] = []

    async def notify_failures_func(*, failed_results: list[object], successful_results: list[object]) -> None:
        notifications.append(
            (
                [result.episode.youtube_id for result in failed_results],
                [result.episode.youtube_id for result in successful_results],
            )
        )

    result = await process_latest_episode(
        downloads_dir="fhs_downloads",
        download_func=lambda downloads_dir: _download_summary(),
        upload_func=upload_func,
        load_func=load_func,
        select_func=select_func,
        ingest_func=ingest_func,
        notify_failures_func=notify_failures_func,
    )

    assert result.chunk_counts == [7]
    assert [(item.episode.youtube_id, item.chunk_count, item.error_details) for item in result.episode_results] == [
        ("fails", None, "too large"),
        ("works", 7, ""),
    ]
    assert notifications == [(["fails"], ["works"])]
