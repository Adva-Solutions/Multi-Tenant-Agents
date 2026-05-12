"""MAF `@tool`-decorated functions exposed to the specialized scholar agents.

All tools resolve the active scholar / project from `TurnContext` (a contextvar
populated by the bot before each workflow run). They return short, human-readable
strings that get echoed back into the conversation, plus they mutate the
persisted Project doc in Cosmos when appropriate.

Tool design rules:
- Never raise on missing data — return a helpful guidance string instead, so
  the LLM can react and ask the scholar.
- Keep return values short; large structured payloads belong inside the
  Project doc, not in the chat.
- Mutating tools always go through `repository.upsert_project` so timestamps
  and document IDs stay consistent.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any
from uuid import uuid4

import structlog

from src.agent.agents.context import get_turn_context
from src.agent.providers.active_project import render_active_project_block
from src.agent.providers.reflection import compute_reflection_delta
from src.agent.repository import (
    create_project as repo_create_project,
)
from src.agent.repository import (
    list_projects as repo_list_projects,
)
from src.agent.repository import (
    load_project,
    slugify_project_id,
    touch_project,
    upsert_project,
)
from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports
from src.common.models import (
    OpenThread,
    Project,
    ProjectStage,
    ReflectionDelta,
    ReflectionLogEntry,
    ReshitArticle,
    SourceRef,
)
from src.common.web_search import search_web_sources

try:
    from agent_framework import tool
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework._tools import tool  # type: ignore

logger = structlog.get_logger()


# ── Helpers ───────────────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _require_active_project() -> tuple[str, Project | None, str]:
    """Resolve (scholar_id, Project|None, error_message) for the current turn."""
    ctx = get_turn_context()
    if not ctx.scholar_id:
        return "", None, (
            "I don't have a scholar identity for this conversation, so I can't "
            "load your projects yet. Try again from a signed-in M365 session."
        )
    if not ctx.active_project_id:
        return ctx.scholar_id, None, (
            "There is no active project. Use `list_projects` to see existing "
            "projects, `switch_project` to pick one, or `create_project` to start a new one."
        )
    project = await load_project(ctx.scholar_id, ctx.active_project_id)
    if project is None:
        return ctx.scholar_id, None, (
            f"I couldn't find project '{ctx.active_project_id}'. "
            "Use `list_projects` to see what's available, or `create_project` to start a new one."
        )
    return ctx.scholar_id, project, ""


def _format_source_line(idx: int, src: SourceRef) -> str:
    bits = [f"  {idx}. {src.filename or '(unnamed)'}"]
    if src.sharepoint_url:
        bits.append(f"<{src.sharepoint_url}>")
    bits.append(f"[{src.role}/{src.status}]")
    if src.note:
        bits.append(f"— {src.note[:120]}")
    return " ".join(bits)


# ── Project CRUD ─────────────────────────────────────────────────────────


@tool
async def list_projects() -> str:
    """List all of the scholar's projects with their stage and last-active date.

    Use this when the scholar asks "what am I working on" or before switching
    projects, so the scholar can see what already exists.
    """
    ctx = get_turn_context()
    if not ctx.scholar_id:
        return "I can't list projects without a scholar identity for this conversation."
    projects = await repo_list_projects(ctx.scholar_id)
    if not projects:
        return "You don't have any projects yet. Use `create_project` to start one."
    projects.sort(key=lambda p: p.last_active_at or p.updated_at, reverse=True)
    lines = ["Your projects:"]
    for p in projects:
        marker = " (active)" if p.project_id == ctx.active_project_id else ""
        lines.append(
            f"- {p.project_id}{marker} — \"{p.title or '(untitled)'}\" "
            f"[{p.stage.value}] (updated {p.updated_at[:10]})"
        )
    return "\n".join(lines)


@tool
async def create_project(
    title: Annotated[str, "Working title for the new project (Hebrew or English)."],
    project_id: Annotated[str, "Optional explicit slug. If empty, derived from the title."] = "",
    stage: Annotated[
        str,
        "Initial stage. One of: discovery, sources, argument, drafting, editing, translating, finalized.",
    ] = "discovery",
) -> str:
    """Create a new project for the scholar and make it the active project."""
    ctx = get_turn_context()
    if not ctx.scholar_id:
        return "I can't create a project without a scholar identity."
    try:
        stage_enum = ProjectStage(stage) if stage else ProjectStage.discovery
    except ValueError:
        stage_enum = ProjectStage.discovery
    project = await repo_create_project(
        ctx.scholar_id, title, project_id=project_id, stage=stage_enum
    )
    ctx.set_active_project(project.project_id)
    return (
        f"Created project '{project.project_id}' titled \"{project.title}\" "
        f"at stage [{project.stage.value}]. It is now the active project."
    )


@tool
async def switch_project(
    project_id: Annotated[str, "The project_id (slug) to switch to. Use list_projects to see options."],
) -> str:
    """Set the active project for this conversation by id."""
    ctx = get_turn_context()
    if not ctx.scholar_id:
        return "I can't switch projects without a scholar identity."
    if not project_id:
        return "Tell me which project_id to switch to (use `list_projects` to see options)."
    slug = slugify_project_id(project_id)
    project = await load_project(ctx.scholar_id, slug)
    if project is None:
        return (
            f"I couldn't find a project with id '{slug}'. Use `list_projects` to see "
            "what exists, or `create_project` to start a new one."
        )
    ctx.set_active_project(project.project_id)
    await touch_project(project)
    return (
        f"Switched to project '{project.project_id}' — \"{project.title}\" "
        f"(stage: {project.stage.value})."
    )


@tool
async def show_active_project() -> str:
    """Return a structured summary of the currently active project."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    return render_active_project_block(project)


@tool
async def set_project_stage(
    stage: Annotated[
        str,
        "New stage. One of: discovery, sources, argument, drafting, editing, translating, finalized.",
    ],
) -> str:
    """Update the active project's stage (after the scholar agrees on the change)."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    try:
        new_stage = ProjectStage(stage)
    except ValueError:
        return f"'{stage}' is not a valid stage."
    project.stage = new_stage
    await upsert_project(project)
    return f"Active project '{project.project_id}' is now at stage [{new_stage.value}]."


@tool
async def update_project_title(
    new_title: Annotated[str, "The new working title."],
) -> str:
    """Rename the active project's working title."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    project.title = new_title.strip() or project.title
    await upsert_project(project)
    return f"Updated project '{project.project_id}' title to \"{project.title}\"."


