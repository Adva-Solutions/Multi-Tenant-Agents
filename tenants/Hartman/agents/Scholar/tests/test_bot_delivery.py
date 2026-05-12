from __future__ import annotations

import asyncio

import pytest

from src.agent.bot import (
    _extract_attachment_candidates,
    _extract_tenant_id,
    _handle_message,
    _process_and_reply,
    _resolve_turn_intent,
    handle_activity,
)
from src.agent.conversation import UserIntent, detect_intent
from src.common.models import (
    AbstractEN,
    ArticleBody,
    ArticlePlan,
    ArticleSection,
    DeliveryJob,
    DeliveryJobKind,
    DocumentEntry,
    DocumentRegistry,
    DocumentSummary,
    PipelineStatus,
    PlanSection,
    ReshitArticle,
    SessionState,
    TitleBlock,
    TitleProposal,
)


def _make_article() -> ReshitArticle:
    return ReshitArticle(
        title_block=TitleBlock(title_he="כותרת", title_en="Existing Article"),
        body=ArticleBody(
            sectioning_system="hybrid",
            sections=[ArticleSection(role="introduction", header="מבוא", text="טקסט.")],
        ),
        abstract_en=AbstractEN(text="Abstract."),
    )


def test_detect_intent_treats_completed_email_request_as_save() -> None:
    intent = detect_intent("Please email the article again", PipelineStatus.completed)

    assert intent == UserIntent.SAVE


def test_detect_intent_does_not_treat_negative_approval_as_approve() -> None:
    intent = detect_intent("dont proceed.", PipelineStatus.awaiting_approval)

    assert intent == UserIntent.REVISE


def test_detect_intent_prefers_add_docs_over_approval_when_files_are_added() -> None:
    intent = detect_intent("yes, add this file too", PipelineStatus.awaiting_approval, has_attachments=True)

    assert intent == UserIntent.ADD_DOCS


@pytest.mark.asyncio
async def test_resolve_turn_intent_prefers_llm_when_confident(monkeypatch: pytest.MonkeyPatch) -> None:
    class IntentProvider:
        model = "tiny-intent-model"

        async def complete(self, **kwargs):
            return {
                "intent": "add_docs",
                "confidence": 0.92,
                "rationale": "The user is adding another file.",
            }

    session = SessionState(
        id="conv-intent",
        conversation_id="conv-intent",
        status=PipelineStatus.awaiting_approval,
        plan=ArticlePlan(
            title_proposal=TitleProposal(title_he="כותרת", title_en="Title"),
            thesis="תזה",
            sections=[PlanSection(header="מבוא", role="introduction", intent="Intro")],
        ),
        registry=DocumentRegistry(),
    )

    monkeypatch.setattr("src.llm.factory.create_provider", lambda *args, **kwargs: IntentProvider())

    intent = await _resolve_turn_intent("yes, add this file too", session, has_attachments=True)

    assert intent == UserIntent.ADD_DOCS


@pytest.mark.asyncio
async def test_resolve_turn_intent_falls_back_to_rules_when_classifier_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenProvider:
        model = "broken-intent-model"

        async def complete(self, **kwargs):
            raise RuntimeError("intent service unavailable")

    session = SessionState(
        id="conv-intent-fallback",
        conversation_id="conv-intent-fallback",
        status=PipelineStatus.completed,
        article=_make_article(),
    )

    monkeypatch.setattr("src.llm.factory.create_provider", lambda *args, **kwargs: BrokenProvider())

    intent = await _resolve_turn_intent("Please email the article again", session, has_attachments=False)

    assert intent == UserIntent.SAVE


def test_extract_tenant_id_prefers_conversation_then_channel_data() -> None:
    assert _extract_tenant_id({"conversation": {"tenantId": "tenant-conv"}}) == "tenant-conv"
    assert _extract_tenant_id({"channelData": {"tenant": {"id": "tenant-channel"}}}) == "tenant-channel"


def test_extract_attachment_candidates_reads_nested_sources() -> None:
    activity = {
        "attachments": [{"name": "top.docx", "contentType": "application/test"}],
        "value": {"files": [{"name": "value.pdf", "contentType": "application/pdf"}]},
        "channelData": {"attachments": [{"name": "channel.txt", "contentType": "text/plain"}]},
        "entities": [{"name": "entity.docx", "contentUrl": "https://files.test/entity.docx"}],
    }

    attachments = _extract_attachment_candidates(activity)

    assert [attachment["name"] for attachment in attachments] == [
        "top.docx",
        "value.pdf",
        "channel.txt",
        "entity.docx",
    ]


