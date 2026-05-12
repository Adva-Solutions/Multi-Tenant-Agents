"""Load staged episode metadata from the SharePoint Episodes folder."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass

import structlog

from src.common.models import Episode
from src.common.sharepoint_client import download_file, list_episodes
from src.discovery.metadata_parser import parse_metadata

logger = structlog.get_logger()


@dataclass(slots=True)
class SharePointEpisodeLoadResult:
    """Parsed SharePoint metadata plus any files that failed to load."""

    episodes: list[Episode]
    metadata_file_count: int
    failed_files: list[str]


async def load_sharepoint_episodes() -> SharePointEpisodeLoadResult:
    """Download and parse all staged episode metadata from SharePoint."""
    all_files = await list_episodes()
    json_files = [item for item in all_files if item["name"].endswith(".info.json")]

    episodes: list[Episode] = []
    failed_files: list[str] = []
    for item in json_files:
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
                tmp_path = tmp.name

            await download_file(item["name"], tmp_path)
            with open(tmp_path, encoding="utf-8") as handle:
                episodes.append(parse_metadata(handle.read()))
        except Exception:
            failed_files.append(item["name"])
            logger.warning("sharepoint_metadata_load_failed", filename=item["name"], exc_info=True)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)

    episodes.sort(key=lambda episode: episode.upload_date, reverse=True)
    return SharePointEpisodeLoadResult(
        episodes=episodes,
        metadata_file_count=len(json_files),
        failed_files=failed_files,
    )