# ── Source / reference inventory ─────────────────────────────────────────


@tool
async def add_source(
    filename: Annotated[str, "Filename or short label for the source."],
    role: Annotated[str, "Either 'source' (drafts to synthesize from) or 'reference' (works to cite)."] = "source",
    sharepoint_url: Annotated[str, "Optional SharePoint or M365 link to the file."] = "",
    note: Annotated[str, "Optional one-line note about why this source matters."] = "",
) -> str:
    """Log a source or reference document into the active project's inventory."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    role_norm = role.strip().lower() if role else "source"
    if role_norm not in ("source", "reference"):
        role_norm = "source"
    src = SourceRef(
        filename=filename.strip(),
        sharepoint_url=sharepoint_url.strip(),
        role=role_norm,
        note=note.strip(),
    )
    target = project.source_inventory if role_norm == "source" else project.reference_inventory
    target.append(src)
    await upsert_project(project)
    return f"Logged {role_norm}: {src.filename} (status: pending). Total {role_norm}s: {len(target)}."


@tool
async def list_sources() -> str:
    """Show the active project's source and reference inventories."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    out: list[str] = []
    if project.source_inventory:
        out.append("Sources:")
        for i, s in enumerate(project.source_inventory, 1):
            out.append(_format_source_line(i, s))
    else:
        out.append("Sources: (none yet)")
    if project.reference_inventory:
        out.append("References:")
        for i, s in enumerate(project.reference_inventory, 1):
            out.append(_format_source_line(i, s))
    else:
        out.append("References: (none yet)")
    return "\n".join(out)


@tool
async def mark_source_read(
    filename: Annotated[str, "Exact filename or label of the source to update."],
    status: Annotated[str, "New status — 'pending' | 'read' | 'summarized' | 'cited'."] = "read",
) -> str:
    """Update the status of a previously logged source or reference."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    needle = filename.strip().lower()
    target_status = status.strip().lower() or "read"
    found: SourceRef | None = None
    for src in project.source_inventory + project.reference_inventory:
        if src.filename.strip().lower() == needle:
            src.status = target_status
            found = src
            break
    if found is None:
        return f"No source named '{filename}' found in this project."
    await upsert_project(project)
    return f"Marked '{found.filename}' as {target_status}."


@tool
async def dedupe_sources() -> str:
    """Remove duplicate filenames from the active project's source/reference inventories."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err

    def _dedup(items: list[SourceRef]) -> tuple[list[SourceRef], int]:
        seen: dict[str, SourceRef] = {}
        for s in items:
            key = (s.filename or "").strip().lower()
            if not key:
                continue
            if key not in seen:
                seen[key] = s
        kept = list(seen.values())
        return kept, len(items) - len(kept)

    project.source_inventory, removed_s = _dedup(project.source_inventory)
    project.reference_inventory, removed_r = _dedup(project.reference_inventory)
    await upsert_project(project)
    return (
        f"Deduped: removed {removed_s} source duplicate(s) and "
        f"{removed_r} reference duplicate(s)."
    )


@tool
async def attach_pending_uploads() -> str:
    """Attach any files the scholar uploaded this turn into the project's source inventory.

    Reads the per-turn attachment list provided by the bot and registers each
    upload as a SourceRef. Use this when the scholar uploads files mid-conversation.
    """
    ctx = get_turn_context()
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    if not ctx.attachments:
        return "No new uploads to attach this turn."
    added = 0
    for doc in ctx.attachments:
        project.source_inventory.append(
            SourceRef(
                filename=doc.filename,
                role="source",
                status="pending",
                note=f"Uploaded via {doc.input_method or 'chat'}",
            )
        )
        added += 1
    await upsert_project(project)
    return f"Attached {added} upload(s) to project '{project.project_id}' as pending sources."


@tool
async def suggest_web_sources(
    query: Annotated[str, "Search query describing the topic, source type, author, or debate to investigate."],
    max_results: Annotated[int, "Maximum number of candidate sources to return, from 1 to 10."] = 5,
) -> str:
    """Search the web for possible sources without adding them to the project inventory."""
    _scholar_id, _project, err = await _require_active_project()
    if err:
        return err
    if not query.strip():
        return "Tell me what topic, author, source, or debate to search for."
    try:
        candidates = await search_web_sources(query.strip(), max_results=max_results)
    except RuntimeError:
        return "Web source search is not configured. Set TAVILY_API_KEY before using this tool."
    except Exception as exc:
        logger.warning("web_source_search_failed", error=str(exc), query=query[:120])
        return "I couldn't complete the web source search right now. Please try again later."

    if not candidates:
        return "No candidate web sources found for that query."

    lines = [
        "Candidate web sources (suggestions only; these have not been added to the project inventory):"
    ]
    for idx, candidate in enumerate(candidates, 1):
        lines.append(f"{idx}. {candidate.title}")
        lines.append(f"   {candidate.url}")
        if candidate.snippet:
            lines.append(f"   {candidate.snippet[:240]}")
    lines.append("Ask me to log any of these with `add_source` if you want them in the inventory.")
    return "\n".join(lines)


# ── Thesis / argument mutators ───────────────────────────────────────────


@tool
async def update_thesis(
    new_thesis: Annotated[str, "The new draft thesis statement (Hebrew or English)."],
) -> str:
    """Replace the active project's draft thesis with a refined version."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    project.thesis_draft = new_thesis.strip()
    await upsert_project(project)
    return f"Thesis updated. Current draft:\n{project.thesis_draft[:600]}"


@tool
async def record_key_question(
    question: Annotated[str, "A research question driving this project."],
) -> str:
    """Append a research question to the active project's key_questions list."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    if not question.strip():
        return "Empty question — nothing recorded."
    project.key_questions.append(question.strip())
    await upsert_project(project)
    return f"Recorded key question. Total key questions: {len(project.key_questions)}."


