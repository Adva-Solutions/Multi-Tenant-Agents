from __future__ import annotations

import pytest

from src.agent.document_translation_delivery import (
    _email_translated_files,
    _poll_and_download_files,
    _submit_pending_files,
    build_document_translation_acknowledgement,
    queue_document_translation_job,
)
from src.common.config import settings
from src.common.models import (
    DocumentTranslationFile,
    DocumentTranslationFileStatus,
    DocumentTranslationJob,
    DocumentTranslationJobStatus,
    PipelineStatus,
    SessionState,
)
from src.documents.resolver import DocumentInput


@pytest.mark.asyncio
async def test_queue_document_translation_job_stages_files(monkeypatch):
    saved: list[SessionState] = []
    uploaded: list[dict[str, object]] = []

    async def fake_save_session(session: SessionState) -> None:
        saved.append(session)

    async def fake_upload(**kwargs):
        uploaded.append(kwargs)

    async def fake_sas(**kwargs):
        return f"https://storage.example.com/{kwargs['container_name']}/{kwargs['blob_name']}?sas"

    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.common.blob_storage.upload_translation_source_blob", fake_upload)
    monkeypatch.setattr("src.common.blob_storage.build_translation_blob_sas_url", fake_sas)
    monkeypatch.setattr(settings, "document_translation_endpoint", "https://translator.example.com")
    monkeypatch.setattr(settings, "document_translation_key", "translator-key")
    monkeypatch.setattr(settings, "document_translation_storage_account_url", "https://storage.example.com")
    monkeypatch.setattr(settings, "document_translation_storage_connection_string", "")

    session = SessionState(id="conv-translation", conversation_id="conv-translation")
    job = await queue_document_translation_job(
        session,
        documents=[
            DocumentInput(
                filename="lecture.docx",
                file_type="docx",
                content_bytes=b"docx",
                input_method="attachment",
            )
        ],
        target_language="English",
        service_url="https://service.example",
        reply_to_activity_id="activity-1",
        user_aad_id="aad-user",
        user_channel_id="29:user",
        channel_id="msteams",
        tenant_id="tenant-1",
    )

    assert session.status == PipelineStatus.document_translation_queued
    assert job.target_language == "en"
    assert job.files[0].original_filename == "lecture.docx"
    assert job.files[0].translated_filename == "lecture.en.docx"
    assert job.files[0].source_url.startswith("https://storage.example.com/translation-source/")
    assert uploaded[0]["content_bytes"] == b"docx"
    assert saved == [session]
    assert "1 attached document" in build_document_translation_acknowledgement(job)


@pytest.mark.asyncio
async def test_submit_poll_and_email_translation_job(monkeypatch):
    saved_statuses: list[str] = []
    notices: list[str] = []
    email_kwargs: dict[str, object] = {}

    async def fake_save_session(session: SessionState) -> None:
        saved_statuses.append(session.status.value)

    async def fake_send_reply(
        service_url: str,
        conversation_id: str,
        reply_to_id: str,
        text: str,
        text_format: str = "markdown",
        attachments: list[dict] | None = None,
    ) -> str:
        notices.append(text)
        return "reply-id"

    class Operation:
        operation_url = "https://translator.example.com/translator/document/job-1"
        job_id = "job-1"

    class Status:
        status = "Succeeded"
        error = ""

    async def fake_start_batch_document_translation(**kwargs):
        assert kwargs["target_language"] == "en"
        return Operation()

    async def fake_poll_batch_document_translation(**kwargs):
        assert kwargs["operation_url"] == Operation.operation_url
        return Status()

    async def fake_download_translation_target_blob(**kwargs):
        assert kwargs["blob_name"] == "target.docx"
        return b"translated"

    async def fake_send_file_email(**kwargs):
        email_kwargs.update(kwargs)
        return "scholar@example.com"

    monkeypatch.setattr("src.agent.conversation.save_session", fake_save_session)
    monkeypatch.setattr("src.agent.document_translation_delivery.send_reply", fake_send_reply)
    monkeypatch.setattr(
        "src.documents.translation.start_batch_document_translation",
        fake_start_batch_document_translation,
    )
    monkeypatch.setattr(
        "src.documents.translation.poll_batch_document_translation",
        fake_poll_batch_document_translation,
    )
    monkeypatch.setattr(
        "src.common.blob_storage.download_translation_target_blob",
        fake_download_translation_target_blob,
    )
    monkeypatch.setattr("src.common.graph_mail.send_file_email", fake_send_file_email)
    monkeypatch.setattr(settings, "graph_auth_mode", "app")

    session = SessionState(id="conv-translation", conversation_id="conv-translation")
    session.document_translation_job = DocumentTranslationJob(
        job_id="translation-job",
        target_language="en",
        status=DocumentTranslationJobStatus.submitted,
        service_url="https://service.example",
        reply_to_activity_id="activity-1",
        user_aad_id="aad-user",
        tenant_id="tenant-1",
        files=[
            DocumentTranslationFile(
                original_filename="source.docx",
                translated_filename="source.en.docx",
                file_type="docx",
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                source_url="https://storage/source.docx?sas",
                target_url="https://storage/target.docx?sas",
                target_blob_name="target.docx",
            )
        ],
    )

    session = await _submit_pending_files(session)
    assert session.document_translation_job is not None
    assert session.document_translation_job.status == DocumentTranslationJobStatus.translating
    assert session.document_translation_job.files[0].status == DocumentTranslationFileStatus.submitted

    session = await _poll_and_download_files(session)
    assert session.document_translation_job.files[0].status == DocumentTranslationFileStatus.translated
    assert session.document_translation_job.files[0].translated_bytes == len(b"translated")

    session = await _email_translated_files(session)
    assert session.status == PipelineStatus.document_translation_completed
    assert session.document_translation_job.status == DocumentTranslationJobStatus.emailed
    assert session.document_translation_job.files[0].status == DocumentTranslationFileStatus.emailed
    assert email_kwargs["filename"] == "source.en.docx"
    assert email_kwargs["content_bytes"] == b"translated"
    assert "I finished the document translation" in notices[-1]
    assert PipelineStatus.document_translation_emailing.value in saved_statuses
