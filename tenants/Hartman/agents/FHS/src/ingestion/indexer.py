"""Azure AI Search upsert operations."""

from __future__ import annotations

import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

from src.common.azure_clients import get_search_client
from src.common.models import SearchDocument

logger = structlog.get_logger()

UPSERT_BATCH_SIZE = 100


@retry(wait=wait_exponential(min=1, max=30), stop=stop_after_attempt(3))
async def upsert_chunks(documents: list[SearchDocument]) -> None:
    """Batch upsert search documents into Azure AI Search."""
    client = get_search_client()

    async with client:
        for i in range(0, len(documents), UPSERT_BATCH_SIZE):
            batch = documents[i : i + UPSERT_BATCH_SIZE]
            docs_dicts = [doc.model_dump(exclude_none=True) for doc in batch]
            result = await client.upload_documents(documents=docs_dicts)
            succeeded = sum(1 for r in result if r.succeeded)
            logger.info("search_upsert_batch", batch_index=i, succeeded=succeeded, total=len(batch))


async def delete_episode_chunks(source_id: str) -> int:
    """Delete all chunks for a given episode source_id. Returns count deleted."""
    client = get_search_client()
    deleted = 0

    async with client:
        results = await client.search(
            search_text="*",
            filter=f"source_id eq '{source_id}'",
            select=["id"],
            top=1000,
        )
        doc_ids = []
        async for result in results:
            doc_ids.append({"id": result["id"]})

        if doc_ids:
            for i in range(0, len(doc_ids), UPSERT_BATCH_SIZE):
                batch = doc_ids[i : i + UPSERT_BATCH_SIZE]
                await client.delete_documents(documents=batch)
                deleted += len(batch)

    logger.info("search_chunks_deleted", source_id=source_id, count=deleted)
    return deleted
