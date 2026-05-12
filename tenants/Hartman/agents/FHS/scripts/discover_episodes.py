"""Discover and list all For Heaven's Sake episodes from GCS metadata."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv(override=True)

from src.common.logging import setup_logging
from src.discovery.episode_filter import filter_fhs_episodes
from src.discovery.gcs_reader import list_all_episodes

setup_logging()


def main() -> None:
    all_episodes = list_all_episodes()
    fhs_episodes = filter_fhs_episodes(all_episodes)

    print(f"\n{'=' * 80}")
    print(f"For Heaven's Sake Episodes: {len(fhs_episodes)}")
    print(f"{'=' * 80}\n")

    total_duration = 0
    for i, ep in enumerate(fhs_episodes, 1):
        total_duration += ep.duration
        date_str = f"{ep.upload_date[:4]}-{ep.upload_date[4:6]}-{ep.upload_date[6:]}" if len(ep.upload_date) == 8 else ep.upload_date
        print(f"  {i:3d}. [{date_str}] {ep.title[:65]:65s} {ep.duration_string:>8s}  {ep.youtube_id}")

    hours = total_duration / 3600
    print(f"\n  Total: {len(fhs_episodes)} episodes, {hours:.1f} hours")
    print(f"  Average episode: {total_duration / max(len(fhs_episodes), 1) / 60:.0f} minutes")


if __name__ == "__main__":
    main()
