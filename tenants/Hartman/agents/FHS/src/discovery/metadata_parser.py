"""Parse yt-dlp .info.json files into Episode models."""

from __future__ import annotations

import json

from src.common.models import Episode


def parse_metadata(raw_json: str | bytes) -> Episode:
    """Parse a yt-dlp .info.json blob into an Episode model."""
    data = json.loads(raw_json) if isinstance(raw_json, (str, bytes)) else raw_json

    # Pick the best thumbnail (prefer maxresdefault)
    thumbnail_url = data.get("thumbnail", "")
    if not thumbnail_url:
        thumbnails = data.get("thumbnails", [])
        for t in reversed(thumbnails):
            if t.get("url"):
                thumbnail_url = t["url"]
                break

    return Episode(
        youtube_id=data["id"],
        title=data.get("title", ""),
        description=data.get("description", ""),
        upload_date=data.get("upload_date", ""),
        duration=data.get("duration", 0),
        duration_string=data.get("duration_string", _format_duration(data.get("duration", 0))),
        webpage_url=data.get("webpage_url", f"https://www.youtube.com/watch?v={data['id']}"),
        playlist_title=data.get("playlist_title", ""),
        playlist_id=data.get("playlist_id", ""),
        channel=data.get("channel", ""),
        tags=data.get("tags", []),
        thumbnail_url=thumbnail_url,
        gcs_uri=data.get("gcs_uri", ""),
        metadata_uri=data.get("metadata_uri", ""),
    )


def _format_duration(seconds: int) -> str:
    """Format seconds as 'H:MM:SS' or 'M:SS'."""
    if seconds <= 0:
        return "0:00"
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"