@tool
async def record_open_thread(
    note: Annotated[str, "What needs follow-up; phrased as an actionable note."],
) -> str:
    """Add an unresolved follow-up item to the active project's open_threads."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    if not note.strip():
        return "Empty note — nothing recorded."
    thread = OpenThread(id=f"thread-{uuid4().hex[:8]}", note=note.strip())
    project.open_threads.append(thread)
    await upsert_project(project)
    return f"Recorded open thread {thread.id}: {thread.note[:120]}"


@tool
async def resolve_open_thread(
    thread_id: Annotated[str, "The id of the open thread to mark resolved."],
) -> str:
    """Mark an open thread as resolved on the active project."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    matched: OpenThread | None = None
    for t in project.open_threads:
        if t.id == thread_id:
            t.resolved = True
            matched = t
            break
    if matched is None:
        return f"No open thread with id '{thread_id}'."
    await upsert_project(project)
    return f"Resolved thread {matched.id}."


@tool
async def propose_counterargument(
    counter: Annotated[str, "A counterargument the scholar should engage with."],
) -> str:
    """Record a counterargument as an open thread for the scholar to address."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    thread = OpenThread(
        id=f"counter-{uuid4().hex[:8]}",
        note=f"Counterargument to engage: {counter.strip()}",
    )
    project.open_threads.append(thread)
    await upsert_project(project)
    return f"Logged counterargument as open thread {thread.id}."


@tool
async def map_argument_to_sources(
    argument: Annotated[str, "The argument or claim under consideration."],
    source_filenames: Annotated[
        str,
        "Comma-separated filenames from the inventory that should support this argument.",
    ],
) -> str:
    """Note which logged sources back a given argument; appends to project notes."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    names = [s.strip() for s in source_filenames.split(",") if s.strip()]
    if not names:
        return "No source filenames provided."
    block = (
        f"\n\n[{_now()[:19]}] Argument → sources mapping:\n"
        f"  Argument: {argument.strip()}\n"
        f"  Sources: {', '.join(names)}\n"
    )
    project.notes = (project.notes or "") + block
    await upsert_project(project)
    return f"Mapped argument to {len(names)} source(s). Saved to project notes."


# ── Drafting / editing / translating ────────────────────────────────────


@tool
async def draft_section(
    section_title: Annotated[str, "Title of the section to draft."],
    instructions: Annotated[str, "What the section should cover, tone, length."],
) -> str:
    """Draft a single article section in Reshit register, returning Hebrew prose."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    from src.llm.factory import create_provider

    provider = create_provider(stage="conversation")
    project_block = render_active_project_block(project)
    system_prompt = (
        "You are an academic writer drafting a single section of a Reshit article. "
        "Write tight scholarly Hebrew prose unless the project's working language is "
        "English. Keep claims defensible. Mark suggested footnote anchors with "
        "[fn: short note] inline. Return only the section body — no headings, "
        "no commentary, no JSON."
    )
    user_message = (
        f"{project_block}\n\n"
        f"SECTION TITLE: {section_title}\n\n"
        f"INSTRUCTIONS:\n{instructions}\n\n"
        "Draft the section now."
    )
    text = await provider.complete(
        system_prompt=system_prompt,
        user_message=user_message,
        response_format="text",
        max_tokens=2200,
        temperature=0.4,
    )
    return text if isinstance(text, str) else str(text)


@tool
async def regenerate_section(
    section_title: Annotated[str, "Title of the section to regenerate."],
    feedback: Annotated[str, "What was wrong with the previous draft and how to fix it."],
) -> str:
    """Re-draft a section based on scholar feedback."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    from src.llm.factory import create_provider

    provider = create_provider(stage="conversation")
    project_block = render_active_project_block(project)
    system_prompt = (
        "You are revising a Reshit article section. Apply the scholar's feedback faithfully. "
        "Match the project's working language. Return only prose."
    )
    user_message = (
        f"{project_block}\n\n"
        f"SECTION TITLE: {section_title}\n\n"
        f"SCHOLAR FEEDBACK:\n{feedback}\n\n"
        "Produce the revised section now."
    )
    text = await provider.complete(
        system_prompt=system_prompt,
        user_message=user_message,
        response_format="text",
        max_tokens=2200,
        temperature=0.4,
    )
    return text if isinstance(text, str) else str(text)


async def _revise_section_impl(text: str, edit_brief: str) -> str:
    from src.llm.factory import create_provider

    provider = create_provider(stage="conversation")
    system_prompt = (
        "You are a scholarly editor for the Reshit journal. Apply the requested edit "
        "while preserving the author's argument and voice. Match the source language."
    )
    user_message = f"EDIT BRIEF: {edit_brief}\n\nCURRENT TEXT:\n{text}\n\nReturn only the revised text."
    out = await provider.complete(
        system_prompt=system_prompt,
        user_message=user_message,
        response_format="text",
        max_tokens=2400,
        temperature=0.3,
    )
    return out if isinstance(out, str) else str(out)


@tool
async def revise_section(
    text: Annotated[str, "The current section text to edit."],
    edit_brief: Annotated[str, "What kind of edit to apply: tighten, restructure, sharpen claims, etc."],
) -> str:
    """Run a focused editing pass over a passage."""
    return await _revise_section_impl(text, edit_brief)


@tool
async def tighten_paragraph(
    paragraph: Annotated[str, "A single paragraph to tighten and sharpen."],
) -> str:
    """Tighten a single paragraph for concision and rigor without changing meaning."""
    return await _revise_section_impl(
        paragraph,
        "Tighten for concision; preserve meaning and citations.",
    )


