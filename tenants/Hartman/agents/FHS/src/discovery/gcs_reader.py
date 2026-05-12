"""Read episode metadata and video files from Google Cloud Storage."""

from __future__ import annotations

import structlog
from google.cloud import storage as gcs

from src.common.config import settings
from src.common.models import Episode
from src.discovery.metadata_parser import parse_metadata

logger = structlog.get_logger()


def list_metadata_files() -> list[str]:
    """List all .info.json files in the GCS bucket."""
    client = gcs.Client()
    bucket = client.bucket(settings.gcs_bucket_name)
    blobs = bucket.list_blobs(prefix=settings.gcs_video_prefix)

    json_paths = []
    for blob in blobs:
        if blob.name.endswith(".info.json"):
            json_paths.append(blob.name)

    logger.info("gcs_metadata_listed", count=len(json_paths))
    return json_paths


def read_metadata(blob_name: str) -> Episode:
    """Download and parse a single .info.json file from GCS."""
    client = gcs.Client()
    bucket = client.bucket(settings.gcs_bucket_name)
    blob = bucket.blob(blob_name)
    raw = blob.download_as_text(encoding="utf-8")
    return parse_metadata(raw)


def list_all_episodes() -> list[Episode]:
    """List and parse all episode metadata from GCS."""
    json_files = list_metadata_files()
    episodes: list[Episode] = []

    for blob_name in json_files:
        try:
            episode = read_metadata(blob_name)
            episodes.append(episode)
        except Exception:
            logger.exception("gcs_metadata_parse_error", blob=blob_name)

    logger.info("gcs_episodes_loaded", total=len(episodes))
    return episodes


def download_video_to_path(youtube_id: str, local_path: str) -> None:
    """Download an MP4 file from GCS to a local path."""
    client = gcs.Client()
    bucket = client.bucket(settings.gcs_bucket_name)
    blob_name = f"{settings.gcs_video_prefix}{youtube_id}.mp4"
    blob = bucket.blob(blob_name)
    blob.download_to_filename(local_path)
    logger.info("gcs_video_downloaded", youtube_id=youtube_id, path=local_path)
