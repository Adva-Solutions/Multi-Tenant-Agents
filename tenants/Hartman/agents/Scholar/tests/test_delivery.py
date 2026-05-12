from __future__ import annotations

import io
import zipfile

import pytest

from src.agent.delivery import (
    build_attachment_filename,
    build_delivery_acknowledgement,
    queue_delivery_job,
    _send_delivery_notice,
    _run_generation_step,
    _run_render_and_email_steps,
)
from src.common.models import (
    AbstractEN,
    ArticlePlan,
    ArticleBody,
    ArticleSection,
    DeliveryJob,
    DeliveryJobKind,
    DeliveryJobStatus,
    DocumentEntry,
    DocumentRegistry,
    DocumentSummary,
    Footnote,
    PipelineStatus,
    PlanSection,
    ReshitArticle,
    SessionState,
    TitleProposal,
    TitleBlock,
)


def _make_article() -> ReshitArticle:
    return ReshitArticle(
        title_block=TitleBlock(title_he="כותרת", title_en="Hartman Title"),
        body=ArticleBody(
            sectioning_system="hybrid",
            sections=[ArticleSection(role="introduction", header="מבוא", text="טקסט עם הערה [^1].")],
        ),
        footnotes=[Footnote(number=1, text="הערת שוליים")],
        abstract_en=AbstractEN(text="Abstract text."),
    )


def _make_plan() -> ArticlePlan:
    return ArticlePlan(
        title_proposal=TitleProposal(title_he="כותרת", title_en="Hartman Title"),
        thesis="Test thesis",
        article_type="research_article",
        language="hebrew",
        sectioning_system="hybrid",
        sections=[
            PlanSection(
                header="מבוא",
                role="introduction",
                intent="Introduce the argument",
                source_docs=["doc_001"],
                key_points=["Point 1"],
            )
        ],
    )


def _make_registry() -> DocumentRegistry:
    return DocumentRegistry(
        documents=[
            DocumentEntry(
                doc_id="doc_001",
                filename="source.docx",
                file_type="docx",
                role="source",
                language="hebrew",
                page_count=1,
                token_count=100,
                summary=DocumentSummary(
                    main_argument="טענה",
                    key_claims=["נקודה"],
                    sections=["מבוא"],
                    sources_cited=[],
                ),
            )
        ],
        total_token_count=100,
    )


@pytest.mark.asyncio
async def test_queue_delivery_job_marks_session_for_background_delivery(monkeypatch):
    saved_statuses: list[str] = []

    async def fake_save_session(session: SessionState) -> None:
        saved_statuses.append(session.status.value)

    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)

    session = SessionState(id="conv-1", conversation_id="conv-1", article=_make_article())
    job = await queue_delivery_job(
        session,
        kind=DeliveryJobKind.article_from_plan,
        service_url="https://example.test",
        reply_to_activity_id="activity-1",
        user_aad_id="user-1",
        user_channel_id="29:user-1",
        channel_id="msteams",
        tenant_id="tenant-1",
    )

    assert job.kind == DeliveryJobKind.article_from_plan
    assert session.delivery_job is not None
    assert session.status.value == "queued_for_delivery"
    assert session.delivery_job.attachment_filename.endswith(".docx")
    assert session.delivery_job.tenant_id == "tenant-1"
    assert session.delivery_job.user_channel_id == "29:user-1"
    assert session.delivery_job.channel_id == "msteams"
    assert saved_statuses == ["queued_for_delivery"]


@pytest.mark.asyncio
async def test_render_and_email_steps_complete_session(monkeypatch):
    saved_statuses: list[str] = []
    notices: list[tuple[str, list[dict] | None]] = []
    email_kwargs: dict[str, object] = {}

    async def fake_save_session(session: SessionState) -> None:
        saved_statuses.append(session.status.value)

    async def fake_send_docx_email(**kwargs) -> str:
        email_kwargs.update(kwargs)
        assert kwargs["filename"].endswith(".docx")
        assert kwargs["docx_bytes"]
        assert kwargs["graph_tenant_id"] == "tenant-2"
        with zipfile.ZipFile(io.BytesIO(kwargs["docx_bytes"]), "r") as archive:
            assert "word/footnotes.xml" in archive.namelist()
        return "user@example.com"

    async def fake_send_reply(
        service_url: str,
        conversation_id: str,
        reply_to_id: str,
        text: str,
        text_format: str = "markdown",
        attachments: list[dict] | None = None,
    ) -> str:
        notices.append((text, attachments))
        return "reply-id"

    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.common.graph_mail.send_docx_email", fake_send_docx_email)
    monkeypatch.setattr("src.agent.delivery.send_reply", fake_send_reply)
    monkeypatch.setattr("src.agent.delivery.settings.public_app_base_url", "https://example.test")

    session = SessionState(id="conv-2", conversation_id="conv-2", article=_make_article())
    await queue_delivery_job(
        session,
        kind=DeliveryJobKind.fast_path,
        service_url="https://example.test",
        reply_to_activity_id="activity-2",
        user_aad_id="user-2",
        user_channel_id="29:user-2",
        channel_id="msteams",
        tenant_id="tenant-2",
        audit_record_id="conv-2:activity-2",
        audit_date="2026-04-14",
    )
    assert session.delivery_job is not None
    session.delivery_job.status = DeliveryJobStatus.rendering_docx

    await _run_render_and_email_steps(session)

    assert session.status.value == "completed"
    assert session.delivery_job is not None
    assert session.delivery_job.status.value == "emailed"
    assert session.delivery_job.recipient_email == "user@example.com"
    assert session.delivery_job.docx_rendered_at
    assert session.delivery_job.email_started_at
    assert session.delivery_job.completed_at
    assert [text for text, _ in notices] == [
        "I've rendered the DOCX and I'm emailing `Hartman Title.docx` now.",
        "I finished the article and emailed `Hartman Title.docx` to `user@example.com`.",
    ]
    assert notices[0][1] is None
    assert isinstance(notices[1][1], list)
    assert "api/feedback" in str(email_kwargs["body_html"])
    assert "emailing" in saved_statuses
    assert "completed" in saved_statuses


