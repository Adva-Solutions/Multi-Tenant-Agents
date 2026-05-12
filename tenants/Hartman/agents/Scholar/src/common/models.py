"""Data contracts — Pydantic models for pipeline stages, article output, and session state."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field, field_validator


# ── Stage 0: Document Registry ──


class BiblioInfo(BaseModel):
    """Bibliographic info for reference documents."""
    author: str = ""
    title: str = ""
    journal_or_publisher: str = ""
    year: str = ""
    pages: str = ""

    @field_validator("*", mode="before")
    @classmethod
    def _coerce_none(cls, v: object) -> object:
        """LLM may return null for optional fields — coerce to empty string."""
        if v is None:
            return ""
        return str(v) if not isinstance(v, str) else v


class DocumentSummary(BaseModel):
    """Structured summary produced by Stage 0."""
    main_argument: str
    key_claims: list[str] = Field(default_factory=list)
    sources_cited: list[str] = Field(default_factory=list)
    sections: list[str] = Field(default_factory=list)
    bibliographic_info: BiblioInfo | None = None

    @field_validator("main_argument", mode="before")
    @classmethod
    def _coerce_main_argument(cls, v: object) -> str:
        if v is None:
            return ""
        return str(v) if not isinstance(v, str) else v

    @field_validator("key_claims", "sources_cited", "sections", mode="before")
    @classmethod
    def _coerce_string_list(cls, v: object) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        if isinstance(v, (list, tuple, set)):
            return [str(item) for item in v if item is not None]
        return [str(v)]


class Stage0SummaryPayload(BaseModel):
    """Validated Stage 0 response payload returned by the LLM."""
    role: str = "source"
    language: str = ""
    summary: DocumentSummary

    @field_validator("role", "language", mode="before")
    @classmethod
    def _coerce_string_field(cls, v: object) -> str:
        if v is None:
            return ""
        return str(v) if not isinstance(v, str) else v


class DocumentEntry(BaseModel):
    """One ingested document with metadata and summary."""
    doc_id: str
    filename: str
    file_type: str = ""  # "docx" | "pdf" | "pptx" | "txt"
    role: str = ""  # "source" | "reference"
    language: str = ""  # "hebrew" | "english" | "mixed"
    page_count: int = 0
    token_count: int = 0
    summary: DocumentSummary | None = None


class DocumentRegistry(BaseModel):
    """Stage 0 output — all ingested documents."""
    documents: list[DocumentEntry] = Field(default_factory=list)
    total_token_count: int = 0


# ── Stage 1: Article Plan ──


class TitleProposal(BaseModel):
    title_he: str
    subtitle_he: str = ""
    title_en: str
    subtitle_en: str = ""


class AuthorInfo(BaseModel):
    name_he: str = ""
    name_en: str = ""
    affiliation_he: str = ""
    affiliation_en: str = ""


class PlanSection(BaseModel):
    """One section in the article plan."""
    header: str
    role: str  # "introduction" | "body" | "conclusion"
    intent: str
    source_docs: list[str] = Field(default_factory=list)
    reference_docs: list[str] = Field(default_factory=list)
    key_points: list[str] = Field(default_factory=list)


class FootnoteSources(BaseModel):
    primary: list[str] = Field(default_factory=list)
    secondary_he: list[str] = Field(default_factory=list)
    secondary_en: list[str] = Field(default_factory=list)


class ArticlePlan(BaseModel):
    """Stage 1 output — intellectual blueprint for the article."""
    title_proposal: TitleProposal
    authors: list[AuthorInfo] = Field(default_factory=list)
    thesis: str
    article_type: str = "research_article"
    language: str = "hebrew"
    sectioning_system: str = "hybrid"  # "named" | "lettered" | "hybrid"
    sections: list[PlanSection] = Field(default_factory=list)
    acknowledgment: str = ""
    estimated_footnote_sources: FootnoteSources | None = None


# ── Final Output: Reshit Article ──


class ArticleSection(BaseModel):
    """One section of the generated article."""
    role: str  # "introduction" | "body" | "conclusion"
    header: str
    text: str
    subsections: list[dict] = Field(default_factory=list)

    @field_validator("role", "header", "text", mode="before")
    @classmethod
    def _coerce_section_strings(cls, v: object) -> str:
        if v is None:
            return ""
        return str(v) if not isinstance(v, str) else v


class Footnote(BaseModel):
    number: int
    text: str

    @field_validator("number", mode="before")
    @classmethod
    def _coerce_number(cls, v: object) -> int:
        if v is None or v == "":
            return 0
        return int(v)

    @field_validator("text", mode="before")
    @classmethod
    def _coerce_text(cls, v: object) -> str:
        if v is None:
            return ""
        return str(v) if not isinstance(v, str) else v


class TitleBlock(BaseModel):
    title_he: str
    subtitle_he: str = ""
    title_en: str
    subtitle_en: str = ""
    authors: list[AuthorInfo] = Field(default_factory=list)
    language: str = "hebrew"
    article_type: str = "research_article"


class ArticleBody(BaseModel):
    sectioning_system: str = "hybrid"
    sections: list[ArticleSection] = Field(default_factory=list)


class AbstractEN(BaseModel):
    text: str

    @field_validator("text", mode="before")
    @classmethod
    def _coerce_text(cls, v: object) -> str:
        if v is None:
            return ""
        return str(v) if not isinstance(v, str) else v


class SectionGenerationPayload(BaseModel):
    """Validated Stage 2 response payload for a single generated section."""
    section: ArticleSection
    footnotes: list[Footnote] = Field(default_factory=list)
    next_footnote_number: int = 1

    @field_validator("next_footnote_number", mode="before")
    @classmethod
    def _coerce_next_footnote_number(cls, v: object) -> int:
        if v is None or v == "":
            return 1
        return int(v)


class AbstractResponsePayload(BaseModel):
    """Validated abstract-generation response payload."""
    abstract_en: AbstractEN


class IntentClassificationPayload(BaseModel):
    """Validated turn-intent classification payload."""
    intent: str = "other"
    confidence: float = 0.0
    rationale: str = ""

    @field_validator("intent", "rationale", mode="before")
    @classmethod
    def _coerce_intent_strings(cls, v: object) -> str:
        if v is None:
            return ""
        return str(v) if not isinstance(v, str) else v

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_confidence(cls, v: object) -> float:
        if v is None or v == "":
            return 0.0
        return float(v)


class ReshitArticle(BaseModel):
    """Complete Reshit-format article output."""
    title_block: TitleBlock
    acknowledgment: str = ""
    body: ArticleBody
    footnotes: list[Footnote] = Field(default_factory=list)
    abstract_en: AbstractEN


# ── Session State (Cosmos DB) ──


class PipelineStatus(str, Enum):
    awaiting_docs = "awaiting_docs"
    ingesting = "ingesting"
    planning = "planning"
    awaiting_approval = "awaiting_approval"
    document_translation_queued = "document_translation_queued"
    document_translation_running = "document_translation_running"
    document_translation_emailing = "document_translation_emailing"
    document_translation_completed = "document_translation_completed"
    document_translation_failed = "document_translation_failed"
    queued_for_delivery = "queued_for_delivery"
    generating_background = "generating_background"
    rendering_docx = "rendering_docx"
    emailing = "emailing"
    generating = "generating"
    completed = "completed"
    delivery_failed = "delivery_failed"
    error = "error"


class DeliveryJobKind(str, Enum):
    fast_path = "fast_path"
    article_from_plan = "article_from_plan"


class DeliveryJobStatus(str, Enum):
    queued = "queued"
    generating = "generating"
    rendering_docx = "rendering_docx"
    emailing = "emailing"
    emailed = "emailed"
    failed = "failed"


class DeliveryJob(BaseModel):
    """Background article delivery job persisted with the session."""

    job_id: str
    kind: DeliveryJobKind
    status: DeliveryJobStatus = DeliveryJobStatus.queued
    requested_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    started_at: str = ""
    article_ready_at: str = ""
    docx_rendered_at: str = ""
    email_started_at: str = ""
    completed_at: str = ""
    requested_by_activity_id: str = ""
    reply_to_activity_id: str = ""
    service_url: str = ""
    user_aad_id: str = ""
    user_channel_id: str = ""
    channel_id: str = ""
    tenant_id: str = ""
    recipient_email: str = ""
    attachment_filename: str = ""
    attempts: int = 0
    last_error: str = ""
    lease_owner: str = ""
    lease_expires_at: str = ""
    audit_record_id: str = ""
    audit_date: str = ""


class DocumentTranslationJobStatus(str, Enum):
    queued = "queued"
    submitted = "submitted"
    translating = "translating"
    downloading = "downloading"
    emailing = "emailing"
    emailed = "emailed"
    failed = "failed"


class DocumentTranslationFileStatus(str, Enum):
    queued = "queued"
    submitted = "submitted"
    translated = "translated"
    emailed = "emailed"
    failed = "failed"


class DocumentTranslationFile(BaseModel):
    """One file inside a durable document translation job."""

    original_filename: str
    translated_filename: str = ""
    file_type: str = ""
    content_type: str = ""
    source_blob_name: str = ""
    target_blob_name: str = ""
    source_url: str = ""
    target_url: str = ""
    translator_operation_url: str = ""
    translator_job_id: str = ""
    status: DocumentTranslationFileStatus = DocumentTranslationFileStatus.queued
    translated_bytes: int = 0
    recipient_email: str = ""
    last_error: str = ""


class DocumentTranslationJob(BaseModel):
    """Background translation job persisted with the session."""

    job_id: str
    status: DocumentTranslationJobStatus = DocumentTranslationJobStatus.queued
    target_language: str = "en"
    source_language: str = ""
    requested_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    started_at: str = ""
    completed_at: str = ""
    requested_by_activity_id: str = ""
    reply_to_activity_id: str = ""
    service_url: str = ""
    user_aad_id: str = ""
    user_channel_id: str = ""
    channel_id: str = ""
    tenant_id: str = ""
    files: list[DocumentTranslationFile] = Field(default_factory=list)
    attempts: int = 0
    last_error: str = ""
    lease_owner: str = ""
    lease_expires_at: str = ""
    audit_record_id: str = ""
    audit_date: str = ""


class ChatMessage(BaseModel):
    """One turn in the conversation history."""
    role: str  # "user" or "assistant"
    content: str


class InputAttachmentAudit(BaseModel):
    """Inbound attachment metadata captured for manager auditing."""

    name: str = ""
    content_type: str = ""
    file_type: str = ""
    has_content_url: bool = False
    has_download_url: bool = False
    has_inline_content: bool = False


class ResolvedDocumentAudit(BaseModel):
    """Resolved input document metadata used by the pipeline."""

    filename: str
    file_type: str = ""
    input_method: str = ""
    size_bytes: int = 0


class OutputArtifactAudit(BaseModel):
    """Generated artifact metadata for manager-visible delivery tracing."""

    artifact_kind: str
    filename: str = ""
    delivery_method: str = ""
    status: str = ""
    size_bytes: int = 0
    recipient: str = ""
    location: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class UserFeedbackAudit(BaseModel):
    """Feedback captured for a specific user-facing junction."""

    junction: str = ""
    sentiment: str = ""
    note: str = ""
    source: str = ""
    related_reply_activity_id: str = ""
    submitted_at: str = ""


class InteractionAuditRecord(BaseModel):
    """Durable per-turn audit record retained beyond session TTL."""

    id: str
    record_type: str = "interaction"
    audit_date: str
    conversation_id: str
    activity_id: str
    channel_id: str = ""
    service_url: str = ""
    from_user_id: str = ""
    user_display_name: str = ""
    user_aad_id: str = ""
    tenant_id: str = ""
    intent: str = ""
    session_status_before: str = ""
    session_status_after: str = ""
    user_prompt: str = ""
    assistant_response: str = ""
    assistant_response_format: str = ""
    response_delivery_status: str = ""
    reply_activity_id: str = ""
    resolved_documents: list[ResolvedDocumentAudit] = Field(default_factory=list)
    inbound_attachments: list[InputAttachmentAudit] = Field(default_factory=list)
    output_artifacts: list[OutputArtifactAudit] = Field(default_factory=list)
    feedback: UserFeedbackAudit | None = None
    error_details: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    ttl: int = 7776000  # 90 days


class ManagerReportStatus(str, Enum):
    queued = "queued"
    running = "running"
    completed = "completed"
    failed = "failed"


class DailyManagerReport(BaseModel):
    """Daily manager report summary and delivery/archive state."""

    id: str
    record_type: str = "manager_report"
    report_date: str
    status: ManagerReportStatus = ManagerReportStatus.queued
    recipient_email: str = ""
    total_interactions: int = 0
    unique_users: int = 0
    failure_count: int = 0
    archived_report_filename: str = ""
    archived_report_url: str = ""
    email_sent_at: str = ""
    archive_saved_at: str = ""
    compiled_at: str = ""
    summary_text: str = ""
    detail_markdown: str = ""
    interaction_ids: list[str] = Field(default_factory=list)
    last_error: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    ttl: int = 31536000  # 365 days


class ScholarReportFinding(BaseModel):
    """One LLM-diagnosed issue or notable pattern in a scholar report."""

    title: str
    category: str
    severity: str = "medium"
    confidence: str = "medium"
    summary: str = ""
    evidence: str = ""
    affected_users: list[str] = Field(default_factory=list)
    affected_user_ids: list[str] = Field(default_factory=list)
    interaction_ids: list[str] = Field(default_factory=list)
    prompt_examples: list[str] = Field(default_factory=list)
    suggested_fix: str = ""


class PerUserBreakdown(BaseModel):
    """Per-scholar weekly activity summary included in global reports."""

    display_name: str = ""
    user_aad_id: str = ""
    interaction_count: int = 0
    intents: dict[str, int] = Field(default_factory=dict)
    failure_count: int = 0
    llm_note: str = ""
    finding_indices: list[int] = Field(default_factory=list)


class ScholarReportLLMOutput(BaseModel):
    """Structured output expected from the scholar report analyzer."""

    executive_summary: str = ""
    findings: list[ScholarReportFinding] = Field(default_factory=list)
    per_user_notes: dict[str, str] = Field(default_factory=dict)


class ScholarReport(BaseModel):
    """Weekly or on-demand scholar diagnostic report."""

    id: str
    record_type: str = "scholar_report"
    schedule_kind: str = "custom"
    window_start: str
    window_end: str
    user_filter_aad_id: str = ""
    user_filter_display_name: str = ""
    status: ManagerReportStatus = ManagerReportStatus.queued
    recipient_email: str = ""
    total_interactions: int = 0
    unique_users: int = 0
    total_test_traffic: int = 0
    executive_summary: str = ""
    findings: list[ScholarReportFinding] = Field(default_factory=list)
    per_user_breakdowns: list[PerUserBreakdown] = Field(default_factory=list)
    summary_text: str = ""
    detail_markdown: str = ""
    interaction_ids: list[str] = Field(default_factory=list)
    archived_report_filename: str = ""
    archived_report_url: str = ""
    email_sent_at: str = ""
    archive_saved_at: str = ""
    compiled_at: str = ""
    llm_model: str = ""
    llm_calls: int = 0
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    last_error: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    ttl: int = 31536000


class SessionState(BaseModel):
    """Conversation state persisted in Cosmos DB across turns."""
    id: str = ""  # conversation_id (Cosmos document ID)
    conversation_id: str = ""
    scholar_id: str = ""  # AAD object ID — links this session to a ScholarProfile
    active_project_id: str = ""  # currently selected project_id under that scholar
    status: PipelineStatus = PipelineStatus.awaiting_docs
    user_prompt: str = ""
    registry: DocumentRegistry | None = None
    plan: ArticlePlan | None = None
    article: ReshitArticle | None = None
    full_texts: dict[str, str] = Field(default_factory=dict)  # doc_id -> extracted text
    messages: list[ChatMessage] = Field(default_factory=list)  # conversation history
    external_context: str = ""  # conversation history from invoking chat
    delivery_job: DeliveryJob | None = None
    document_translation_job: DocumentTranslationJob | None = None
    pending_reflection: "ReflectionDelta | None" = None  # awaiting scholar confirmation
    turns_since_last_reflection: int = 0
    workflow_checkpoint_id: str = ""  # latest MAF workflow checkpoint for this conversation
    workflow_pending_request_id: str = ""  # outstanding request_info awaiting scholar input
    error_details: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    ttl: int = 86400  # 24 hours


# ── Per-scholar persistent profile and projects ──


class ProjectStage(str, Enum):
    """Where the scholar is in their work on a given project."""
    discovery = "discovery"
    sources = "sources"
    argument = "argument"
    drafting = "drafting"
    editing = "editing"
    translating = "translating"
    finalized = "finalized"


class SourceRef(BaseModel):
    """A single source the scholar has identified for a project."""
    filename: str = ""
    sharepoint_url: str = ""
    role: str = "source"  # "source" | "reference"
    status: str = "pending"  # "pending" | "read" | "summarized" | "cited"
    doc_id: str = ""  # populated once ingested into a DocumentRegistry
    note: str = ""
    added_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class OpenThread(BaseModel):
    """An unresolved task or question the agent owes follow-up on."""
    id: str
    note: str
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    resolved: bool = False


class ReflectionDelta(BaseModel):
    """Structured proposal for project state changes; applied only after scholar confirms."""
    summary_for_scholar: str = ""
    proposed_stage: str = ""  # empty = no stage change proposed
    proposed_thesis: str = ""  # empty = no thesis change proposed
    proposed_title: str = ""
    new_sources: list[SourceRef] = Field(default_factory=list)
    new_open_threads: list[OpenThread] = Field(default_factory=list)
    resolved_thread_ids: list[str] = Field(default_factory=list)
    new_key_questions: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    confirmed_by_scholar: bool = False
    confirmed_at: str = ""


class ReflectionLogEntry(BaseModel):
    """An append-only entry in the project's reflection history."""
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    summary: str = ""
    delta: ReflectionDelta | None = None
    confirmed_by_scholar: bool = False


