"""Azure OpenAI embedding via direct HTTP (bypasses openai SDK which hangs on some Windows setups)."""

from __future__ import annotations

import os

from dotenv import load_dotenv
load_dotenv(override=True)

import httpx
import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

from src.common.config import settings

logger = structlog.get_logger()

MAX_BATCH_SIZE = 16  # Azure OpenAI limit per embedding call

_EMBED_URL = (
    f"{settings.azure_openai_endpoint.rstrip('/')}"
    f"/openai/deployments/{settings.azure_openai_embedding_deployment}"
    f"/embeddings?api-version=2024-10-21"
)


async def embed(text: str) -> list[float]:
    """Embed a single text. Returns a 3072-dim vector."""
    vectors = await embed_batch([text])
    return vectors[0]


@retry(wait=wait_exponential(min=2, max=60), stop=stop_after_attempt(3))
async def embed_batch(texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts via direct HTTP to Azure OpenAI."""
    api_key = os.getenv("AZURE_OPENAI_KEY", "")
    all_embeddings: list[list[float]] = []

    async with httpx.AsyncClient(timeout=30.0) as client:
        for i in range(0, len(texts), MAX_BATCH_SIZE):
            batch = texts[i : i + MAX_BATCH_SIZE]
            logger.debug("embedding_batch", batch_index=i, batch_size=len(batch))

            resp = await client.post(
                _EMBED_URL,
                headers={"api-key": api_key, "Content-Type": "application/json"},
                json={"input": batch},
            )
            resp.raise_for_status()
            data = resp.json()
            batch_embeddings = [item["embedding"] for item in data["data"]]
            all_embeddings.extend(batch_embeddings)

    return all_embeddings
