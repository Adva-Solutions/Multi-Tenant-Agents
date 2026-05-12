"""Azure AI Search hybrid query execution for the FHS podcast index."""

from __future__ import annotations

import httpx
import structlog

from src.common.config import settings
from src.ingestion.embedder import embed

logger = structlog.get_logger()

_SEARCH_URL = (
    f"{settings.azure_search_endpoint.rstrip('/')}"
    f"/indexes/{settings.azure_search_index_name}/docs/search?api-version=2024-07-01"
)

SELECT_FIELDS = [
    "id", "source_id", "episode_title", "youtube_id", "youtube_url",
    "content", "chunk_index",
    "start_time_seconds", "end_time_seconds",
    "speaker", "speakers_in_chunk", "hosts", "guests",
    "upload_date", "thumbnail_url",
]


async def hybrid_search(
    query: str,
    top: int = 15,
    speaker_filter: str | None = None,
    episode_filter: str | None = None,
) -> list[dict]:
    """Execute a hybrid search (vector + keyword + semantic ranker) on the podcast index.

    Args:
        query: User's search query.
        top: Max results to return.
        speaker_filter: Optional speaker name to filter by.
        episode_filter: Optional youtube_id to filter by.

    Returns:
        List of search result dicts.
    """
    # 1. Embed the query
    query_vector = await embed(query)

    # 2. Build OData filter
    filters: list[str] = []
    if speaker_filter:
        filters.append(f"speaker eq '{speaker_filter}'")
    if episode_filter:
        filters.append(f"youtube_id eq '{episode_filter}'")
    filter_expr = " and ".join(filters) if filters else None

    # 3. Build search request
    body: dict = {
        "search": query,
        "select": ",".join(SELECT_FIELDS),
        "top": top,
        "queryType": "semantic",
        "semanticConfiguration": "fhs-semantic-config",
        "vectorQueries": [
            {
                "kind": "vector",
                "vector": query_vector,
                "fields": "content_vector",
                "k": 20,
            }
        ],
    }
    if filter_expr:
        body["filter"] = filter_expr

    # 4. Execute via direct HTTP
    api_key = settings.azure_search_admin_key
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            _SEARCH_URL,
            headers={"api-key": api_key, "Content-Type": "application/json"},
            json=body,
        )
        resp.raise_for_status()
        data = resp.json()

    search_results = data.get("value", [])

    logger.info(
        "hybrid_search_complete",
        query_length=len(query),
        result_count=len(search_results),
        filter=filter_expr,
    )

    return search_results[:top]