class Project(BaseModel):
    """A scholarly project — one ongoing piece of writing/research for a scholar.

    Persisted in the `projects` Cosmos container. Document id is `{scholar_id}::{project_id}`,
    partition key is `/scholar_id`. No TTL — projects persist indefinitely.
    """

    id: str = ""  # `{scholar_id}::{project_id}` (Cosmos doc ID)
    scholar_id: str = ""
    project_id: str = ""  # url-safe slug, unique per scholar
    title: str = ""  # working title, can be renamed
    stage: ProjectStage = ProjectStage.discovery
    thesis_draft: str = ""
    key_questions: list[str] = Field(default_factory=list)
    source_inventory: list[SourceRef] = Field(default_factory=list)
    reference_inventory: list[SourceRef] = Field(default_factory=list)
    plan: ArticlePlan | None = None
    article: ReshitArticle | None = None
    open_threads: list[OpenThread] = Field(default_factory=list)
    reflections_log: list[ReflectionLogEntry] = Field(default_factory=list)
    notes: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_active_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ScholarProfile(BaseModel):
    """A per-scholar profile spanning all conversations and projects.

    Persisted in the `scholars` Cosmos container. Document id and partition key
    are both `scholar_id` (AAD object ID).
    """

    id: str = ""  # scholar_id (Cosmos doc ID)
    scholar_id: str = ""  # AAD object ID
    display_name: str = ""
    preferred_language: str = "hebrew"  # "hebrew" | "english"
    working_languages: list[str] = Field(default_factory=lambda: ["hebrew", "english"])
    scholarly_interests: list[str] = Field(default_factory=list)
    known_recurring_themes: list[str] = Field(default_factory=list)
    default_register_overrides: dict[str, str] = Field(default_factory=dict)
    project_ids: list[str] = Field(default_factory=list)
    last_active_project_id: str = ""
    profile_version: int = 1
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


# Resolve forward references — SessionState references ReflectionDelta declared below it.
SessionState.model_rebuild()
