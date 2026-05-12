"""Web search adapters used by scholar-facing source discovery tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from src.common.config import settings

logger = structlog.get_logger()


@dataclass(frozen=True)
class WebSourceCandidate:
    """A possible scholarly source discovered through web search."""

    title: str
    url: str
    snippet: str = ""


async def search_web_sources(
    query: str,
    *,
    max_results: int | None = None,
) -> list[WebSourceCandidate]:
    """Return candidate web sources for a scholar's source-compilation query."""
    if not settings.tavily_api_key.strip():
        raise RuntimeError("Tavily web search is not configured.")

    limit = max(1, min(max_results or settings.source_web_search_max_results, 10))
    payload: dict[str, Any] = {
        "query": query,
        "max_results": limit,
        "search_depth": settings.source_web_search_depth,
        "include_answer": False,
        "include_raw_content": False,
    }
    headers = {
        "Authorization": f"Bearer {settings.tavily_api_key}",
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.post("https://api.tavily.com/search", json=payload, headers=headers)
    response.raise_for_status()
    data = response.json()

    candidates: list[WebSourceCandidate] = []
    for item in data.get("results", []):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        snippet = str(item.get("content") or item.get("snippet") or "").strip()
        if title and url:
            candidates.append(WebSourceCandidate(title=title, url=url, snippet=snippet))

    logger.info("web_source_search_completed", query=query[:120], results=len(candidates))
    return candidates
