"""Download FHS podcast episodes from YouTube to fhs_downloads/.

Uses bgutil POT provider (Docker on port 4416) + Firefox cookies + Node.js runtime.
Start the POT server first:
  docker run --name bgutil-provider -d --init -p 4416:4416 brainicism/bgutil-ytdlp-pot-provider
"""

from __future__ import annotations

import sys
from src.discovery.youtube_downloader import (
    DEFAULT_DOWNLOADS_DIR,
    download_pending_episodes,
    list_pending_playlist_entries,
)


def main() -> None:
    out_dir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DOWNLOADS_DIR
    print(f"Fetching playlist...")
    entries, private_entries, pending_entries = list_pending_playlist_entries(out_dir)
    print(f"Playlist has {len(entries)} episodes")
    print(
        f"Already downloaded: {len(entries) - len(private_entries) - len(pending_entries)}"
        f"  |  Private: {len(private_entries)}"
        f"  |  Pending: {len(pending_entries)}"
    )
    print()
    summary = download_pending_episodes(out_dir)
    print(f"\nDone in {summary.elapsed_seconds/60:.1f} min — {summary.downloaded} downloaded, {summary.failed} failed")


if __name__ == "__main__":
    main()
