"""Transcript enrichment — consolidates segments and identifies speakers via Claude.

Inspired by LEBBA's TranscriptEnricher: sends transcript TEXT (not audio) to an LLM
to group fine-grained ASR segments into topic-coherent blocks, map speaker IDs to
real names, and assign topic labels.

Replaces the separate speaker_identifier.py and improves chunking quality by using
semantic grouping instead of fixed time windows.
"""

from __future__ import annotations

import json
import os

import httpx
import structlog

from src.common.config import settings
from src.common.models import SpeakerMapping, TranscriptSegment

logger = structlog.get_logger()

KNOWN_HOSTS = ["Donniel Hartman", "Yossi Klein Halevi", "Elana Stein Hain"]

# Max segments per enrichment call (~400 segments × ~60 tokens ≈ 24K prompt tokens)
_ENRICH_BATCH_SIZE = 400

ENRICHMENT_PROMPT = """\
You are analyzing a transcript from the "For Heaven's Sake" podcast by the Shalom Hartman Institute.

The podcast's regular hosts are:
- Donniel Hartman (usually opens the episode, introduces the topic)
- Yossi Klein Halevi (often responds second, brings Israeli perspective)
- Elana Stein Hain (joined later in the show's run, brings halakhic/textual perspective)
Not all hosts appear in every episode. Some episodes have guest speakers.

EPISODE TITLE: {title}
EPISODE DESCRIPTION:
{description}

The transcript has {segment_count} fine-grained segments (indices 0 to {last_index}) from automatic speech recognition.
Duration: {duration_minutes:.0f} minutes.

TASKS:
1. GROUP consecutive segments into ~{target_groups} coherent blocks (~30-60 seconds each).
   Never split a speaker's continuous thought across groups.
   Each group must contain CONSECUTIVE segment indices (no gaps or reordering).
   EVERY segment index from 0 to {last_index} must appear in exactly one group.

2. MAP generic speaker labels (e.g. "Speaker 1", "Speaker 2") to real names from the known hosts list.
   Use the episode description and conversation context to identify guest speakers too.
   If you cannot identify a speaker, keep "Speaker N" as the label.

3. ASSIGN 1-3 concise topic labels (2-5 words each) per group describing what is discussed.

TRANSCRIPT:
{transcript_text}

Respond with ONLY a JSON object:
{{
  "speaker_mapping": {{"1": "Full Name", "2": "Full Name"}},
  "hosts": ["Confirmed Host Name"],
  "guests": ["Guest Name"],
  "groups": [
    {{
      "segment_indices": [0, 1, 2, 3],
      "speaker_name": "Donniel Hartman",
      "topics": ["Topic label 1", "Topic label 2"]
    }}
  ]
}}
"""


async def enrich_transcript(
    segments: list[TranscriptSegment],
    episode_title: str,
    episode_description: str,
) -> tuple[list[TranscriptSegment], SpeakerMapping, list[list[str]]]:
    """Enrich transcript segments via Claude: group, identify speakers, assign topics.

    Returns:
        Tuple of (enriched_segments_with_speaker_names, speaker_mapping, topics_per_group).
        The segments are returned in their original order with speaker_name populated.
        topics_per_group aligns with the groups from Claude's response.
    """
    if not segments:
        return [], SpeakerMapping(), []

    if len(segments) > _ENRICH_BATCH_SIZE:
        return await _enrich_batched(segments, episode_title, episode_description)

    return await _enrich_single(segments, episode_title, episode_description)


async def _enrich_batched(
    segments: list[TranscriptSegment],
    title: str,
    description: str,
) -> tuple[list[TranscriptSegment], SpeakerMapping, list[list[str]]]:
    """Process large transcripts in batches."""
    batches = [segments[i : i + _ENRICH_BATCH_SIZE] for i in range(0, len(segments), _ENRICH_BATCH_SIZE)]
    logger.info("enrichment_batching", total_segments=len(segments), batch_count=len(batches))

    all_enriched: list[TranscriptSegment] = []
    combined_mapping = SpeakerMapping()
    all_topics: list[list[str]] = []

    for batch_idx, batch in enumerate(batches):
        logger.info("enrichment_batch", batch=batch_idx + 1, of=len(batches), segments=len(batch))
        try:
            enriched, mapping, topics = await _enrich_single(batch, title, description)
            all_enriched.extend(enriched)
            # Merge speaker mappings
            combined_mapping.mapping.update(mapping.mapping)
            if not combined_mapping.hosts:
                combined_mapping.hosts = mapping.hosts
                combined_mapping.guests = mapping.guests
            all_topics.extend(topics)
        except Exception:
            logger.exception("enrichment_batch_failed", batch=batch_idx + 1)
            # Fallback: keep raw segments
            all_enriched.extend(batch)

    return all_enriched, combined_mapping, all_topics


