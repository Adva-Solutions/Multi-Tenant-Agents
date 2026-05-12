"""Stage locally downloaded episode files into SharePoint."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

from src.common.sharepoint_client import file_exists, upload_file


@dataclass(slots=True)
class UploadSummary:
    """Counts captured while uploading downloaded episode files."""

    uploaded: int
    skipped: int
    failed: int
    elapsed_seconds: float
    total_files: int


def collect_downloaded_episode_files(downloads_dir: str) -> tuple[list[str], list[str]]:
    """Return metadata files and audio files staged in the local download directory."""
    files = sorted(os.listdir(downloads_dir))
    m4a_files = [filename for filename in files if filename.endswith(".m4a")]
    json_files = [filename for filename in files if filename.endswith(".info.json") and not filename.startswith("PL")]
    return json_files, m4a_files


async def upload_downloaded_episodes(downloads_dir: str = "fhs_downloads") -> UploadSummary:
    """Upload local episode metadata first, then audio, into SharePoint."""
    if not os.path.isdir(downloads_dir):
        raise FileNotFoundError(f"Directory not found: {downloads_dir}")

    json_files, m4a_files = collect_downloaded_episode_files(downloads_dir)
    total_files = len(json_files) + len(m4a_files)

    uploaded = 0
    skipped = 0
    failed = 0
    started_at = time.time()

    for to_upload in (json_files, m4a_files):
        for filename in to_upload:
            local_path = os.path.join(downloads_dir, filename)
            try:
                if await file_exists(filename):
                    skipped += 1
                    continue

                await upload_file(local_path, filename)
                uploaded += 1
                elapsed = time.time() - started_at
                size_mb = os.path.getsize(local_path) / 1_048_576
                print(
                    f"  [{uploaded + skipped}/{total_files}] "
                    f"UP  {filename[:55]:55s} {size_mb:>6.1f} MB  ({elapsed/60:.1f}m)"
                )
            except Exception as exc:
                failed += 1
                print(f"  FAIL {filename[:55]:55s} {str(exc)[:80]}")

    return UploadSummary(
        uploaded=uploaded,
        skipped=skipped,
        failed=failed,
        elapsed_seconds=time.time() - started_at,
        total_files=total_files,
    )
