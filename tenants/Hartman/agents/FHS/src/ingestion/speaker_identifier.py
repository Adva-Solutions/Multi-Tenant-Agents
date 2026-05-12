"""LLM-based speaker identification — maps diarized speaker IDs to real names."""

from __future__ import annotations

import json
import os

import httpx
import structlog

from src.common.config import settings
from src.common.models import SpeakerMapping, TranscriptSegment

logger = structlog.get_logger()

KNOWN_HOSTS = ["Donniel Hartman", "Yossi Klein Halevi", "Elana Stein Hain"]

SPEAKER_ID_PROMPT = """\
You are analyzing a podcast transcript from "For Heaven's Sake" by the Shalom Hartman Institute.

The podcast's regular hosts are:
- Donniel Hartman (usually opens the episode, introduces the topic)
- Yossi Klein Halevi (often responds second, brings Israeli perspective)
- Elana Stein Hain (joined later in the show's run, brings halakhic/textual perspective)

Not all hosts appear in every episode. Some episodes have guest speakers.

Given the episode metadata and the first few minutes of transcript, map each Speaker ID to a real name.

EPISODE TITLE: {title}
EPISODE DESCRIPTION:
{description}

TRANSCRIPT (first ~5 minutes):
{transcript_excerpt}

Respond with ONLY a JSON object in this exact format:
{{
  "mapping": {{
    "1": "Speaker Full Name",
    "2": "Speaker Full Name"
  }},
  "hosts": ["Host Name 1", "Host Name 2"],
  "guests": ["Guest Name"]
}}

Rules:
- Use full names exactly as listed above for known hosts.
- If a speaker is not one of the known hosts, check the episode description for guest names.
- If you cannot identify a speaker, use "Unknown Speaker N".
- The "hosts" list should only contain confirmed known hosts.
- The "guests" list should contain identified non-host speakers.
"""


async def identify_speakers(
    segments: list[TranscriptSegment],
    episode_title: str,
    episode_description: str,
) -> SpeakerMapping:
    """Use Claude to map speaker IDs to real names.

    Sends the first ~5 minutes of transcript to Claude along with
    episode metadata for identification.
    """
    # Build transcript excerpt (first ~5 minutes)
    excerpt_lines: list[str] = []
    for seg in segments:
        if seg.start > 300:  # 5 minutes
            break
        speaker_label = f"Speaker {seg.speaker_id}" if seg.speaker_id is not None else "Unknown"
        excerpt_lines.append(f"[{_fmt(seg.start)}] {speaker_label}: {seg.text}")

    transcript_excerpt = "\n".join(excerpt_lines)

    prompt = SPEAKER_ID_PROMPT.format(
        title=episode_title,
        description=episode_description[:1000],
        transcript_excerpt=transcript_excerpt,
    )

    # Call Claude
    raw_response = await _call_claude(prompt)

    # Parse JSON response
    try:
        # Extract JSON from response (handle markdown code blocks)
        json_str = raw_response
        if "```" in json_str:
            json_str = json_str.split("```")[1]
            if json_str.startswith("json"):
                json_str = json_str[4:]
        data = json.loads(json_str.strip())

        mapping = {int(k): v for k, v in data.get("mapping", {}).items()}
        hosts = data.get("hosts", [])
        guests = data.get("guests", [])

        logger.info(
            "speakers_identified",
            mapping=mapping,
            hosts=hosts,
            guests=guests,
        )

        return SpeakerMapping(
            mapping=mapping,
            confidence="llm_inferred",
            hosts=hosts,
            guests=guests,
        )

    except (json.JSONDecodeError, KeyError, ValueError):
        logger.exception("speaker_id_parse_error", raw_response=raw_response[:500])
        # Fallback: use generic labels
        speaker_ids = {seg.speaker_id for seg in segments if seg.speaker_id is not None}
        fallback = {sid: f"Speaker {sid}" for sid in sorted(speaker_ids)}
        return SpeakerMapping(mapping=fallback, confidence="fallback")


def apply_speaker_names(
    segments: list[TranscriptSegment], mapping: SpeakerMapping
) -> list[TranscriptSegment]:
    """Apply speaker name mapping to all transcript segments."""
    for seg in segments:
        if seg.speaker_id is not None and seg.speaker_id in mapping.mapping:
            seg.speaker_name = mapping.mapping[seg.speaker_id]
        elif seg.speaker_id is not None:
            seg.speaker_name = f"Speaker {seg.speaker_id}"
    return segments


async def _call_claude(prompt: str) -> str:
    """Call Claude via direct HTTP."""
    from dotenv import load_dotenv
    load_dotenv(override=True)

    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise RuntimeError("Set ANTHROPIC_API_KEY in .env")

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": settings.claude_sonnet_model,
                "max_tokens": 1024,
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        resp.raise_for_status()
        data = resp.json()

    return data["content"][0]["text"]


def _fmt(seconds: float) -> str:
    m = int(seconds // 60)
    s = int(seconds % 60)
    return f"{m}:{s:02d}"
