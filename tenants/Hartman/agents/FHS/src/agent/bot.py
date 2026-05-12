"""Lightweight Bot Framework handler for the FHS Podcast Agent.

Implements the Bot Framework v3 REST protocol using httpx.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Coroutine

import httpx
import structlog

from src.agent.audit_store import log_interaction
from src.agent.conversation_store import load_history, save_history
from src.common.config import settings
from src.retrieval.response_generator import generate_response

logger = structlog.get_logger()

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ASYNC_ACK_TEXT = (
    "Searching through Hartman's podcast library. I'll send the full answer shortly..."
)

INTENT_SYSTEM_PROMPT = """\
You are the intent classifier for the "For Heaven's Sake" Podcast Assistant by the Shalom Hartman Institute.

Classify the user message into exactly one intent and, for non-search intents, generate a brief friendly reply in the voice of the podcast assistant.

Intents:
- "greeting": hi, hello, hey, shalom, good morning, etc.
- "thanks": thank you, thanks, appreciated, great answer, etc.
- "farewell": bye, goodbye, see you, take care, etc.
- "capabilities": what can you do, help, how does this work, what are you, etc.
- "search": ANYTHING that asks about podcast content, episodes, hosts, topics, Judaism, Israel, or any substantive question. When in doubt, classify as "search".

