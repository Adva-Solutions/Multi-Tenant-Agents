"""Podcast-optimized chunking — speaker-turn boundaries + time windows.

Designed for long-form discussion podcasts where hosts develop arguments
over 2-3 minutes. Uses wider windows (120s) than standard audio chunking (90s).
"""

from __future__ import annotations

import tiktoken

from src.common.models import Chunk, TranscriptSegment

_ENCODER = tiktoken.get_encoding("cl100k_base")

# Chunking parameters
MAX_DURATION_SECONDS = 120.0
OVERLAP_SECONDS = 20.0
MIN_SPEAKER_TURN_SECONDS = 15.0  # Ignore brief interjections as turn boundaries
SILENCE_GAP_THRESHOLD = 3.0  # Seconds of silence that indicate a topic shift


def estimate_tokens(text: str) -> int:
    """Estimate token count using cl100k_base (used by text-embedding-3-large)."""
    return len(_ENCODER.encode(text))


def chunk_podcast_transcript(segments: list[TranscriptSegment]) -> list[Chunk]:
    """Chunk a podcast transcript using speaker-turn boundaries and time windows.

    Strategy:
    1. Identify natural boundaries: speaker turns (sustained >15s) and silence gaps (>3s).
    2. Create chunks at these boundaries, respecting the 120s max window.
    3. Apply 20s overlap between adjacent chunks.
    4. Prefix each segment with [Speaker Name]: for context.
    """
    if not segments:
        return []

    # Find natural boundary points
    boundaries = _find_boundaries(segments)

    # Create chunks at boundary points
    chunks = _create_chunks_at_boundaries(segments, boundaries)

    return chunks


def _find_boundaries(segments: list[TranscriptSegment]) -> list[float]:
    """Find natural chunk boundary points based on speaker turns and silence gaps."""
    boundaries: set[float] = set()

    if not segments:
        return []

    # Add the start of the transcript
    boundaries.add(segments[0].start)

    prev_speaker = segments[0].speaker_name or segments[0].speaker_id
    speaker_start = segments[0].start

    for i in range(1, len(segments)):
        seg = segments[i]
        prev_seg = segments[i - 1]

        current_speaker = seg.speaker_name or seg.speaker_id

        # Speaker turn boundary: different speaker sustained for > MIN_SPEAKER_TURN_SECONDS
        if current_speaker != prev_speaker:
            # Check if the previous speaker spoke for a meaningful duration
            if seg.start - speaker_start >= MIN_SPEAKER_TURN_SECONDS:
                boundaries.add(seg.start)
            speaker_start = seg.start
            prev_speaker = current_speaker

        # Silence gap boundary: gap > SILENCE_GAP_THRESHOLD between segments
        gap = seg.start - prev_seg.end
        if gap >= SILENCE_GAP_THRESHOLD:
            boundaries.add(seg.start)

    return sorted(boundaries)


def _create_chunks_at_boundaries(
    segments: list[TranscriptSegment],
    boundaries: list[float],
) -> list[Chunk]:
    """Create chunks using boundary points, enforcing max duration and overlap."""
    if not segments:
        return []

    chunks: list[Chunk] = []
    chunk_idx = 0

    global_start = segments[0].start
    global_end = segments[-1].end

    # Build a sorted list of candidate split points
    # Include boundaries + regularly spaced points at MAX_DURATION_SECONDS intervals
    split_points = set(boundaries)
    t = global_start
    while t < global_end:
        split_points.add(t)
        t += MAX_DURATION_SECONDS
    split_points = sorted(split_points)

    # Merge split points that are too close together
    merged_splits = [split_points[0]]
    for sp in split_points[1:]:
        if sp - merged_splits[-1] >= MIN_SPEAKER_TURN_SECONDS:
            merged_splits.append(sp)

    # Create chunks between consecutive split points (with overlap)
    for i in range(len(merged_splits)):
        chunk_start = merged_splits[i]

        # Find the end: next split point, but cap at MAX_DURATION_SECONDS
        if i + 1 < len(merged_splits):
            chunk_end = merged_splits[i + 1]
            # If this span is too long, subdivide
            if chunk_end - chunk_start > MAX_DURATION_SECONDS:
                chunk_end = chunk_start + MAX_DURATION_SECONDS
        else:
            chunk_end = global_end

        # Collect segments in this time window (with overlap)
        effective_start = chunk_start - (OVERLAP_SECONDS if i > 0 else 0)
        chunk_segments = [
            seg for seg in segments
            if seg.end > effective_start and seg.start < chunk_end
        ]

        if not chunk_segments:
            continue

        # Build content with speaker labels
        content_parts: list[str] = []
        speakers_in_chunk: set[str] = set()
        current_speaker: str | None = None

        for seg in chunk_segments:
            speaker = seg.speaker_name or f"Speaker {seg.speaker_id}"
            speakers_in_chunk.add(speaker)

            if speaker != current_speaker:
                content_parts.append(f"\n[{speaker}]: {seg.text}")
                current_speaker = speaker
            else:
                content_parts.append(seg.text)

        content = " ".join(content_parts).strip()
        if not content:
            continue

        # Determine primary speaker (most text in this chunk)
        speaker_text_len: dict[str, int] = {}
        for seg in chunk_segments:
            speaker = seg.speaker_name or f"Speaker {seg.speaker_id}"
            speaker_text_len[speaker] = speaker_text_len.get(speaker, 0) + len(seg.text)
        primary_speaker = max(speaker_text_len, key=speaker_text_len.get) if speaker_text_len else None

        actual_start = chunk_segments[0].start
        actual_end = chunk_segments[-1].end

        chunks.append(Chunk(
            chunk_index=chunk_idx,
            content=content,
            start_time_seconds=actual_start,
            end_time_seconds=actual_end,
            speaker=primary_speaker,
            speakers_in_chunk=sorted(speakers_in_chunk),
            content_role="transcript",
        ))
        chunk_idx += 1

    return chunks