async def _enrich_single(
    segments: list[TranscriptSegment],
    title: str,
    description: str,
) -> tuple[list[TranscriptSegment], SpeakerMapping, list[list[str]]]:
    """Run enrichment on a single batch of segments."""
    # Build transcript text for the prompt
    batch_start = segments[0].start if segments else 0
    batch_end = segments[-1].end if segments else 0
    duration_minutes = (batch_end - batch_start) / 60

    transcript_lines: list[str] = []
    for i, seg in enumerate(segments):
        speaker_label = f"Speaker {seg.speaker_id}" if seg.speaker_id is not None else "Unknown"
        content_preview = seg.text[:200] + "..." if len(seg.text) > 200 else seg.text
        transcript_lines.append(
            f'[{i}] {seg.start:.1f}-{seg.end:.1f}s ({speaker_label}): "{content_preview}"'
        )
    transcript_text = "\n".join(transcript_lines)

    target_groups = max(8, int(duration_minutes * 1.5))

    prompt = ENRICHMENT_PROMPT.format(
        title=title,
        description=description[:1000],
        segment_count=len(segments),
        last_index=len(segments) - 1,
        duration_minutes=duration_minutes,
        target_groups=target_groups,
        transcript_text=transcript_text,
    )

    logger.info(
        "enrichment_started",
        segment_count=len(segments),
        duration_minutes=round(duration_minutes, 1),
        target_groups=target_groups,
    )

    # Call Claude
    raw_response = await _call_claude(prompt)

    # Parse response — progressive extraction: try full JSON, then regex fallback
    result = _parse_enrichment_response(raw_response)

    # Extract speaker mapping
    raw_mapping = result.get("speaker_mapping", {})
    hosts = result.get("hosts", [])
    guests = result.get("guests", [])

    # Parse speaker mapping — keys may be numeric or string labels
    int_mapping: dict[int, str] = {}
    for k, v in raw_mapping.items():
        try:
            int_mapping[int(k)] = v
        except (ValueError, TypeError):
            pass

    mapping = SpeakerMapping(
        mapping=int_mapping,
        confidence="llm_inferred",
        hosts=hosts or [h for h in KNOWN_HOSTS if any(h.split()[0].lower() in seg.text.lower() for seg in segments[:20])],
        guests=guests,
    )

    # Apply segment-level speaker names from mapping
    enriched = _apply_mapping(segments, mapping)

    # Apply group-level speaker names (more accurate than segment-level)
    groups = result.get("groups", [])
    topics_per_group = [g.get("topics", []) for g in groups]

    for group in groups:
        indices = group.get("segment_indices", [])
        speaker_name = group.get("speaker_name", "")
        if speaker_name:
            for i in indices:
                if 0 <= i < len(enriched):
                    enriched[i].speaker_name = speaker_name

    # GUARANTEE: every segment has a speaker_name — never None or empty
    _ensure_speaker_names(enriched, mapping)

    logger.info(
        "enrichment_complete",
        groups=len(groups),
        speakers=mapping.mapping,
        hosts=mapping.hosts,
        guests=mapping.guests,
    )

    return enriched, mapping, topics_per_group


