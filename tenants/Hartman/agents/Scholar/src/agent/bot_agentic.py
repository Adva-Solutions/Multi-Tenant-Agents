"""Agentic conversational handler — drives the MAF HandoffBuilder workflow.

This module replaces the rule-based intent ladder in `_handle_message` with a
single workflow.run() call. The TriageAgent decides routing; specialists run
their workflows via @tool calls. Per-turn execution context (scholar id,
active project, attachments) is shared with stateless tools through
`src.agent.agents.context`.

Activated when `settings.workflow_mode == "agentic"`. The legacy ladder is
kept intact in `bot.py` as `_handle_message_legacy` for one-release rollback.
"""

from __future__ import annotations

from typing import Any

import structlog

from src.agent.agents.context import TurnContext, turn_context
from src.agent.inline_translation import (
    detect_inline_translation_request,
    handle_inline_translation_request,
)
from src.agent.workflow import build_scholar_workflow, get_checkpoint_storage

logger = structlog.get_logger()


def _build_user_message(text: str):
    """Build a MAF Message carrying the scholar's turn text."""
    from agent_framework import Message

    return Message(role="user", contents=[text])


def _extract_assistant_text(outputs: list[Any]) -> str:
    """Concatenate the assistant text from each agent output event.

    Each handoff agent emits an `AgentResponse` (or `AgentResponseUpdate`)
    as an output event. We keep only the textual content; tool-call payloads
    are surfaced via their human-readable confirmations (which the tools
    themselves return as strings).
    """
    parts: list[str] = []
    for out in outputs:
        text = ""
        for attr in ("text", "content", "message"):
            value = getattr(out, attr, None)
            if isinstance(value, str) and value.strip():
                text = value
                break
        if not text:
            messages = getattr(out, "messages", None)
            if messages:
                segments: list[str] = []
                for msg in messages:
                    if getattr(msg, "role", None) and str(msg.role).lower() != "assistant":
                        continue
                    msg_text = getattr(msg, "text", "") or ""
                    if not msg_text:
                        for content in getattr(msg, "contents", []) or []:
                            ctext = getattr(content, "text", "")
                            if ctext:
                                segments.append(ctext)
                    elif msg_text.strip():
                        segments.append(msg_text)
                text = "\n\n".join(s for s in segments if s.strip())
        if text and text.strip():
            parts.append(text.strip())

    if not parts:
        return ""
    seen: set[str] = set()
    deduped: list[str] = []
    for part in parts:
        if part in seen:
            continue
        seen.add(part)
        deduped.append(part)
    return "\n\n---\n\n".join(deduped) if len(deduped) > 1 else deduped[0]


async def _resolve_pending_attachments(
    text: str,
    attachments: list[dict],
    *,
    user_aad_id: str,
    user_graph_token: str,
    tenant_id: str,
    external_context: str = "",
) -> list:
    """Best-effort document resolution for attachments referenced this turn."""
    resolution_text = f"{text}\n\n{external_context.strip()}" if external_context.strip() else text
    if not attachments and not resolution_text:
        return []
    try:
        from src.documents.resolver import resolve_documents

        return await resolve_documents(
            user_message=resolution_text,
            user_graph_token=user_graph_token,
            user_aad_id=user_aad_id,
            tenant_id=tenant_id,
            attachments=attachments if attachments else None,
        )
    except Exception as exc:
        logger.warning("agentic_attachment_resolution_failed", error=str(exc))
        return []