def test_extract_attachment_candidates_recurses_into_message_payload() -> None:
    activity = {
        "channelData": {
            "messagePayload": {
                "attachments": [
                    {
                        "name": "nested.docx",
                        "contentType": "application/vnd.microsoft.teams.file.download.info",
                        "content": {
                            "downloadUrl": "https://files.test/nested.docx",
                            "fileType": "docx",
                        },
                    }
                ]
            }
        }
    }

    attachments = _extract_attachment_candidates(activity)

    assert len(attachments) == 1
    assert attachments[0]["name"] == "nested.docx"


@pytest.mark.asyncio
async def test_handle_message_save_queues_existing_article(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SessionState(
        id="conv-1",
        conversation_id="conv-1",
        status=PipelineStatus.completed,
        article=_make_article(),
    )
    captured: dict[str, object] = {}

    async def fake_load_session(conversation_id: str) -> SessionState:
        assert conversation_id == "conv-1"
        return session

    async def fake_save_session(session_to_save: SessionState) -> None:
        assert session_to_save is session

    async def fake_queue_delivery_job(
        session_to_queue: SessionState,
        *,
        kind: DeliveryJobKind,
        service_url: str,
        reply_to_activity_id: str,
        user_aad_id: str,
        user_channel_id: str = "",
        channel_id: str = "",
        tenant_id: str = "",
        audit_record_id: str = "",
        audit_date: str = "",
    ) -> DeliveryJob:
        assert session_to_queue is session
        captured.update(
            kind=kind,
            service_url=service_url,
            reply_to_activity_id=reply_to_activity_id,
            user_aad_id=user_aad_id,
            user_channel_id=user_channel_id,
            channel_id=channel_id,
            tenant_id=tenant_id,
            audit_record_id=audit_record_id,
            audit_date=audit_date,
        )
        session.delivery_job = DeliveryJob(
            job_id="job-1",
            kind=kind,
            service_url=service_url,
            reply_to_activity_id=reply_to_activity_id,
            user_aad_id=user_aad_id,
            user_channel_id=user_channel_id,
            channel_id=channel_id,
            tenant_id=tenant_id,
            audit_record_id=audit_record_id,
            audit_date=audit_date,
        )
        return session.delivery_job

    class DummyProvider:
        model = "dummy-model"

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)
    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.llm.factory.create_provider", lambda stage=None: DummyProvider())
    monkeypatch.setattr("src.agent.bot.queue_delivery_job", fake_queue_delivery_job)

    reply = await _handle_message(
        text="Email it to me again",
        conversation_id="conv-1",
        activity_id="activity-1",
        attachments=[],
        service_url="https://example.test",
        user_aad_id="user-1",
        user_channel_id="29:user-1",
        channel_id="msteams",
        user_display_name="User One",
    )

    assert "email" in reply.lower()
    assert captured["kind"] == DeliveryJobKind.fast_path
    assert captured["user_aad_id"] == "user-1"
    assert captured["audit_record_id"] == ""


@pytest.mark.asyncio
async def test_handle_message_save_does_not_queue_delivery_in_delegated_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = SessionState(
        id="conv-2",
        conversation_id="conv-2",
        status=PipelineStatus.completed,
        article=_make_article(),
    )
    queued = False

    async def fake_load_session(conversation_id: str) -> SessionState:
        assert conversation_id == "conv-2"
        return session

    async def fake_save_session(session_to_save: SessionState) -> None:
        assert session_to_save is session

    async def fake_queue_delivery_job(*args, **kwargs):
        nonlocal queued
        queued = True
        raise AssertionError("delivery queue should stay disabled in delegated mode")

    class DummyProvider:
        model = "dummy-model"

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)
    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.llm.factory.create_provider", lambda stage=None: DummyProvider())
    monkeypatch.setattr("src.agent.bot.queue_delivery_job", fake_queue_delivery_job)
    monkeypatch.setattr("src.agent.bot.settings.graph_auth_mode", "delegated")

    reply = await _handle_message(
        text="Email it to me again",
        conversation_id="conv-2",
        activity_id="activity-2",
        attachments=[],
        service_url="https://example.test",
        user_aad_id="user-2",
        user_channel_id="29:user-2",
        channel_id="msteams",
        user_display_name="User Two",
    )

    assert "docx" in reply.lower()
    assert queued is False


