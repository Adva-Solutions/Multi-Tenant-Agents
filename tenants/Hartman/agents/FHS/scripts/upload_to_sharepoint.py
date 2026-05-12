"""Upload locally downloaded FHS episodes (M4A + metadata) to SharePoint."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv(override=True)

from src.ingestion.sharepoint_stage import collect_downloaded_episode_files, upload_downloaded_episodes


async def main() -> None:
    downloads_dir = sys.argv[1] if len(sys.argv) > 1 else "fhs_downloads"

    if not os.path.isdir(downloads_dir):
        print(f"Directory not found: {downloads_dir}")
        sys.exit(1)

    json_files, m4a_files = collect_downloaded_episode_files(downloads_dir)

    print(f"Found {len(m4a_files)} audio files, {len(json_files)} metadata files in {downloads_dir}")
    summary = await upload_downloaded_episodes(downloads_dir)
    print(
        f"\nDone in {summary.elapsed_seconds/60:.1f} min — "
        f"{summary.uploaded} uploaded, {summary.skipped} skipped, {summary.failed} failed"
    )


if __name__ == "__main__":
    asyncio.run(main())