@pytest.mark.asyncio
async def test_run_generation_step_sends_background_progress_updates(monkeypatch):
    notices: list[tuple[str, bool]] = []
    saved_statuses: list[str] = []

    async def fake_save_session(session: SessionState) -> None:
        saved_statuses.append(session.status.value)

    async def fake_send_delivery_notice(
        session: SessionState,
        message: str,
        *,
        include_feedback: bool = False,
    ) -> None:
        notices.append((message, include_feedback))

    class DummyProvider:
        model = "claude-opus-4-6"

    async def fake_run_stage2(*args, progress_callback=None, **kwargs):
        assert progress_callback is not None
        await progress_callback("Started background drafting.")
        await progress_callback("Started background drafting.")
        await progress_callback("Finished the opening section.")
        return _make_article()

    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.llm.factory.create_provider", lambda stage=None: DummyProvider())
    monkeypatch.setattr("src.pipeline.orchestrator.run_stage2", fake_run_stage2)
    monkeypatch.setattr("src.agent.delivery._send_delivery_notice", fake_send_delivery_notice)

    session = SessionState(
        id="conv-progress",
        conversation_id="conv-progress",
        status=PipelineStatus.awaiting_approval,
        plan=_make_plan(),
        registry=_make_registry(),
        full_texts={"doc_001": "טקסט מקור"},
        user_prompt="Write the article.",
    )
    await queue_delivery_job(
        session,
        kind=DeliveryJobKind.article_from_plan,
        service_url="https://example.test",
        reply_to_activity_id="activity-progress",
        user_aad_id="user-progress",
    )
    assert session.delivery_job is not None
    session.delivery_job.status = DeliveryJobStatus.generating

    await _run_generation_step(session)

    assert notices == [
        ("Started background drafting.", False),
        ("Finished the opening section.", False),
        ("I've finished drafting the article. I'm rendering the DOCX now.", False),
    ]
    assert session.status.value == "rendering_docx"
    assert "rendering_docx" in saved_statuses


@pytest.mark.asyncio
async def test_run_generation_step_fast_path_sends_progress_updates(monkeypatch):
    notices: list[tuple[str, bool]] = []
    saved_statuses: list[str] = []

    async def fake_save_session(session: SessionState) -> None:
        saved_statuses.append(session.status.value)

    async def fake_send_delivery_notice(
        session: SessionState,
        message: str,
        *,
        include_feedback: bool = False,
    ) -> None:
        notices.append((message, include_feedback))

    class DummyProvider:
        model = "claude-sonnet-4-6"
        name = "dummy"

    async def fake_generate_fast_path(*args, progress_callback=None, **kwargs):
        assert progress_callback is not None
        await progress_callback("Fast path drafting started.")
        await progress_callback("Fast path drafting started.")
        await progress_callback("Fast path final structure is ready.")
        return _make_article()

    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.llm.factory.create_provider", lambda stage=None: DummyProvider())
    monkeypatch.setattr("src.pipeline.orchestrator._generate_fast_path", fake_generate_fast_path)
    monkeypatch.setattr("src.agent.delivery._send_delivery_notice", fake_send_delivery_notice)

    session = SessionState(
        id="conv-fast-progress",
        conversation_id="conv-fast-progress",
        status=PipelineStatus.awaiting_docs,
        registry=_make_registry(),
        full_texts={"doc_001": "טקסט מקור"},
        user_prompt="Write the article directly.",
    )
    await queue_delivery_job(
        session,
        kind=DeliveryJobKind.fast_path,
        service_url="https://example.test",
        reply_to_activity_id="activity-fast-progress",
        user_aad_id="user-fast-progress",
    )
    assert session.delivery_job is not None
    session.delivery_job.status = DeliveryJobStatus.generating

    await _run_generation_step(session)

    assert notices == [
        ("Fast path drafting started.", False),
        ("Fast path final structure is ready.", False),
        ("I've finished drafting the article. I'm rendering the DOCX now.", False),
    ]
    assert session.status.value == "rendering_docx"
    assert "rendering_docx" in saved_statuses


