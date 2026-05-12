"""Multi-turn conversation state manager.

Persists pipeline state (document registry, article plan, generated sections)
in Azure Cosmos DB across Copilot chat turns.

Handles intent detection to classify each user message.
Uses AgentSession-aligned state management with Cosmos DB persistence.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime

import structlog

from src.common.models import (
    ArticlePlan,
    DocumentRegistry,
    PipelineStatus,
    SessionState,
)

logger = structlog.get_logger()


# ── Intent Detection ──


class UserIntent:
    """Classified intent of a user message."""
    START = "start"
    APPROVE = "approve"
    REVISE = "revise"
    ADD_DOCS = "add_docs"
    SAVE = "save"
    OTHER = "other"


def _has_file_indicators(text: str, has_attachments: bool) -> bool:
    """Check if the message references files (attachments or filenames)."""
    if has_attachments:
        return True
    lower = text.lower()
    file_extensions = [".docx", ".pdf", ".doc", ".txt", ".pptx", ".xlsx"]
    return any(ext in lower for ext in file_extensions)


def detect_intent(text: str, status: PipelineStatus, has_attachments: bool = False) -> str:
    """Classify the user's message based on text content and current pipeline state."""
    lower = text.lower().strip()
    add_docs_cues = ["also use", "add this", "and this file", "attach", "attached", "upload", "גם את"]

    if any(word in lower for word in ["save", "שמור", "sharepoint", "download", "הורד"]):
        return UserIntent.SAVE

    # Once an article exists, scholars often ask to "email" / "send again" rather than
    # using the literal word "save". Treat those as export intents too.
    if status == PipelineStatus.completed and any(
        word in lower for word in ["email", "mail", "send", "resend", "deliver", "attachment"]
    ):
        return UserIntent.SAVE

    if any(word in lower for word in add_docs_cues):
        return UserIntent.ADD_DOCS

    if status == PipelineStatus.awaiting_approval:
        rejection_patterns = [
            r"\bdon'?t proceed\b",
            r"\bdo not proceed\b",
            r"\bnot approved\b",
            r"\bdon'?t go ahead\b",
            r"\bdo not go ahead\b",
            r"\bhold off\b",
            r"\bnot yet\b",
            r"\bwait\b",
            r"\bstop\b",
            r"\bcancel\b",
            r"\bno\b",
            r"\bnope\b",
            r"\bלא\b",
            r"\bאל תמשיך\b",
            r"\bעצור\b",
            r"\bבטל\b",
        ]
        if any(re.search(pattern, lower) for pattern in rejection_patterns):
            return UserIntent.REVISE

        approval_patterns = [
            r"\bproceed\b",
            r"\byes\b",
            r"\bapprove\b",
            r"\bgo ahead\b",
            r"\bok\b",
            r"\bokay\b",
            r"\bsounds good\b",
            r"\blooks good\b",
            r"\blgtm\b",
            r"\bהמשך\b",
            r"\bכן\b",
            r"\bאשר\b",
        ]
        if any(re.search(pattern, lower) for pattern in approval_patterns):
            return UserIntent.APPROVE

    revision_patterns = [
        r"\b(change|modify|revise|update|fix|shorten|lengthen|rewrite)\b",
        r"שנה|תקן|קצר|הארך|שכתב",
        r"the .+ is too",
        r"make it more|make it less",
    ]
    if any(re.search(p, lower) for p in revision_patterns):
        return UserIntent.REVISE

    if _has_file_indicators(text, has_attachments):
        return UserIntent.START

    return UserIntent.OTHER


# ── Session Persistence (Cosmos DB) ──


async def load_session(conversation_id: str) -> SessionState | None:
    """Load a session from Cosmos DB by conversation ID."""
    try:
        from src.common.azure_clients import get_sessions_container
        container = await get_sessions_container()
        if container is None:
            return None

        item = await container.read_item(item=conversation_id, partition_key=conversation_id)
        return SessionState(**item)
    except Exception as e:
        if "NotFound" in str(type(e).__name__) or "404" in str(e):
            return None
        logger.warning("session_load_failed", conversation_id=conversation_id, error=str(e))
        return None


async def save_session(session: SessionState) -> None:
    """Save or update a session in Cosmos DB."""
    session.updated_at = datetime.now(UTC).isoformat()

    try:
        from src.common.azure_clients import get_sessions_container
        container = await get_sessions_container()
        if container is None:
            return

        await container.upsert_item(session.model_dump())
        logger.info("session_saved", conversation_id=session.conversation_id, status=session.status.value)
    except Exception:
        logger.exception("session_save_failed", conversation_id=session.conversation_id)


def create_session(conversation_id: str) -> SessionState:
    """Create a new empty session."""
    return SessionState(
        id=conversation_id,
        conversation_id=conversation_id,
        status=PipelineStatus.awaiting_docs,
    )


