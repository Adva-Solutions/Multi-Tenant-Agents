"""Ingest a single FHS episode by YouTube ID."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv(override=True)

from src.common.azure_clients import close_azure_clients
from src.common.logging import setup_logging
from src.discovery.gcs_reader import read_metadata
from src.common.config import settings
from src.ingestion.pipeline import ingest_episode

setup_logging()


async def main() -> None:
    try:
        if len(sys.argv) < 2:
            print("Usage: python scripts/ingest_episode.py <youtube-id> [--force]")
            print("Example: python scripts/ingest_episode.py VXhANUGgUKE")
            sys.exit(1)

        youtube_id = sys.argv[1]
        force = "--force" in sys.argv

        # Read metadata from GCS
        blob_name = f"{settings.gcs_video_prefix}{youtube_id}.info.json"
        print(f"Reading metadata for {youtube_id}...")

        try:
            episode = read_metadata(blob_name)
        except Exception as e:
            print(f"Failed to read metadata: {e}")
            sys.exit(1)

        print(f"Episode: {episode.title}")
        print(f"Duration: {episode.duration_string}")
        print(f"Upload date: {episode.upload_date}")
        print()

        chunk_count = await ingest_episode(episode, force=force)
        print(f"\nDone! Created {chunk_count} chunks for '{episode.title}'")
    finally:
        await close_azure_clients()


if __name__ == "__main__":
    asyncio.run(main())