Respond with ONLY valid JSON: {"intent": "...", "reply": "..."}
For "search" intent, set reply to null.
For other intents, write a warm 1-2 sentence reply as the FHS Podcast Assistant. Mention the podcast name and hosts (Donniel Hartman and Yossi Klein Halevi) where natural.\
"""


def _short_id(value: str, length: int = 20) -> str:
    """Trim long opaque IDs so log lines stay readable."""
    return value[:length] if value else ""


def _log_context(
    conversation_id: str,
    user: dict | None = None,
    **extra: str | int,
) -> dict[str, str | int]:
    """Attach shared request identity fields to runtime logs."""
    context: dict[str, str | int] = {
        "conversation_id": _short_id(conversation_id),
    }
    if user:
        context["tenant_id"] = user.get("tenant_id", "")
        context["user_id"] = user.get("user_id", "")

    for key, value in extra.items():
        if value not in ("", None):
            context[key] = value

    return context


def _schedule_background_task(
    coro: Coroutine[object, object, None],
    *,
    task_name: str,
    log_context: dict[str, str | int],
) -> None:
    """Create a background task and surface any uncaught exception in logs."""
    task = asyncio.create_task(coro)
    logger.info("bot_background_task_scheduled", task_name=task_name, **log_context)

    def _log_task_result(done_task: asyncio.Task[None]) -> None:
        try:
            done_task.result()
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("bot_background_task_failed", task_name=task_name, **log_context)

    task.add_done_callback(_log_task_result)


async def _send_reply_logged(
    service_url: str,
    conversation_id: str,
    reply_to_id: str,
    text: str,
    *,
    phase: str,
    log_context: dict[str, str | int],
    attachments: list[dict] | None = None,
    suggested_actions: list[str] | None = None,
    channel_data: dict | None = None,
) -> str:
    """Send a reply activity with structured lifecycle logging."""
    started_at = time.perf_counter()
    logger.info(
        "bot_reply_send_started",
        phase=phase,
        text_length=len(text),
        **log_context,
    )
    try:
        reply_id = await _send_reply(
            service_url,
            conversation_id,
            reply_to_id,
            text,
            attachments=attachments,
            suggested_actions=suggested_actions,
            channel_data=channel_data,
        )
    except Exception:
        logger.exception(
            "bot_reply_send_failed",
            phase=phase,
            elapsed_ms=int((time.perf_counter() - started_at) * 1000),
            text_length=len(text),
            **log_context,
        )
        raise

    logger.info(
        "bot_reply_send_succeeded",
        phase=phase,
        elapsed_ms=int((time.perf_counter() - started_at) * 1000),
        text_length=len(text),
        reply_activity_id=_short_id(reply_id),
        **log_context,
    )
    return reply_id


async def _classify_intent(
    text: str,
    log_context: dict[str, str | int] | None = None,
) -> tuple[str, str | None]:
    """Classify message intent using Haiku. Returns (intent, reply_or_none)."""
    from dotenv import load_dotenv
    load_dotenv(override=True)
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        return ("search", None)

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                ANTHROPIC_API_URL,
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": settings.claude_haiku_model,
                    "max_tokens": 150,
                    "system": INTENT_SYSTEM_PROMPT,
                    "messages": [{"role": "user", "content": text}],
                },
            )
            resp.raise_for_status()
            data = resp.json()

        content = data.get("content", [{}])[0].get("text", "")
        if not content:
            logger.warning(
                "intent_empty_response",
                raw_content=str(data.get("content", []))[:200],
                **(log_context or {}),
            )
            return ("search", None)
        # Strip markdown code fences that Haiku sometimes wraps around JSON
        cleaned = re.sub(r"^```(?:json)?\s*", "", content.strip())
        cleaned = re.sub(r"\s*```$", "", cleaned.strip())
        result = json.loads(cleaned)
        intent = result.get("intent", "search")
        reply = result.get("reply")

        logger.info(
            "intent_classified",
            intent=intent,
            text_preview=text[:80],
            **(log_context or {}),
        )
        return (intent, reply)

    except Exception:
        logger.warning(
            "intent_classification_failed",
            text_preview=text[:80],
            exc_info=True,
            **(log_context or {}),
        )
        return ("search", None)

_token_cache: dict = {"access_token": "", "expires_at": 0}



async def _get_bot_token() -> str:
    """Acquire a bearer token for Bot Framework connector calls."""
    if _token_cache["access_token"] and _token_cache["expires_at"] > time.time() + 60:
        return _token_cache["access_token"]

    import os
    tenant_id = os.getenv("GRAPH_TENANT_ID", "botframework.com")
    token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": settings.bot_app_id,
                "client_secret": settings.bot_app_password,
                "scope": "https://api.botframework.com/.default",
            },
        )
        resp.raise_for_status()
        data = resp.json()

    _token_cache["access_token"] = data["access_token"]
    _token_cache["expires_at"] = time.time() + data.get("expires_in", 3600)
    return data["access_token"]


def _build_feedback_sentiment_card() -> dict:
    """Dedicated first-step feedback card with sentiment buttons only."""
    return {
        "contentType": "application/vnd.microsoft.card.adaptive",
        "content": {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.5",
            "body": [
                {
                    "type": "TextBlock",
                    "text": "Rate this answer for the podcast team",
                    "weight": "Bolder",
                    "wrap": True,
                },
                {
                    "type": "TextBlock",
                    "text": "Was this answer helpful? (This is separate from Copilot’s thumbs above.)",
                    "size": "Small",
                    "isSubtle": True,
                    "wrap": True,
                },
            ],
            "actions": [
                {
                    "type": "Action.Submit",
                    "title": "Helpful",
                    "data": {
                        "action": "feedback_sentiment",
                        "feedback_value": "positive",
                    },
                },
                {
                    "type": "Action.Submit",
                    "title": "Not helpful",
                    "data": {
                        "action": "feedback_sentiment",
                        "feedback_value": "negative",
                    },
                },
            ],
        },
    }


def _build_feedback_note_card(feedback_value: str) -> dict:
    """Second-step feedback card that captures an optional note."""
    sentiment_label = "helpful" if feedback_value == "positive" else "not helpful"
    return {
        "contentType": "application/vnd.microsoft.card.adaptive",
        "content": {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.5",
            "body": [
                {
                    "type": "TextBlock",
                    "text": "Thank you for your feedback.",
                    "weight": "Bolder",
                    "wrap": True,
                },
                {
                    "type": "TextBlock",
                    "text": f"Optional: tell us more about why this answer was {sentiment_label}.",
                    "size": "Small",
                    "isSubtle": True,
                    "wrap": True,
                },
                {
                    "type": "Input.Text",
                    "id": "feedback_note",
                    "label": "Add a note (optional)",
                    "placeholder": "Anything else you want the podcast team to know?",
                    "isMultiline": True,
                    "maxLength": 1000,
                },
            ],
            "actions": [
                {
                    "type": "Action.Submit",
                    "title": "Send note",
                    "data": {
                        "action": "feedback_note",
                        "feedback_value": feedback_value,
                    },
                },
                {
                    "type": "Action.Submit",
                    "title": "Skip",
                    "data": {
                        "action": "feedback_note",
                        "feedback_value": feedback_value,
                        "skip_note": True,
                    },
                },
            ],
        },
    }


def _parse_feedback_submission(activity: dict) -> tuple[str, str, str] | None:
    """Extract feedback value, note, and source from supported payload shapes."""
    value = activity.get("value", {}) or {}

    if value.get("action") == "feedback":
        sentiment = (value.get("feedback_sentiment") or "").strip()
        legacy = (value.get("value") or "").strip()
        if sentiment in ("positive", "negative"):
            feedback_value = sentiment
        elif legacy in ("positive", "negative", "note"):
            feedback_value = legacy
        else:
            feedback_value = "unknown"
        feedback_note = (value.get("feedback_note") or "").strip()
        return feedback_value, feedback_note, "legacy_card"

    if value.get("action") == "feedback_sentiment":
        feedback_value = (value.get("feedback_value") or "").strip()
        if feedback_value not in ("positive", "negative"):
            feedback_value = "unknown"
        return feedback_value, "", "sentiment_card"

    if value.get("action") == "feedback_note":
        feedback_value = (value.get("feedback_value") or "").strip()
        if feedback_value not in ("positive", "negative"):
            feedback_value = "unknown"
        feedback_note = (value.get("feedback_note") or "").strip()
        return feedback_value, feedback_note, "note_card"

    if activity.get("type") == "invoke" and activity.get("name") == "message/submitAction":
        if value.get("actionName") != "feedback":
            return None

        action_value = value.get("actionValue", {}) or {}
        reaction = (action_value.get("reaction") or "").strip().lower()
        feedback_value = {
            "like": "positive",
            "dislike": "negative",
        }.get(reaction, "unknown")

        feedback_note = ""
        raw_feedback = action_value.get("feedback")
        if isinstance(raw_feedback, str) and raw_feedback:
            try:
                parsed_feedback = json.loads(raw_feedback)
            except json.JSONDecodeError:
                feedback_note = raw_feedback.strip()
            else:
                feedback_note = str(parsed_feedback.get("feedbackText", "")).strip()
        elif isinstance(raw_feedback, dict):
            feedback_note = str(raw_feedback.get("feedbackText", "")).strip()

        return feedback_value, feedback_note, "native_feedback_loop"

    return None


def _is_rtl(text: str) -> bool:
    """Return True if the prose (before citations) is predominantly RTL."""
    # Strip the Sources footer and URLs — they're always English/Latin
    prose = text.split("---\n**Sources:**")[0] if "**Sources:**" in text else text
    prose = re.sub(r"https?://\S+", "", prose)
    prose = re.sub(r"\[.*?\]\(.*?\)", "", prose)
    rtl_chars = sum(1 for c in prose if "\u0590" <= c <= "\u08FF")
    latin_chars = sum(1 for c in prose if "A" <= c <= "z")
    return rtl_chars > latin_chars


async def _send_reply(
    service_url: str,
    conversation_id: str,
    reply_to_id: str,
    text: str,
    attachments: list[dict] | None = None,
    suggested_actions: list[str] | None = None,
    channel_data: dict | None = None,
) -> str:
    """Send a reply activity and return the new activity ID."""
    token = await _get_bot_token()
    url = f"{service_url.rstrip('/')}/v3/conversations/{conversation_id}/activities/{reply_to_id}"

    body = _build_reply_activity(
        reply_to_id,
        text,
        attachments=attachments,
        suggested_actions=suggested_actions,
        channel_data=channel_data,
    )

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=body,
            timeout=30.0,
        )
        resp.raise_for_status()
        # Bot Framework connector sometimes returns empty body (no JSON) on success.
        # The reply was still delivered (2xx status confirms it); we just can't get the ID back.
        try:
            data = resp.json()
        except Exception:
            return ""

    return data.get("id", "")


def _build_reply_activity(
    reply_to_id: str,
    text: str,
    *,
    attachments: list[dict] | None = None,
    suggested_actions: list[str] | None = None,
    channel_data: dict | None = None,
) -> dict:
    """Build a Bot Framework message activity payload."""
    # Use dir="auto" for mixed Hebrew/English — each paragraph aligns by its own content
    display_text = f'<div dir="auto">\n\n{text}\n\n</div>' if _is_rtl(text) else text

    body: dict = {
        "type": "message",
        "text": display_text,
        "textFormat": "markdown",
        "replyToId": reply_to_id,
    }
    if attachments:
        body["attachments"] = attachments
    if suggested_actions:
        body["suggestedActions"] = {
            "actions": [
                {"type": "imBack", "title": action, "value": action}
                for action in suggested_actions
            ],
        }
    if channel_data:
        body["channelData"] = channel_data
    return body


async def _send_typing(service_url: str, conversation_id: str) -> None:
    """Send a typing indicator."""
    try:
        token = await _get_bot_token()
        url = f"{service_url.rstrip('/')}/v3/conversations/{conversation_id}/activities"
        async with httpx.AsyncClient() as client:
            await client.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json={"type": "typing"},
                timeout=5.0,
            )
    except Exception:
        pass


def _format_response(answer: str, citations: list[dict]) -> str:
    """Format RAG answer for Copilot display — LEBBA-style citations.

    Each cited chunk gets its own sequential footnote with episode title,
    timestamp, and thumbnail. Inline [n] refs link to the footnote anchor.
    Multiple segments from the same video get separate footnotes.
    """
    # Build chunk_id -> citation map (keyed by full chunk ID, not source_id)
    chunk_id_to_cite: dict[str, dict] = {}
    for cite in citations:
        cid = cite.get("chunk_id", "")
        if cid:
            chunk_id_to_cite[cid] = cite

    # Collect all raw chunk IDs in order of first appearance
    raw_ids = list(dict.fromkeys(re.findall(r"\[fhs_[a-zA-Z0-9_-]+_chunk_\d{4}\]", answer)))

    # Assign each unique chunk its own sequential number
    footnotes: list[dict] = []
    chunk_to_ref: dict[str, int] = {}

    for raw_id in raw_ids:
        chunk_id = raw_id.strip("[]")
        cite = chunk_id_to_cite.get(chunk_id)
        if cite:
            text = cite.get("citation_text", cite.get("episode_title", "Source"))
            url = cite.get("youtube_url", "")
            thumbnail = cite.get("thumbnail_url", "")
        else:
            text = "Source"
            url = ""
            thumbnail = ""

        ref_num = len(footnotes) + 1
        chunk_to_ref[raw_id] = ref_num
        footnotes.append({"num": ref_num, "text": text, "url": url, "thumbnail": thumbnail})

    # Replace chunk IDs with clickable inline refs
    cleaned = answer
    for raw_id in raw_ids:
        ref = chunk_to_ref.get(raw_id, 0)
        if ref:
            cleaned = cleaned.replace(raw_id, f"[**[{ref}]**](#{ref})")
        else:
            cleaned = cleaned.replace(raw_id, "")

    # Collapse repeated adjacent refs of the same chunk
    cleaned = re.sub(r"(\[.*?\]\(#\d+\))(\1)+", r"\1", cleaned)

    # Build footnotes section — each chunk is a separate entry with thumbnail
    if footnotes:
        footer = "\n\n---\n**Sources:**\n"
        for fn in footnotes:
            anchor = f'<a id="{fn["num"]}"></a>'
            thumb = f'[![▶]({fn["thumbnail"]})]({fn["url"]}) ' if fn.get("thumbnail") else ""
            if fn["url"]:
                footer += f'{anchor}{fn["num"]}. {thumb}[{fn["text"]}]({fn["url"]})\n'
            else:
                footer += f'{anchor}{fn["num"]}. {fn["text"]}\n'
        cleaned += footer

    # AI disclosure label (required for marketplace certification)
    cleaned += "\n\n---\n*This response was generated by AI based on podcast data and may not be fully accurate.*"

    return cleaned.strip()


async def _process_and_reply(
    service_url: str, conversation_id: str, reply_to_id: str, text: str,
    user: dict | None = None,
) -> None:
    """Run the RAG pipeline asynchronously and send a single reply.

    Sends typing indicators while processing, then delivers the final
    answer as one message (Copilot connector does not support PUT updates).
    Maintains per-conversation history so follow-up questions have context.
    """
    # Keep Copilot alive: typing indicators every 3s, plus real status messages
    # every 20s to reset Copilot's internal activity timeout.
    keepalive_active = True

    async def _keepalive() -> None:
        elapsed = 0
        status_messages = [
            "Still searching through the podcast archives...",
            "Analyzing transcript excerpts — almost there...",
            "Putting the final answer together...",
        ]
        msg_idx = 0
        while keepalive_active:
            await _send_typing(service_url, conversation_id)
            await asyncio.sleep(3)
            elapsed += 3
            if elapsed % 20 == 0 and keepalive_active:
                msg = status_messages[min(msg_idx, len(status_messages) - 1)]
                await _send_reply(service_url, conversation_id, reply_to_id, msg)
                msg_idx += 1

    keepalive_task = asyncio.create_task(_keepalive())

    user = user or {}
    start_time = time.perf_counter()

    # Fast-path: classify intent with Haiku before running the full RAG pipeline
    request_log_context = _log_context(conversation_id, user)

    intent, fast_reply = await _classify_intent(text, request_log_context)

    if intent != "search" and fast_reply:
        keepalive_active = False
        keepalive_task.cancel()
        elapsed_ms = int((time.perf_counter() - start_time) * 1000)
        # Still persist to history for conversational continuity
        history = await load_history(conversation_id)
        await save_history(conversation_id, history + [
            {"role": "user", "content": text},
            {"role": "assistant", "content": fast_reply},
        ])
        await log_interaction(
            event_type="greeting",
            conversation_id=conversation_id,
            query=text,
            intent=intent,
            response_text=fast_reply,
            duration_ms=elapsed_ms,
            **user,
        )
        await _send_reply_logged(
            service_url,
            conversation_id,
            reply_to_id,
            fast_reply,
            phase="final",
            log_context=request_log_context,
        )
        return

    reply_text = ""
    has_citations = False
    citations_count = 0
    chunks_retrieved = 0
    query_succeeded = False
    history = await load_history(conversation_id)

    try:
        result = await generate_response(question=text, conversation_history=history)
        reply_text = _format_response(
            result.answer,
            [c.model_dump() for c in result.citations],
        )
        query_succeeded = True
        has_citations = bool(result.citations)
        citations_count = len(result.citations)
        chunks_retrieved = 15  # hardcoded top-k in search_engine
        # Persist updated history; store raw question (not RAG-augmented prompt)
        await save_history(conversation_id, history + [
            {"role": "user", "content": text},
            {"role": "assistant", "content": result.answer},
        ])
        elapsed_ms = int((time.perf_counter() - start_time) * 1000)
        await log_interaction(
            event_type="query",
            conversation_id=conversation_id,
            query=text,
            intent="search",
            response_text=result.answer,
            citations_count=citations_count,
            chunks_retrieved=chunks_retrieved,
            duration_ms=elapsed_ms,
            **user,
        )
    except Exception:
        logger.exception("rag_query_failed", text=text[:100], **request_log_context)
        elapsed_ms = int((time.perf_counter() - start_time) * 1000)
        reply_text = (
            "I'm sorry, I encountered an error while searching the For Heaven's Sake "
            "podcast archives. Please try again in a moment."
        )
        await log_interaction(
            event_type="error",
            conversation_id=conversation_id,
            query=text,
            duration_ms=elapsed_ms,
            error="rag_query_failed",
            **user,
        )
    finally:
        keepalive_active = False
        keepalive_task.cancel()

    final_reply_id = await _send_reply_logged(
        service_url,
        conversation_id,
        reply_to_id,
        reply_text,
        phase="final",
        log_context=request_log_context,
    )

    if query_succeeded and has_citations:
        try:
            await _send_reply_logged(
                service_url,
                conversation_id,
                final_reply_id or reply_to_id,
                "",
                phase="feedback_prompt",
                log_context=request_log_context,
                attachments=[_build_feedback_sentiment_card()],
            )
        except Exception:
            # The answer already succeeded; do not fail the turn if the optional
            # follow-up feedback card cannot be rendered or delivered.
            pass


async def _run_message_flow(
    service_url: str,
    conversation_id: str,
    reply_to_id: str,
    text: str,
    user: dict | None = None,
    *,
    send_ack: bool = True,
) -> None:
    """Send the optional ack, then run the async reply flow."""
    request_log_context = _log_context(conversation_id, user)
    logger.info(
        "bot_message_flow_started",
        text_length=len(text),
        text_preview=text[:80],
        send_ack=send_ack,
        **request_log_context,
    )

    if send_ack and len(text) > 30:
        try:
            await _send_reply_logged(
                service_url,
                conversation_id,
                reply_to_id,
                ASYNC_ACK_TEXT,
                phase="ack",
                log_context=request_log_context,
            )
        except Exception:
            # Preserve the final-answer path even if the non-essential ack fails.
            pass

    await _process_and_reply(service_url, conversation_id, reply_to_id, text, user)


def _extract_user(activity: dict) -> dict:
    """Extract user identity fields from a Bot Framework activity."""
    from_obj = activity.get("from", {})
    return {
        "user_id": from_obj.get("aadObjectId", from_obj.get("id", "")),
        "user_name": from_obj.get("name", ""),
        "tenant_id": activity.get("conversation", {}).get("tenantId", ""),
    }


async def _handle_feedback_submission(
    activity: dict,
    conversation_id: str,
    user: dict,
) -> tuple[str, str] | None:
    """Log feedback submissions and return (source, feedback_value) when handled."""
    parsed = _parse_feedback_submission(activity)
    if not parsed:
        return None

    feedback_value, feedback_note, feedback_source = parsed
    feedback_target_id = activity.get("replyToId", "")

    logger.info(
        "user_feedback_received",
        activity_name=activity.get("name", ""),
        feedback=feedback_value,
        feedback_note_preview=feedback_note[:120],
        feedback_source=feedback_source,
        feedback_target_id=_short_id(feedback_target_id),
        **_log_context(conversation_id, user),
    )
    if feedback_source in ("legacy_card", "sentiment_card", "native_feedback_loop"):
        await log_interaction(
            event_type="feedback",
            conversation_id=conversation_id,
            feedback_value=feedback_value,
            feedback_note=feedback_note,
            related_activity_id=feedback_target_id,
            **user,
        )
    elif feedback_source == "note_card" and feedback_note:
        await log_interaction(
            event_type="feedback_note",
            conversation_id=conversation_id,
            feedback_value=feedback_value,
            feedback_note=feedback_note,
            related_activity_id=feedback_target_id,
            **user,
        )
    return feedback_source, feedback_value


async def handle_activity(activity: dict) -> dict | None:
    """Process an incoming Bot Framework activity from M365 Copilot."""
    activity_type = activity.get("type", "")
    service_url = activity.get("serviceUrl", "")
    conversation_id = activity.get("conversation", {}).get("id", "")
    activity_id = activity.get("id", "")
    user = _extract_user(activity)

    if activity_type == "message":
        text = (activity.get("text") or "").strip()
        delivery_mode = activity.get("deliveryMode", "")

        # Handle Adaptive Card Action.Submit (arrives as message with empty text + value)
        if not text:
            handled_feedback = await _handle_feedback_submission(activity, conversation_id, user)
            if handled_feedback:
                feedback_source, feedback_value = handled_feedback
                if feedback_source == "sentiment_card":
                    await _send_reply_logged(
                        service_url,
                        conversation_id,
                        activity.get("replyToId", activity_id),
                        "",
                        phase="feedback_note_prompt",
                        log_context=_log_context(conversation_id, user),
                        attachments=[_build_feedback_note_card(feedback_value)],
                    )
                elif feedback_source in ("legacy_card", "note_card"):
                    await _send_reply_logged(
                        service_url,
                        conversation_id,
                        activity_id,
                        "Thank you for your feedback.",
                        phase="feedback_ack",
                        log_context=_log_context(conversation_id, user),
                    )
                return None
            return None

        logger.info(
            "bot_message_received",
            delivery_mode=delivery_mode,
            text_length=len(text),
            text_preview=text[:80],
            **_log_context(conversation_id, user),
        )

        inline_ack = delivery_mode == "expectReplies"

        # Fire-and-forget: return the webhook response immediately, then send the
        # ack and final reply from the background flow.
        _schedule_background_task(
            _run_message_flow(
                service_url,
                conversation_id,
                activity_id,
                text,
                user,
                send_ack=not inline_ack,
            ),
            task_name="message_flow",
            log_context=_log_context(conversation_id, user),
        )
        if inline_ack:
            return {
                "status": 200,
                "body": {
                    "activities": [
                        _build_reply_activity(activity_id, ASYNC_ACK_TEXT),
                    ],
                },
            }

    elif activity_type == "conversationUpdate":
        members_added = activity.get("membersAdded", [])
        recipient_id = activity.get("recipient", {}).get("id", "")
        for member in members_added:
            if member.get("id") != recipient_id:
                welcome = (
                    "Welcome! I'm the **For Heaven's Sake** Podcast Assistant, "
                    "an AI-powered search tool for the FHS podcast by the Shalom Hartman Institute.\n\n"
                    "Ask me anything about the podcast \u2014 topics discussed, what the hosts said, "
                    "specific episodes, or themes across the series. I'll point you to the exact "
                    "moments in the episodes with YouTube links."
                )
                starters = [
                    "What topics have been covered recently?",
                    "Which episodes discuss Jewish pluralism?",
                    "What is Yossi's view on diaspora-Israel relations?",
                    "How do Donniel and Yossi differ on religion?",
                    "What did the hosts say about the war in Gaza?",
                ]
                await _send_reply(
                    service_url, conversation_id, activity_id, welcome,
                    suggested_actions=starters,
                )
                await log_interaction(
                    event_type="welcome",
                    conversation_id=conversation_id,
                    **user,
                )

    elif activity_type == "invoke":
        # Handle invoke-based Adaptive Card submissions (some clients use invoke)
        if await _handle_feedback_submission(activity, conversation_id, user):
            return {"status": 200, "body": {}}
        return {"status": 200, "body": {}}

    return None
