from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from src.common.config import settings


@pytest.mark.asyncio
async def test_translation_target_sas_uses_container_scope_for_list_permission(monkeypatch) -> None:
    from src.common.blob_storage import build_translation_blob_sas_url

    monkeypatch.setattr(
        settings,
        "document_translation_storage_connection_string",
        "DefaultEndpointsProtocol=https;"
        "AccountName=translationacct;"
        "AccountKey=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=;"
        "EndpointSuffix=core.windows.net",
    )
    monkeypatch.setattr(settings, "document_translation_storage_account_url", "")
    monkeypatch.setattr(settings, "document_translation_sas_ttl_minutes", 30)

    url = await build_translation_blob_sas_url(
        container_name="translation-target",
        blob_name="job-1/target/document.en.docx",
        permission="cwl",
    )

    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    assert parsed.path == "/translation-target/job-1/target/document.en.docx"
    assert query["sr"] == ["c"]
    assert "w" in query["sp"][0]
    assert "l" in query["sp"][0]