@tool
async def add_footnote(
    anchor_phrase: Annotated[str, "The phrase in the section the footnote should attach to."],
    footnote_text: Annotated[str, "The full footnote text in Reshit citation style."],
) -> str:
    """Append a footnote draft to the project's notes; the editor agent decides placement later."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    block = (
        f"\n\n[{_now()[:19]}] Footnote draft:\n"
        f"  Anchor: \"{anchor_phrase}\"\n"
        f"  Footnote: {footnote_text}\n"
    )
    project.notes = (project.notes or "") + block
    await upsert_project(project)
    return "Footnote draft saved to project notes."


@tool
async def renumber_footnotes() -> str:
    """Renumber all footnotes in the active project's article (if one exists) sequentially."""
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    article = project.article
    if article is None or not article.footnotes:
        return "There is no article with footnotes on this project yet."
    article.footnotes.sort(key=lambda fn: fn.number)
    for i, fn in enumerate(article.footnotes, 1):
        fn.number = i
    project.article = article
    await upsert_project(project)
    return f"Renumbered {len(article.footnotes)} footnote(s) sequentially."


@tool
async def translate_section_to_english(
    hebrew_text: Annotated[str, "Hebrew section text to translate to English."],
) -> str:
    """Translate a section from Hebrew to academic English while preserving citations."""
    from src.llm.factory import create_provider

    provider = create_provider(stage="conversation")
    system_prompt = (
        "You translate Reshit-style Hebrew academic prose into precise scholarly English. "
        "Preserve transliterated terms in italics where conventional. Keep citations intact. "
        "Do not summarize."
    )
    out = await provider.complete(
        system_prompt=system_prompt,
        user_message=f"Translate to English:\n\n{hebrew_text}",
        response_format="text",
        max_tokens=2400,
        temperature=0.2,
    )
    return out if isinstance(out, str) else str(out)


@tool
async def translate_section_to_hebrew(
    english_text: Annotated[str, "English section text to translate to Hebrew."],
) -> str:
    """Translate a section from English to scholarly Reshit-register Hebrew."""
    from src.llm.factory import create_provider

    provider = create_provider(stage="conversation")
    system_prompt = (
        "You translate academic English into Reshit-style scholarly Hebrew. "
        "Use formal register, preserve citations, do not summarize."
    )
    out = await provider.complete(
        system_prompt=system_prompt,
        user_message=f"Translate to Hebrew:\n\n{english_text}",
        response_format="text",
        max_tokens=2400,
        temperature=0.2,
    )
    return out if isinstance(out, str) else str(out)


@tool
async def translate_attached_document(
    target_language: Annotated[
        str,
        "Target language code or name, e.g. 'en', 'English', 'he', or 'Hebrew'.",
    ] = "en",
    source_language: Annotated[
        str,
        "Optional source language code or name. Leave empty for auto-detect.",
    ] = "",
) -> str:
    """Translate the current turn's attached document with Microsoft Document Translation and email it."""
    from src.common.config import settings
    from src.common.graph_mail import send_file_email
    from src.documents.translation import (
        content_type_for_file_type,
        normalize_translation_language,
        translate_document_with_microsoft,
    )

    ctx = get_turn_context()
    if not settings.document_translation_enabled:
        return (
            "Microsoft document translation is not configured yet. "
            "Set DOCUMENT_TRANSLATION_ENDPOINT and DOCUMENT_TRANSLATION_KEY, then try again."
        )
    if not ctx.scholar_id:
        return "I can't email a translated document without a signed-in scholar identity."
    if not ctx.attachments:
        return "Attach a DOCX, PDF, PPTX, or TXT file and ask me to translate it."

    target = normalize_translation_language(target_language)
    sent: list[str] = []
    for document in ctx.attachments:
        translated = await translate_document_with_microsoft(
            document=document,
            target_language=target,
            source_language=source_language,
        )
        recipient = await send_file_email(
            recipient_user_id=ctx.scholar_id,
            filename=translated.filename,
            content_bytes=translated.content_bytes,
            content_type=getattr(
                translated,
                "content_type",
                content_type_for_file_type(getattr(translated, "file_type", document.file_type)),
            ),
            subject=f"Translated document: {translated.filename}",
            body_text=(
                "Your translated document is attached.\n\n"
                f"Original file: {document.filename}\n"
                f"Target language: {target}"
            ),
            graph_tenant_id=ctx.tenant_id,
            user_graph_token=ctx.user_graph_token,
        )
        sent.append(f"`{translated.filename}` to `{recipient}`")

    if len(sent) == 1:
        return f"I translated the attached document and emailed {sent[0]}."
    return "I translated the attached documents and emailed:\n- " + "\n- ".join(sent)


# ── Formatting (form-only, never content) ──────────────────────────────


# Unicode bidi isolates — invisible markers that lock an embedded run into
# its own direction without changing the surrounding paragraph's base
# direction. Using FSI (auto-detect) lets one helper handle Latin, digits,
# URLs, and quoted Hebrew-inside-English alike.
_BIDI_FSI = "\u2068"  # FIRST STRONG ISOLATE
_BIDI_PDI = "\u2069"  # POP DIRECTIONAL ISOLATE
_BIDI_LRI = "\u2066"  # LEFT-TO-RIGHT ISOLATE
_BIDI_RLI = "\u2067"  # RIGHT-TO-LEFT ISOLATE
_BIDI_MARKS = (_BIDI_FSI, _BIDI_PDI, _BIDI_LRI, _BIDI_RLI)


def _is_hebrew_char(ch: str) -> bool:
    return "\u0590" <= ch <= "\u05ff" or "\ufb1d" <= ch <= "\ufb4f"


def _is_strong_latin(ch: str) -> bool:
    import unicodedata

    if not ch.isalpha():
        return False
    return unicodedata.name(ch, "").startswith("LATIN")


def _line_is_rtl_dominant(line: str) -> bool:
    """True if a line is a Hebrew-base line.

    Uses the Unicode "first-strong" rule (UAX #9): the paragraph direction is
    decided by the first strong directional character. A line counts as RTL-base
    if either:
      (a) the first strong character is Hebrew, OR
      (b) Hebrew strong chars outnumber Latin strong chars (handles lines that
          start with a citation in Latin but are otherwise in Hebrew).

    This matches how Word, Teams, browsers, and modern PDF viewers actually
    decide paragraph alignment, so our isolation pass targets exactly the lines
    a scholar would see misaligned.
    """
    hebrew = 0
    latin = 0
    first_strong = ""
    for ch in line:
        if _is_hebrew_char(ch):
            hebrew += 1
            if not first_strong:
                first_strong = "rtl"
        elif _is_strong_latin(ch):
            latin += 1
            if not first_strong:
                first_strong = "ltr"
    if hebrew == 0:
        return False
    if first_strong == "rtl":
        return True
    return hebrew >= latin


