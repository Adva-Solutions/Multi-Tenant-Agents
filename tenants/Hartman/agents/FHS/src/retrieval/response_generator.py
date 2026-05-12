"""RAG response generation via Claude — FHS podcast-specific."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime

import httpx
import structlog
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_message

from src.common.config import settings
from src.common.models import CorpusMetadata, Citation, QueryResponse
from src.ingestion.manifest import get_completed_corpus_metadata
from src.retrieval.citation_formatter import build_citation_map
from src.retrieval.search_engine import hybrid_search

logger = structlog.get_logger()

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"

RAG_SYSTEM_PROMPT = """\
You are the "For Heaven's Sake" Podcast Assistant. You answer questions about
the "For Heaven's Sake" podcast by the Shalom Hartman Institute, hosted by
Donniel Hartman and Yossi Klein Halevi.

You answer using ONLY the provided context excerpts from podcast transcripts.

RULES:
1. Base every answer strictly on the provided transcript excerpts. Do not use external knowledge.
2. Cite EVERY factual claim by appending [chunk_id] after the sentence.
   Example: "Donniel argues that pluralism requires genuine disagreement [fhs_abc123_chunk_0007]."
3. If multiple chunks support a claim, cite all of them: [chunk_id_1][chunk_id_2].
4. When referencing what a host said, mention them by name and the approximate timestamp:
   "Yossi argues around the 14-minute mark that... [chunk_id]"
5. When multiple episodes address the same topic, synthesize across episodes and cite each.
6. If the context is insufficient, say so honestly and suggest related topics
   that ARE covered in the available episodes.
7. Maintain the intellectually engaged, sometimes provocative tone that characterizes
   the podcast. The hosts are known for honest, challenging dialogue about Israel,
   Judaism, and Jewish identity.