@pytest.mark.asyncio
async def test_render_and_email_steps_use_stored_delegated_token(monkeypatch):
    saved_statuses: list[str] = []
    captured: dict[str, object] = {}

    async def fake_save_session(session: SessionState) -> None:
        saved_statuses.append(session.status.value)

    async def fake_get_stored_graph_user_token_for_identity(**kwargs) -> str:
        captured["token_lookup"] = kwargs
        return "delegated-token"

    async def fake_send_docx_email(**kwargs) -> str:
        captured["send_docx_email"] = kwargs
        return "user@example.com,archive@example.com"

    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr(
        "src.agent.delivery.get_stored_graph_user_token_for_identity",
        fake_get_stored_graph_user_token_for_identity,
    )
    monkeypatch.setattr("src.common.graph_mail.send_docx_email", fake_send_docx_email)
    monkeypatch.setattr("src.agent.delivery.settings.graph_auth_mode", "delegated")
    monkeypatch.setattr("src.agent.delivery.settings.delegated_docx_email_enabled", True)
    monkeypatch.setattr("src.agent.delivery.settings.graph_oauth_connection_name", "GraphDelegated")

    session = SessionState(id="conv-3", conversation_id="conv-3", article=_make_article())
    await queue_delivery_job(
        session,
        kind=DeliveryJobKind.fast_path,
        service_url="https://example.test",
        reply_to_activity_id="activity-3",
        user_aad_id="user-3",
        user_channel_id="29:user-3",
        channel_id="msteams",
        tenant_id="tenant-3",
    )
    assert session.delivery_job is not None
    session.delivery_job.status = DeliveryJobStatus.rendering_docx

    await _run_render_and_email_steps(session)

    assert captured["token_lookup"]["user_id"] == "29:user-3"
    assert captured["token_lookup"]["channel_id"] == "msteams"
    assert captured["send_docx_email"]["user_graph_token"] == "delegated-token"
    assert session.delivery_job is not None
    assert session.delivery_job.recipient_email == "user@example.com,archive@example.com"
    assert "completed" in saved_statuses


def test_build_attachment_filename_uses_safe_docx_name():
    session = SessionState(id="conv-3", conversation_id="conv-3", article=_make_article())

    filename = build_attachment_filename(session)

    assert filename.endswith(".docx")
    assert "/" not in filename
    assert "\\" not in filename


def test_delivery_acknowledgement_mentions_email():
    message = build_delivery_acknowledgement(DeliveryJobKind.fast_path)

    assert "email" in message.lower()
    assert "render" in message.lower()
    assert "plan" not in message.lower()


def test_delivery_acknowledgement_mentions_approved_plan_for_plan_path():
    message = build_delivery_acknowledgement(DeliveryJobKind.article_from_plan)

    assert "plan is approved" in message.lower()
    assert "email" in message.lower()


@pytest.mark.asyncio
async def test_send_delivery_notice_attaches_feedback_card(monkeypatch):
    captured: dict[str, object] = {}

    async def fake_send_reply(
        service_url: str,
        conversation_id: str,
        reply_to_id: str,
        text: str,
        text_format: str = "markdown",
        attachments: list[dict] | None = None,
    ) -> str:
        captured.update(
            service_url=service_url,
            conversation_id=conversation_id,
            reply_to_id=reply_to_id,
            text=text,
            text_format=text_format,
            attachments=attachments,
        )
        return "reply-id"

    monkeypatch.setattr("src.agent.delivery.send_reply", fake_send_reply)

    session = SessionState(id="conv-4", conversation_id="conv-4", article=_make_article())
    session.delivery_job = DeliveryJob(
        job_id="job-4",
        kind=DeliveryJobKind.fast_path,
        service_url="https://example.test",
        reply_to_activity_id="activity-4",
        user_aad_id="user-4",
        audit_record_id="conv-4:activity-4",
        audit_date="2026-04-14",
    )

    await _send_delivery_notice(session, "Done", include_feedback=True)

    assert captured["text"] == "Done"
    attachments = captured["attachments"]
    assert isinstance(attachments, list)
    assert attachments[0]["content"]["actions"][0]["data"]["feedback_junction"] == "delivery"


@pytest.mark.asyncio
async def test_send_delivery_notice_skips_feedback_card_by_default(monkeypatch):
    captured: dict[str, object] = {}

    async def fake_send_reply(
        service_url: str,
        conversation_id: str,
        reply_to_id: str,
        text: str,
        text_format: str = "markdown",
        attachments: list[dict] | None = None,
    ) -> str:
        captured["attachments"] = attachments
        return "reply-id"

    monkeypatch.setattr("src.agent.delivery.send_reply", fake_send_reply)

    session = SessionState(id="conv-5", conversation_id="conv-5", article=_make_article())
    session.delivery_job = DeliveryJob(
        job_id="job-5",
        kind=DeliveryJobKind.article_from_plan,
        service_url="https://example.test",
        reply_to_activity_id="activity-5",
        user_aad_id="user-5",
        audit_record_id="conv-5:activity-5",
        audit_date="2026-04-14",
    )

    await _send_delivery_notice(session, "Progress update")

    assert captured["attachments"] is None