def _wrap_ltr_runs_in_rtl_line(line: str) -> str:
    """Wrap inline Latin / digit / URL runs in U+2068 … U+2069 (FSI/PDI).

    Idempotent — runs already wrapped in any bidi isolate are left alone.
    Hebrew, whitespace, and Hebrew punctuation pass through untouched.
    """
    import re

    if not line or not _line_is_rtl_dominant(line):
        return line

    # A "Latin run" here = at least one Latin letter, optionally including
    # digits, ASCII punctuation, hyphens, slashes, dots, colons, parentheses,
    # @ and underscores — i.e. URLs, emails, citations like "(Berkovits 2003)",
    # acronyms like "M365", and bare English words.
    pattern = re.compile(
        r"[A-Za-z0-9][A-Za-z0-9._:/\-@%&?=#+~()\[\]]*"
    )

    out: list[str] = []
    i = 0
    for m in pattern.finditer(line):
        start, end = m.span()
        run = m.group(0)
        if not any(ch.isalpha() for ch in run):
            # Pure digit/punctuation runs are weakly directional; let the
            # paragraph's base direction handle them rather than over-wrap.
            continue
        # Skip if already inside an isolate produced by a previous pass.
        prev_char = line[start - 1] if start > 0 else ""
        next_char = line[end] if end < len(line) else ""
        if prev_char == _BIDI_FSI and next_char == _BIDI_PDI:
            continue
        if prev_char in (_BIDI_LRI, _BIDI_RLI) and next_char == _BIDI_PDI:
            continue
        out.append(line[i:start])
        out.append(_BIDI_FSI + run + _BIDI_PDI)
        i = end
    out.append(line[i:])
    return "".join(out)


@tool
async def fix_bidi_direction(
    text: Annotated[
        str,
        "The text to wrap inline Latin/numeric runs inside U+2068/U+2069 isolates. "
        "Operates per line; only RTL-dominant lines are touched.",
    ],
) -> str:
    """Lock embedded English / digit runs inside their own bidi isolates so a Hebrew line
    doesn't flip alignment when an English word appears.

    Pure deterministic Unicode pass. Idempotent. Does NOT change any visible glyphs —
    only inserts invisible Unicode bidi controls (U+2068 First Strong Isolate, U+2069
    Pop Directional Isolate). The output renders identically to the input in every
    correct bidi renderer (Word, Teams, browsers, modern PDF), but stops the
    'one English word ruins the line' problem at its source.
    """
    if not text:
        return text
    lines = text.split("\n")
    fixed = [_wrap_ltr_runs_in_rtl_line(line) for line in lines]
    return "\n".join(fixed)


def _strip_bidi_marks(text: str) -> str:
    """Remove all FSI/PDI/LRI/RLI marks from a string (test helper / undo)."""
    out = text
    for mark in _BIDI_MARKS:
        out = out.replace(mark, "")
    return out


def _detect_dominant_bullet(text: str) -> str:
    """Return the bullet marker that appears most often as a line prefix."""
    import re

    counts: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([-*•·▪‣])\s+", line)
        if m:
            counts[m.group(1)] = counts.get(m.group(1), 0) + 1
    if not counts:
        return ""
    return max(counts, key=counts.get)


def _unify_lists_in_text(text: str) -> tuple[str, dict[str, int]]:
    """Normalize bullet markers and numbered-list punctuation across `text`.

    Returns (rewritten_text, stats) where stats reports how many lines were
    touched. Numbered lists are normalized to `N.` form (the Reshit house style
    used in `prompts/`); bullet markers are normalized to whichever marker
    already dominates, with `-` as the fallback.
    """
    import re

    dominant_bullet = _detect_dominant_bullet(text) or "-"
    bullet_changes = 0
    number_changes = 0
    out: list[str] = []
    bullet_re = re.compile(r"^(\s*)([-*•·▪‣])(\s+)")
    number_re = re.compile(r"^(\s*)(\d+)([)\.])(\s+)")
    for line in text.splitlines():
        new_line = line
        m = bullet_re.match(new_line)
        if m and m.group(2) != dominant_bullet:
            new_line = bullet_re.sub(rf"\1{dominant_bullet}\3", new_line, count=1)
            bullet_changes += 1
        m2 = number_re.match(new_line)
        if m2 and m2.group(3) != ".":
            new_line = number_re.sub(rf"\1\2.\4", new_line, count=1)
            number_changes += 1
        out.append(new_line)
    return "\n".join(out), {
        "bullets_changed": bullet_changes,
        "numbers_changed": number_changes,
        "dominant_bullet": dominant_bullet,
    }


@tool
async def unify_list_markers(
    text: Annotated[str, "Text containing one or more bullet or numbered lists."],
) -> str:
    """Normalize bullet and numbered-list markers across a passage.

    - Bullets: pick the marker that already dominates (or `-` if none) and rewrite
      outliers (`*`, `•`, `·`, `▪`, `‣`).
    - Numbered lists: convert `N)` to `N.` (Reshit house style). Numbers
      themselves are NOT renumbered — that's the editor's call.
    Returns the rewritten text.
    """
    if not text:
        return text
    rewritten, _stats = _unify_lists_in_text(text)
    return rewritten


