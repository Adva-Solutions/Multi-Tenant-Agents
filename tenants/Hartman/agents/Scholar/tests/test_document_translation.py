from __future__ import annotations

import httpx
import pytest

from src.agent.agents import tools as agent_tools
from src.agent.agents.context import TurnContext, turn_context
from src.common.config import settings
from src.documents.resolver import DocumentInput


@pytest.mark.asyncio
async def test_microsoft_document_translator_posts_document_and_returns_bytes(monkeypatch):
    from src.documents.translation import translate_document_with_microsoft

    seen: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("Ocp-Apim-Subscription-Key")
        body = await request.aread()
        seen["body"] = body
        assert b"source.docx" in body
        return httpx.Response(
            200,
            headers={
                "content-type": (
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                )
            },
            content=b"translated-docx",
        )

    monkeypatch.setattr(settings, "document_translation_endpoint", "https://translator.example.com")
    monkeypatch.setattr(settings, "document_translation_key", "translator-key")

    result = await translate_document_with_microsoft(
        document=DocumentInput(
            filename="source.docx",
            file_type="docx",
            content_bytes=b"docx-bytes",
            input_method="attachment",
        ),
        target_language="en",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    assert result.filename == "source.en.docx"
    assert result.content_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert result.content_bytes == b"translated-docx"
    assert seen["url"] == (
        "https://translator.example.com/translator/document:translate"
        "?targetLanguage=en&api-version=2024-05-01"
    )
    assert seen["key"] == "translator-key"


@pytest.mark.asyncio
async def test_batch_document_translation_starts_and_polls(monkeypatch):
    from src.documents.translation import (
        poll_batch_document_translation,
        start_batch_document_translation,
    )

    seen: dict[str, object] = {"polls": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen["start_url"] = str(request.url)
            body = await request.aread()
            seen["body"] = body
            return httpx.Response(
                202,
                headers={
                    "Operation-Location": (
                        "https://translator.example.com/translator/document/job-123"
                        "?api-version=2024-05-01"
                    )
                },
            )
        seen["polls"] = int(seen["polls"]) + 1
        return httpx.Response(200, json={"status": "Succeeded"})

    monkeypatch.setattr(settings, "document_translation_endpoint", "https://translator.example.com")
    monkeypatch.setattr(settings, "document_translation_key", "translator-key")
    monkeypatch.setattr(settings, "document_translation_poll_interval_seconds", 0.01)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    operation = await start_batch_document_translation(
        source_url="https://storage/source.docx?sas",
        target_url="https://storage/target.docx?sas",
        target_language="English",
        client=client,
    )
    status = await poll_batch_document_translation(
        operation_url=operation.operation_url,
        client=client,
    )
    await client.aclose()

    assert operation.job_id == "job-123"
    assert status.status == "Succeeded"
    assert seen["start_url"] == (
        "https://translator.example.com/translator/document/batches"
        "?api-version=2024-05-01"
    )
    assert b"https://storage/source.docx?sas" in seen["body"]
    assert seen["polls"] == 1


@pytest.mark.asyncio
async def test_batch_document_translation_retries_retryable_start(monkeypatch):
    from src.documents.translation import start_batch_document_translation

    attempts = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(
            202,
            headers={
                "Operation-Location": (
                    "https://translator.example.com/translator/document/job-456"
                    "?api-version=2024-05-01"
                )
            },
        )

    monkeypatch.setattr(settings, "document_translation_endpoint", "https://translator.example.com")
    monkeypatch.setattr(settings, "document_translation_key", "translator-key")
    monkeypatch.setattr(settings, "document_translation_max_attempts", 2)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    operation = await start_batch_document_translation(
        source_url="https://storage/source.docx?sas",
        target_url="https://storage/target.docx?sas",
        target_language="en",
        client=client,
    )
    await client.aclose()

    assert operation.job_id == "job-456"
    assert attempts == 2


@pytest.mark.asyncio
async def test_translate_attached_document_emails_translated_file(monkeypatch):
    translated = DocumentInput(
        filename="lecture.en.docx",
        file_type="docx",
        content_bytes=b"translated",
        input_method="microsoft_document_translation",
    )
    email_kwargs: dict[str, object] = {}

    async def fake_translate_document(*, document, target_language, source_language=""):
        assert document.filename == "lecture.docx"
        assert target_language == "en"
        assert source_language == ""
        return translated

    async def fake_send_file_email(**kwargs):
        email_kwargs.update(kwargs)
        return "scholar@example.com"

    monkeypatch.setattr(settings, "document_translation_endpoint", "https://translator.example.com")
    monkeypatch.setattr(settings, "document_translation_key", "translator-key")
    monkeypatch.setattr("src.documents.translation.translate_document_with_microsoft", fake_translate_document)
    monkeypatch.setattr("src.common.graph_mail.send_file_email", fake_send_file_email)

    ctx = TurnContext(
        scholar_id="aad-user",
        conversation_id="conv-1",
        tenant_id="tenant-1",
        attachments=[
            DocumentInput(
                filename="lecture.docx",
                file_type="docx",
                content_bytes=b"original",
                input_method="attachment",
            )
        ],
    )
    with turn_context(ctx):
        reply = await agent_tools.translate_attached_document.func(target_language="en")

    assert "emailed `lecture.en.docx` to `scholar@example.com`" in reply
    assert email_kwargs["recipient_user_id"] == "aad-user"
    assert email_kwargs["filename"] == "lecture.en.docx"
    assert email_kwargs["content_bytes"] == b"translated"
    assert email_kwargs["content_type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert email_kwargs["graph_tenant_id"] == "tenant-1"
