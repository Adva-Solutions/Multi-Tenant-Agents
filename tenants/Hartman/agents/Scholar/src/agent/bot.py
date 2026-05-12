"""Bot Framework handler — delegates to Agent Framework for LLM interactions.

Implements the Bot Framework v3 REST protocol using httpx.
Handles incoming activities from Azure Bot Service / M365 Copilot
and replies via the connector service URL.

Multi-turn conversation flow for scholarly article generation:
  Turn 1: Scholar provides docs + prompt → Ingest → Show plan → await approval
  Turn 2: Scholar approves/adjusts → Generate article (parallel sections)
  Turn 3: Scholar requests revisions → Regenerate section(s)
  Turn 4: Scholar says save → Format .docx → save to SharePoint
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog

from src.agent.auth import (
    build_oauth_card_attachment,
    exchange_graph_user_token,
    extract_graph_user_token,
    get_graph_sign_in_resource,
    get_graph_user_token_by_code,
    get_stored_graph_user_token,
)
from src.agent.channel import send_reply as _send_reply
from src.agent.channel import send_typing as _send_typing
from src.agent.delivery import (
    build_delivery_acknowledgement,
    build_delivery_in_progress_message,
    queue_delivery_job,
)
from src.agent.feedback import build_feedback_card, parse_feedback_submission
from src.agent.manager_reports import (
    build_interaction_audit_id,
    record_interaction_audit,
    record_interaction_feedback,
    summarize_inbound_attachments,
)
from src.common.config import settings
from src.common.graph_mail import resolve_mailbox_for_user_token
from src.common.logging import bind_log_context, clear_log_context
from src.common.models import (
    ChatMessage,
    DeliveryJobKind,
    IntentClassificationPayload,
    OutputArtifactAudit,
    PipelineStatus,
)
from src.llm.base import LLMRefusalError, is_retryable_llm_error

if TYPE_CHECKING:
    from src.common.models import ReshitArticle, SessionState

logger = structlog.get_logger()
_SIGN_IN_PROMPT_SENT = "__SIGN_IN_PROMPT_SENT__"


async def _append_session_messages(conversation_id: str, user_text: str, assistant_text: str) -> None:
    from src.agent.conversation import load_session, save_session

    session = await load_session(conversation_id)
    if session is None:
        return

    new_messages: list[ChatMessage] = []
    if user_text.strip():
        new_messages.append(ChatMessage(role="user", content=user_text))
    if assistant_text.strip():
        new_messages.append(ChatMessage(role="assistant", content=assistant_text))
    if not new_messages:
        return

    session.messages.extend(new_messages)
    session.messages = session.messages[-20:]
    await save_session(session)


def _truncate_text(value: str, limit: int | None = None) -> str:
    max_len = limit or settings.log_user_content_max_chars
    if len(value) <= max_len:
        return value
    return value[:max_len] + "...[truncated]"


def _serialize_json(value: object, limit: int | None = None) -> str:
    max_len = limit or settings.log_attachment_payload_max_chars
    rendered = json.dumps(value, default=str, ensure_ascii=False)
    if len(rendered) <= max_len:
        return rendered
    return rendered[:max_len] + "...[truncated]"


def _summarize_attachments(attachments: list[dict]) -> list[dict]:
    summaries: list[dict] = []
    for attachment in attachments:
        content = attachment.get("content")
        content_url = attachment.get("contentUrl")
        summaries.append(
            {
                "name": attachment.get("name"),
                "contentType": attachment.get("contentType"),
                "has_content": bool(content),
                "content_chars": len(content) if isinstance(content, str) else 0,
                "has_content_url": bool(content_url),
                "content_url_preview": _truncate_text(content_url or "", 300) if content_url else "",
            }
        )
    return summaries


def _extract_tenant_id(activity: dict) -> str:
    """Best-effort tenant extraction for cross-tenant audit debugging."""
    conversation = activity.get("conversation")
    if isinstance(conversation, dict):
        tenant_id = str(conversation.get("tenantId") or "").strip()
        if tenant_id:
            return tenant_id

    channel_data = activity.get("channelData")
    if isinstance(channel_data, dict):
        tenant = channel_data.get("tenant")
        if isinstance(tenant, dict):
            tenant_id = str(tenant.get("id") or tenant.get("tenantId") or "").strip()
            if tenant_id:
                return tenant_id
        tenant_id = str(channel_data.get("tenantId") or "").strip()
        if tenant_id:
            return tenant_id

    return ""


def _extract_attachment_candidates(activity: dict) -> list[dict]:
    """Collect file-like payloads from multiple Bot/Teams/Copilot locations."""
    candidates: list[dict] = []
    seen: set[str] = set()

    def _maybe_add(raw: object) -> None:
        if not isinstance(raw, dict):
            return
        key = _serialize_json(raw, 2000)
        if key in seen:
            return
        seen.add(key)
        candidates.append(raw)

    def _looks_like_attachment(raw: dict) -> bool:
        if raw.get("contentUrl"):
            return True
        content = raw.get("content")
        if isinstance(content, dict) and any(
            content.get(field) for field in ("downloadUrl", "contentUrl", "fileDownloadInfo", "fileType")
        ):
            return True
        content_type = str(raw.get("contentType") or "").lower()
        if content_type and (
            content_type.startswith("application/")
            or content_type.startswith("text/")
            or "attachment" in content_type
            or "file" in content_type
        ):
            return True
        return bool(raw.get("name")) and isinstance(content, dict)

    def _walk(raw: object) -> None:
        if isinstance(raw, dict):
            if _looks_like_attachment(raw):
                _maybe_add(raw)
            for value in raw.values():
                _walk(value)
        elif isinstance(raw, list):
            for item in raw:
                _walk(item)

    top_level = activity.get("attachments")
    if isinstance(top_level, list):
        for item in top_level:
            _maybe_add(item)

    for container_key in ("value", "channelData"):
        container = activity.get(container_key)
        if not isinstance(container, dict):
            continue
        for list_key in ("attachments", "files"):
            nested = container.get(list_key)
            if isinstance(nested, list):
                for item in nested:
                    _maybe_add(item)

    entities = activity.get("entities")
    if isinstance(entities, list):
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            if any(
                entity.get(field)
                for field in ("contentUrl", "downloadUrl", "fileDownloadInfo", "contentType")
            ):
                _maybe_add(entity)

    for container_key in ("value", "channelData"):
        _walk(activity.get(container_key))

    return candidates


def _document_resolution_text(text: str, external_context: str = "") -> str:
    """Combine explicit turn text with M365 work context for file lookup."""
    if external_context.strip():
        return f"{text}\n\n{external_context.strip()}"
    return text


def _is_document_summary_request(text: str, *, has_documents: bool) -> bool:
    """Detect simple file-summary turns that should not enter article planning."""
    if not has_documents:
        return False
    lowered = (text or "").lower()
    if any(cue in lowered for cue in ("translate", "translation", "draft", "generate", "article", "section")):
        return False
    return any(
        cue in lowered
        for cue in (
            "summarize",
            "summarise",
            "summary",
            "what is in",
            "what's in",
            "read this",
            "explain",
            "תקצר",
            "סכם",
            "סיכום",
        )
    )


def _is_document_section_draft_request(text: str, *, has_documents: bool) -> bool:
    """Detect attached-document section drafts that need extracted source text."""
    if not has_documents:
        return False
    lowered = (text or "").lower()
    if any(cue in lowered for cue in ("translate", "translation", "full article", "full draft")):
        return False
    current_file_cue = any(
        cue in lowered
        for cue in (
            ".pdf",
            ".docx",
            ".pptx",
            ".txt",
            "attached",
            "this pdf",
            "this document",
            "this file",
        )
    )
    if not current_file_cue:
        return False
    return "section" in lowered and any(cue in lowered for cue in ("draft", "write", "compose"))


def _is_document_full_article_request(text: str, *, has_documents: bool) -> bool:
    """Detect direct requests to generate a full draft from attached documents."""
    if not has_documents:
        return False
    lowered = (text or "").lower()
    if any(cue in lowered for cue in ("translate", "translation", "summarize", "summary")):
        return False
    current_file_cue = any(
        cue in lowered
        for cue in (
            ".pdf",
            ".docx",
            ".pptx",
            ".txt",
            "attached",
            "this pdf",
            "this document",
            "this file",
        )
    )
    if not current_file_cue:
        return False
    return any(
        cue in lowered
        for cue in (
            "full article",
            "full draft",
            "complete article",
            "generate an article",
            "generate a draft",
            "draft an article",
        )
    )


def _source_excerpt_block(full_texts: dict[str, str], *, max_chars: int = 45_000) -> str:
    """Build a bounded source block for direct section drafting."""
    parts: list[str] = []
    remaining = max_chars
    for doc_id, text in full_texts.items():
        if remaining <= 0:
            break
        excerpt = text[:remaining]
        parts.append(f"--- {doc_id} ---\n{excerpt}")
        remaining -= len(excerpt)
    return "\n\n".join(parts)


async def _handle_document_section_draft_request(
    *,
    text: str,
    resolution_text: str,
    conversation_id: str,
    activity_id: str,
    attachments: list[dict],
    service_url: str,
    user_aad_id: str,
    user_graph_token: str,
    tenant_id: str,
    audit_context: dict[str, object] | None,
) -> str:
    """Draft a short section from attached documents after deterministic extraction."""
    from src.agent.conversation import create_session, load_session, save_session
    from src.agent.manager_reports import summarize_resolved_documents
    from src.documents.resolver import resolve_documents
    from src.llm.factory import create_provider, create_stage0_fallback_provider
    from src.pipeline.orchestrator import run_stage0

    session = await load_session(conversation_id)
    if session is None:
        session = create_session(conversation_id)
    if user_aad_id and not session.scholar_id:
        session.scholar_id = user_aad_id
    if audit_context is not None:
        audit_context["intent"] = "document_section_draft"
        audit_context["session_status_before"] = session.status.value

    if service_url and conversation_id:
        await _send_reply(
            service_url,
            conversation_id,
            activity_id,
            "I found the PDF. I'm extracting its text so the section draft is grounded in the source.",
        )

    documents = await resolve_documents(
        user_message=resolution_text,
        user_graph_token=user_graph_token,
        user_aad_id=user_aad_id,
        tenant_id=tenant_id,
        attachments=attachments,
    )
    if audit_context is not None:
        audit_context["resolved_documents"] = summarize_resolved_documents(documents)
    if not documents:
        return "I couldn't read any attached DOCX, PDF, PPTX, or TXT files for this draft."

    stage0_provider = create_provider(stage="stage0")
    fallback_provider = create_stage0_fallback_provider(getattr(stage0_provider, "model", ""))
    registry, full_texts = await run_stage0(documents, stage0_provider, fallback_provider=fallback_provider)
    session.registry = registry
    session.full_texts = full_texts
    session.user_prompt = text
    session.status = PipelineStatus.completed
    await save_session(session)

    source_block = _source_excerpt_block(full_texts)
    provider = create_provider(stage="stage2")
    draft = await provider.complete(
        system_prompt=(
            "You are a scholarly editor for Reshit. Draft only from the supplied source text. "
            "Do not claim access to missing materials. Write polished academic prose."
        ),
        user_message=(
            f"User request:\n{text}\n\n"
            "Document source text:\n"
            f"{source_block}\n\n"
            "Write the requested section now. Use a section title and four substantial paragraphs."
        ),
        response_format="text",
        max_tokens=1800,
        temperature=0.3,
    )
    if audit_context is not None:
        audit_context["session_status_after"] = session.status.value
    return str(draft).strip()


async def _handle_document_full_article_request(
    *,
    text: str,
    resolution_text: str,
    conversation_id: str,
    activity_id: str,
    attachments: list[dict],
    service_url: str,
    user_aad_id: str,
    user_graph_token: str,
    tenant_id: str,
    external_context: str,
    audit_context: dict[str, object] | None,
) -> str:
    """Run the full article pipeline immediately for explicit full-draft requests."""
    from src.agent.conversation import create_session, load_session, save_session
    from src.agent.manager_reports import summarize_resolved_documents
    from src.documents.resolver import resolve_documents
    from src.llm.factory import create_provider, create_stage0_fallback_provider
    from src.pipeline.orchestrator import run_stage0, run_stage1, run_stage2

    session = await load_session(conversation_id)
    if session is None:
        session = create_session(conversation_id)
    if user_aad_id and not session.scholar_id:
        session.scholar_id = user_aad_id
    if external_context and not session.external_context:
        session.external_context = external_context
    if audit_context is not None:
        audit_context["intent"] = "document_full_article"
        audit_context["session_status_before"] = session.status.value

    async def send_progress(message: str) -> None:
        if service_url and conversation_id:
            await _send_reply(service_url, conversation_id, activity_id, message)

    await send_progress("I found the PDF. I'm extracting it and building the article draft from the source.")
    documents = await resolve_documents(
        user_message=resolution_text,
        user_graph_token=user_graph_token,
        user_aad_id=user_aad_id,
        tenant_id=tenant_id,
        attachments=attachments,
    )
    if audit_context is not None:
        audit_context["resolved_documents"] = summarize_resolved_documents(documents)
    if not documents:
        return "I couldn't read any attached DOCX, PDF, PPTX, or TXT files for this article draft."

    stage0_provider = create_provider(stage="stage0")
    fallback_provider = create_stage0_fallback_provider(getattr(stage0_provider, "model", ""))
    registry, full_texts = await run_stage0(documents, stage0_provider, fallback_provider=fallback_provider)
    await send_progress("I extracted the source. I'm creating the article plan and drafting from it now.")
    plan = await run_stage1(
        registry,
        text,
        create_provider(stage="stage1"),
        external_context=session.external_context,
    )
    article = await run_stage2(
        plan,
        registry,
        full_texts,
        text,
        create_provider(stage="stage2"),
        external_context=session.external_context,
        progress_callback=send_progress,
        abstract_provider=create_provider(stage="abstract"),
    )
    session.registry = registry
    session.full_texts = full_texts
    session.plan = plan
    session.article = article
    session.user_prompt = text
    session.status = PipelineStatus.completed
    await save_session(session)
    if audit_context is not None:
        audit_context["session_status_after"] = session.status.value
    return _format_article_response(article)


def _build_feedback_attachments(audit_context: dict[str, object] | None) -> list[dict] | None:
    """Build a targeted feedback card when the current reply requests one."""
    if not audit_context:
        return None
    junction = str(audit_context.get("feedback_junction") or "").strip().lower()
    audit_record_id = str(audit_context.get("audit_record_id") or "").strip()
    audit_date = str(audit_context.get("audit_date") or "").strip()
    if not (junction and audit_record_id and audit_date):
        return None
    return [
        build_feedback_card(
            junction=junction,
            audit_record_id=audit_record_id,
            audit_date=audit_date,
        )
    ]


def _normalize_user_intent(value: str) -> str:
    from src.agent.conversation import UserIntent

    normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
    allowed = {
        UserIntent.START,
        UserIntent.APPROVE,
        UserIntent.REVISE,
        UserIntent.ADD_DOCS,
        UserIntent.SAVE,
        UserIntent.OTHER,
    }
    return normalized if normalized in allowed else UserIntent.OTHER


def _clamp_intent_for_session(intent: str, *, session: SessionState) -> str:
    from src.agent.conversation import UserIntent

    normalized = _normalize_user_intent(intent)
    if normalized == UserIntent.APPROVE and not (session.plan and session.registry):
        return UserIntent.OTHER
    if normalized == UserIntent.SAVE and session.article is None:
        return UserIntent.OTHER
    return normalized


async def _resolve_turn_intent(
    text: str,
    session: SessionState,
    *,
    has_attachments: bool,
) -> str:
    """Classify turn intent with an LLM first, then fall back to rules."""
    from src.agent.conversation import detect_intent
    from src.llm.factory import create_provider

    rule_intent = _clamp_intent_for_session(
        detect_intent(text, session.status, has_attachments=has_attachments),
        session=session,
    )
    try:
        provider = create_provider(stage="intent")
        system_prompt = (
            "Classify the user's intent for a scholarly writing bot. "
            "Return JSON only. "
            "Valid intents are: start, approve, revise, add_docs, save, other.\n\n"
            "Use 'start' when the user is beginning a workflow with source materials.\n"
            "Use 'add_docs' when the user is adding more materials to an existing workflow.\n"
            "Use 'approve' only when the user is clearly approving an existing plan.\n"
            "Use 'revise' when the user is asking to change a plan or article.\n"
            "Use 'save' only when the user wants export, email, download, or save.\n"
            "Use 'other' for ordinary chat or unclear intent.\n\n"
            "Set confidence between 0 and 1."
        )
        user_message = (
            f"USER MESSAGE:\n{text}\n\n"
            f"SESSION STATUS: {session.status.value}\n"
            f"HAS ATTACHMENTS: {has_attachments}\n"
            f"HAS PLAN: {bool(session.plan)}\n"
            f"HAS ARTICLE: {bool(session.article)}\n"
            f"RULE-BASED BASELINE: {rule_intent}\n"
        )
        result = await provider.complete(
            system_prompt=system_prompt,
            user_message=user_message,
            response_format="json",
            max_tokens=120,
            temperature=0.0,
            response_model=IntentClassificationPayload,
        )
        payload = IntentClassificationPayload.model_validate(result)
        llm_intent = _clamp_intent_for_session(payload.intent, session=session)
        final_intent = (
            llm_intent
            if payload.confidence >= settings.intent_classifier_min_confidence
            else rule_intent
        )
        logger.info(
            "turn_intent_classified",
            session_status=session.status.value,
            rule_intent=rule_intent,
            llm_intent=llm_intent,
            final_intent=final_intent,
            confidence=payload.confidence,
            provider_model=getattr(provider, "model", ""),
        )
        return final_intent
    except Exception as exc:
        logger.warning(
            "turn_intent_classifier_failed",
            session_status=session.status.value,
            rule_intent=rule_intent,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        return rule_intent


async def _resolve_user_display_name(user_display_name: str, user_graph_token: str) -> str:
    """Best-effort display-name enrichment from a delegated Graph token."""
    if user_display_name.strip():
        return user_display_name.strip()
    token = user_graph_token.strip()
    if not token:
        return ""
    try:
        mailbox = await resolve_mailbox_for_user_token(token)
    except Exception:
        logger.warning("user_display_name_resolution_failed", exc_info=True)
        return ""
    resolved = mailbox.display_name.strip()
    if resolved:
        logger.info("user_display_name_resolved", user_display_name=resolved)
    return resolved


async def _conversational_reply(
    text: str,
    conversation_id: str,
    session: SessionState,
) -> str:
    """Handle conversational fallback, preferring the agent path when available."""
    try:
        logger.info(
            "conversation_reply_started",
            conversation_id=conversation_id,
            session_status=session.status.value,
            text_length=len(text),
        )
        from src.agent.scholar_agent import get_scholar_chat_agent

        agent = get_scholar_chat_agent()
        agent_session = agent.create_session(session_id=conversation_id)
        agent_session.state["scholar_session"] = session.model_dump()

        stream = agent.run(text, session=agent_session, stream=True)
        async for _ in stream:
            pass
        response = await stream.get_final_response()
        logger.info(
            "conversation_reply_completed",
            conversation_id=conversation_id,
            path="agent_framework",
            response_length=len(response.text),
        )
        return response.text
    except Exception:
        logger.exception("conversational_agent_unavailable", conversation_id=conversation_id)

        from src.llm.factory import create_provider
        from src.pipeline.prompts import load_conversation_prompt

        provider = create_provider(stage="conversation")
        session_lines = [f"Current status: {session.status.value}"]
        if session.user_prompt:
            session_lines.append(f"Original user request: {session.user_prompt[:1000]}")
        if session.external_context:
            session_lines.append(f"Prior chat context: {session.external_context[:1000]}")
        if session.plan:
            session_lines.append(f"Current thesis: {session.plan.thesis[:1000]}")
        if session.article:
            session_lines.append(
                f"Completed article exists with {len(session.article.body.sections)} sections."
            )

        system_prompt = load_conversation_prompt().replace(
            "{session_context}",
            "\n".join(session_lines),
        )
        response = await provider.complete(
            system_prompt=system_prompt,
            user_message=text,
            response_format="text",
            max_tokens=2000,
            temperature=0.4,
        )
        rendered = response if isinstance(response, str) else str(response)
        logger.info(
            "conversation_reply_completed",
            conversation_id=conversation_id,
            path="llm_fallback",
            response_length=len(rendered),
        )
        return rendered


async def _handle_message(
    text: str,
    conversation_id: str,
    activity_id: str,
    attachments: list[dict],
    service_url: str,
    user_aad_id: str = "",
    user_channel_id: str = "",
    channel_id: str = "",
    user_display_name: str = "",
    user_graph_token: str = "",
    tenant_id: str = "",
    external_context: str = "",
    audit_context: dict[str, object] | None = None,
) -> str:
    """Dispatch to the agentic workflow or the legacy intent ladder.

    Selection is governed by `settings.workflow_mode`:
      * "agentic" (default) — single workflow.run() call into the HandoffBuilder mesh.
      * "legacy"            — the original detect_intent / _resolve_turn_intent ladder
                              kept intact for one release as a rollback.
    """
    from src.agent.conversation import _has_file_indicators
    from src.agent.document_translation_intent import detect_document_translation_request

    current_turn_has_document_reference = bool(attachments) or _has_file_indicators(text, False)
    resolution_text = _document_resolution_text(text, external_context)
    has_document_reference = current_turn_has_document_reference or _has_file_indicators(external_context, False)
    document_translation = detect_document_translation_request(
        text,
        has_attachments=has_document_reference,
    )
    if document_translation is not None:
        from src.agent.conversation import create_session, load_session
        from src.agent.document_translation_delivery import (
            build_document_translation_acknowledgement,
            build_document_translation_in_progress_message,
            queue_document_translation_job,
        )
        from src.agent.manager_reports import summarize_resolved_documents
        from src.documents.resolver import resolve_documents

        session = await load_session(conversation_id)
        if session is None:
            session = create_session(conversation_id)
        if user_aad_id and not session.scholar_id:
            session.scholar_id = user_aad_id
        if audit_context is not None:
            audit_context["intent"] = "document_translation"
            audit_context["session_status_before"] = session.status.value
        if session.document_translation_job is not None and session.document_translation_job.status.value in {
            "queued",
            "submitted",
            "translating",
            "downloading",
            "emailing",
        }:
            if audit_context is not None:
                audit_context["session_status_after"] = session.status.value
            return build_document_translation_in_progress_message()
        if not settings.document_translation_batch_enabled:
            if audit_context is not None:
                audit_context["session_status_after"] = session.status.value
                audit_context["error_details"] = "Batch document translation is not configured."
            return (
                "Microsoft document translation is configured for this app, but the durable "
                "Blob-backed translation queue is not configured yet. Set the translation "
                "Blob Storage settings and try again."
            )
        documents = await resolve_documents(
            user_message=text if current_turn_has_document_reference else resolution_text,
            user_graph_token=user_graph_token,
            user_aad_id=user_aad_id,
            tenant_id=tenant_id,
            attachments=attachments,
        )
        if audit_context is not None:
            audit_context["resolved_documents"] = summarize_resolved_documents(documents)
        if not documents:
            if audit_context is not None:
                audit_context["session_status_after"] = session.status.value
            return "I couldn't read any attached DOCX, PDF, PPTX, or TXT files to translate."
        job = await queue_document_translation_job(
            session,
            documents=documents,
            target_language=document_translation.target_language,
            source_language=document_translation.source_language,
            service_url=service_url,
            reply_to_activity_id=activity_id,
            user_aad_id=user_aad_id,
            user_channel_id=user_channel_id,
            channel_id=channel_id,
            tenant_id=tenant_id,
            audit_record_id=str(audit_context.get("audit_record_id", "")) if audit_context else "",
            audit_date=str(audit_context.get("audit_date", "")) if audit_context else "",
        )
        if audit_context is not None:
            audit_context["session_status_after"] = session.status.value
            audit_context["output_artifacts"] = [
                OutputArtifactAudit(
                    artifact_kind="translated_document",
                    filename=item.translated_filename,
                    delivery_method="email",
                    status="queued",
                )
                for item in job.files
            ]
        return build_document_translation_acknowledgement(job)

    if _is_document_summary_request(text, has_documents=has_document_reference):
        from src.agent.conversation import create_session, format_document_summary, load_session, save_session
        from src.agent.manager_reports import summarize_resolved_documents
        from src.documents.resolver import resolve_documents
        from src.llm.factory import create_provider, create_stage0_fallback_provider
        from src.pipeline.orchestrator import run_stage0

        session = await load_session(conversation_id)
        if session is None:
            session = create_session(conversation_id)
        if user_aad_id and not session.scholar_id:
            session.scholar_id = user_aad_id
        if audit_context is not None:
            audit_context["intent"] = "document_summary"
            audit_context["session_status_before"] = session.status.value

        documents = await resolve_documents(
            user_message=resolution_text,
            user_graph_token=user_graph_token,
            user_aad_id=user_aad_id,
            tenant_id=tenant_id,
            attachments=attachments,
        )
        if audit_context is not None:
            audit_context["resolved_documents"] = summarize_resolved_documents(documents)

        provider = create_provider(stage="stage0")
        fallback_provider = create_stage0_fallback_provider(getattr(provider, "model", ""))
        registry, full_texts = await run_stage0(documents, provider, fallback_provider=fallback_provider)

        session.registry = registry
        session.full_texts = full_texts
        session.status = PipelineStatus.awaiting_approval
        await save_session(session)

        if audit_context is not None:
            audit_context["session_status_after"] = session.status.value
        return format_document_summary(registry)

    if _is_document_section_draft_request(text, has_documents=has_document_reference):
        return await _handle_document_section_draft_request(
            text=text,
            resolution_text=resolution_text,
            conversation_id=conversation_id,
            activity_id=activity_id,
            attachments=attachments,
            service_url=service_url,
            user_aad_id=user_aad_id,
            user_graph_token=user_graph_token,
            tenant_id=tenant_id,
            audit_context=audit_context,
        )

    if _is_document_full_article_request(text, has_documents=has_document_reference):
        return await _handle_document_full_article_request(
            text=text,
            resolution_text=resolution_text,
            conversation_id=conversation_id,
            activity_id=activity_id,
            attachments=attachments,
            service_url=service_url,
            user_aad_id=user_aad_id,
            user_graph_token=user_graph_token,
            tenant_id=tenant_id,
            external_context=external_context,
            audit_context=audit_context,
        )

    if settings.workflow_mode.lower() == "agentic":
        from src.agent.bot_agentic import handle_message_agentic

        return await handle_message_agentic(
            text,
            conversation_id=conversation_id,
            user_aad_id=user_aad_id,
            user_display_name=user_display_name,
            user_graph_token=user_graph_token,
            tenant_id=tenant_id,
            attachments=attachments,
            user_channel_id=user_channel_id,
            channel_id=channel_id,
            external_context=external_context,
            audit_context=audit_context,
        )

    return await _handle_message_legacy(
        text=text,
        conversation_id=conversation_id,
        activity_id=activity_id,
        attachments=attachments,
        service_url=service_url,
        user_aad_id=user_aad_id,
        user_channel_id=user_channel_id,
        channel_id=channel_id,
        user_display_name=user_display_name,
        user_graph_token=user_graph_token,
        tenant_id=tenant_id,
        external_context=external_context,
        audit_context=audit_context,
    )


async def _handle_message_legacy(
    text: str,
    conversation_id: str,
    activity_id: str,
    attachments: list[dict],
    service_url: str,
    user_aad_id: str = "",
    user_channel_id: str = "",
    channel_id: str = "",
    user_display_name: str = "",
    user_graph_token: str = "",
    tenant_id: str = "",
    external_context: str = "",
    audit_context: dict[str, object] | None = None,
) -> str:
    """Legacy multi-turn orchestrator (intent ladder + 3-stage pipeline)."""
    from src.agent.conversation import (
        UserIntent,
        create_session,
        format_plan_summary,
        format_registry_summary,
        load_session,
        save_session,
    )
    from src.documents.resolver import resolve_documents
    from src.llm.factory import create_provider, create_stage0_fallback_provider
    from src.pipeline.orchestrator import compute_fast_path_threshold, run_stage0, run_stage1, run_stage2

    session = await load_session(conversation_id)
    if session is None:
        session = create_session(conversation_id)
        logger.info("session_created", conversation_id=conversation_id, status=session.status.value)
    else:
        logger.info("session_loaded", conversation_id=conversation_id, status=session.status.value)
    if audit_context is not None:
        audit_context["session_status_before"] = session.status.value

    if external_context and not session.external_context:
        session.external_context = external_context

    has_attachments = bool(attachments)
    intent = await _resolve_turn_intent(text, session, has_attachments=has_attachments)
    if audit_context is not None:
        audit_context["intent"] = intent
    logger.info(
        "message_handling_started",
        conversation_id=conversation_id,
        session_status=session.status.value,
        intent=intent,
        has_attachments=has_attachments,
        attachment_count=len(attachments),
        external_context_length=len(external_context),
        text_length=len(text),
    )

    if (
        settings.doc_delivery_enabled
        and session.delivery_job is not None
        and session.delivery_job.status.value in {"queued", "generating", "rendering_docx", "emailing"}
        and intent in {UserIntent.APPROVE, UserIntent.OTHER, UserIntent.SAVE}
    ):
        await save_session(session)
        if audit_context is not None:
            audit_context["session_status_after"] = session.status.value
        return build_delivery_in_progress_message()

    can_queue_async_delivery = (
        settings.doc_delivery_enabled
        and bool(user_aad_id)
        and bool(user_channel_id)
        and bool(channel_id)
        and bool(service_url)
    )

    stage0_provider = create_provider(stage="stage0")
    stage0_fallback_provider = create_stage0_fallback_provider(getattr(stage0_provider, "model", ""))
    stage1_provider = create_provider(stage="stage1")
    stage2_provider = create_provider(stage="stage2")
    abstract_provider = create_provider(stage="abstract")
    fast_path_provider = create_provider(stage="fast_path")
    sent_progress_updates: set[str] = set()

    async def send_progress_update(message: str) -> None:
        if not service_url or not conversation_id or message in sent_progress_updates:
            return
        sent_progress_updates.add(message)
        logger.info(
            "generation_progress_update",
            conversation_id=conversation_id,
            message=message,
        )
        await _send_reply(service_url, conversation_id, activity_id, message)

    async def send_sign_in_prompt(message: str) -> str:
        connection_name = settings.graph_oauth_connection_name
        if not connection_name:
            return message

        try:
            sign_in_resource = await get_graph_sign_in_resource(
                {
                    "id": activity_id,
                    "channelId": "msteams",
                    "serviceUrl": service_url,
                    "conversation": {"id": conversation_id, "tenantId": tenant_id},
                    "from": {"id": user_channel_id or user_aad_id or ""},
                    "recipient": {"id": settings.bot_app_id},
                },
                connection_name=connection_name,
            )
        except Exception:
            logger.exception("graph_sign_in_resource_failed", conversation_id=conversation_id)
            return message

        attachment = build_oauth_card_attachment(connection_name, sign_in_resource)
        await _send_reply(
            service_url,
            conversation_id,
            activity_id,
            message,
            attachments=[attachment],
            recipient={
                "id": user_channel_id or user_aad_id or "",
                "name": user_display_name,
                "aadObjectId": user_aad_id,
            },
        )
        if audit_context is not None:
            audit_context["session_status_after"] = session.status.value
        return _SIGN_IN_PROMPT_SENT

    # ── START: Scholar provides documents + prompt ──
    if intent == UserIntent.START or (intent == UserIntent.ADD_DOCS):
        await send_progress_update(
            "I'm opening the documents you shared and checking which materials I can use."
        )
        try:
            documents = await resolve_documents(
                user_message=text,
                user_graph_token=user_graph_token,
                user_aad_id=user_aad_id,
                tenant_id=tenant_id,
                attachments=attachments if attachments else None,
            )
            if audit_context is not None:
                from src.agent.manager_reports import summarize_resolved_documents

                audit_context["resolved_documents"] = summarize_resolved_documents(documents)
        except ValueError as e:
            error_text = str(e)
            if settings.is_delegated_graph_mode and "delegated Microsoft 365 access is not available" in error_text:
                return await send_sign_in_prompt(
                    "Please sign in to Microsoft 365 so I can open files you reference by name, "
                    "then retry your request."
                )
            if audit_context is not None:
                audit_context["error_details"] = error_text
                audit_context["session_status_after"] = session.status.value
            return error_text

        session.status = PipelineStatus.ingesting
        session.user_prompt = text
        logger.info("pipeline_stage_transition", conversation_id=conversation_id, stage="ingesting")
        await send_progress_update(
            "I found the documents. I'm extracting the text and building a source summary now."
        )
        registry, full_texts = await run_stage0(
            documents,
            stage0_provider,
            fallback_provider=stage0_fallback_provider,
        )

        if session.registry and intent == UserIntent.ADD_DOCS:
            session.registry.documents.extend(registry.documents)
            session.registry.total_token_count += registry.total_token_count
            session.full_texts.update(full_texts)
        else:
            session.registry = registry
            session.full_texts = full_texts

        threshold = compute_fast_path_threshold(fast_path_provider)
        use_fast_path = session.registry.total_token_count < threshold
        logger.info(
            "fast_path_decision",
            conversation_id=conversation_id,
            total_tokens=session.registry.total_token_count,
            threshold=int(threshold),
            use_fast_path=use_fast_path,
        )

        session.status = PipelineStatus.planning
        logger.info("pipeline_stage_transition", conversation_id=conversation_id, stage="planning")
        await send_progress_update(
            "I finished reading the documents. I'm drafting the article plan now."
        )
        plan = await run_stage1(session.registry, session.user_prompt, stage1_provider,
                                external_context=session.external_context)
        session.plan = plan
        session.status = PipelineStatus.awaiting_approval
        await save_session(session)
        logger.info("pipeline_stage_transition", conversation_id=conversation_id, stage="awaiting_approval")
        await send_progress_update(
            "I finished the outline and article plan. I'm posting it below for your approval."
        )
        if audit_context is not None:
            audit_context["session_status_after"] = session.status.value
            audit_context["feedback_junction"] = "plan"

        summary = format_registry_summary(session.registry)
        plan_text = format_plan_summary(plan)
        return f"<div>{summary}<hr/>{plan_text}</div>"

    # ── APPROVE: Scholar approves the plan ──
    if intent == UserIntent.APPROVE and session.plan and session.registry:
        if can_queue_async_delivery:
            await queue_delivery_job(
                session,
                kind=DeliveryJobKind.article_from_plan,
                service_url=service_url,
                reply_to_activity_id=activity_id,
                user_aad_id=user_aad_id,
                user_channel_id=user_channel_id,
                channel_id=channel_id,
                tenant_id=tenant_id,
                audit_record_id=str(audit_context.get("audit_record_id", "")) if audit_context else "",
                audit_date=str(audit_context.get("audit_date", "")) if audit_context else "",
            )
            logger.info("pipeline_stage_transition", conversation_id=conversation_id, stage="queued_for_delivery")
            if audit_context is not None:
                audit_context["session_status_after"] = session.status.value
            return build_delivery_acknowledgement(DeliveryJobKind.article_from_plan)

        session.status = PipelineStatus.generating
        await save_session(session)
        logger.info("pipeline_stage_transition", conversation_id=conversation_id, stage="generation_from_plan")
        await send_progress_update("I have the plan and I'm drafting the article now.")

        article = await run_stage2(
            session.plan, session.registry, session.full_texts,
            session.user_prompt, stage2_provider,
            external_context=session.external_context,
            progress_callback=send_progress_update,
            abstract_provider=abstract_provider,
        )
        session.article = article
        session.status = PipelineStatus.completed
        await save_session(session)
        logger.info("pipeline_stage_transition", conversation_id=conversation_id, stage="completed")
        if audit_context is not None:
            audit_context["session_status_after"] = session.status.value

        return _format_article_response(article)

    # ── SAVE: Export to .docx / SharePoint ──
    if intent == UserIntent.SAVE and session.article:
        if can_queue_async_delivery:
            delivery_kind = (
                DeliveryJobKind.article_from_plan if session.plan is not None else DeliveryJobKind.fast_path
            )
            await queue_delivery_job(
                session,
                kind=delivery_kind,
                service_url=service_url,
                reply_to_activity_id=activity_id,
                user_aad_id=user_aad_id,
                user_channel_id=user_channel_id,
                channel_id=channel_id,
                tenant_id=tenant_id,
                audit_record_id=str(audit_context.get("audit_record_id", "")) if audit_context else "",
                audit_date=str(audit_context.get("audit_date", "")) if audit_context else "",
            )
            logger.info(
                "pipeline_stage_transition",
                conversation_id=conversation_id,
                stage="queued_for_delivery_existing_article",
            )
            if audit_context is not None:
                audit_context["session_status_after"] = session.status.value
            return (
                "I already have the article. I'm rendering the DOCX in the background "
                "and will email it to you shortly."
            )

        from src.agent.delivery import build_attachment_filename
        from src.documents.formatter import format_docx

        docx_bytes = format_docx(session.article)
        attachment_filename = build_attachment_filename(session)
        logger.info(
            "article_export_ready",
            conversation_id=conversation_id,
            bytes_len=len(docx_bytes),
        )
        if audit_context is not None:
            audit_context["output_artifacts"] = [
                OutputArtifactAudit(
                    artifact_kind="docx",
                    filename=attachment_filename,
                    delivery_method="inline_save_request",
                    status="rendered",
                    size_bytes=len(docx_bytes),
                )
            ]
            audit_context["session_status_after"] = session.status.value
        return (
            f"Article formatted as .docx ({len(docx_bytes):,} bytes). "
            f"SharePoint save functionality coming soon."
        )

    # ── REVISE: Scholar wants changes ──
    if intent == UserIntent.REVISE:
        logger.info(
            "revise_requested",
            conversation_id=conversation_id,
            session_status=session.status.value,
        )
        if session.status == PipelineStatus.awaiting_approval and session.plan:
            if audit_context is not None:
                audit_context["session_status_after"] = session.status.value
            return (
                "Please describe what you'd like to change about the plan. "
                "For example: 'Add a section about X' or 'Change the thesis to Y'."
            )
        if session.status == PipelineStatus.completed and session.article:
            if audit_context is not None:
                audit_context["session_status_after"] = session.status.value
            return (
                "Please describe what you'd like to revise. "
                "For example: 'Shorten the introduction' or 'Add a footnote about X'."
            )

    # ── Conversational fallback — Agent Framework-powered scholarly assistant ──
    reply = await _conversational_reply(text, conversation_id, session)
    await save_session(session)
    if audit_context is not None:
        audit_context["session_status_after"] = session.status.value
    logger.info(
        "message_handling_completed",
        conversation_id=conversation_id,
        session_status=session.status.value,
        reply_length=len(reply),
        path="conversational_fallback",
    )

    return reply


_SUPERSCRIPTS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")


def _footnote_to_superscript(text: str) -> str:
    """Replace [^N] footnote markers with Unicode superscript numbers."""
    import re
    def _replace(m: re.Match) -> str:
        return m.group(1).translate(_SUPERSCRIPTS)
    return re.sub(r"\[\^(\d+)\]", _replace, text)


def _format_quotes(text: str) -> str:
    """Convert [quote]...[/quote] markers to HTML blockquotes."""
    import re
    def _quote_replace(m: re.Match) -> str:
        content = m.group(1).strip()
        return f"<blockquote>{content}</blockquote>"
    return re.sub(r"\[quote\](.*?)\[/quote\]", _quote_replace, text, flags=re.DOTALL)


def _format_article_response(article: ReshitArticle) -> str:
    """Format the generated article as HTML for display in Teams chat."""
    import html as html_mod

    parts: list[str] = []

    parts.append('<div dir="rtl">')
    parts.append(f"<h1>{html_mod.escape(article.title_block.title_he)}</h1>")

    if article.title_block.authors:
        authors = ", ".join(a.name_he for a in article.title_block.authors if a.name_he)
        if authors:
            parts.append(f"<em>{html_mod.escape(authors)}</em>")

    for section in article.body.sections:
        parts.append(f"<h2>{html_mod.escape(section.header)}</h2>")
        section_text = _footnote_to_superscript(section.text)
        section_text = _format_quotes(section_text)
        for para in section_text.split("\n\n"):
            para = para.strip()
            if para:
                if para.startswith("<blockquote>"):
                    parts.append(para)
                else:
                    parts.append(f"<p>{html_mod.escape(para)}</p>")

    if article.footnotes:
        parts.append("<hr/>")
        parts.append("<strong>הערות:</strong>")
        for fn in article.footnotes:
            marker = "*" if fn.number == 0 else str(fn.number)
            parts.append(f"<p>{html_mod.escape(marker)}. {html_mod.escape(fn.text)}</p>")

    parts.append("</div>")

    parts.append("<hr/>")
    parts.append('<div dir="ltr">')
    if article.title_block.title_en:
        parts.append(f"<h3>{html_mod.escape(article.title_block.title_en)}</h3>")
    parts.append("<strong>Abstract</strong>")
    parts.append(f"<p>{html_mod.escape(article.abstract_en.text)}</p>")
    parts.append("</div>")

    result = "\n".join(parts)
    original_length = len(result)

    if len(result) > 25000:
        result = (
            result[:25000]
            + "\n<p><em>... (article truncated for chat display — use 'save' "
            "to get the full .docx)</em></p>"
        )
        logger.warning(
            "article_response_truncated",
            original_length=original_length,
            truncated_length=len(result),
        )

    logger.info(
        "article_response_formatted",
        sections=len(article.body.sections),
        footnotes=len(article.footnotes),
        response_length=len(result),
    )

    return result


async def _process_and_reply(
    text: str,
    conversation_id: str,
    attachments: list[dict],
    service_url: str,
    activity_id: str,
    user_aad_id: str,
    user_channel_id: str,
    user_graph_token: str,
    channel_id: str,
    from_user_id: str,
    user_display_name: str,
    tenant_id: str,
    activity: dict | None = None,
) -> None:
    """Run the pipeline in the background and send a reply when done."""
    import asyncio

    clear_log_context()
    bind_log_context(
        conversation_id=conversation_id,
        activity_id=activity_id,
        user_aad_id=user_aad_id,
        service_url=service_url,
        component="bot_turn",
    )
    logger.info(
        "turn_processing_started",
        attachment_count=len(attachments),
        text_length=len(text),
    )
    audit_context: dict[str, object] = {
        "audit_record_id": build_interaction_audit_id(conversation_id, activity_id),
        "audit_date": datetime.now(UTC).date().isoformat(),
        "inbound_attachments": summarize_inbound_attachments(attachments),
        "session_status_before": "",
        "session_status_after": "",
        "intent": "",
        "resolved_documents": [],
        "output_artifacts": [],
        "error_details": "",
    }

    external_context = ""
    if activity:
        from src.agent.context import extract_conversation_context
        external_context = await extract_conversation_context(
            activity=activity,
            service_url=service_url,
            conversation_id=conversation_id,
        )
        logger.info(
            "external_context_extracted",
            external_context_length=len(external_context),
        )

    if settings.is_delegated_graph_mode and not user_graph_token:
        try:
            user_graph_token = await get_stored_graph_user_token(activity or {}, settings.graph_oauth_connection_name)
        except Exception:
            logger.exception("graph_token_lookup_failed", conversation_id=conversation_id)

    typing_active = True

    async def _keep_typing() -> None:
        while typing_active:
            try:
                await _send_typing(
                    service_url,
                    conversation_id,
                    activity_id=activity_id,
                    user_id=user_channel_id or from_user_id,
                    user_name=user_display_name,
                    user_aad_id=user_aad_id,
                )
            except Exception:
                logger.warning("bot_typing_failed", conversation_id=conversation_id, exc_info=True)
            await asyncio.sleep(3)

    typing_task = asyncio.create_task(_keep_typing())

    try:
        reply_text = await _handle_message(
            text=text,
            conversation_id=conversation_id,
            activity_id=activity_id,
            attachments=attachments,
            service_url=service_url,
            user_aad_id=user_aad_id,
            user_channel_id=user_channel_id,
            channel_id=channel_id,
            user_display_name=user_display_name,
            user_graph_token=user_graph_token,
            tenant_id=tenant_id,
            external_context=external_context,
            audit_context=audit_context,
        )
        logger.info("turn_processing_completed", reply_length=len(reply_text))
    except LLMRefusalError as e:
        logger.warning("llm_source_refusal", llm_feedback=e.llm_text[:500])
        audit_context["error_details"] = e.llm_text[:4000]
        audit_context["session_status_after"] = PipelineStatus.error.value
        audit_context["feedback_junction"] = "error"
        reply_text = (
            "**There seems to be an issue with the source materials.**\n\n"
            "The documents you provided may not fit the scholarly framework "
            "expected for a *Reshit* academic article. "
            "Here's what I noticed:\n\n"
            f"> {e.llm_text[:1500]}\n\n"
            "Please clarify how you'd like these materials used, "
            "or provide different source documents."
        )
    except Exception as exc:
        logger.exception("pipeline_error", text=text[:100])
        audit_context["error_details"] = str(exc)[:4000] or "Unhandled pipeline error during turn processing."
        audit_context["session_status_after"] = PipelineStatus.error.value
        audit_context["feedback_junction"] = "error"
        if is_retryable_llm_error(exc):
            reply_text = (
                "The model service is temporarily busy, so I couldn't finish this request right now. "
                "Please try again in a moment."
            )
        else:
            reply_text = (
                "I'm sorry, I encountered an error while processing your request. "
                "Please try again in a moment."
            )
    finally:
        typing_active = False
        typing_task.cancel()

    reply_delivery_status = "send_skipped"
    reply_activity_id = ""
    if reply_text == _SIGN_IN_PROMPT_SENT:
        reply_delivery_status = "sent"
        await _append_session_messages(
            conversation_id,
            text,
            "Sent Microsoft 365 sign-in prompt.",
        )
        await record_interaction_audit(
            conversation_id=conversation_id,
            activity_id=activity_id,
            channel_id=channel_id,
            service_url=service_url,
            from_user_id=from_user_id,
            user_display_name=user_display_name,
            user_aad_id=user_aad_id,
            tenant_id=tenant_id,
            user_prompt=text,
            assistant_response="Sent Microsoft 365 sign-in prompt.",
            assistant_response_format="markdown",
            response_delivery_status=reply_delivery_status,
            reply_activity_id=reply_activity_id,
            intent=str(audit_context.get("intent") or ""),
            session_status_before=str(audit_context.get("session_status_before") or ""),
            session_status_after=str(audit_context.get("session_status_after") or ""),
            inbound_attachments=list(audit_context.get("inbound_attachments") or []),
            resolved_documents=list(audit_context.get("resolved_documents") or []),
            output_artifacts=list(audit_context.get("output_artifacts") or []),
            error_details=str(audit_context.get("error_details") or ""),
            audit_date=str(audit_context.get("audit_date") or ""),
        )
        clear_log_context()
        return
    try:
        fmt = "xml" if reply_text.lstrip().startswith("<div") else "markdown"
        reply_attachments = _build_feedback_attachments(audit_context)
        reply_activity_id = await _send_reply(
            service_url,
            conversation_id,
            activity_id,
            reply_text,
            text_format=fmt,
            attachments=reply_attachments,
        )
        reply_delivery_status = "sent"
        await _append_session_messages(conversation_id, text, reply_text)
    except Exception as exc:
        reply_delivery_status = "send_failed"
        if not audit_context.get("error_details"):
            audit_context["error_details"] = str(exc)[:4000]
        logger.exception("reply_send_failed", text_length=len(reply_text))
    finally:
        await record_interaction_audit(
            conversation_id=conversation_id,
            activity_id=activity_id,
            channel_id=channel_id,
            service_url=service_url,
            from_user_id=from_user_id,
            user_display_name=user_display_name,
            user_aad_id=user_aad_id,
            tenant_id=tenant_id,
            user_prompt=text,
            assistant_response=reply_text,
            assistant_response_format="xml" if reply_text.lstrip().startswith("<div") else "markdown",
            response_delivery_status=reply_delivery_status,
            reply_activity_id=reply_activity_id,
            intent=str(audit_context.get("intent") or ""),
            session_status_before=str(audit_context.get("session_status_before") or ""),
            session_status_after=str(audit_context.get("session_status_after") or ""),
            inbound_attachments=list(audit_context.get("inbound_attachments") or []),
            resolved_documents=list(audit_context.get("resolved_documents") or []),
            output_artifacts=list(audit_context.get("output_artifacts") or []),
            error_details=str(audit_context.get("error_details") or ""),
            audit_date=str(audit_context.get("audit_date") or ""),
        )
        clear_log_context()


async def handle_activity(activity: dict) -> dict | None:
    """Process an incoming Bot Framework activity."""
    activity_type = activity.get("type", "")
    service_url = activity.get("serviceUrl", "")
    conversation_id = activity.get("conversation", {}).get("id", "")
    activity_id = activity.get("id", "")
    channel_id = activity.get("channelId", "")
    from_user = activity.get("from", {}) or {}
    user_display_name = str(from_user.get("name") or "").strip()
    from_user_id = str(from_user.get("id") or "").strip()
    tenant_id = _extract_tenant_id(activity)
    user_graph_token = extract_graph_user_token(activity)
    if not user_display_name and user_graph_token:
        user_display_name = await _resolve_user_display_name(user_display_name, user_graph_token)

    bind_log_context(
        conversation_id=conversation_id,
        activity_id=activity_id,
        channel_id=channel_id,
        from_id=from_user_id,
        user_aad_id=from_user.get("aadObjectId", ""),
        user_display_name=user_display_name,
        tenant_id=tenant_id,
        graph_auth_mode=settings.graph_auth_mode,
        has_user_graph_token=bool(user_graph_token),
        service_url=service_url,
        component="bot_activity",
    )
    logger.info("activity_received", activity_type=activity_type)

    if activity_type == "message":
        text = (activity.get("text") or "").strip()
        feedback_submission = parse_feedback_submission(activity)
        if feedback_submission is not None:
            await record_interaction_feedback(
                audit_record_id=feedback_submission.audit_record_id,
                audit_date=feedback_submission.audit_date,
                junction=feedback_submission.junction,
                sentiment=feedback_submission.sentiment,
                note=feedback_submission.note,
                source=feedback_submission.source,
                related_reply_activity_id=feedback_submission.related_reply_activity_id,
            )
            await _send_reply(
                service_url,
                conversation_id,
                activity_id,
                "Thank you for your feedback.",
            )
            return None
        if not text:
            logger.info("empty_message_ignored")
            return None

        attachments = _extract_attachment_candidates(activity)
        entities = activity.get("entities", [])
        value = activity.get("value", {})

        logger.info(
            "bot_message_received",
            text_length=len(text),
            text_preview=_truncate_text(text, 300),
            text_full=_truncate_text(text),
            attachments_count=len(attachments),
            attachments_summary=_summarize_attachments(attachments),
            attachments_raw=_serialize_json(attachments),
            entities_count=len(entities),
            entities_raw=_serialize_json(entities, 3000),
            value_raw=_serialize_json(value, 3000) if value else "",
            channel=channel_id,
            user_display_name=user_display_name,
            tenant_id=tenant_id,
            graph_auth_mode=settings.graph_auth_mode,
            has_user_graph_token=bool(user_graph_token),
        )

        user_aad_id = from_user.get("aadObjectId", "")

        import asyncio
        asyncio.create_task(
            _process_and_reply(
                text=text,
                conversation_id=conversation_id,
                attachments=attachments,
                service_url=service_url,
                activity_id=activity_id,
                user_aad_id=user_aad_id,
                user_channel_id=from_user_id,
                user_graph_token=user_graph_token,
                channel_id=channel_id,
                from_user_id=from_user_id,
                user_display_name=user_display_name,
                tenant_id=tenant_id,
                activity=activity,
            )
        )

    elif activity_type == "conversationUpdate":
        members_added = activity.get("membersAdded", [])
        recipient_id = activity.get("recipient", {}).get("id", "")
        for member in members_added:
            if member.get("id") != recipient_id:
                logger.info("conversation_member_added", member_id=member.get("id", ""))
                await _send_reply(
                    service_url,
                    conversation_id,
                    activity_id,
                    "Welcome! I'm the Reshit Scholar Agent "
                    "(סוכן ראשית) \u2014 your scholarly writing assistant for "
                    "*Reshit* (ראשית \u2014 עיונים ביהדות).\n\n"
                    "I can help you with:\n"
                    "- **Brainstorm** ideas and refine your thesis\n"
                    "- **Outline** an article in Reshit format\n"
                    "- **Draft sections** in formal academic Hebrew\n"
                    "- **Format citations** and compile footnotes\n"
                    "- **Write an English abstract**\n"
                    "- **Generate a full article** from your source documents\n\n"
                    "**Accepted file types:** PDF, Word (.docx), "
                    "PowerPoint (.pptx), and plain text (.txt). You can attach "
                    "files directly in the chat or reference files stored in "
                    "SharePoint/OneDrive.\n\n"
                    "Tell me about your research, or attach documents to get started.",
                )

    elif activity_type == "invoke":
        invoke_name = str(activity.get("name") or "").strip()
        invoke_value = activity.get("value")
        logger.info(
            "invoke_received",
            invoke_name=invoke_name,
            has_value=isinstance(invoke_value, dict),
            invoke_value_preview=_truncate_text(_serialize_json(invoke_value), 500) if invoke_value else "",
        )
        feedback_submission = parse_feedback_submission(activity)
        if feedback_submission is not None:
            await record_interaction_feedback(
                audit_record_id=feedback_submission.audit_record_id,
                audit_date=feedback_submission.audit_date,
                junction=feedback_submission.junction,
                sentiment=feedback_submission.sentiment,
                note=feedback_submission.note,
                source=feedback_submission.source,
                related_reply_activity_id=feedback_submission.related_reply_activity_id,
            )
            logger.info("invoke_feedback_recorded", invoke_name=invoke_name)
            return {"status": 200, "body": {}}
        if invoke_name in {"signin/tokenExchange", "tokens/response"}:
            exchanged = ""
            try:
                exchanged = await exchange_graph_user_token(activity, settings.graph_oauth_connection_name)
            except Exception:
                logger.exception("invoke_graph_token_exchange_failed", invoke_name=invoke_name)
            if exchanged:
                await _send_reply(
                    service_url,
                    conversation_id,
                    activity_id,
                    "Microsoft 365 access is connected. Please retry your request.",
                )
                logger.info("invoke_graph_token_exchanged", invoke_name=invoke_name)
            else:
                logger.info("invoke_activity_handled", invoke_name=invoke_name, exchanged=False)
        elif invoke_name == "signin/verifyState":
            verified = ""
            code = ""
            if isinstance(invoke_value, dict):
                code = str(invoke_value.get("state") or invoke_value.get("magicCode") or "").strip()
            try:
                if code and code != "CancelledByUser":
                    verified = await get_graph_user_token_by_code(
                        activity,
                        code,
                        settings.graph_oauth_connection_name,
                    )
                else:
                    verified = await get_stored_graph_user_token(
                        activity,
                        settings.graph_oauth_connection_name,
                    )
            except Exception:
                logger.exception("invoke_verify_state_failed", invoke_name=invoke_name)
            if verified:
                await _send_reply(
                    service_url,
                    conversation_id,
                    activity_id,
                    "Microsoft 365 access is connected. Please retry your request.",
                )
                logger.info("invoke_graph_token_verified", invoke_name=invoke_name)
            else:
                logger.info(
                    "invoke_activity_handled",
                    invoke_name=invoke_name,
                    exchanged=False,
                    verify_state_code=code,
                )
        else:
            logger.info("invoke_activity_handled", invoke_name=invoke_name, has_user_graph_token=bool(user_graph_token))
        return {"status": 200, "body": {}}

    return None