@pytest.mark.asyncio
async def test_handle_activity_redeems_verify_state_magic_code(monkeypatch: pytest.MonkeyPatch) -> None:
    replies: list[str] = []

    async def fake_get_graph_user_token_by_code(activity: dict, magic_code: str, connection_name: str) -> str:
        assert magic_code == "123456"
        assert connection_name
        return "delegated-token"

    async def fake_send_reply(service_url: str, conversation_id: str, activity_id: str, text: str, **kwargs) -> str:
        assert service_url == "https://example.test"
        assert conversation_id == "conv-verify"
        assert activity_id == "activity-verify"
        replies.append(text)
        return "reply-id"

    monkeypatch.setattr("src.agent.bot.settings.graph_oauth_connection_name", "GraphDelegated")
    monkeypatch.setattr("src.agent.bot.get_graph_user_token_by_code", fake_get_graph_user_token_by_code)
    monkeypatch.setattr("src.agent.bot._send_reply", fake_send_reply)

    result = await handle_activity(
        {
            "type": "invoke",
            "name": "signin/verifyState",
            "id": "activity-verify",
            "serviceUrl": "https://example.test",
            "channelId": "msteams",
            "conversation": {"id": "conv-verify", "tenantId": "tenant-1"},
            "from": {"id": "29:user-1", "aadObjectId": "user-1", "name": "User One"},
            "value": {"state": "123456"},
        }
    )

    assert result == {"status": 200, "body": {}}
    assert replies == ["Microsoft 365 access is connected. Please retry your request."]


@pytest.mark.asyncio
async def test_process_and_reply_does_not_send_generic_article_plan_ack_for_pdf_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies: list[str] = []

    async def fake_handle_message(**kwargs) -> str:
        return "PDF summary response"

    async def fake_send_reply(service_url: str, conversation_id: str, activity_id: str, text: str, **kwargs) -> str:
        replies.append(text)
        return f"reply-{len(replies)}"

    async def fake_send_typing(*args, **kwargs) -> None:
        return None

    async def fake_append_messages(*args, **kwargs) -> None:
        return None

    async def fake_record_interaction_audit(**kwargs) -> None:
        return None

    monkeypatch.setattr("src.agent.bot._handle_message", fake_handle_message)
    monkeypatch.setattr("src.agent.bot._send_reply", fake_send_reply)
    monkeypatch.setattr("src.agent.bot._send_typing", fake_send_typing)
    monkeypatch.setattr("src.agent.bot._append_session_messages", fake_append_messages)
    monkeypatch.setattr("src.agent.bot.record_interaction_audit", fake_record_interaction_audit)

    await _process_and_reply(
        text="Can you summarize it?",
        conversation_id="conv-pdf-ack",
        attachments=[{"name": "article.pdf", "contentType": "application/pdf"}],
        service_url="https://example.test",
        activity_id="activity-pdf-ack",
        user_aad_id="user-1",
        user_channel_id="29:user-1",
        user_graph_token="",
        channel_id="msteams",
        from_user_id="29:user-1",
        user_display_name="User One",
        tenant_id="tenant-1",
        activity=None,
    )

    assert replies == ["PDF summary response"]


@pytest.mark.asyncio
async def test_handle_message_plan_stage_marks_feedback_junction(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SessionState(id="conv-plan", conversation_id="conv-plan")
    audit_context: dict[str, object] = {}

    async def fake_load_session(conversation_id: str) -> SessionState:
        assert conversation_id == "conv-plan"
        return session

    async def fake_resolve_documents(**kwargs):
        return [object()]

    async def fake_run_stage0(*args, **kwargs):
        registry = DocumentRegistry(
            documents=[
                DocumentEntry(
                    doc_id="doc-1",
                    filename="source.docx",
                    file_type="docx",
                    role="source",
                    language="english",
                    token_count=1000,
                    summary=DocumentSummary(main_argument="argument"),
                )
            ],
            total_token_count=1000,
        )
        return registry, {"doc-1": "full text"}

    async def fake_run_stage1(*args, **kwargs):
        return ArticlePlan(
            title_proposal=TitleProposal(title_he="כותרת", title_en="Title"),
            thesis="Thesis",
            sections=[
                PlanSection(
                    header="מבוא",
                    role="introduction",
                    intent="Introduce the topic",
                )
            ],
        )

    async def fake_save_session(session_to_save: SessionState) -> None:
        assert session_to_save is session

    async def fake_send_reply(service_url: str, conversation_id: str, activity_id: str, text: str, **kwargs) -> str:
        return "reply-id"

    class DummyProvider:
        model = "dummy-model"

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)
    monkeypatch.setattr("src.documents.resolver.resolve_documents", fake_resolve_documents)
    monkeypatch.setattr("src.pipeline.orchestrator.run_stage0", fake_run_stage0)
    monkeypatch.setattr("src.pipeline.orchestrator.run_stage1", fake_run_stage1)
    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.llm.factory.create_provider", lambda stage=None: DummyProvider())
    monkeypatch.setattr("src.pipeline.orchestrator.compute_fast_path_threshold", lambda provider: 2000)
    monkeypatch.setattr("src.agent.bot._send_reply", fake_send_reply)

    reply = await _handle_message(
        text="Please review these sources",
        conversation_id="conv-plan",
        activity_id="activity-plan",
        attachments=[{"name": "source.docx", "contentType": "application/test"}],
        service_url="https://example.test",
        user_aad_id="user-1",
        user_channel_id="29:user-1",
        channel_id="msteams",
        user_display_name="User One",
        audit_context=audit_context,
    )

    assert reply.startswith("<div>")
    assert session.status == PipelineStatus.awaiting_approval
    assert audit_context["feedback_junction"] == "plan"