@tool
async def audit_formatting(
    text: Annotated[
        str,
        "A passage to audit. Pass either a section, a paragraph block, or the whole article body.",
    ],
) -> str:
    """Read-only audit: surface formatting problems without changing the text.

    Looks for: bidi/RTL hazards (English embedded in Hebrew lines without isolates),
    mixed bullet/numbered-list markers, mixed footnote-marker styles, mixed citation
    punctuation across the passage, and obvious whitespace inconsistencies.
    """
    if not text:
        return "Empty input — nothing to audit."

    findings: list[str] = []

    rtl_lines_needing_iso = 0
    for line in text.splitlines():
        if not _line_is_rtl_dominant(line):
            continue
        # If a Latin run exists in this RTL line and is not already wrapped, flag it.
        if any(ch.isalpha() and ord(ch) < 0x80 for ch in line):
            wrapped = _wrap_ltr_runs_in_rtl_line(line)
            if wrapped != line:
                rtl_lines_needing_iso += 1
    if rtl_lines_needing_iso:
        findings.append(
            f"{rtl_lines_needing_iso} Hebrew line(s) contain unisolated Latin/digit runs — "
            f"call `fix_bidi_direction` to wrap them in U+2068/U+2069."
        )

    bullet_markers = {b for b in ("-", "*", "•", "·", "▪", "‣") if b in text}
    if len(bullet_markers) >= 2:
        findings.append(
            f"Mixed bullet markers in use: {sorted(bullet_markers)}. "
            f"Call `unify_list_markers` to converge."
        )

    if "1)" in text and "1." in text:
        findings.append(
            "Mixed numbered-list punctuation: both `1)` and `1.` appear. "
            "`unify_list_markers` will normalize to `N.`."
        )

    superscripts = sum(1 for ch in text if ch in "⁰¹²³⁴⁵⁶⁷⁸⁹")
    bracket_fn = text.count("[fn:") + text.count("[FN:")
    if superscripts and bracket_fn:
        findings.append(
            "Mixed footnote markers: superscript digits and `[fn: ...]` anchors both "
            "appear. Decide on one style; renumbering belongs to EditorAgent."
        )

    delivery = await _audit_citation_drift(text)
    if delivery:
        findings.append(delivery)

    if not findings:
        return "No formatting issues detected in the supplied passage."
    return "Formatting audit:\n- " + "\n- ".join(findings)


async def _audit_citation_drift(text: str) -> str:
    """LLM-light heuristic for citation punctuation drift.

    Counts a few cheap signals (mixed page abbreviations, mixed author/year
    delimiters, parenthetical vs. footnote forms) and returns a one-liner if
    drift is plausible. Cheaper than a model call and avoids false positives
    on short snippets.
    """
    import re

    page_pp = len(re.findall(r"\b(p{1,2})\.?\s*\d", text))
    page_he = text.count("עמ' ") + text.count("עמ׳ ")
    if page_pp and page_he:
        return (
            "Mixed page abbreviations across citations (`p.` / `pp.` and `עמ'`). "
            "Pick one per language and call `unify_citation_punctuation` with a clear brief."
        )

    semicolons = len(re.findall(r"\)\s*;\s*\(", text))
    commas = len(re.findall(r"\)\s*,\s*\(", text))
    if semicolons and commas:
        return (
            "Mixed delimiters between consecutive parenthetical citations (`); (` and `), (`). "
            "Pick one and call `unify_citation_punctuation`."
        )
    return ""


@tool
async def unify_citation_punctuation(
    text: Annotated[
        str,
        "The text whose citations should be normalized (no bibliographic facts will change).",
    ],
    target_style_brief: Annotated[
        str,
        "A short brief describing the target style (e.g. 'Hebrew footnotes: author, title, publisher, year, עמ׳ N.'). "
        "Be specific about punctuation, field order, and language of connector words.",
    ],
) -> str:
    """LLM-driven pass that normalizes citation punctuation, field order, and connector
    language WITHOUT changing any author, title, year, publisher, or page number.

    Pass a clear `target_style_brief`. The model is instructed to refuse silent edits
    to bibliographic facts and to flag anything ambiguous.
    """
    if not text.strip():
        return text
    from src.llm.factory import create_provider

    provider = create_provider(stage="conversation")
    system_prompt = (
        "You are a Reshit-journal copy editor. Your ONLY job is to normalize citation "
        "punctuation, field order, and the language of connector words (e.g. 'ed.', "
        "'trans.', 'עורך', 'מהדורה') so that every citation in the passage uses ONE "
        "consistent style. You MUST NOT change any author name, title, publisher, "
        "place of publication, year, or page number. You MUST NOT translate citation "
        "content. You MUST NOT add or remove citations. If a citation is missing data, "
        "leave it as-is and append a single line at the end starting with `[FORMATTER NOTE]` "
        "describing what's missing. Return only the rewritten passage (plus the optional note)."
    )
    user_message = (
        f"TARGET STYLE BRIEF:\n{target_style_brief.strip()}\n\n"
        f"PASSAGE:\n{text}\n\n"
        "Rewrite citations to match the brief. Do not touch prose."
    )
    out = await provider.complete(
        system_prompt=system_prompt,
        user_message=user_message,
        response_format="text",
        max_tokens=2400,
        temperature=0.1,
    )
    return out if isinstance(out, str) else str(out)


@tool
async def format_check_article() -> str:
    """Run `audit_formatting` over the persisted article on the active project.

    Read-only — does not mutate the project. Reports per-section findings so the
    scholar can decide which sections need `apply_formatting_pass`.
    """
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    article = project.article
    if article is None:
        return "There is no generated article on this project yet — nothing to audit."
    sections = getattr(getattr(article, "body", None), "sections", []) or []
    if not sections:
        return "The article has no sections — nothing to audit."

    lines: list[str] = [f"Formatting audit of '{getattr(article.title_block, 'title_he', project.title)}':"]
    for idx, section in enumerate(sections, 1):
        body = getattr(section, "body", "") or getattr(section, "text", "") or ""
        report = await audit_formatting.func(text=body)
        if report.startswith("No formatting issues"):
            lines.append(f"  {idx}. clean.")
        else:
            heading = getattr(section, "title", "") or getattr(section, "heading", "") or "(untitled)"
            lines.append(f"  {idx}. {heading}: {report.splitlines()[1] if len(report.splitlines()) > 1 else report}")
    return "\n".join(lines)


