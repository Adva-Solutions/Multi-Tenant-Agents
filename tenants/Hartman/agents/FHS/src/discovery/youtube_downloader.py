"""Download FHS episodes from the configured YouTube playlist."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import yt_dlp

PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLAdhHNOLk91c42OcormAnyOaAF2BxS7DQ"
DEFAULT_DOWNLOADS_DIR = "fhs_downloads"


@dataclass(slots=True)
class DownloadSummary:
    """Counts captured while downloading playlist episodes locally."""

    playlist_count: int
    private_count: int
    pending_count: int
    downloaded: int
    failed: int
    elapsed_seconds: float


def build_opts(out_dir: str) -> dict:
    """Build yt-dlp options for the FHS playlist."""
    return {
        "format": "bestvideo[height<=720]+bestaudio/best[height<=720]/best",
        "outtmpl": os.path.join(out_dir, "%(id)s.%(ext)s"),
        "merge_output_format": "mp4",
        "keepvideo": True,
        "writeinfojson": True,
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "m4a", "preferredquality": "192"},
        ],
        "extractor_args": {
            "youtube": {"player_client": ["mweb", "android_vr"]},
            "youtubepot-bgutilhttp": {"base_url": ["http://127.0.0.1:4416"]},
        },
        "cookiesfrombrowser": ("firefox",),
        "js_runtimes": {"node": {}},
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
    }


def already_downloaded(yt_id: str, out_dir: str) -> bool:
    """Return True when both the audio and metadata are already present."""
    return (
        os.path.exists(os.path.join(out_dir, f"{yt_id}.m4a"))
        and os.path.exists(os.path.join(out_dir, f"{yt_id}.info.json"))
    )


def is_private_video(entry: dict) -> bool:
    """Skip private playlist entries that yt-dlp cannot download."""
    return entry.get("title") == "[Private video]"


def list_pending_playlist_entries(out_dir: str = DEFAULT_DOWNLOADS_DIR) -> tuple[list[dict], list[dict], list[dict]]:
    """Return all playlist entries plus the private and pending subsets."""
    os.makedirs(out_dir, exist_ok=True)
    opts = build_opts(out_dir)
    flat_opts = {**opts, "extract_flat": True, "quiet": True}

    with yt_dlp.YoutubeDL(flat_opts) as ydl:
        playlist = ydl.extract_info(PLAYLIST_URL, download=False)

    entries = playlist.get("entries", []) or []
    private_entries = [entry for entry in entries if entry and is_private_video(entry)]
    pending_entries = [
        entry
        for entry in entries
        if entry and not is_private_video(entry) and not already_downloaded(entry["id"], out_dir)
    ]
    return entries, private_entries, pending_entries


def download_pending_episodes(out_dir: str = DEFAULT_DOWNLOADS_DIR) -> DownloadSummary:
    """Download every playlist episode that is not already present locally."""
    os.makedirs(out_dir, exist_ok=True)
    entries, private_entries, pending_entries = list_pending_playlist_entries(out_dir)
    opts = build_opts(out_dir)

    downloaded = 0
    failed = 0
    started_at = time.time()

    for index, entry in enumerate(pending_entries, 1):
        yt_id = entry["id"]
        title = entry.get("title", yt_id)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={yt_id}", download=True)

            if info and already_downloaded(yt_id, out_dir):
                downloaded += 1
                elapsed = time.time() - started_at
                size = os.path.getsize(os.path.join(out_dir, f"{yt_id}.m4a")) / 1_048_576
                print(f"  [{index}/{len(pending_entries)}] OK   {title[:60]:60s} {size:5.1f} MB  ({elapsed/60:.1f}m)")
            else:
                failed += 1
                print(f"  [{index}/{len(pending_entries)}] FAIL {title[:60]:60s} (no output)")
        except Exception as exc:
            failed += 1
            print(f"  [{index}/{len(pending_entries)}] FAIL {title[:60]:60s} {str(exc)[:60]}")

    return DownloadSummary(
        playlist_count=len(entries),
        private_count=len(private_entries),
        pending_count=len(pending_entries),
        downloaded=downloaded,
        failed=failed,
        elapsed_seconds=time.time() - started_at,
    )
