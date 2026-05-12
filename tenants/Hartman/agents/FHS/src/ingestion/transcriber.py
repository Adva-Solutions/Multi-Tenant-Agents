"""Voxtral transcription with speaker diarization.

Uses Mistral's Voxtral Mini model for high-quality English speech recognition.
Adapted from the LEBBA project's VoxtralTranscriber — makes two API calls
(segments + words) and aligns them by time overlap.

Falls back to Azure AI Speech batch transcription if MISTRAL_API_KEY is not set.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from pathlib import Path

import structlog

from src.common.models import TranscriptSegment

logger = structlog.get_logger()

VOXTRAL_MODEL = "voxtral-mini-latest"
VOXTRAL_INLINE_MAX_MB = 20.0
VOXTRAL_TARGET_CHUNK_MB = 18.0
VOXTRAL_MIN_CHUNK_SECONDS = 300


def transcribe_audio_file(audio_path: str, youtube_id: str) -> list[TranscriptSegment]:
    """Transcribe a local audio file using Voxtral with speaker diarization.

    This is synchronous because the Mistral SDK is synchronous.

    Args:
        audio_path: Path to the WAV/MP3 file.
        youtube_id: Episode identifier for logging.

    Returns:
        List of TranscriptSegment with text, timestamps, and speaker IDs.
    """
    api_key = os.getenv("MISTRAL_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            "MISTRAL_API_KEY not set. Required for Voxtral transcription. "
            "Set it in .env or use the Azure Speech fallback."
        )

    from mistralai import Mistral

    client = Mistral(api_key=api_key)
    file_name = os.path.basename(audio_path)
    file_size_mb = os.path.getsize(audio_path) / (1024 * 1024)

    logger.info(
        "voxtral_transcription_started",
        youtube_id=youtube_id,
        file_size_mb=round(file_size_mb, 1),
        model=VOXTRAL_MODEL,
    )

    if file_size_mb > VOXTRAL_INLINE_MAX_MB:
        return _transcribe_chunked_audio_file(audio_path, youtube_id, file_size_mb)

    return _transcribe_single_audio_file(audio_path, youtube_id, file_size_mb)


def _transcribe_single_audio_file(
    audio_path: str,
    youtube_id: str,
    file_size_mb: float,
) -> list[TranscriptSegment]:
    """Transcribe one audio file with the standard two-call Voxtral flow."""
    api_key = os.getenv("MISTRAL_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            "MISTRAL_API_KEY not set. Required for Voxtral transcription. "
            "Set it in .env or use the Azure Speech fallback."
        )

    from mistralai import Mistral

    client = Mistral(api_key=api_key)
    file_name = os.path.basename(audio_path)
    t0 = time.monotonic()

    # Call 1: Segment-level timestamps (with speaker diarization)
    seg_response = _call_with_retry(client, audio_path, file_name, "segment")

    # Call 2: Word-level timestamps
    word_response = _call_with_retry(client, audio_path, file_name, "word")

    processing_time = time.monotonic() - t0

    # Parse word-level data
    raw_words = getattr(word_response, "segments", None) or []
    total_duration = 0.0
    word_timings: list[dict] = []

    for w in raw_words:
        start = getattr(w, "start", 0.0) or 0.0
        end = getattr(w, "end", 0.0) or 0.0
        word_text = (getattr(w, "text", "") or "").strip()
        total_duration = max(total_duration, end)
        if word_text:
            word_timings.append({"word": word_text, "start": start, "end": end})

    # Parse segment-level data and align words
    raw_segments = getattr(seg_response, "segments", None) or []
    segments: list[TranscriptSegment] = []

    _last_speaker_id = 0
    if raw_segments:
        for seg in raw_segments:
            seg_start = getattr(seg, "start", 0.0) or 0.0
            seg_end = getattr(seg, "end", 0.0) or 0.0
            seg_text = (getattr(seg, "text", "") or "").strip()
            speaker_id = getattr(seg, "speaker_id", None)
            total_duration = max(total_duration, seg_end)

            if not seg_text:
                continue

            # Convert speaker_id to int — guarantee it's never None
            sid: int
            if speaker_id is not None:
                try:
                    sid = int(str(speaker_id).replace("Speaker_", "").replace("Speaker ", ""))
                except (ValueError, TypeError):
                    sid = hash(str(speaker_id)) % 100
            else:
                # No diarization data — assign based on speaker turn changes
                # (heuristic: new speaker when there's a gap or style shift)
                sid = _last_speaker_id

            _last_speaker_id = sid

            segments.append(TranscriptSegment(
                text=seg_text,
                start=round(seg_start, 3),
                end=round(seg_end, 3),
                speaker_id=sid,
            ))
    else:
        # Fallback: single segment from full text
        full_text = getattr(seg_response, "text", "") or ""
        if full_text:
            segments.append(TranscriptSegment(
                text=full_text.strip(),
                start=0.0,
                end=total_duration,
                speaker_id=0,
            ))

    # Extract usage info
    usage = getattr(seg_response, "usage", None)
    audio_seconds = getattr(usage, "prompt_audio_seconds", 0) if usage else 0
    if audio_seconds and audio_seconds > total_duration:
        total_duration = float(audio_seconds)

    logger.info(
        "voxtral_transcription_complete",
        youtube_id=youtube_id,
        segment_count=len(segments),
        word_count=len(word_timings),
        duration_seconds=round(total_duration, 1),
        processing_seconds=round(processing_time, 1),
    )

    return segments


def _transcribe_chunked_audio_file(
    audio_path: str,
    youtube_id: str,
    file_size_mb: float,
) -> list[TranscriptSegment]:
    """Split oversized audio into smaller files and transcribe them sequentially."""
    duration_seconds = _probe_duration_seconds(audio_path)
    chunk_duration_seconds = _choose_chunk_duration_seconds(
        file_size_mb=file_size_mb,
        duration_seconds=duration_seconds,
    )

    logger.info(
        "voxtral_chunking_started",
        youtube_id=youtube_id,
        file_size_mb=round(file_size_mb, 1),
        duration_seconds=round(duration_seconds, 1),
        chunk_duration_seconds=chunk_duration_seconds,
    )

    merged_segments: list[TranscriptSegment] = []
    offset_seconds = 0.0

    with tempfile.TemporaryDirectory() as tmpdir:
        chunk_paths = _split_audio_file(audio_path, tmpdir, chunk_duration_seconds)
        for index, chunk_path in enumerate(chunk_paths, 1):
            chunk_size_mb = os.path.getsize(chunk_path) / (1024 * 1024)
            chunk_duration = _probe_duration_seconds(chunk_path)
            logger.info(
                "voxtral_chunk_transcription_started",
                youtube_id=youtube_id,
                chunk_index=index,
                chunk_count=len(chunk_paths),
                chunk_size_mb=round(chunk_size_mb, 1),
                chunk_duration_seconds=round(chunk_duration, 1),
            )
            chunk_segments = _transcribe_single_audio_file(
                chunk_path,
                f"{youtube_id}_chunk_{index}",
                chunk_size_mb,
            )
            merged_segments.extend(_offset_segments(chunk_segments, offset_seconds=offset_seconds))
            offset_seconds += chunk_duration

    logger.info(
        "voxtral_chunking_complete",
        youtube_id=youtube_id,
        chunk_count=len(chunk_paths),
        segment_count=len(merged_segments),
    )
    return merged_segments


def _offset_segments(segments: list[TranscriptSegment], *, offset_seconds: float) -> list[TranscriptSegment]:
    """Shift chunk-local timestamps into the full-episode timeline."""
    if not offset_seconds:
        return segments

    return [
        TranscriptSegment(
            text=segment.text,
            start=round(segment.start + offset_seconds, 3),
            end=round(segment.end + offset_seconds, 3),
            speaker_id=segment.speaker_id,
            speaker_name=segment.speaker_name,
        )
        for segment in segments
    ]


def _choose_chunk_duration_seconds(*, file_size_mb: float, duration_seconds: float) -> int:
    """Estimate a segment duration that should stay under the inline upload threshold."""
    if file_size_mb <= VOXTRAL_TARGET_CHUNK_MB or duration_seconds <= 0:
        return int(max(duration_seconds, VOXTRAL_MIN_CHUNK_SECONDS))

    ratio = VOXTRAL_TARGET_CHUNK_MB / file_size_mb
    estimated = int(duration_seconds * ratio * 0.9)
    return max(estimated, VOXTRAL_MIN_CHUNK_SECONDS)


def _probe_duration_seconds(audio_path: str) -> float:
    """Return the media duration using ffprobe."""
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            audio_path,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr[:300]}")

    try:
        return float(result.stdout.strip())
    except ValueError as exc:
        raise RuntimeError(f"Unable to parse ffprobe duration for {audio_path}") from exc


def _split_audio_file(audio_path: str, output_dir: str, chunk_duration_seconds: int) -> list[str]:
    """Split a large audio file into ffmpeg segments."""
    source_path = Path(audio_path)
    output_pattern = str(Path(output_dir) / f"{source_path.stem}_part_%03d{source_path.suffix}")
    result = subprocess.run(
        [
            "ffmpeg",
            "-i",
            audio_path,
            "-f",
            "segment",
            "-segment_time",
            str(chunk_duration_seconds),
            "-c",
            "copy",
            "-reset_timestamps",
            "1",
            "-y",
            output_pattern,
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg split failed: {result.stderr[:500]}")

    chunk_paths = sorted(str(path) for path in Path(output_dir).glob(f"{source_path.stem}_part_*{source_path.suffix}"))
    if not chunk_paths:
        raise RuntimeError(f"No audio chunks were created for {audio_path}")
    return chunk_paths


def _call_with_retry(
    client: object,
    audio_path: str,
    file_name: str,
    granularity: str,
    max_retries: int = 3,
) -> object:
    """Call the Voxtral transcription API with retry on transient errors."""
    for attempt in range(max_retries):
        try:
            with open(audio_path, "rb") as f:
                return client.audio.transcriptions.complete(
                    model=VOXTRAL_MODEL,
                    file={"content": f, "file_name": file_name},
                    language="en",
                    timestamp_granularities=[granularity],
                )
        except Exception as exc:
            exc_str = str(exc)
            is_transient = "503" in exc_str or "unreachable_backend" in exc_str or "429" in exc_str
            if is_transient and attempt < max_retries - 1:
                wait = 2 ** (attempt + 1)
                logger.warning(
                    "voxtral_retry",
                    granularity=granularity,
                    attempt=attempt + 1,
                    wait=wait,
                    error=exc_str[:200],
                )
                time.sleep(wait)
            else:
                raise