def format_registry_summary(registry: DocumentRegistry) -> str:
    """Format the document registry as a human-readable summary for the scholar."""
    parts: list[str] = []
    parts.append("<section>")
    parts.append(
        f"<p dir=\"ltr\"><strong>I've ingested {len(registry.documents)} documents "
        f"({registry.total_token_count:,} tokens total).</strong></p>"
    )

    sources = [d for d in registry.documents if d.role == "source"]
    refs = [d for d in registry.documents if d.role == "reference"]

    if sources:
        parts.append(f"<p dir=\"ltr\"><strong>Sources</strong> (your research — {len(sources)} files):</p>")
        parts.append("<ul dir=\"ltr\">")
        for d in sources:
            arg = ""
            if d.summary:
                arg = (
                    d.summary.main_argument[:120] + "..."
                    if len(d.summary.main_argument) > 120
                    else d.summary.main_argument
                )
            parts.append(
                "<li>"
                f"{html.escape(d.filename)} ({d.page_count}pp, {html.escape(d.language)}): "
                f"{html.escape(arg)}"
                "</li>"
            )
        parts.append("</ul>")

    if refs:
        parts.append(f"<p dir=\"ltr\"><strong>References</strong> (published works — {len(refs)} files):</p>")
        parts.append("<ul dir=\"ltr\">")
        for d in refs:
            biblio = ""
            if d.summary and d.summary.bibliographic_info:
                b = d.summary.bibliographic_info
                biblio = f" — {b.author}, {b.year}" if b.author else ""
            arg = ""
            if d.summary and d.summary.main_argument:
                arg = (
                    d.summary.main_argument[:120] + "..."
                    if len(d.summary.main_argument) > 120
                    else d.summary.main_argument
                )
                arg = f": {arg}"
            parts.append(
                "<li>"
                f"{html.escape(d.filename)} ({d.page_count}pp){html.escape(biblio)}"
                f"{html.escape(arg)}"
                "</li>"
            )
        parts.append("</ul>")

    parts.append("</section>")
    return "".join(parts)


def format_document_summary(registry: DocumentRegistry) -> str:
    """Format Stage 0 summaries as the answer to an explicit summarize request."""
    parts: list[str] = []
    parts.append("<section>")
    parts.append("<p dir=\"ltr\"><strong>Document Summary</strong></p>")

    for document in registry.documents:
        summary = document.summary
        parts.append(
            "<article dir=\"ltr\">"
            f"<p><strong>{html.escape(document.filename)}</strong> "
            f"({document.page_count}pp, {html.escape(document.language or 'unknown')})</p>"
        )

        if summary and summary.main_argument:
            parts.append(f"<p><strong>Main argument:</strong> {html.escape(summary.main_argument)}</p>")

        if summary and summary.key_claims:
            parts.append("<p><strong>Key claims:</strong></p><ul>")
            for claim in summary.key_claims:
                parts.append(f"<li>{html.escape(claim)}</li>")
            parts.append("</ul>")

        if summary and summary.sections:
            parts.append("<p><strong>Structure:</strong></p><ul>")
            for section in summary.sections:
                parts.append(f"<li>{html.escape(section)}</li>")
            parts.append("</ul>")

        if summary and summary.sources_cited:
            parts.append("<p><strong>Sources cited:</strong></p><ul>")
            for source in summary.sources_cited:
                parts.append(f"<li>{html.escape(source)}</li>")
            parts.append("</ul>")

        parts.append("</article>")

    parts.append("</section>")
    return "".join(parts)


def format_plan_summary(plan: ArticlePlan) -> str:
    """Format the article plan as a human-readable summary for scholar approval."""
    parts: list[str] = []
    parts.append("<section>")
    parts.append("<p dir=\"ltr\"><strong>Proposed Article Plan</strong></p>")
    parts.append(f"<p dir=\"rtl\"><strong>כותרת:</strong> {html.escape(plan.title_proposal.title_he)}</p>")
    if plan.title_proposal.title_en:
        parts.append(
            f"<p dir=\"ltr\"><strong>English title:</strong> {html.escape(plan.title_proposal.title_en)}</p>"
        )
    parts.append(
        f"<p dir=\"ltr\"><strong>Type:</strong> {html.escape(plan.article_type.replace('_', ' ').title())}</p>"
    )
    parts.append(f"<p dir=\"rtl\"><strong>תזה:</strong> {html.escape(plan.thesis)}</p>")
    parts.append(
        f"<p dir=\"ltr\"><strong>Sections ({html.escape(plan.sectioning_system)}):</strong></p><ol>"
    )

    for _i, s in enumerate(plan.sections):
        docs_info: list[str] = []
        if s.source_docs:
            docs_info.append(f"Sources: {', '.join(s.source_docs)}")
        if s.reference_docs:
            docs_info.append(f"References: {', '.join(s.reference_docs)}")
        meta = f"<div dir=\"ltr\"><small>{html.escape(' | '.join(docs_info))}</small></div>" if docs_info else ""
        parts.append(
            "<li>"
            f"<div dir=\"rtl\"><strong>{html.escape(s.header)}</strong> — {html.escape(s.intent)}</div>"
            f"<div dir=\"ltr\"><small>Role: {html.escape(s.role)}</small></div>"
            f"{meta}"
            "</li>"
        )

    parts.append("</ol>")
    parts.append("<p dir=\"ltr\"><strong>Shall I proceed with generating the article?</strong></p>")
    parts.append("<ul dir=\"ltr\">")
    parts.append("<li>Ask me to adjust the plan</li>")
    parts.append("<li>Add more documents</li>")
    parts.append("<li>Change the thesis or structure</li>")
    parts.append("</ul>")
    parts.append("</section>")

    return "".join(parts)
