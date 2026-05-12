"""Extract audio from MP4 video files and upload to Azure Blob Storage.

Downloads video from GCS, extracts audio via ffmpeg (16kHz mono WAV),
and uploads the WAV to Azure Blob for batch transcription.
"""

from __future__ import annotations

import os
import subprocess
import tempfile

import structlog

from src.common.azure_clients import get_blob_service_client
from src.common.config import settings
from src.discovery.gcs_reader import download_video_to_path

logger = structlog.get_logger()


async def extract_and_upload(youtube_id: str) -> str:
    """Extract audio from a GCS video and upload WAV to Azure Blob.

    Returns the blob URL of the uploaded WAV file.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        mp4_path = os.path.join(tmpdir, f"{youtube_id}.mp4")
        wav_path = os.path.join(tmpdir, f"{youtube_id}.wav")

        # 1. Download MP4 from GCS
        logger.info("audio_downloading_video", youtube_id=youtube_id)
        download_video_to_path(youtube_id, mp4_path)

        # 2. Extract audio via ffmpeg (16kHz mono WAV — optimal for Azure Speech)
        logger.info("audio_extracting", youtube_id=youtube_id)
        cmd = [
            "ffmpeg", "-i", mp4_path,
            "-vn",  # No video
            "-acodec", "pcm_s16le",  # 16-bit PCM
            "-ar", "16000",  # 16kHz sample rate
            "-ac", "1",  # Mono
            "-y",  # Overwrite
            wav_path,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {result.stderr[:500]}")

        wav_size = os.path.getsize(wav_path)
        logger.info("audio_extracted", youtube_id=youtube_id, wav_size_mb=round(wav_size / 1_048_576, 1))

        # 3. Upload WAV to Azure Blob Storage
        blob_name = f"{youtube_id}.wav"
        blob_url = f"{settings.storage_account_url.rstrip('/')}/{settings.storage_raw_container}/{blob_name}"

        blob_service = get_blob_service_client()
        async with blob_service:
            container_client = blob_service.get_container_client(settings.storage_raw_container)
            # Ensure container exists
            try:
                await container_client.create_container()
            except Exception:
                pass  # Already exists

            blob_client = container_client.get_blob_client(blob_name)
            with open(wav_path, "rb") as f:
                await blob_client.upload_blob(f, overwrite=True)

        logger.info("audio_uploaded_to_blob", youtube_id=youtube_id, blob_url=blob_url)
        return blob_url
