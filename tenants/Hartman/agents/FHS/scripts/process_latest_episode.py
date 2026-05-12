"""Download, stage, and ingest the newest unprocessed FHS episodes."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

load_dotenv(override=True)

from src.common.azure_clients import close_azure_clients
from src.common.logging import setup_logging
from src.discovery.youtube_downloader import DEFAULT_DOWNLOADS_DIR
from src.ingestion.latest_episode_runner import process_latest_episode

setup_logging()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--downloads-dir", default=DEFAULT_DOWNLOADS_DIR, help="Directory for yt-dlp downloads")
    parser.add_argument("--force", action="store_true", help="Re-process all staged episodes even if already completed")
    parser.add_argument("--dry-run", action="store_true", help="Print the selected episodes without ingesting them")
    return parser.parse_args()


async def main() -> None:
    args = _parse_args()

    try:
        try:
            result = await process_latest_episode(
                downloads_dir=args.downloads_dir,
                force=args.force,
                dry_run=args.dry_run,
            )
        except RuntimeError as exc:
            print(str(exc))
            sys.exit(1)

        download_summary = result.download_summary
        upload_summary = result.upload_summary
        selected_episodes = result.selected_episodes

        print("Downloading pending playlist episodes...")
        print(
            f"Playlist: {download_summary.playlist_count} total"
            f" | private: {download_summary.private_count}"
            f" | pending: {download_summary.pending_count}"
            f" | downloaded: {download_summary.downloaded}"
            f" | failed: {download_summary.failed}"
        )
        print()

        print("Uploading downloaded files to SharePoint...")
        print(
            f"SharePoint staging: {upload_summary.uploaded} uploaded"
            f" | {upload_summary.skipped} skipped"
            f" | {upload_summary.failed} failed"
        )
        print()

        print("Selecting the newest staged episodes to ingest...")
        if not selected_episodes:
            print("No new unprocessed episodes found in SharePoint.")
            return

        print(f"Selected {len(selected_episodes)} episode(s):")
        for episode in selected_episodes:
            print(f"  - {episode.title} [{episode.youtube_id}] ({episode.upload_date or 'unknown'})")

        if args.dry_run:
            print("\nDry run only — skipping ingestion.")
            return

        successful_results = [item for item in result.episode_results if not item.error_details]
        failed_results = [item for item in result.episode_results if item.error_details]
        total_chunks = sum(item.chunk_count or 0 for item in successful_results)
        print()
        for item in successful_results:
            print(f"Done! Created {item.chunk_count} chunks for '{item.episode.title}'")
        if failed_results:
            print()
            print("Failed episodes:")
            for item in failed_results:
                print(f"  - {item.episode.title} [{item.episode.youtube_id}]")
                print(f"    {item.error_details}")
        print(
            f"\nProcessed {len(successful_results)} episode(s) successfully, "
            f"{len(failed_results)} failed, {total_chunks} chunks total."
        )
        if failed_results:
            if result.notification_error:
                print(f"Failure email could not be sent: {result.notification_error}")
            else:
                print("Failure summary emailed to noam@advas.ai.")
    finally:
        await close_azure_clients()


if __name__ == "__main__":
    asyncio.run(main())