async def handle_message_agentic(
    text: str,
    *,
    conversation_id: str,
    user_aad_id: str,
    user_display_name: str,
    user_graph_token: str,
    tenant_id: str,
    attachments: list[dict],
    user_channel_id: str = "",
    channel_id: str = "",
    external_context: str = "",
    audit_context: dict[str, object] | None = None,
) -> str:
    """Drive one user turn through the multi-agent workflow.

    Returns the assistant's reply text (markdown). Callers handle audit /
    delivery / reply send-out exactly as for the legacy path.
    """
    from src.agent.conversation import create_session, load_session, save_session
    from src.agent.repository import get_or_create_scholar_profile

    session = await load_session(conversation_id)
    if session is None:
        session = create_session(conversation_id)
        logger.info("session_created", conversation_id=conversation_id)
    else:
        logger.info("session_loaded", conversation_id=conversation_id)

    if not session.scholar_id and user_aad_id:
        session.scholar_id = user_aad_id
    if external_context and not session.external_context:
        session.external_context = external_context
    if audit_context is not None:
        audit_context["session_status_before"] = session.status.value
        audit_context["intent"] = "agentic"

    if user_aad_id:
        try:
            await get_or_create_scholar_profile(
                scholar_id=user_aad_id,
                display_name=user_display_name,
            )
        except Exception as exc:
            logger.warning("scholar_profile_bootstrap_failed", error=str(exc))

    inline_translation = detect_inline_translation_request(text)
    if inline_translation is not None:
        reply_text = await handle_inline_translation_request(
            inline_translation,
            session=session,
            scholar_id=session.scholar_id or user_aad_id,
        )
        await save_session(session)
        if audit_context is not None:
            audit_context["session_status_after"] = session.status.value
            audit_context["active_project_id"] = session.active_project_id
            audit_context["intent"] = "inline_translation"
        logger.info(
            "agentic_inline_translation_completed",
            conversation_id=conversation_id,
            active_project_id=session.active_project_id,
            reply_length=len(reply_text),
        )
        return reply_text

    resolved_attachments = await _resolve_pending_attachments(
        text,
        attachments,
        user_aad_id=user_aad_id,
        user_graph_token=user_graph_token,
        tenant_id=tenant_id,
        external_context=external_context,
    )

    workflow = build_scholar_workflow()
    storage = get_checkpoint_storage()

    turn = TurnContext(
        scholar_id=session.scholar_id or user_aad_id,
        active_project_id=session.active_project_id,
        conversation_id=conversation_id,
        display_name=user_display_name,
        tenant_id=tenant_id,
        user_graph_token=user_graph_token,
        user_channel_id=user_channel_id,
        channel_id=channel_id,
        attachments=resolved_attachments,
    )

    reply_text = ""
    new_request_id = ""
    new_checkpoint_id = ""

    with turn_context(turn):
        try:
            run_kwargs: dict[str, Any] = {}
            if storage is not None:
                run_kwargs["checkpoint_storage"] = storage

            user_message = _build_user_message(text)
            result = await workflow.run(
                user_message,
                **run_kwargs,
            )

            outputs = result.get_outputs()
            reply_text = _extract_assistant_text(outputs)

            # Normal chat turns are complete workflow runs. Do not treat
            # request-info events as a pending user response unless we add an
            # explicit request/response tool later; resuming via responses= for
            # completed turns corrupts the MAF runner.
            new_request_id = ""
        except Exception:
            logger.exception("agentic_workflow_failed", conversation_id=conversation_id)
            raise

    if storage is not None:
        try:
            latest = await storage.get_latest(workflow_name="scholar-workflow")
            if latest is not None:
                new_checkpoint_id = getattr(latest, "checkpoint_id", "") or ""
        except Exception as exc:
            logger.warning("checkpoint_lookup_failed", error=str(exc))

    if turn.active_project_id and turn.active_project_id != session.active_project_id:
        session.active_project_id = turn.active_project_id

    session.workflow_pending_request_id = new_request_id
    if new_checkpoint_id:
        session.workflow_checkpoint_id = new_checkpoint_id
    await save_session(session)

    if audit_context is not None:
        audit_context["session_status_after"] = session.status.value
        audit_context["active_project_id"] = session.active_project_id

    if not reply_text:
        reply_text = (
            "I've processed your message. Could you tell me a bit more about what you'd "
            "like to work on next?"
        )

    logger.info(
        "agentic_turn_completed",
        conversation_id=conversation_id,
        reply_length=len(reply_text),
        has_pending_request=bool(new_request_id),
        active_project_id=session.active_project_id,
    )
    return reply_text


__all__ = ["handle_message_agentic"]
