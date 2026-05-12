"""Filter episodes to For Heaven's Sake podcast only."""

from __future__ import annotations

import structlog

from src.common.models import Episode

logger = structlog.get_logger()

FHS_PLAYLIST_KEYWORDS = ["for heaven's sake", "for heavens sake"]


def is_fhs_episode(episode: Episode) -> bool:
    """Check if an episode belongs to the For Heaven's Sake podcast."""
    playlist = (episode.playlist_title or "").lower()
    return any(kw in playlist for kw in FHS_PLAYLIST_KEYWORDS)


def filter_fhs_episodes(episodes: list[Episode]) -> list[Episode]:
    """Filter a list of episodes to only FHS episodes, sorted by upload date."""
    fhs = [ep for ep in episodes if is_fhs_episode(ep)]
    fhs.sort(key=lambda e: e.upload_date)
    logger.info("fhs_episodes_filtered", total_input=len(episodes), fhs_count=len(fhs))
    return fhs