@tool
async def apply_formatting_pass(
    section_index: Annotated[
        int,
        "1-based index into the article's sections list. Use 0 to apply to all sections.",
    ] = 0,
) -> str:
    """Apply the deterministic format fixes (bidi isolates + list-marker unification)
    to one or all sections of the persisted article and save the project.

    Citation cleanup is intentionally NOT included here — it requires a target-style
    brief and goes through `unify_citation_punctuation`.
    """
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    article = project.article
    if article is None:
        return "There is no generated article on this project yet — nothing to format."
    sections = getattr(getattr(article, "body", None), "sections", []) or []
    if not sections:
        return "The article has no sections — nothing to format."

    indices: list[int]
    if section_index == 0:
        indices = list(range(len(sections)))
    elif 1 <= section_index <= len(sections):
        indices = [section_index - 1]
    else:
        return f"section_index {section_index} out of range (1..{len(sections)} or 0 for all)."

    touched = 0
    bullet_changes = 0
    number_changes = 0
    bidi_changes = 0
    for i in indices:
        section = sections[i]
        body = getattr(section, "body", None)
        attr = "body"
        if body is None:
            body = getattr(section, "text", None)
            attr = "text"
        if not body:
            continue
        bidi_fixed = "\n".join(_wrap_ltr_runs_in_rtl_line(line) for line in body.split("\n"))
        list_fixed, stats = _unify_lists_in_text(bidi_fixed)
        if list_fixed != body:
            setattr(section, attr, list_fixed)
            touched += 1
            bullet_changes += stats["bullets_changed"]
            number_changes += stats["numbers_changed"]
            if bidi_fixed != body:
                bidi_changes += 1

    if touched:
        await upsert_project(project)

    return (
        f"Formatting pass applied to {touched} section(s): "
        f"{bidi_changes} with bidi isolation, "
        f"{bullet_changes} bullet marker(s) normalized, "
        f"{number_changes} numbered-list marker(s) normalized."
    )


@tool
async def localize_citation(
    citation: Annotated[str, "The citation to localize."],
    target_language: Annotated[str, "'hebrew' or 'english'."],
) -> str:
    """Convert a citation between Hebrew and English while keeping bibliographic structure."""
    from src.llm.factory import create_provider

    provider = create_provider(stage="conversation")
    system_prompt = (
        "You convert Reshit-style citations between Hebrew and English. "
        "Preserve author, title, publisher, year and pages. Use the target language's "
        "punctuation conventions. Return only the converted citation."
    )
    out = await provider.complete(
        system_prompt=system_prompt,
        user_message=f"Target language: {target_language}\n\nCitation:\n{citation}",
        response_format="text",
        max_tokens=400,
        temperature=0.1,
    )
    return out if isinstance(out, str) else str(out)


# ── Full pipeline (wraps run_stage0/1/2) ─────────────────────────────────


@tool
async def generate_full_article(
    user_prompt: Annotated[
        str,
        "What the scholar wants the article to argue and any framing context.",
    ],
) -> str:
    """Run the full Reshit article pipeline (Stage 0 → Stage 1 → Stage 2) on this turn's uploads.

    Use this only when the scholar has uploaded source documents this turn and wants
    a complete article draft. The result is saved on the active project as `project.article`.
    """
    ctx = get_turn_context()
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    if not ctx.attachments:
        return (
            "I need the source documents attached on this turn to generate a full article. "
            "Please upload your source drafts first."
        )

    from src.pipeline.orchestrator import run_stage0, run_stage1, run_stage2

    try:
        registry, full_texts = await run_stage0(ctx.attachments)
    except Exception as exc:
        logger.exception("full_pipeline_stage0_failed")
        return f"Stage 0 ingestion failed: {exc}"

    try:
        plan = await run_stage1(registry, user_prompt)
    except Exception as exc:
        logger.exception("full_pipeline_stage1_failed")
        return f"Stage 1 planning failed: {exc}"

    try:
        article: ReshitArticle = await run_stage2(plan, registry, full_texts, user_prompt)
    except Exception as exc:
        logger.exception("full_pipeline_stage2_failed")
        return f"Stage 2 generation failed: {exc}"

    project.plan = plan
    project.article = article
    project.stage = ProjectStage.editing
    await upsert_project(project)

    return (
        f"Generated full article '{article.title_block.title_he}' with "
        f"{len(article.body.sections)} sections and {len(article.footnotes)} footnotes. "
        f"Saved on project '{project.project_id}'. Stage moved to [editing]."
    )


@tool
async def apply_plan(
    user_prompt: Annotated[str, "Framing context for what the article should argue."] = "",
) -> str:
    """Run Stage 1 planning over the active project's source uploads (or stored registry)."""
    ctx = get_turn_context()
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    from src.pipeline.orchestrator import run_stage0, run_stage1

    if ctx.attachments:
        try:
            registry, _full_texts = await run_stage0(ctx.attachments)
        except Exception as exc:
            return f"Stage 0 failed: {exc}"
    else:
        return (
            "No fresh uploads and no persisted registry on the project yet. "
            "Upload source documents first or call generate_full_article."
        )
    try:
        plan = await run_stage1(registry, user_prompt or project.thesis_draft or project.title)
    except Exception as exc:
        return f"Stage 1 planning failed: {exc}"
    project.plan = plan
    project.stage = ProjectStage.drafting
    await upsert_project(project)
    return (
        f"Stage 1 plan generated with {len(plan.sections)} sections. "
        f"Active project moved to [drafting]."
    )


# ── Reflection helpers ──────────────────────────────────────────────────


@tool
async def request_reflection() -> str:
    """Compute a fresh reflection on the active project and surface it to the scholar.

    Use this when the scholar asks "what do you understand about my project?", or
    "summarize where we are". Returns a human-readable summary; the scholar can
    then call `confirm_reflection_delta` or `discard_pending_reflection`.
    """
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    ctx = get_turn_context()
    recent = ctx.extras.get("recent_dialog", "") if ctx.extras else ""
    delta = await compute_reflection_delta(project, recent)
    ctx.extras["pending_reflection"] = delta.model_dump(mode="json")
    parts = [
        "Here is my current understanding of where you stand:",
        delta.summary_for_scholar or "(no summary)",
    ]
    if delta.proposed_stage:
        parts.append(f"Stage proposal: {delta.proposed_stage}")
    if delta.proposed_thesis:
        parts.append(f"Thesis proposal: {delta.proposed_thesis[:400]}")
    if delta.new_sources:
        parts.append(f"New sources to log: {len(delta.new_sources)}")
    if delta.new_open_threads:
        parts.append(f"New open threads: {len(delta.new_open_threads)}")
    parts.append(
        "If this is right, ask me to confirm; if not, tell me what to fix and I'll re-reflect."
    )
    return "\n\n".join(parts)


