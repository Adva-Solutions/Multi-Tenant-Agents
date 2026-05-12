"""Citation formatter — converts search results into YouTube-linked citations."""

from __future__ import annotations

from src.common.models import Citation


def format_citation(chunk: dict) -> Citation:
    """Convert a search result dict into a Citation with YouTube deep link."""
    start = chunk.get("start_time_seconds")
    end = chunk.get("end_time_seconds")
    time_range = _format_time_range(start, end)

    # Build citation text
    title = chunk.get("episode_title", "Unknown Episode")
    citation_parts = [title]
    if time_range:
        citation_parts.append(time_range)

    # Build YouTube URL with timestamp
    youtube_id = chunk.get("youtube_id", "")
    youtube_url = chunk.get("youtube_url", f"https://www.youtube.com/watch?v={youtube_id}")
    if start is not None and youtube_id:
        youtube_url = f"https://www.youtube.com/watch?v={youtube_id}&t={int(start)}"

    return Citation(
        source_id=chunk.get("source_id", ""),
        chunk_id=chunk.get("id", ""),
        episode_title=title,
        citation_text=", ".join(citation_parts),
        time_range=time_range,
        youtube_url=youtube_url,
        speaker=chunk.get("speaker"),
        thumbnail_url=chunk.get("thumbnail_url", ""),
    )


def build_citation_map(search_results: list[dict]) -> dict[str, Citation]:
    """Build a mapping of chunk_id -> Citation from search results."""
    return {result["id"]: format_citation(result) for result in search_results}


def _format_time_range(start: float | None, end: float | None) -> str | None:
    """Format a time range as 'MM:SS-MM:SS'."""
    if start is None or end is None:
        return None
    return f"{_format_seconds(start)}-{_format_seconds(end)}"


def _format_seconds(seconds: float) -> str:
    """Format seconds as 'M:SS' or 'H:MM:SS'."""
    total = int(seconds)
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"
