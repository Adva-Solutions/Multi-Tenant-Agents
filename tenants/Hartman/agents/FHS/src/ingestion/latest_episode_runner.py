"""Orchestrate the safe latest-episodes trigger flow."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import structlog

from src.common.models import Episode, EpisodeProcessingResult
from src.discovery.youtube_downloader import DEFAULT_DOWNLOADS_DIR, DownloadSummary, download_pending_episodes
from src.ingestion.failure_notifications import send_failure_email
from src.ingestion.latest_episode import select_latest_unprocessed_episodes
from src.ingestion.pipeline import ingest_episode
from src.ingestion.sharepoint_episode_source import SharePointEpisodeLoadResult, load_sharepoint_episodes
from src.ingestion.sharepoint_stage import UploadSummary, upload_downloaded_episodes

logger = structlog.get_logger()

DownloadFunc = Callable[[str], DownloadSummary]
UploadFunc = Callable[[str], Awaitable[UploadSummary]]
LoadEpisodesFunc = Callable[[], Awaitable[SharePointEpisodeLoadResult]]
SelectEpisodeFunc = Callable[..., Awaitable[list[Episode]]]
IngestFunc = Callable[..., Awaitable[int]]
FailureNotifier = Callable[..., Awaitable[None]]


@dataclass(slots=True)
class LatestEpisodeRunResult:
    """Outcome of the latest-episodes trigger flow."""

    download_summary: DownloadSummary
    upload_summary: UploadSummary
    load_result: SharePointEpisodeLoadResult
    selected_episodes: list[Episode]
    episode_results: list[EpisodeProcessingResult]
    chunk_counts: list[int]
    notification_error: str = ""


async def process_latest_episode(
    *,
    downloads_dir: str = DEFAULT_DOWNLOADS_DIR,
    force: bool = False,
    dry_run: bool = False,
    download_func: DownloadFunc = download_pending_episodes,
    upload_func: UploadFunc = upload_downloaded_episodes,
    load_func: LoadEpisodesFunc = load_sharepoint_episodes,
    select_func: SelectEpisodeFunc | None = None,
    ingest_func: IngestFunc | None = None,
    notify_failures_func: FailureNotifier | None = send_failure_email,
) -> LatestEpisodeRunResult:
    """Run the download -> upload -> select -> ingest flow for the latest episodes."""
    if select_func is None:
        async def select_func(episodes: list[Episode], force: bool) -> list[Episode]:
            return await select_latest_unprocessed_episodes(episodes, force=force)

    if ingest_func is None:
        async def ingest_func(episode: Episode, force: bool) -> int:
            return await ingest_episode(episode, force=force)

    download_summary = download_func(downloads_dir)
    if download_summary.failed:
        raise RuntimeError(f"Aborting because the download stage reported {download_summary.failed} failure(s).")

    upload_summary = await upload_func(downloads_dir)
    if upload_summary.failed:
        raise RuntimeError(f"Aborting because the upload stage reported {upload_summary.failed} failure(s).")

    load_result = await load_func()
    if load_result.failed_files:
        failed_count = len(load_result.failed_files)
        raise RuntimeError(f"Aborting because {failed_count} metadata file(s) failed to load from SharePoint.")

    selected_episodes = await select_func(load_result.episodes, force=force)
    if not selected_episodes:
        return LatestEpisodeRunResult(
            download_summary=download_summary,
            upload_summary=upload_summary,
            load_result=load_result,
            selected_episodes=[],
            episode_results=[],
            chunk_counts=[],
        )

    if dry_run:
        return LatestEpisodeRunResult(
            download_summary=download_summary,
            upload_summary=upload_summary,
            load_result=load_result,
            selected_episodes=selected_episodes,
            episode_results=[],
            chunk_counts=[],
        )

    episode_results: list[EpisodeProcessingResult] = []
    chunk_counts: list[int] = []
    successful_results: list[EpisodeProcessingResult] = []
    failed_results: list[EpisodeProcessingResult] = []
    for episode in selected_episodes:
        try:
            chunk_count = await ingest_func(episode, force=force)
        except Exception as exc:
            result = EpisodeProcessingResult(
                episode=episode,
                chunk_count=None,
                error_details=str(exc)[:500],
            )
            failed_results.append(result)
            episode_results.append(result)
            logger.warning(
                "latest_episode_processing_failed",
                youtube_id=episode.youtube_id,
                title=episode.title,
                error=result.error_details,
            )
            continue

        result = EpisodeProcessingResult(
            episode=episode,
            chunk_count=chunk_count,
            error_details="",
        )
        successful_results.append(result)
        episode_results.append(result)
        chunk_counts.append(chunk_count)

    notification_error = ""
    if failed_results and notify_failures_func is not None:
        try:
            await notify_failures_func(
                failed_results=failed_results,
                successful_results=successful_results,
            )
        except Exception as exc:
            notification_error = str(exc)[:500]
            logger.warning("latest_episode_failure_notification_failed", error=notification_error)

    return LatestEpisodeRunResult(
        download_summary=download_summary,
        upload_summary=upload_summary,
        load_result=load_result,
        selected_episodes=selected_episodes,
        episode_results=episode_results,
        chunk_counts=chunk_counts,
        notification_error=notification_error,
    )