@tool
async def confirm_reflection_delta(
    corrections: Annotated[
        str,
        "Optional free-text corrections the scholar wants applied before persisting "
        "(e.g., 'change stage to drafting; the thesis is X').",
    ] = "",
) -> str:
    """Persist the pending reflection delta into the active project, optionally with corrections.

    Applies stage/thesis/title proposals, appends new sources/open threads/key questions,
    and writes an entry to project.reflections_log. Then clears the pending delta.
    """
    ctx = get_turn_context()
    _scholar_id, project, err = await _require_active_project()
    if err:
        return err
    pending = ctx.extras.get("pending_reflection") if ctx.extras else None
    if not pending:
        return "There is no pending reflection to confirm. Call `request_reflection` first."
    try:
        delta = ReflectionDelta(**pending)
    except Exception:
        return "The pending reflection was malformed and couldn't be applied."

    if delta.proposed_stage:
        try:
            project.stage = ProjectStage(delta.proposed_stage)
        except ValueError:
            pass
    if delta.proposed_title:
        project.title = delta.proposed_title.strip() or project.title
    if delta.proposed_thesis:
        project.thesis_draft = delta.proposed_thesis.strip()
    for src in delta.new_sources:
        target = project.source_inventory if src.role != "reference" else project.reference_inventory
        target.append(src)
    for thread in delta.new_open_threads:
        project.open_threads.append(thread)
    for tid in delta.resolved_thread_ids:
        for t in project.open_threads:
            if t.id == tid:
                t.resolved = True
    for q in delta.new_key_questions:
        if q and q not in project.key_questions:
            project.key_questions.append(q)

    delta.confirmed_by_scholar = True
    delta.confirmed_at = _now()
    project.reflections_log.append(
        ReflectionLogEntry(
            timestamp=_now(),
            summary=(corrections.strip() or delta.summary_for_scholar)[:1200],
            delta=delta,
            confirmed_by_scholar=True,
        )
    )
    await upsert_project(project)
    ctx.extras.pop("pending_reflection", None)
    return (
        f"Reflection applied to project '{project.project_id}'. "
        f"Stage: [{project.stage.value}]; sources: {len(project.source_inventory)}; "
        f"open threads: {sum(1 for t in project.open_threads if not t.resolved)}."
    )


@tool
async def discard_pending_reflection() -> str:
    """Discard the pending reflection without changing the project."""
    ctx = get_turn_context()
    if ctx.extras.pop("pending_reflection", None):
        return "Discarded the pending reflection."
    return "There was no pending reflection to discard."


# ── Tool group registries (used by agent factories) ─────────────────────


PROJECT_MANAGEMENT_TOOLS: list[Any] = [
    list_projects,
    create_project,
    switch_project,
    show_active_project,
    set_project_stage,
    update_project_title,
]

REFLECTION_TOOLS: list[Any] = [
    request_reflection,
    confirm_reflection_delta,
    discard_pending_reflection,
]

DISCOVERY_TOOLS: list[Any] = [
    update_thesis,
    record_key_question,
    record_open_thread,
    resolve_open_thread,
    show_active_project,
]

SOURCE_TOOLS: list[Any] = [
    add_source,
    list_sources,
    mark_source_read,
    dedupe_sources,
    attach_pending_uploads,
    suggest_web_sources,
    show_active_project,
]

ARGUMENT_TOOLS: list[Any] = [
    propose_counterargument,
    map_argument_to_sources,
    update_thesis,
    record_open_thread,
    resolve_open_thread,
    show_active_project,
]

DRAFTING_TOOLS: list[Any] = [
    draft_section,
    regenerate_section,
    apply_plan,
    show_active_project,
]

EDITOR_TOOLS: list[Any] = [
    revise_section,
    tighten_paragraph,
    add_footnote,
    renumber_footnotes,
    show_active_project,
]

TRANSLATOR_TOOLS: list[Any] = [
    translate_section_to_english,
    translate_section_to_hebrew,
    translate_attached_document,
    localize_citation,
    show_active_project,
]

FORMATTING_TOOLS: list[Any] = [
    audit_formatting,
    fix_bidi_direction,
    unify_list_markers,
    unify_citation_punctuation,
    format_check_article,
    apply_formatting_pass,
    show_active_project,
]

FULL_PIPELINE_TOOLS: list[Any] = [
    generate_full_article,
    apply_plan,
    show_active_project,
]


__all__ = [
    "PROJECT_MANAGEMENT_TOOLS",
    "REFLECTION_TOOLS",
    "DISCOVERY_TOOLS",
    "SOURCE_TOOLS",
    "ARGUMENT_TOOLS",
    "DRAFTING_TOOLS",
    "EDITOR_TOOLS",
    "TRANSLATOR_TOOLS",
    "FORMATTING_TOOLS",
    "FULL_PIPELINE_TOOLS",
    # Individual tools (re-exported for tests):
    "list_projects",
    "create_project",
    "switch_project",
    "show_active_project",
    "set_project_stage",
    "update_project_title",
    "add_source",
    "list_sources",
    "mark_source_read",
    "dedupe_sources",
    "attach_pending_uploads",
    "suggest_web_sources",
    "update_thesis",
    "record_key_question",
    "record_open_thread",
    "resolve_open_thread",
    "propose_counterargument",
    "map_argument_to_sources",
    "draft_section",
    "regenerate_section",
    "revise_section",
    "tighten_paragraph",
    "add_footnote",
    "renumber_footnotes",
    "translate_section_to_english",
    "translate_section_to_hebrew",
    "translate_attached_document",
    "localize_citation",
    "audit_formatting",
    "fix_bidi_direction",
    "unify_list_markers",
    "unify_citation_punctuation",
    "format_check_article",
    "apply_formatting_pass",
    "generate_full_article",
    "apply_plan",
    "request_reflection",
    "confirm_reflection_delta",
    "discard_pending_reflection",
]