@pytest.mark.asyncio
async def test_handle_message_sends_early_progress_updates_for_plan_path(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SessionState(id="conv-plan-progress", conversation_id="conv-plan-progress")
    progress_messages: list[str] = []

    async def fake_load_session(conversation_id: str) -> SessionState:
        assert conversation_id == "conv-plan-progress"
        return session

    async def fake_resolve_documents(**kwargs):
        return [object()]

    async def fake_run_stage0(*args, **kwargs):
        registry = DocumentRegistry(
            documents=[
                DocumentEntry(
                    doc_id="doc-1",
                    filename="source.docx",
                    file_type="docx",
                    role="source",
                    language="english",
                    token_count=1000,
                    summary=DocumentSummary(main_argument="argument"),
                )
            ],
            total_token_count=1000,
        )
        return registry, {"doc-1": "full text"}

    async def fake_run_stage1(*args, **kwargs):
        return ArticlePlan(
            title_proposal=TitleProposal(title_he="כותרת", title_en="Title"),
            thesis="Thesis",
            sections=[
                PlanSection(
                    header="מבוא",
                    role="introduction",
                    intent="Introduce the topic",
                )
            ],
        )

    async def fake_save_session(session_to_save: SessionState) -> None:
        assert session_to_save is session

    async def fake_send_reply(service_url: str, conversation_id: str, activity_id: str, text: str, **kwargs) -> str:
        progress_messages.append(text)
        return "reply-id"

    class DummyProvider:
        model = "dummy-model"

    monkeypatch.setattr("src.agent.conversation.load_session", fake_load_session)
    monkeypatch.setattr("src.documents.resolver.resolve_documents", fake_resolve_documents)
    monkeypatch.setattr("src.pipeline.orchestrator.run_stage0", fake_run_stage0)
    monkeypatch.setattr("src.pipeline.orchestrator.run_stage1", fake_run_stage1)
    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.llm.factory.create_provider", lambda stage=None: DummyProvider())
    monkeypatch.setattr("src.pipeline.orchestrator.compute_fast_path_threshold", lambda provider: 2000)
    monkeypatch.setattr("src.agent.bot._send_reply", fake_send_reply)

    reply = await _handle_message(
        text="Please review these sources",
        conversation_id="conv-plan-progress",
        activity_id="activity-plan-progress",
        attachments=[{"name": "source.docx", "contentType": "application/test"}],
        service_url="https://example.test",
        user_aad_id="user-1",
        user_channel_id="29:user-1",
        channel_id="msteams",
        user_display_name="User One",
    )

    assert reply.startswith("<div>")
    assert session.status == PipelineStatus.awaiting_approval
    assert progress_messages == [
        "I'm opening the documents you shared and checking which materials I can use.",
        "I found the documents. I'm extracting the text and building a source summary now.",
        "I finished reading the documents. I'm drafting the article plan now.",
        "I finished the outline and article plan. I'm posting it below for your approval.",
    ]


@pytest.mark.asyncio
async def test_handle_activity_enriches_blank_user_display_name_from_graph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class DummyMailbox:
        display_name = "Resolved User"

    async def fake_process_and_reply(**kwargs) -> None:
        captured.update(kwargs)

    async def fake_resolve_mailbox_for_user_token(user_graph_token: str):
        assert user_graph_token == "delegated-token"
        return DummyMailbox()

    monkeypatch.setattr("src.agent.bot.resolve_mailbox_for_user_token", fake_resolve_mailbox_for_user_token)
    monkeypatch.setattr("src.agent.bot._process_and_reply", fake_process_and_reply)

    result = await handle_activity(
        {
            "type": "message",
            "id": "activity-display-name",
            "serviceUrl": "https://example.test",
            "channelId": "msteams",
            "conversation": {"id": "conv-display-name", "tenantId": "tenant-1"},
            "from": {"id": "29:user-1", "aadObjectId": "user-1", "name": ""},
            "value": {"authentication": {"token": "Bearer delegated-token"}},
            "text": "hello there",
        }
    )

    await asyncio.sleep(0)

    assert result is None
    assert captured["user_display_name"] == "Resolved User"
