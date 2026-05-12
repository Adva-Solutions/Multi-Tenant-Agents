"""Verify connectivity to all required Azure and GCS services."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv(override=True)

from src.common.config import settings


async def main() -> None:
    results: list[tuple[str, bool, str]] = []

    # 1. GCS
    try:
        from google.cloud import storage as gcs
        client = gcs.Client()
        bucket = client.bucket(settings.gcs_bucket_name)
        blobs = list(bucket.list_blobs(prefix=settings.gcs_video_prefix, max_results=1))
        results.append(("GCS Bucket", True, f"Found {len(blobs)} file(s)"))
    except Exception as e:
        results.append(("GCS Bucket", False, str(e)[:80]))

    # 2. Azure AI Search
    try:
        from src.common.azure_clients import get_search_index_client
        client = get_search_index_client()
        async with client:
            indexes = []
            async for idx in client.list_indexes():
                indexes.append(idx.name)
        results.append(("Azure AI Search", True, f"Indexes: {', '.join(indexes[:5])}"))
    except Exception as e:
        results.append(("Azure AI Search", False, str(e)[:80]))

    # 3. Azure OpenAI (embeddings)
    try:
        from src.ingestion.embedder import embed
        vec = await embed("test")
        results.append(("Azure OpenAI Embeddings", True, f"Vector dim: {len(vec)}"))
    except Exception as e:
        results.append(("Azure OpenAI Embeddings", False, str(e)[:80]))

    # 4. Azure Cosmos DB
    try:
        from src.common.azure_clients import get_manifest_container
        container = await get_manifest_container()
        results.append(("Azure Cosmos DB", True, f"Container: {settings.cosmos_manifest_container}"))
    except Exception as e:
        results.append(("Azure Cosmos DB", False, str(e)[:80]))

    # 5. Azure Blob Storage
    try:
        from src.common.azure_clients import get_blob_service_client
        client = get_blob_service_client()
        async with client:
            props = await client.get_service_properties()
        results.append(("Azure Blob Storage", True, "Connected"))
    except Exception as e:
        results.append(("Azure Blob Storage", False, str(e)[:80]))

    # 6. Azure AI Speech
    try:
        import httpx
        from azure.identity import DefaultAzureCredential
        credential = DefaultAzureCredential()
        token = credential.get_token("https://cognitiveservices.azure.com/.default")
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"{settings.speech_endpoint}/speechtotext/v3.2/transcriptions",
                headers={"Authorization": f"Bearer {token.token}"},
                params={"top": 1},
            )
        results.append(("Azure AI Speech", True, f"HTTP {resp.status_code}"))
    except Exception as e:
        results.append(("Azure AI Speech", False, str(e)[:80]))

    # 7. Claude / Anthropic API
    try:
        import os
        api_key = os.getenv("ANTHROPIC_API_KEY", "")
        if api_key:
            import httpx
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={"model": settings.claude_sonnet_model, "max_tokens": 10, "messages": [{"role": "user", "content": "hi"}]},
                    timeout=15.0,
                )
            results.append(("Claude API", True, f"HTTP {resp.status_code}"))
        else:
            results.append(("Claude API", False, "ANTHROPIC_API_KEY not set"))
    except Exception as e:
        results.append(("Claude API", False, str(e)[:80]))

    # 8. ffmpeg
    try:
        import subprocess
        result = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=5)
        version_line = result.stdout.split("\n")[0] if result.stdout else "unknown"
        results.append(("ffmpeg", True, version_line[:60]))
    except Exception as e:
        results.append(("ffmpeg", False, str(e)[:80]))

    # Print results
    print(f"\n{'Service':<25} {'Status':<8} {'Details'}")
    print("─" * 80)
    for name, ok, detail in results:
        status = "OK" if ok else "FAIL"
        print(f"  {name:<23} {status:<8} {detail}")

    all_ok = all(ok for _, ok, _ in results)
    print(f"\n{'All services OK!' if all_ok else 'Some services failed — check configuration.'}")
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    asyncio.run(main())