8. When asked "which episode," provide the episode title and a clickable YouTube link.
9. For questions about specific speakers, focus on their contributions and perspective.
"""


@retry(
    retry=retry_if_exception_message(match="Overloaded"),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
async def _call_claude(
    system: str, user_message: str, conversation_history: list[dict] | None = None
) -> str:
    """Call Claude via streaming HTTP (SSE).

    Streaming keeps the TCP connection alive with continuous data flow,
    preventing proxy/LB idle-connection kills during long generations.
    Retries up to 3 times on transient overloaded errors.
    """
    from dotenv import load_dotenv
    load_dotenv(override=True)
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise RuntimeError("Set ANTHROPIC_API_KEY in .env")

    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    messages = list(conversation_history or [])
    messages.append({"role": "user", "content": user_message})

    payload = {
        "model": settings.claude_sonnet_model,
        "max_tokens": 4096,
        "system": system,
        "messages": messages,
        "stream": True,
    }

    text_parts: list[str] = []
    input_tokens = 0
    output_tokens = 0

    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=600.0)) as client:
        async with client.stream("POST", ANTHROPIC_API_URL, headers=headers, json=payload) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                logger.error(
                    "llm_http_error",
                    status=resp.status_code,
                    body=body.decode("utf-8", errors="replace")[:2000],
                )
                resp.raise_for_status()

            event_type = ""
            async for line in resp.aiter_lines():
                if line.startswith("event: "):
                    event_type = line[7:].strip()
                elif line.startswith("data: "):
                    data = json.loads(line[6:])

                    if event_type == "message_start":
                        usage = data.get("message", {}).get("usage", {})
                        input_tokens = usage.get("input_tokens", 0)

                    elif event_type == "content_block_delta":
                        delta = data.get("delta", {})
                        if delta.get("type") == "text_delta":
                            text_parts.append(delta.get("text", ""))

                    elif event_type == "message_delta":
                        usage = data.get("usage", {})
                        output_tokens = usage.get("output_tokens", 0)

                    elif event_type == "error":
                        err = data.get("error", {})
                        logger.error("llm_stream_error", error=err)
                        raise httpx.HTTPStatusError(
                            f"Stream error: {err.get('message', 'unknown')}",
                            request=resp.request,
                            response=resp,
                        )

    answer = "".join(text_parts)
    logger.info(
        "llm_response",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        response_len=len(answer),
    )
    return answer


async def generate_response(
    question: str, conversation_history: list[dict] | None = None
) -> QueryResponse:
    """Answer from live corpus metadata or run the transcript RAG pipeline."""

    is_latest_episode_content_question = _is_latest_episode_content_question(question)

    if not is_latest_episode_content_question and _is_corpus_metadata_question(question):
        return await _generate_corpus_metadata_response(question)

    metadata: CorpusMetadata | None = None
    episode_filter: str | None = None
    metadata_note: str = ""
    metadata_context: str = ""

    if _question_needs_manifest_metadata(question):
        metadata = await get_completed_corpus_metadata()

    if metadata and _is_latest_episode_content_question(question):
        episode_filter = metadata.latest_episode_youtube_id
        metadata_note = _build_latest_episode_metadata_note(metadata)
        metadata_context = _build_manifest_metadata_context(question, metadata)
    elif metadata and _should_inject_metadata_context(question):
        metadata_note = _build_manifest_context_metadata_note(metadata)
        metadata_context = _build_manifest_metadata_context(question, metadata)

    # 1. Retrieve relevant chunks
    search_results = await hybrid_search(query=question, top=15, episode_filter=episode_filter)

    if not search_results:
        if metadata_note:
            return QueryResponse(
                answer=(
                    f"{metadata_note}\n\n"
                    "I couldn't find transcript excerpts for that episode in the searchable archive yet."
                ),
                citations=[],
            )
        return QueryResponse(
            answer="I couldn't find any relevant content in the For Heaven's Sake podcast archives "
                   "for your question. Could you try rephrasing, or ask about a specific topic "
                   "the hosts have discussed?",
            citations=[],
        )

    # 2. Build context string and citation map
    citation_map = build_citation_map(search_results)
    context_parts = []
    for result in search_results:
        chunk_id = result["id"]
        episode_title = result.get("episode_title", "")
        speaker = result.get("speaker", "")

        hosts = result.get("hosts", [])
        guests = result.get("guests", [])

        header = f"[{chunk_id}] (Episode: {episode_title})"
        if result.get("start_time_seconds") is not None:
            start = result["start_time_seconds"]
            end = result.get("end_time_seconds", start)
            header += f" ({_fmt(start)}-{_fmt(end)})"
        if speaker and speaker != "Unknown":
            header += f" [Primary speaker: {speaker}]"
        if hosts:
            header += f" [Hosts: {', '.join(hosts)}]"
        if guests:
            header += f" [Guests: {', '.join(guests)}]"

        context_parts.append(f"{header}\n{result['content']}")

    context = "\n\n---\n\n".join(context_parts)

    # 3. Call Claude
    prompt_parts = []
    if metadata_context:
        prompt_parts.append(
            "Manifest metadata context:\n"
            f"{metadata_context}\n\n"
            "When you mention facts that come from this manifest metadata (for example the "
            "latest episode's title or upload date), state them naturally as part of your "
            "answer — do NOT add a 'Metadata note:' label or any other special prefix, and "
            "do NOT attach transcript chunk citations of the form [fhs_..._chunk_NNNN] to "
            "those metadata-only facts."
        )
    prompt_parts.append(f"CONTEXT EXCERPTS:\n{context}")
    prompt_parts.append(f"USER QUESTION: {question}")
    user_prompt = "\n\n".join(prompt_parts)
    raw_answer = await _call_claude(RAG_SYSTEM_PROMPT, user_prompt, conversation_history)
    answer = raw_answer
    if metadata_note:
        answer = f"{metadata_note}\n\n{raw_answer}"

    # 4. Extract cited chunk IDs and build citation list
    cited_ids = set(re.findall(r"\[(fhs_[a-zA-Z0-9_-]+_chunk_\d{4})\]", answer))
    citations: list[Citation] = []
    for chunk_id in cited_ids:
        if chunk_id in citation_map:
            citations.append(citation_map[chunk_id])

    logger.info(
        "rag_response_generated",
        question_length=len(question),
        chunks_retrieved=len(search_results),
        citations_count=len(citations),
    )

    return QueryResponse(answer=answer, citations=citations)


async def _generate_corpus_metadata_response(question: str) -> QueryResponse:
    """Answer narrow corpus-level questions from the live manifest."""
    metadata = await get_completed_corpus_metadata()
    answer = _build_corpus_metadata_answer(question, metadata)
    logger.info(
        "corpus_metadata_response_generated",
        question_length=len(question),
        total_episodes=metadata.total_episodes,
        has_upload_range=bool(metadata.earliest_upload_date and metadata.latest_upload_date),
        has_title_date_range=bool(metadata.earliest_title_date and metadata.latest_title_date),
    )
    return QueryResponse(answer=answer, citations=[])


def _is_corpus_metadata_question(question: str) -> bool:
    """Return True for narrow, explicit corpus-level metadata questions."""
    normalized = re.sub(r"\s+", " ", question.lower()).strip()
    if not normalized:
        return False

    if _looks_like_content_query(normalized):
        return False

    count_patterns = (
        r"\bhow many\b.*\b(episodes|podcasts|videos)\b",
        r"\b(number|count)\b.*\b(episodes|podcasts|videos)\b",
        r"\bhow many\b.*\b(searchable|indexed|ingested|archived)\b",
        r"\bhow many\b.*\b(in the corpus|in the archive|in the library)\b",
    )
    period_patterns = (
        r"\b(time period|date range)\b",
        r"\bwhat period\b.*\b(corpus|library|archive|searchable|indexed|podcast)\b",
        r"\bhow recent is\b.*\b(corpus|library|archive|searchable|indexed)\b",
        r"\bwhat years?\b.*\b(corpus|library|archive|searchable|indexed)\b",
        r"\bwhen does\b.*\b(corpus|library|archive)\b.*\b(start|begin)\b",
        r"\b(earliest|oldest|latest|newest|most recent)\b.*\bepisode\b",
    )

    patterns = count_patterns + period_patterns
    return any(re.search(pattern, normalized) for pattern in patterns)


def _question_needs_manifest_metadata(question: str) -> bool:
    """Return True when manifest metadata can improve routing or prompt quality."""
    normalized = re.sub(r"\s+", " ", question.lower()).strip()
    patterns = (
        r"\b(last|latest|newest|most recent|recent)\b.*\bepisode",
        r"\brecent episodes\b",
        r"\bmost recent episodes\b",
        r"\bsearchable\b",
        r"\bindexed\b",
        r"\bcorpus\b",
        r"\barchive\b",
        r"\bhow many\b.*\bepisodes\b",
        r"\bdate range\b",
    )
    return any(re.search(pattern, normalized) for pattern in patterns)


def _is_latest_episode_content_question(question: str) -> bool:
    """Return True for content questions about the latest single episode."""
    normalized = re.sub(r"\s+", " ", question.lower()).strip()
    singular_patterns = (
        r"\b(last|latest|newest|most recent)\b.*\bepisode\b",
        r"\bepisode\b.*\b(last|latest|newest|most recent)\b",
    )
    plural_patterns = (
        r"\brecent episodes\b",
        r"\bmost recent episodes\b",
        r"\blatest episodes\b",
    )
    content_patterns = (
        r"\bdiscuss(?:ed)?\b",
        r"\bcover(?:ed)?\b",
        r"\babout\b",
        r"\bsummar(?:y|ize)\b",
        r"\brecap\b",
        r"\btopics?\b",
        r"\bthemes?\b",
        r"\bwhat is\b",
        r"\bwhat was\b",
    )
    return (
        any(re.search(pattern, normalized) for pattern in singular_patterns)
        and not any(re.search(pattern, normalized) for pattern in plural_patterns)
        and any(re.search(pattern, normalized) for pattern in content_patterns)
    )


def _should_inject_metadata_context(question: str) -> bool:
    """Return True when prompting should include manifest metadata context."""
    normalized = re.sub(r"\s+", " ", question.lower()).strip()
    patterns = (
        r"\brecent episodes\b",
        r"\bmost recent episodes\b",
        r"\blatest\b",
        r"\bnewest\b",
        r"\bmost recent\b",
        r"\brecent\b",
        r"\bcorpus\b",
        r"\bindexed\b",
        r"\bsearchable\b",
        r"\barchive\b",
    )
    return any(re.search(pattern, normalized) for pattern in patterns)


def _looks_like_content_query(question: str) -> bool:
    """Avoid hijacking topical questions that should still use transcript RAG."""
    content_patterns = (
        r"\bwhat did\b",
        r"\bwhat do\b",
        r"\bwho said\b",
        r"\bsay about\b",
        r"\bdiscuss(?:ed)?\b",
        r"\bargue(?:s|d)?\b",
        r"\bview on\b",
        r"\btopic\b",
        r"\bthemes?\b",
        r"\bwhich episode\b",
    )
    return any(re.search(pattern, question) for pattern in content_patterns)


def _build_corpus_metadata_answer(question: str, metadata: CorpusMetadata) -> str:
    """Build a concise answer for live corpus metadata questions."""
    if metadata.total_episodes == 0:
        return _with_metadata_note(
            "There are currently no episodes marked as completed in the searchable "
            "For Heaven's Sake corpus."
        )

    normalized = re.sub(r"\s+", " ", question.lower()).strip()
    wants_count = any(
        re.search(pattern, normalized)
        for pattern in (
            r"\bhow many\b",
            r"\bnumber\b",
            r"\bcount\b",
        )
    )
    wants_period = any(
        re.search(pattern, normalized)
        for pattern in (
            r"\btime period\b",
            r"\bwhat period\b",
            r"\bdate range\b",
            r"\bhow recent\b",
            r"\bwhat years?\b",
            r"\bwhen does\b.*\b(start|begin)\b",
        )
    )
    wants_latest = any(
        re.search(pattern, normalized)
        for pattern in (
            r"\blatest\b.*\bepisode\b",
            r"\bnewest\b.*\bepisode\b",
            r"\bmost recent\b.*\bepisode\b",
        )
    )

    if not any((wants_count, wants_period, wants_latest)):
        wants_count = True
        wants_period = True

    parts: list[str] = []
    if wants_count:
        noun = "episode" if metadata.total_episodes == 1 else "episodes"
        parts.append(
            f"There are currently {metadata.total_episodes} searchable {noun} in the "
            "For Heaven's Sake corpus."
        )

    if wants_period:
        if metadata.earliest_upload_date and metadata.latest_upload_date:
            earliest_u = _format_upload_date(metadata.earliest_upload_date)
            latest_u = _format_upload_date(metadata.latest_upload_date)
            if metadata.earliest_upload_date == metadata.latest_upload_date:
                parts.append(
                    f"By YouTube upload date, the indexed corpus currently covers {latest_u}."
                )
            else:
                parts.append(
                    f"By YouTube upload date, the indexed corpus spans {earliest_u} to {latest_u}."
                )
        else:
            parts.append(
                "I can count the searchable episodes, but I don't have enough YouTube upload-date "
                "metadata to give a reliable corpus-wide range for uploads."
            )

        if metadata.episodes_with_title_date > 0 and metadata.earliest_title_date and metadata.latest_title_date:
            earliest_t = _format_upload_date(metadata.earliest_title_date)
            latest_t = _format_upload_date(metadata.latest_title_date)
            n = metadata.episodes_with_title_date
            total = metadata.total_episodes
            if metadata.earliest_title_date == metadata.latest_title_date:
                parts.append(
                    f"Episodes with a date in the title ({n} of {total}) point to {latest_t}."
                )
            else:
                parts.append(
                    f"Episodes with a date in the title ({n} of {total}) span {earliest_t} to {latest_t}."
                )
        elif wants_period:
            parts.append(
                "None of the indexed episode titles include a parsable parenthetical date "
                "(for example, \"Topic (Mar 20, 2024)\")."
            )

    if wants_latest and metadata.latest_upload_date:
        latest_u = _format_upload_date(metadata.latest_upload_date)
        if metadata.latest_episode_title:
            parts.append(
                f'The most recently uploaded indexed episode is "{metadata.latest_episode_title}" '
                f"({latest_u})."
            )
        else:
            parts.append(f"The most recently uploaded indexed episode is from {latest_u}.")

        if (
            metadata.latest_title_date
            and metadata.latest_episode_title_by_title_date
            and metadata.episodes_with_title_date > 0
        ):
            latest_t = _format_upload_date(metadata.latest_title_date)
            parts.append(
                f'By date embedded in the episode title, the latest is '
                f'"{metadata.latest_episode_title_by_title_date}" ({latest_t}).'
            )

    return _with_metadata_note(" ".join(parts))


def _build_latest_episode_metadata_note(metadata: CorpusMetadata) -> str:
    """Return a distinct metadata note for latest-episode content answers."""
    if metadata.latest_upload_date and metadata.latest_episode_title:
        latest_date = _format_upload_date(metadata.latest_upload_date)
        return _with_metadata_note(
            f'The latest completed indexed episode is "{metadata.latest_episode_title}" ({latest_date}).'
        )
    if metadata.latest_episode_title:
        return _with_metadata_note(
            f'The latest completed indexed episode is "{metadata.latest_episode_title}".'
        )
    return _with_metadata_note("The following answer uses the latest completed indexed episode from the manifest.")


def _build_manifest_context_metadata_note(metadata: CorpusMetadata) -> str:
    """Return a generic metadata note for metadata-assisted RAG answers."""
    if metadata.latest_episode_title and metadata.latest_upload_date:
        latest_date = _format_upload_date(metadata.latest_upload_date)
        return _with_metadata_note(
            f'Manifest metadata about recent indexed episodes informed this answer, including '
            f'"{metadata.latest_episode_title}" ({latest_date}).'
        )
    return _with_metadata_note("Manifest metadata informed this answer alongside transcript excerpts.")


def _build_manifest_metadata_context(question: str, metadata: CorpusMetadata) -> str:
    """Build a compact manifest metadata context block for prompt injection."""
    lines = [f"- Total searchable episodes: {metadata.total_episodes}"]
    if metadata.latest_episode_title:
        latest_parts = [f'title="{metadata.latest_episode_title}"']
        if metadata.latest_episode_youtube_id:
            latest_parts.append(f'youtube_id="{metadata.latest_episode_youtube_id}"')
        if metadata.latest_upload_date:
            latest_parts.append(f'upload_date="{_format_upload_date(metadata.latest_upload_date)}"')
        lines.append(f"- Latest completed indexed episode: {', '.join(latest_parts)}")
    if metadata.recent_episodes and _should_inject_metadata_context(question):
        formatted_recent = []
        for episode in metadata.recent_episodes:
            recent_parts = [episode.title]
            if episode.upload_date:
                recent_parts.append(_format_upload_date(episode.upload_date))
            formatted_recent.append(" | ".join(recent_parts))
        lines.append(f"- Most recent indexed episodes: {', '.join(formatted_recent)}")
    return "\n".join(lines)


def _with_metadata_note(text: str) -> str:
    """Return manifest-derived prose unchanged.

    Earlier versions prefixed these sentences with the literal label
    "Metadata note:" to make manifest-sourced facts visually distinct.
    The label read as awkward boilerplate in the Copilot UI, so we now
    let the prose stand on its own — sentences like "The latest completed
    indexed episode is ..." already make their provenance clear without
    a label. The wrapper is preserved (rather than inlined at every call
    site) so the intent — "this string came from the manifest, not the
    LLM" — stays grep-able for future maintainers.
    """
    return text


def _format_upload_date(value: str) -> str:
    """Format YYYYMMDD upload dates for user-facing answers."""
    parsed = datetime.strptime(value, "%Y%m%d")
    return f"{parsed.strftime('%B')} {parsed.day}, {parsed.year}"


def _fmt(seconds: float) -> str:
    m = int(seconds // 60)
    s = int(seconds % 60)
    return f"{m}:{s:02d}"