def _parse_enrichment_response(raw: str) -> dict:
    """Parse Claude's enrichment response with progressive fallback.

    1. Try full JSON parse
    2. Try extracting JSON from markdown code blocks
    3. Try regex extraction of key fields from partial JSON
    4. Return empty dict on total failure
    """
    import re

    # Strip markdown code fences
    cleaned = raw.strip()
    if "```" in cleaned:
        parts = cleaned.split("```")
        for part in parts[1::2]:  # odd-indexed parts are inside fences
            candidate = part.strip()
            if candidate.startswith("json"):
                candidate = candidate[4:].strip()
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue

    # Try direct parse
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Regex extraction of individual fields from malformed JSON
    result: dict = {}

    # Extract speaker_mapping
    sm_match = re.search(r'"speaker_mapping"\s*:\s*(\{[^}]+\})', cleaned)
    if sm_match:
        try:
            result["speaker_mapping"] = json.loads(sm_match.group(1))
        except json.JSONDecodeError:
            pass

    # Extract hosts array
    hosts_match = re.search(r'"hosts"\s*:\s*(\[[^\]]+\])', cleaned)
    if hosts_match:
        try:
            result["hosts"] = json.loads(hosts_match.group(1))
        except json.JSONDecodeError:
            pass

    # Extract guests array
    guests_match = re.search(r'"guests"\s*:\s*(\[[^\]]+\])', cleaned)
    if guests_match:
        try:
            result["guests"] = json.loads(guests_match.group(1))
        except json.JSONDecodeError:
            pass

    # Extract groups array (greedy — may be large)
    groups_match = re.search(r'"groups"\s*:\s*(\[[\s\S]+\])\s*\}?\s*$', cleaned)
    if groups_match:
        try:
            result["groups"] = json.loads(groups_match.group(1))
        except json.JSONDecodeError:
            pass

    if result:
        logger.info("enrichment_partial_parse", keys=list(result.keys()))
    else:
        logger.warning("enrichment_parse_failed", response_preview=raw[:300])

    return result


def _apply_mapping(
    segments: list[TranscriptSegment], mapping: SpeakerMapping,
) -> list[TranscriptSegment]:
    """Apply speaker name mapping to segments."""
    for seg in segments:
        if seg.speaker_id is not None and seg.speaker_id in mapping.mapping:
            seg.speaker_name = mapping.mapping[seg.speaker_id]
    return segments


def _ensure_speaker_names(
    segments: list[TranscriptSegment], mapping: SpeakerMapping,
) -> None:
    """Guarantee every segment has a non-empty speaker_name.

    Fills gaps by:
    1. Inheriting from the nearest neighbour with a name (same speaker_id)
    2. Using mapping.hosts if diarization found the right number of speakers
    3. Last resort: "Host" (never "Unknown")
    """
    # First pass: fill from mapping for any that still lack a name
    for seg in segments:
        if not seg.speaker_name and seg.speaker_id is not None:
            if seg.speaker_id in mapping.mapping:
                seg.speaker_name = mapping.mapping[seg.speaker_id]

    # Second pass: propagate from neighbours with same speaker_id
    for i, seg in enumerate(segments):
        if seg.speaker_name:
            continue
        # Look backward then forward for same speaker_id
        for direction in (-1, 1):
            j = i + direction
            while 0 <= j < len(segments):
                if segments[j].speaker_id == seg.speaker_id and segments[j].speaker_name:
                    seg.speaker_name = segments[j].speaker_name
                    break
                j += direction
            if seg.speaker_name:
                break

    # Third pass: if diarization found N speakers matching N known hosts, map by frequency
    if mapping.hosts:
        unnamed_ids = {seg.speaker_id for seg in segments if not seg.speaker_name and seg.speaker_id is not None}
        if unnamed_ids:
            # Count words per speaker_id to map most-speaking to first host, etc.
            id_word_count: dict[int, int] = {}
            for seg in segments:
                if seg.speaker_id in unnamed_ids:
                    id_word_count[seg.speaker_id] = id_word_count.get(seg.speaker_id, 0) + len(seg.text.split())
            sorted_ids = sorted(id_word_count, key=lambda x: id_word_count[x], reverse=True)
            available_hosts = [h for h in mapping.hosts if h not in {s.speaker_name for s in segments if s.speaker_name}]
            for sid, host in zip(sorted_ids, available_hosts):
                for seg in segments:
                    if seg.speaker_id == sid and not seg.speaker_name:
                        seg.speaker_name = host

    # Final pass: anything still unnamed gets "Host"
    for seg in segments:
        if not seg.speaker_name:
            seg.speaker_name = "Host"


async def _call_claude(prompt: str) -> str:
    """Call Claude via direct HTTP."""
    from dotenv import load_dotenv
    load_dotenv(override=True)

    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise RuntimeError("Set ANTHROPIC_API_KEY in .env")

    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": settings.claude_sonnet_model,
                "max_tokens": 8192,
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        resp.raise_for_status()
        data = resp.json()

    return data["content"][0]["text"]
