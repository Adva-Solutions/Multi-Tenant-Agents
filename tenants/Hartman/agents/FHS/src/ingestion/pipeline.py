"""Episode ingestion pipeline — orchestrates the full processing flow.

SharePoint M4A → Voxtral transcription (diarization)
             → Claude enrichment (speaker names + topic grouping)
             → podcast chunking → embedding → indexing

Falls back to GCS MP4 → ffmpeg if SharePoint audio not available.
"""

from __future__ import annotations

import os
import tempfile

import structlog

from src.common.config import settings
from src.common.models import (
    Episode,
    IngestionStatus,
    ManifestEntry,
    SearchDocument,
)
from src.common.sharepoint_client import download_file as sp_download, file_exists as sp_exists
from src.discovery.title_date import parse_episode_title_date
from src.ingestion.chunking import chunk_podcast_transcript
from src.ingestion.embedder import embed_batch
from src.ingestion.enricher import enrich_transcript
from src.ingestion.indexer import delete_episode_chunks, upsert_chunks
from src.ingestion.manifest import get_entry, update_status, upsert_entry
from src.ingestion.transcriber import transcribe_audio_file

logger = structlog.get_logger()


async def ingest_episode(episode: Episode, force: bool = False) -> int:
    """Run the full ingestion pipeline for a single episode.

    Pipeline:
    1. Download MP4 from GCS, extract audio with ffmpeg
    2. Transcribe with Voxtral (speaker diarization built-in)
    3. Enrich with Claude (speaker name mapping + topic grouping)
    4. Chunk transcript at semantic/speaker boundaries
    5. Embed chunks with Azure OpenAI
    6. Index into Azure AI Search

    Args:
        episode: Parsed episode metadata.
        force: If True, re-process even if already completed.

    Returns:
        Number of chunks created.
    """
    source_id = f"fhs_{episode.youtube_id}"
    logger.info("pipeline_started", source_id=source_id, title=episode.title)

    # Check if already processed
    existing = await get_entry(source_id)
    if existing and existing.ingestion_status == IngestionStatus.COMPLETED and not force:
        logger.info("pipeline_skipped_already_complete", source_id=source_id)
        return existing.chunk_count

    # Create or update manifest entry
    title_date = parse_episode_title_date(episode.title) or ""
    manifest = ManifestEntry(
        id=source_id,
        youtube_id=episode.youtube_id,
        episode_title=episode.title,
        upload_date=episode.upload_date,
        episode_title_date=title_date,
        duration_seconds=episode.duration,
        gcs_uri=episode.gcs_uri or f"gs://hartman-rag-sources/video-sources/{episode.youtube_id}.mp4",
        ingestion_status=IngestionStatus.PENDING,
    )
    await upsert_entry(manifest)

    try:
        # If re-processing, delete old chunks first
        if existing and existing.chunk_count > 0:
            await delete_episode_chunks(source_id)

        # Stage 1: Get audio (SharePoint M4A preferred, GCS MP4 + ffmpeg fallback)
        await update_status(source_id, IngestionStatus.EXTRACTING_AUDIO)
        with tempfile.TemporaryDirectory() as tmpdir:
            m4a_name = f"{episode.youtube_id}.m4a"

            if settings.sharepoint_drive_id and await sp_exists(m4a_name):
                # SharePoint path: download pre-extracted M4A
                audio_path = os.path.join(tmpdir, m4a_name)
                logger.info("pipeline_downloading_from_sharepoint", source_id=source_id)
                await sp_download(m4a_name, audio_path)
            else:
                # GCS fallback: download MP4 and extract audio with ffmpeg
                from src.discovery.gcs_reader import download_video_to_path

                mp4_path = os.path.join(tmpdir, f"{episode.youtube_id}.mp4")
                audio_path = os.path.join(tmpdir, f"{episode.youtube_id}.wav")

                logger.info("pipeline_downloading_from_gcs", source_id=source_id)
                download_video_to_path(episode.youtube_id, mp4_path)

                logger.info("pipeline_extracting_audio", source_id=source_id)
                import subprocess
                result = subprocess.run(
                    ["ffmpeg", "-i", mp4_path, "-vn", "-acodec", "pcm_s16le",
                     "-ar", "16000", "-ac", "1", "-y", audio_path],
                    capture_output=True, text=True, timeout=600,
                )
                if result.returncode != 0:
                    raise RuntimeError(f"ffmpeg failed: {result.stderr[:500]}")

            audio_size_mb = os.path.getsize(audio_path) / 1_048_576
            logger.info("pipeline_audio_ready", source_id=source_id, size_mb=round(audio_size_mb, 1))

            # Stage 2: Transcribe with Voxtral (synchronous — has built-in diarization)
            await update_status(source_id, IngestionStatus.TRANSCRIBING)
            segments = transcribe_audio_file(audio_path, episode.youtube_id)

        if not segments:
            logger.warning("pipeline_no_segments", source_id=source_id)
            await update_status(source_id, IngestionStatus.FAILED, error_details="No transcript segments")
            return 0

        # Stage 3: Enrich with Claude (speaker identification + topic grouping)
        await update_status(source_id, IngestionStatus.IDENTIFYING_SPEAKERS)
        segments, speaker_mapping, topics_per_group = await enrich_transcript(
            segments=segments,
            episode_title=episode.title,
            episode_description=episode.description,
        )

        # Save speaker mapping in manifest
        entry = await get_entry(source_id)
        if entry:
            entry.speaker_mapping = speaker_mapping
            await upsert_entry(entry)

        # Stage 4: Chunk transcript at semantic/speaker boundaries
        await update_status(source_id, IngestionStatus.CHUNKING)
        chunks = chunk_podcast_transcript(segments)

        if not chunks:
            logger.warning("pipeline_no_chunks", source_id=source_id)
            await update_status(source_id, IngestionStatus.FAILED, error_details="No chunks created")
            return 0

        logger.info("pipeline_chunks_created", source_id=source_id, chunk_count=len(chunks))

        # Stage 5: Embed
        await update_status(source_id, IngestionStatus.EMBEDDING)
        chunk_texts = [c.content for c in chunks]
        embeddings = await embed_batch(chunk_texts)

        # Stage 6: Build search documents and index
        youtube_url = episode.webpage_url or f"https://www.youtube.com/watch?v={episode.youtube_id}"
        search_docs = []
        for chunk, embedding in zip(chunks, embeddings):
            doc_id = f"fhs_{episode.youtube_id}_chunk_{chunk.chunk_index:04d}"
            search_docs.append(SearchDocument(
                id=doc_id,
                source_id=source_id,
                episode_title=episode.title,
                youtube_id=episode.youtube_id,
                youtube_url=youtube_url,
                episode_description=episode.description[:500],
                upload_date=episode.upload_date,
                duration_seconds=episode.duration,
                content=chunk.content,
                content_vector=embedding,
                chunk_index=chunk.chunk_index,
                start_time_seconds=chunk.start_time_seconds,
                end_time_seconds=chunk.end_time_seconds,
                speaker=chunk.speaker,
                speakers_in_chunk=chunk.speakers_in_chunk,
                hosts=speaker_mapping.hosts,
                guests=speaker_mapping.guests,
                thumbnail_url=episode.thumbnail_url,
            ))

        await upsert_chunks(search_docs)

        # Mark as completed
        await update_status(source_id, IngestionStatus.COMPLETED, chunk_count=len(search_docs))
        logger.info("pipeline_complete", source_id=source_id, chunk_count=len(search_docs))
        return len(search_docs)

    except Exception as e:
        logger.exception("pipeline_failed", source_id=source_id)
        await update_status(source_id, IngestionStatus.FAILED, error_details=str(e)[:500])
        raise
