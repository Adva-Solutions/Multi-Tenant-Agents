"""Cosmos DB manifest CRUD — source of truth for episode ingestion state."""

from __future__ import annotations

from datetime import datetime

import structlog

from src.common.azure_clients import get_manifest_container
from src.common.models import CorpusEpisodeMetadata, CorpusMetadata, IngestionStatus, ManifestEntry
from src.discovery.title_date import effective_title_date

logger = structlog.get_logger()


async def get_entry(source_id: str) -> ManifestEntry | None:
    """Retrieve a manifest entry by source_id."""
    container = await get_manifest_container()
    try:
        item = await container.read_item(item=source_id, partition_key=source_id)
        return ManifestEntry(**item)
    except Exception:
        return None


async def upsert_entry(entry: ManifestEntry) -> None:
    """Create or update a manifest entry."""
    entry.updated_at = datetime.utcnow()
    container = await get_manifest_container()
    await container.upsert_item(entry.model_dump(mode="json"))
    logger.info("manifest_upserted", source_id=entry.id, status=entry.ingestion_status)


async def update_status(
    source_id: str,
    status: IngestionStatus,
    chunk_count: int | None = None,
    error_details: str | None = None,
) -> None:
    """Update the processing status of a manifest entry."""
    entry = await get_entry(source_id)
    if not entry:
        logger.error("manifest_entry_not_found", source_id=source_id)
        return

    entry.ingestion_status = status
    entry.updated_at = datetime.utcnow()

    if status == IngestionStatus.COMPLETED:
        entry.processing_completed_at = datetime.utcnow()
        if chunk_count is not None:
            entry.chunk_count = chunk_count
        entry.error_details = None
    elif status == IngestionStatus.FAILED:
        entry.error_details = error_details
    elif status in (IngestionStatus.EXTRACTING_AUDIO, IngestionStatus.TRANSCRIBING):
        if not entry.processing_started_at:
            entry.processing_started_at = datetime.utcnow()

    await upsert_entry(entry)


async def list_entries(
    status: IngestionStatus | None = None,
    page: int = 1,
    page_size: int = 50,
) -> list[ManifestEntry]:
    """List manifest entries with optional status filter."""
    container = await get_manifest_container()

    conditions = []
    params = []
    if status:
        conditions.append("c.ingestion_status = @status")
        params.append({"name": "@status", "value": status.value})

    where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    query = f"SELECT * FROM c{where_clause} ORDER BY c.updated_at DESC OFFSET @offset LIMIT @limit"
    params.extend([
        {"name": "@offset", "value": (page - 1) * page_size},
        {"name": "@limit", "value": page_size},
    ])

    items = container.query_items(query=query, parameters=params)
    entries = []
    async for item in items:
        entries.append(ManifestEntry(**item))
    return entries


async def get_completed_corpus_metadata() -> CorpusMetadata:
    """Aggregate metadata for episodes currently marked completed."""
    container = await get_manifest_container()
    items = container.query_items(
        query=(
            "SELECT c.youtube_id, c.episode_title, c.upload_date, c.episode_title_date FROM c "
            "WHERE c.ingestion_status = @status"
        ),
        parameters=[{"name": "@status", "value": IngestionStatus.COMPLETED.value}],
    )

    total_episodes = 0
    earliest_upload_date: str | None = None
    latest_upload_date: str | None = None
    latest_episode_youtube_id: str | None = None
    latest_episode_title: str | None = None
    episodes_with_title_date = 0
    earliest_title_date: str | None = None
    latest_title_date: str | None = None
    latest_episode_title_by_title_date: str | None = None
    recent_episodes: list[CorpusEpisodeMetadata] = []
    latest_episode_sort_date: str | None = None

    async for item in items:
        total_episodes += 1
        youtube_id = str(item.get("youtube_id", "")).strip()
        title = str(item.get("episode_title", "")).strip()
        stored_title_date = item.get("episode_title_date")
        if isinstance(stored_title_date, str):
            stored_title_date = stored_title_date.strip() or None
        else:
            stored_title_date = None

        upload_date = str(item.get("upload_date", "")).strip()
        if _is_valid_upload_date(upload_date):
            if earliest_upload_date is None or upload_date < earliest_upload_date:
                earliest_upload_date = upload_date

            if latest_upload_date is None or upload_date > latest_upload_date:
                latest_upload_date = upload_date

        parsed_title_date = effective_title_date(stored_title_date, title)
        if parsed_title_date and _is_valid_upload_date(parsed_title_date):
            episodes_with_title_date += 1
            if earliest_title_date is None or parsed_title_date < earliest_title_date:
                earliest_title_date = parsed_title_date
            if latest_title_date is None or parsed_title_date > latest_title_date:
                latest_title_date = parsed_title_date
                latest_episode_title_by_title_date = title or None

        sort_date = upload_date if _is_valid_upload_date(upload_date) else parsed_title_date
        if sort_date and _is_valid_upload_date(sort_date):
            if latest_episode_sort_date is None or sort_date > latest_episode_sort_date:
                latest_episode_sort_date = sort_date
                latest_episode_youtube_id = youtube_id or None
                latest_episode_title = title or None

            if youtube_id:
                recent_episodes.append(
                    CorpusEpisodeMetadata(
                        youtube_id=youtube_id,
                        title=title,
                        upload_date=upload_date or None,
                        title_date=parsed_title_date,
                    )
                )

    return CorpusMetadata(
        total_episodes=total_episodes,
        earliest_upload_date=earliest_upload_date,
        latest_upload_date=latest_upload_date,
        latest_episode_youtube_id=latest_episode_youtube_id,
        latest_episode_title=latest_episode_title,
        episodes_with_title_date=episodes_with_title_date,
        earliest_title_date=earliest_title_date,
        latest_title_date=latest_title_date,
        latest_episode_title_by_title_date=latest_episode_title_by_title_date,
        recent_episodes=sorted(
            recent_episodes,
            key=lambda episode: episode.upload_date or episode.title_date or "",
            reverse=True,
        )[:5],
    )


def _is_valid_upload_date(value: str) -> bool:
    """Return True for expected yt-dlp upload dates (YYYYMMDD)."""
    return len(value) == 8 and value.isdigit()
