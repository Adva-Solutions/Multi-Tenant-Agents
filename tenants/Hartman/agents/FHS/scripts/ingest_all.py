"""Batch ingest FHS episodes from SharePoint (or GCS fallback)."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Fix Windows cp1252 encoding for episode titles with non-ASCII characters
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv
load_dotenv(override=True)

import structlog

from src.common.azure_clients import close_azure_clients
from src.common.logging import setup_logging
from src.ingestion.pipeline import ingest_episode
from src.ingestion.sharepoint_episode_source import load_sharepoint_episodes

setup_logging()
logger = structlog.get_logger()

MAX_CONCURRENT = 1  # Sequential — Voxtral rate limits


async def main() -> None:
    try:
        force = "--force" in sys.argv
        limit = None
        for arg in sys.argv[1:]:
            if arg.isdigit():
                limit = int(arg)

        print("Listing episodes from SharePoint...")
        load_result = await load_sharepoint_episodes()
        episodes = load_result.episodes
        print(f"Found {load_result.metadata_file_count} metadata files in SharePoint")

        for filename in load_result.failed_files:
            print(f"  SKIP {filename}: failed to download or parse metadata")

        if not episodes:
            print("No episodes found. Upload metadata with scripts/upload_to_sharepoint.py first.")
            return

        if limit:
            episodes = episodes[:limit]

        print(f"Will ingest {len(episodes)} episodes" + (" (force)" if force else ""))
        print()

        completed = 0
        failed = 0
        skipped = 0
        total_chunks = 0
        t0 = time.time()

        for i, episode in enumerate(episodes, 1):
            try:
                chunk_count = await ingest_episode(episode, force=force)
                if chunk_count == 0:
                    skipped += 1
                    status = "SKIP"
                else:
                    completed += 1
                    total_chunks += chunk_count
                    status = "OK  "

                elapsed = time.time() - t0
                print(
                    f"  [{i}/{len(episodes)}] {status} "
                    f"{episode.title[:55]:55s} "
                    f"{chunk_count:>3} chunks  ({elapsed/60:.1f}m)"
                )
            except Exception as e:
                failed += 1
                elapsed = time.time() - t0
                print(f"  [{i}/{len(episodes)}] FAIL {episode.title[:55]:55s} {str(e)[:60]}")

        elapsed = time.time() - t0
        print(f"\n{'=' * 60}")
        print(f"Batch ingestion complete in {elapsed / 60:.1f} minutes")
        print(f"  Completed: {completed}")
        print(f"  Skipped:   {skipped}")
        print(f"  Failed:    {failed}")
        print(f"  Total chunks: {total_chunks}")
    finally:
        await close_azure_clients()


if __name__ == "__main__":
    asyncio.run(main())
