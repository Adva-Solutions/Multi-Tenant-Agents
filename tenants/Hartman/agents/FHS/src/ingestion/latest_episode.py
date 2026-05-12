"""Helpers for choosing the newest episodes to process."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from src.common.models import Episode, IngestionStatus, ManifestEntry
from src.ingestion.manifest import get_entry

ManifestGetter = Callable[[str], Awaitable[ManifestEntry | None]]


async def select_latest_unprocessed_episode(
    episodes: Sequence[Episode],
    *,
    get_entry: ManifestGetter = get_entry,
    force: bool = False,
) -> Episode | None:
    """Return the newest episode that is not already completed.

    Episodes are sorted by upload date descending before selection so callers can
    provide metadata in any order.
    """
    if not episodes:
        return None

    ordered_episodes = sorted(episodes, key=lambda episode: episode.upload_date, reverse=True)

    if force:
        return ordered_episodes[0]

    for episode in ordered_episodes:
        manifest_entry = await get_entry(f"fhs_{episode.youtube_id}")
        if not manifest_entry or manifest_entry.ingestion_status != IngestionStatus.COMPLETED:
            return episode

    return None


async def select_latest_unprocessed_episodes(
    episodes: Sequence[Episode],
    *,
    get_entry: ManifestGetter = get_entry,
    force: bool = False,
) -> list[Episode]:
    """Return every episode that is not already completed, newest first."""
    if not episodes:
        return []

    ordered_episodes = sorted(episodes, key=lambda episode: episode.upload_date, reverse=True)

    if force:
        return ordered_episodes

    selected: list[Episode] = []
    for episode in ordered_episodes:
        manifest_entry = await get_entry(f"fhs_{episode.youtube_id}")
        if not manifest_entry or manifest_entry.ingestion_status != IngestionStatus.COMPLETED:
            selected.append(episode)

    return selected
