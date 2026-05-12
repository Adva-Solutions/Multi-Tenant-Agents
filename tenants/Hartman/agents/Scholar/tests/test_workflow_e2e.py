"""End-to-end smoke tests for the agentic workflow.

Verifies:
- The cached HandoffBuilder workflow can be built without LLM calls.
- The agentic bot path delegates to the workflow and never touches the
  legacy intent ladder when settings.workflow_mode == 'agentic'.
- Per-turn TurnContext is populated correctly (scholar id, project id).
- Falls back to the in-memory checkpoint store when Cosmos is not configured.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from src.agent import bot, bot_agentic
from src.agent.agents.context import get_turn_context
from src.agent.workflow import (
    CosmosCheckpointStorage,
    build_scholar_workflow,
    get_checkpoint_storage,
    reset_workflow_cache,
)
from src.common.config import settings
from src.common.models import PipelineStatus, SessionState
from src.documents.resolver import DocumentInput


@pytest.fixture(autouse=True)
def _reset_workflow_each_test():
    reset_workflow_cache()
    yield
    reset_workflow_cache()


def test_workflow_builds_with_inmemory_storage_when_cosmos_off(monkeypatch) -> None:
    """No Cosmos endpoint → fall back to InMemoryCheckpointStorage."""
    monkeypatch.setattr(settings, "cosmos_endpoint", "")
    workflow = build_scholar_workflow()
    storage = get_checkpoint_storage()
    assert workflow is not None
    assert storage is not None
    assert type(storage).__name__ == "InMemoryCheckpointStorage"


def test_workflow_uses_cosmos_storage_when_configured(monkeypatch) -> None:
    monkeypatch.setattr(
        settings, "cosmos_endpoint", "https://example.documents.azure.com:443/"
    )
    workflow = build_scholar_workflow()
    storage = get_checkpoint_storage()
    assert workflow is not None
    assert isinstance(storage, CosmosCheckpointStorage)


@pytest.mark.asyncio
async def test_agentic_handler_persists_session_and_invokes_workflow(monkeypatch) -> None:
    """The agentic handler should:
    - load/create a session
    - bootstrap a scholar profile
    - dispatch to workflow.run() exactly once
    - extract the assistant text from outputs
    - persist checkpoint_id back to the session without treating completed
      request-info events as pending user responses
    """
    monkeypatch.setattr(settings, "cosmos_endpoint", "")  # use in-memory storage
    monkeypatch.setattr(settings, "workflow_mode", "agentic")

    session_holder: dict[str, SessionState] = {}

    async def _load_session(conv_id: str):
        return session_holder.get(conv_id)

    async def _save_session(session: SessionState):
        session_holder[session.conversation_id] = session

    def _create_session(conv_id: str) -> SessionState:
        return SessionState(
            id=conv_id,
            conversation_id=conv_id,
            status=PipelineStatus.awaiting_docs,
        )

    monkeypatch.setattr("src.agent.conversation.load_session", _load_session)
    monkeypatch.setattr("src.agent.conversation.save_session", _save_session)
    monkeypatch.setattr("src.agent.conversation.create_session", _create_session)

    async def _profile_stub(*, scholar_id: str, display_name: str = ""):
        return SimpleNamespace(scholar_id=scholar_id, display_name=display_name)

    monkeypatch.setattr(
        "src.agent.repository.get_or_create_scholar_profile", _profile_stub
    )

    async def _no_attachments(*_args, **_kwargs):
        return []

    monkeypatch.setattr(bot_agentic, "_resolve_pending_attachments", _no_attachments)

    captured_run: dict[str, Any] = {}

    class _FakeOutput:
        def __init__(self, text: str) -> None:
            self.text = text

    class _FakeRunResult:
        def __init__(self, outputs: list[Any], request_events: list[Any]) -> None:
            self._outputs = outputs
            self._request_events = request_events

        def get_outputs(self) -> list[Any]:
            return self._outputs

        def get_request_info_events(self) -> list[Any]:
            return self._request_events

    class _FakeWorkflow:
        async def run(self, *args, **kwargs):
            captured_run["args"] = args
            captured_run["kwargs"] = kwargs
            captured_run["turn_ctx"] = {
                "scholar_id": get_turn_context().scholar_id,
                "active_project_id": get_turn_context().active_project_id,
                "conversation_id": get_turn_context().conversation_id,
            }
            return _FakeRunResult(
                outputs=[_FakeOutput("Welcome — what would you like to work on?")],
                request_events=[SimpleNamespace(request_id="req-123")],
            )

    monkeypatch.setattr(bot_agentic, "build_scholar_workflow", lambda: _FakeWorkflow())

    class _FakeStorage:
        async def get_latest(self, *, workflow_name: str):
            return SimpleNamespace(checkpoint_id="cp-abc")

    monkeypatch.setattr(bot_agentic, "get_checkpoint_storage", lambda: _FakeStorage())

    audit: dict[str, object] = {}
    reply = await bot_agentic.handle_message_agentic(
        "Help me plan an article on Kiddush HaShem.",
        conversation_id="conv-1",
        user_aad_id="aad-7",
        user_display_name="Dr Maeir",
        user_graph_token="",
        tenant_id="tenant-1",
        attachments=[],
        external_context="",
        audit_context=audit,
    )

    assert reply.startswith("Welcome")
    assert captured_run["turn_ctx"]["scholar_id"] == "aad-7"
    assert captured_run["turn_ctx"]["conversation_id"] == "conv-1"

    saved = session_holder["conv-1"]
    assert saved.scholar_id == "aad-7"
    assert saved.workflow_pending_request_id == ""
    assert saved.workflow_checkpoint_id == "cp-abc"
    assert audit["intent"] == "agentic"


@pytest.mark.asyncio
async def test_agentic_attachment_resolution_includes_m365_work_context(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def fake_resolve_documents(**kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("src.documents.resolver.resolve_documents", fake_resolve_documents)

    await bot_agentic._resolve_pending_attachments(
        "Can you summarize it?",
        [],
        user_aad_id="aad-1",
        user_graph_token="delegated-token",
        tenant_id="tenant-1",
        external_context="Work context: Mijal-Bitton_Identity-Politics_iEngage.pdf",
    )

    assert "Can you summarize it?" in captured["user_message"]
    assert "Mijal-Bitton_Identity-Politics_iEngage.pdf" in captured["user_message"]
    assert captured["user_graph_token"] == "delegated-token"


@pytest.mark.asyncio
async def test_document_translation_request_bypasses_agentic_workflow(monkeypatch) -> None:
    monkeypatch.setattr(settings, "workflow_mode", "agentic")
    monkeypatch.setattr(settings, "document_translation_endpoint", "https://translator.example.com")
    monkeypatch.setattr(settings, "document_translation_key", "translator-key")
    monkeypatch.setattr(settings, "document_translation_storage_account_url", "https://storage.example.com")
    monkeypatch.setattr(settings, "document_translation_storage_connection_string", "")

    session = SessionState(id="conv-doc-translate", conversation_id="conv-doc-translate")
    queued: dict[str, object] = {}

    async def fake_load_session(conversation_id: str):
        return session

    async def fake_resolve_documents(**kwargs):
        return [
            DocumentInput(
                filename="lecture.docx",
                file_type="docx",
                content_bytes=b"docx",
                input_method="attachment",
            )
        ]

    async def fake_queue_document_translation_job(session_arg, **kwargs):
        from src.common.models import DocumentTranslationFile, DocumentTranslationJob

        queued.update(kwargs)
        session_arg.document_translation_job = DocumentTranslationJob(
            job_id="job-1",
            target_language="en",
            files=[DocumentTranslationFile(original_filename="lecture.docx", translated_filename="lecture.en.docx")],
        )
        session_arg.status = PipelineStatus.document_translation_queued
        return session_arg.document_translation_job

    class ShouldNotRunWorkflow:
        async def run(self, *args, **kwargs):
            raise AssertionError("MAF workflow should not run for document translation requests")

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)
    monkeypatch.setattr("src.documents.resolver.resolve_documents", fake_resolve_documents)
    monkeypatch.setattr(
        "src.agent.document_translation_delivery.queue_document_translation_job",
        fake_queue_document_translation_job,
    )
    monkeypatch.setattr(bot_agentic, "build_scholar_workflow", lambda: ShouldNotRunWorkflow())

    audit: dict[str, object] = {}
    reply = await bot._handle_message(
        text="Please translate the attached document to English.",
        conversation_id="conv-doc-translate",
        activity_id="activity-1",
        attachments=[
            {
                "name": "lecture.docx",
                "contentType": (
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                ),
            }
        ],
        service_url="https://service.example",
        user_aad_id="aad-user",
        user_channel_id="29:user",
        channel_id="msteams",
        tenant_id="tenant-1",
        audit_context=audit,
    )

    assert "queued 1 attached document" in reply.lower()
    assert queued["target_language"] == "en"
    assert audit["intent"] == "document_translation"
    assert audit["session_status_after"] == PipelineStatus.document_translation_queued.value


@pytest.mark.asyncio
async def test_translation_with_current_filename_ignores_stale_external_context(monkeypatch) -> None:
    monkeypatch.setattr(settings, "workflow_mode", "agentic")
    monkeypatch.setattr(settings, "document_translation_endpoint", "https://translator.example.com")
    monkeypatch.setattr(settings, "document_translation_key", "translator-key")
    monkeypatch.setattr(settings, "document_translation_storage_account_url", "https://storage.example.com")
    monkeypatch.setattr(settings, "document_translation_storage_connection_string", "")

    session = SessionState(id="conv-doc-translate-current", conversation_id="conv-doc-translate-current")
    captured: dict[str, object] = {}

    async def fake_load_session(conversation_id: str):
        return session

    async def fake_resolve_documents(**kwargs):
        captured.update(kwargs)
        return [
            DocumentInput(
                filename="current-source.docx",
                file_type="docx",
                content_bytes=b"docx",
                input_method="graph_delegated_search",
            )
        ]

    async def fake_queue_document_translation_job(session_arg, **kwargs):
        from src.common.models import DocumentTranslationFile, DocumentTranslationJob

        session_arg.document_translation_job = DocumentTranslationJob(
            job_id="job-current",
            target_language="he",
            files=[
                DocumentTranslationFile(
                    original_filename="current-source.docx",
                    translated_filename="current-source.he.docx",
                )
            ],
        )
        session_arg.status = PipelineStatus.document_translation_queued
        return session_arg.document_translation_job

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)
    monkeypatch.setattr("src.documents.resolver.resolve_documents", fake_resolve_documents)
    monkeypatch.setattr(
        "src.agent.document_translation_delivery.queue_document_translation_job",
        fake_queue_document_translation_job,
    )

    reply = await bot._handle_message(
        text="current-source.docx please translate to Hebrew",
        conversation_id="conv-doc-translate-current",
        activity_id="activity-current",
        attachments=[],
        service_url="https://service.example",
        user_aad_id="aad-user",
        external_context=(
            "Previous answer mentioned stale-source.pdf and "
            "<article><strong>another-stale.pdf</strong></article>."
        ),
    )

    assert "queued 1 attached document" in reply.lower()
    assert captured["user_message"] == "current-source.docx please translate to Hebrew"
    assert "stale-source.pdf" not in captured["user_message"]


@pytest.mark.asyncio
async def test_external_context_translation_words_do_not_steal_draft_turn(monkeypatch) -> None:
    monkeypatch.setattr(settings, "workflow_mode", "agentic")
    monkeypatch.setattr(settings, "document_translation_endpoint", "https://translator.example.com")
    monkeypatch.setattr(settings, "document_translation_key", "translator-key")
    monkeypatch.setattr(settings, "document_translation_storage_account_url", "https://storage.example.com")
    monkeypatch.setattr(settings, "document_translation_storage_connection_string", "")

    async def fail_queue(*args, **kwargs):
        raise AssertionError("draft turns must not be routed to document translation")

    async def fake_agentic(*args, **kwargs):
        return "agentic-draft-reply"

    monkeypatch.setattr(
        "src.agent.document_translation_delivery.queue_document_translation_job",
        fail_queue,
    )
    monkeypatch.setattr("src.agent.bot_agentic.handle_message_agentic", fake_agentic)

    reply = await bot._handle_message(
        text=(
            "Using the PDF source already summarized above, draft one polished section "
            "for an English Reshit-style article."
        ),
        conversation_id="conv-draft-after-translation",
        activity_id="activity-draft",
        attachments=[],
        service_url="https://service.example",
        external_context=(
            "Previous turn: Translate Mijal-Bitton_Identity-Politics_iEngage-Global-Online-Class_Jun-9-2020.pdf "
            "to Hebrew and email me the translated document."
        ),
    )

    assert reply == "agentic-draft-reply"


@pytest.mark.asyncio
async def test_attached_pdf_section_draft_uses_extracted_text(monkeypatch) -> None:
    monkeypatch.setattr(settings, "workflow_mode", "agentic")

    session = SessionState(id="conv-pdf-section", conversation_id="conv-pdf-section")

    async def fake_load_session(conversation_id: str):
        return session

    async def fake_save_session(session_arg: SessionState):
        assert session_arg is session

    async def fake_resolve_documents(**kwargs):
        return [
            DocumentInput(
                filename="identity-politics.pdf",
                file_type="pdf",
                content_bytes=b"%PDF-1.7",
                input_method="attachment",
            )
        ]

    async def fake_run_stage0(documents, *args, **kwargs):
        from src.common.models import DocumentEntry, DocumentRegistry, DocumentSummary

        return (
            DocumentRegistry(
                documents=[
                    DocumentEntry(
                        doc_id="doc-1",
                        filename="identity-politics.pdf",
                        file_type="pdf",
                        role="source",
                        language="english",
                        summary=DocumentSummary(main_argument="Identity politics shapes belonging."),
                    )
                ],
                total_token_count=500,
            ),
            {"doc-1": "Identity politics can become a grammar of Jewish communal belonging."},
        )

    class FakeProvider:
        name = "fake"
        context_limit = 100_000
        model = "fake-model"

        def count_tokens(self, text: str) -> int:
            return len(text.split())

        async def complete(self, system_prompt: str, user_message: str, **kwargs):
            assert "Identity politics can become a grammar" in user_message
            return "### Belonging After Identity\n\nA grounded section draft."

    async def should_not_run_agentic(*args, **kwargs):
        raise AssertionError("document section drafts should use the deterministic source-text path")

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)
    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.documents.resolver.resolve_documents", fake_resolve_documents)
    monkeypatch.setattr("src.pipeline.orchestrator.run_stage0", fake_run_stage0)
    monkeypatch.setattr("src.llm.factory.create_provider", lambda *args, **kwargs: FakeProvider())
    monkeypatch.setattr("src.llm.factory.create_stage0_fallback_provider", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.agent.bot_agentic.handle_message_agentic", should_not_run_agentic)

    audit: dict[str, object] = {}
    reply = await bot._handle_message(
        text="Draft one polished section from this attached PDF.",
        conversation_id="conv-pdf-section",
        activity_id="activity-section",
        attachments=[{"name": "identity-politics.pdf", "contentType": "application/pdf"}],
        service_url="",
        user_aad_id="aad-user",
        audit_context=audit,
    )

    assert "Belonging After Identity" in reply
    assert audit["intent"] == "document_section_draft"
    assert session.full_texts["doc-1"].startswith("Identity politics")


@pytest.mark.asyncio
async def test_pdf_summary_request_bypasses_agentic_workflow(monkeypatch) -> None:
    monkeypatch.setattr(settings, "workflow_mode", "agentic")

    session = SessionState(id="conv-pdf-summary", conversation_id="conv-pdf-summary")

    async def fake_load_session(conversation_id: str):
        return session

    async def fake_save_session(session_arg: SessionState):
        assert session_arg is session

    async def fake_resolve_documents(**kwargs):
        assert kwargs["user_message"] == "Can you summarize this PDF?"
        return [
            DocumentInput(
                filename="identity-politics.pdf",
                file_type="pdf",
                content_bytes=b"%PDF-1.7",
                input_method="attachment",
            )
        ]

    async def fake_run_stage0(documents, *args, **kwargs):
        assert documents[0].file_type == "pdf"
        from src.common.models import DocumentEntry, DocumentRegistry, DocumentSummary

        return (
            DocumentRegistry(
                documents=[
                    DocumentEntry(
                        doc_id="doc-1",
                        filename="identity-politics.pdf",
                        file_type="pdf",
                        role="reference",
                        language="english",
                        page_count=7,
                        token_count=1400,
                        summary=DocumentSummary(
                            main_argument="The essay analyzes Jewish identity politics.",
                            key_claims=["Identity is negotiated socially."],
                        ),
                    )
                ],
                total_token_count=1400,
            ),
            {"doc-1": "full text"},
        )

    class ShouldNotRunWorkflow:
        async def run(self, *args, **kwargs):
            raise AssertionError("MAF workflow should not run for attached PDF summary requests")

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)
    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.documents.resolver.resolve_documents", fake_resolve_documents)
    monkeypatch.setattr("src.pipeline.orchestrator.run_stage0", fake_run_stage0)
    monkeypatch.setattr(bot_agentic, "build_scholar_workflow", lambda: ShouldNotRunWorkflow())

    audit: dict[str, object] = {}
    reply = await bot._handle_message(
        text="Can you summarize this PDF?",
        conversation_id="conv-pdf-summary",
        activity_id="activity-1",
        attachments=[{"name": "identity-politics.pdf", "contentType": "application/pdf"}],
        service_url="https://service.example",
        user_aad_id="aad-user",
        user_channel_id="29:user",
        channel_id="msteams",
        tenant_id="tenant-1",
        audit_context=audit,
    )

    assert "Document Summary" in reply
    assert "I've ingested" not in reply
    assert "identity-politics.pdf" in reply
    assert "The essay analyzes Jewish identity politics" in reply
    assert "Identity is negotiated socially." in reply
    assert audit["intent"] == "document_summary"


@pytest.mark.asyncio
async def test_agentic_handler_continues_with_normal_message_turn(monkeypatch) -> None:
    """Subsequent normal chat turns pass a new message only."""
    monkeypatch.setattr(settings, "cosmos_endpoint", "")

    existing = SessionState(
        id="conv-2",
        conversation_id="conv-2",
        scholar_id="aad-9",
        active_project_id="proj-x",
        workflow_pending_request_id="req-prev",
        workflow_checkpoint_id="cp-prev",
    )

    async def _load(_id):
        return existing

    async def _save(_session):
        pass

    monkeypatch.setattr("src.agent.conversation.load_session", _load)
    monkeypatch.setattr("src.agent.conversation.save_session", _save)
    monkeypatch.setattr(
        "src.agent.conversation.create_session",
        lambda c: SessionState(id=c, conversation_id=c),
    )

    async def _profile_stub(*, scholar_id: str, display_name: str = ""):
        return SimpleNamespace(scholar_id=scholar_id)

    monkeypatch.setattr(
        "src.agent.repository.get_or_create_scholar_profile", _profile_stub
    )

    async def _no_attachments(*_args, **_kwargs):
        return []

    monkeypatch.setattr(bot_agentic, "_resolve_pending_attachments", _no_attachments)

    seen_args: tuple[Any, ...] = ()
    seen_kwargs: dict = {}

    class _FakeWorkflow:
        async def run(self, *args, **kwargs):
            nonlocal seen_args
            seen_args = args
            seen_kwargs.update(kwargs)
            return SimpleNamespace(
                get_outputs=lambda: [SimpleNamespace(text="Continuing from where we left off.")],
                get_request_info_events=lambda: [],
            )

    monkeypatch.setattr(bot_agentic, "build_scholar_workflow", lambda: _FakeWorkflow())
    monkeypatch.setattr(bot_agentic, "get_checkpoint_storage", lambda: None)

    reply = await bot_agentic.handle_message_agentic(
        "Yes, do it.",
        conversation_id="conv-2",
        user_aad_id="aad-9",
        user_display_name="",
        user_graph_token="",
        tenant_id="",
        attachments=[],
    )

    assert "Continuing" in reply
    assert seen_args
    assert "responses" not in seen_kwargs
    assert "checkpoint_id" not in seen_kwargs


@pytest.mark.asyncio
async def test_agentic_handler_uses_inline_translation_fast_path(monkeypatch) -> None:
    monkeypatch.setattr(settings, "cosmos_endpoint", "")

    session_holder: dict[str, SessionState] = {}

    async def _load_session(conv_id: str):
        return session_holder.get(conv_id)

    async def _save_session(session: SessionState):
        session_holder[session.conversation_id] = session

    def _create_session(conv_id: str) -> SessionState:
        return SessionState(id=conv_id, conversation_id=conv_id)

    monkeypatch.setattr("src.agent.conversation.load_session", _load_session)
    monkeypatch.setattr("src.agent.conversation.save_session", _save_session)
    monkeypatch.setattr("src.agent.conversation.create_session", _create_session)
    async def _profile_stub(**_kwargs):
        return SimpleNamespace()

    monkeypatch.setattr("src.agent.repository.get_or_create_scholar_profile", _profile_stub)

    workflow_called = False

    class _FakeWorkflow:
        async def run(self, *_args, **_kwargs):
            nonlocal workflow_called
            workflow_called = True
            return SimpleNamespace(get_outputs=lambda: [], get_request_info_events=lambda: [])

    async def _fake_inline_handler(request, *, session, scholar_id):
        session.active_project_id = "yom-kippur-in-antiquity"
        return "## Translation\n\nWe know Yom Kippur..."

    monkeypatch.setattr(bot_agentic, "build_scholar_workflow", lambda: _FakeWorkflow())
    monkeypatch.setattr(bot_agentic, "handle_inline_translation_request", _fake_inline_handler)

    reply = await bot_agentic.handle_message_agentic(
        'Switch to the persistent project "Yom Kippur in Antiquity". '
        "Translate this Hebrew into careful English: אנחנו מכירים את יום הכיפורים.",
        conversation_id="conv-inline",
        user_aad_id="aad-inline",
        user_display_name="",
        user_graph_token="",
        tenant_id="",
        attachments=[],
    )

    assert "Translation" in reply
    assert not workflow_called
    assert session_holder["conv-inline"].active_project_id == "yom-kippur-in-antiquity"


@pytest.mark.asyncio
async def test_bot_dispatcher_routes_to_agentic_when_flag_set(monkeypatch) -> None:
    """`_handle_message` must respect settings.workflow_mode."""
    from src.agent import bot

    monkeypatch.setattr(settings, "workflow_mode", "agentic")

    captured: dict[str, str] = {}

    async def _fake_agentic(text: str, **kwargs):
        captured["text"] = text
        captured["conversation_id"] = kwargs["conversation_id"]
        return "agentic-reply"

    monkeypatch.setattr(
        "src.agent.bot_agentic.handle_message_agentic", _fake_agentic
    )

    reply = await bot._handle_message(
        text="hello",
        conversation_id="conv-3",
        activity_id="act-1",
        attachments=[],
        service_url="",
        user_aad_id="aad-1",
    )

    assert reply == "agentic-reply"
    assert captured["text"] == "hello"
    assert captured["conversation_id"] == "conv-3"


@pytest.mark.asyncio
async def test_bot_dispatcher_uses_legacy_when_flag_unset(monkeypatch) -> None:
    from src.agent import bot

    monkeypatch.setattr(settings, "workflow_mode", "legacy")

    called: dict[str, bool] = {"legacy": False}

    async def _fake_legacy(**kwargs):
        called["legacy"] = True
        return "legacy-reply"

    monkeypatch.setattr(bot, "_handle_message_legacy", _fake_legacy)

    reply = await bot._handle_message(
        text="hello",
        conversation_id="conv-4",
        activity_id="act",
        attachments=[],
        service_url="",
    )

    assert reply == "legacy-reply"
    assert called["legacy"] is True
