"""Episode listing endpoint — shows indexed episodes from the manifest."""

from __future__ import annotations

from fastapi import APIRouter, Query

from src.common.models import IngestionStatus, ManifestEntry
from src.ingestion.manifest import list_entries

router = APIRouter()


@router.get("/episodes")
async def list_episodes(
    status: str | None = Query(None, description="Filter by ingestion status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> dict:
    """List indexed FHS episodes."""
    status_filter = IngestionStatus(status) if status else None
    entries = await list_entries(status=status_filter, page=page, page_size=page_size)

    return {
        "episodes": [_summarize(e) for e in entries],
        "page": page,
        "page_size": page_size,
        "count": len(entries),
    }


def _summarize(entry: ManifestEntry) -> dict:
    """Summarize a manifest entry for the API response."""
    return {
        "id": entry.id,
        "youtube_id": entry.youtube_id,
        "title": entry.episode_title,
        "upload_date": entry.upload_date,
        "episode_title_date": entry.episode_title_date,
        "duration_seconds": entry.duration_seconds,
        "status": entry.ingestion_status.value,
        "chunk_count": entry.chunk_count,
        "hosts": entry.speaker_mapping.hosts if entry.speaker_mapping else [],
        "guests": entry.speaker_mapping.guests if entry.speaker_mapping else [],
    }
