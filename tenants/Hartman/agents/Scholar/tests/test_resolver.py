from __future__ import annotations

import base64

import pytest

from src.documents import resolver


class _FakeResponse:
    def __init__(self, content: bytes, status_code: int = 200) -> None:
        self.content = content
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")
        return None

    def json(self) -> object:
        import json

        return json.loads(self.content.decode("utf-8"))


class _FakeAsyncClient:
    def __init__(self, payloads: dict[str, bytes]) -> None:
        self._payloads = payloads

    async def __aenter__(self) -> _FakeAsyncClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResponse:
        assert headers == {}
        return _FakeResponse(self._payloads[url])


class _FakeGraphAsyncClient:
    def __init__(self, responses: dict[str, _FakeResponse]) -> None:
        self._responses = responses
        self.requested_urls: list[str] = []

    async def __aenter__(self) -> _FakeGraphAsyncClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def get(self, url: str, headers: dict[str, str] | None = None, **kwargs) -> _FakeResponse:
        self.requested_urls.append(url)
        assert headers == {"Authorization": "Bearer delegated-token"}
        return self._responses[url]


def test_classify_file_type_rejects_legacy_doc() -> None:
    assert resolver.classify_file_type("notes.doc") is None
    assert resolver.classify_file_type("notes.docx") == "docx"


def test_extract_file_references_starts_after_instruction_sentence() -> None:
    files = resolver.extract_file_references(
        "Summarize this PDF only. דף פרטים לאזרחות בשגרירות (2).pdf"
    )

    assert files == ["דף פרטים לאזרחות בשגרירות (2).pdf"]


def test_extract_file_references_ignores_chat_history_prefixes() -> None:
    files = resolver.extract_file_references(
        "Draft one section from this attached PDF.\n\n"
        "user: TTranslate Mijal-Bitton_Identity-Politics_iEngage-Global-Online-Class_Jun-9-2020.pdf\n"
        "assistant: ok\n"
        "user: Mijal-Bitton_Identity-Politics_iEngage-Global-Online-Class_Jun-9-2020.pdf"
    )

    assert files == ["Mijal-Bitton_Identity-Politics_iEngage-Global-Online-Class_Jun-9-2020.pdf"]


def _make_simple_docx_bytes(text: str) -> bytes:
    import io

    from docx import Document

    doc = Document()
    doc.add_paragraph(text)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


@pytest.mark.asyncio
async def test_resolve_documents_supports_teams_download_info(monkeypatch) -> None:
    payloads = {
        "https://files.test/source.docx": _make_simple_docx_bytes("Teams DOCX payload"),
        "https://files.test/reference.pdf": b"pdf-bytes",
    }
    monkeypatch.setattr(
        resolver.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _FakeAsyncClient(payloads),
    )

    documents = await resolver.resolve_documents(
        user_message="",
        attachments=[
            {
                "name": "source.docx",
                "contentType": "application/vnd.microsoft.teams.file.download.info",
                "content": {
                    "downloadUrl": "https://files.test/source.docx",
                    "fileType": "docx",
                },
            },
            {
                "name": "reference.pdf",
                "contentType": "application/vnd.microsoft.teams.file.download.info",
                "content": {
                    "fileDownloadInfo": {
                        "downloadUrl": "https://files.test/reference.pdf",
                    },
                    "fileType": "pdf",
                },
            },
        ],
    )

    assert [doc.filename for doc in documents] == ["source.docx", "reference.pdf"]
    assert [doc.file_type for doc in documents] == ["docx", "pdf"]
    assert [doc.content_bytes for doc in documents] == [payloads["https://files.test/source.docx"], b"pdf-bytes"]


@pytest.mark.asyncio
async def test_resolve_documents_fetches_sharepoint_pdf_content_url_through_graph(monkeypatch) -> None:
    sharepoint_url = "https://tenant.sharepoint.com/sites/Reshit/Shared%20Documents/article.pdf"
    graph_share_url = resolver._graph_share_url(sharepoint_url)
    graph_item = {
        "id": "item-1",
        "name": "article.pdf",
        "parentReference": {"driveId": "drive-1"},
    }
    graph_content_url = "https://graph.microsoft.com/v1.0/drives/drive-1/items/item-1/content"
    client = _FakeGraphAsyncClient(
        {
            graph_share_url: _FakeResponse(__import__("json").dumps(graph_item).encode("utf-8")),
            graph_content_url: _FakeResponse(b"%PDF-1.7 fake pdf bytes"),
        }
    )
    monkeypatch.setattr(resolver.httpx, "AsyncClient", lambda *args, **kwargs: client)

    documents = await resolver.resolve_documents(
        user_message="Summarize the attached PDF.",
        user_graph_token="delegated-token",
        attachments=[
            {
                "name": "article.pdf",
                "contentType": "application/pdf",
                "contentUrl": sharepoint_url,
            }
        ],
    )

    assert len(documents) == 1
    assert documents[0].filename == "article.pdf"
    assert documents[0].file_type == "pdf"
    assert documents[0].content_bytes == b"%PDF-1.7 fake pdf bytes"
    assert documents[0].input_method == "graph_share_link"


@pytest.mark.asyncio
async def test_resolve_documents_accepts_inline_base64_docx() -> None:
    docx_bytes = _make_simple_docx_bytes("שלום עולם")

    documents = await resolver.resolve_documents(
        user_message="",
        attachments=[
            {
                "name": "inline.docx",
                "contentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "content": base64.b64encode(docx_bytes).decode("ascii"),
            }
        ],
    )

    assert len(documents) == 1
    assert documents[0].filename == "inline.docx"
    assert documents[0].file_type == "docx"
    assert documents[0].content_bytes == docx_bytes


@pytest.mark.asyncio
async def test_resolve_documents_rejects_invalid_inline_docx_payload() -> None:
    with pytest.raises(ValueError, match=r"not a valid \.docx file"):
        await resolver.resolve_documents(
            user_message="",
            attachments=[
                {
                    "name": "broken.docx",
                    "contentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "content": base64.b64encode(b"this-is-not-a-valid-docx").decode("ascii"),
                }
            ],
        )


@pytest.mark.asyncio
async def test_resolve_documents_rejects_legacy_doc_attachment() -> None:
    with pytest.raises(ValueError, match=r"resave it as \.docx"):
        await resolver.resolve_documents(
            user_message="",
            attachments=[
                {
                    "name": "legacy.doc",
                    "contentType": "application/msword",
                    "content": {
                        "downloadUrl": "https://files.test/legacy.doc",
                        "fileType": "doc",
                    },
                }
            ],
        )


@pytest.mark.asyncio
async def test_resolve_documents_passes_tenant_to_graph_search(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def fake_search_files_via_graph(
        file_names: list[str],
        user_graph_token: str = "",
        user_aad_id: str = "",
        tenant_id: str = "",
    ):
        captured["file_names"] = file_names
        captured["user_graph_token"] = user_graph_token
        captured["user_aad_id"] = user_aad_id
        captured["tenant_id"] = tenant_id
        return []

    monkeypatch.setattr(resolver, "search_files_via_graph", fake_search_files_via_graph)
    monkeypatch.setattr(resolver.settings, "bot_app_id", "app-id")
    monkeypatch.setattr(resolver.settings, "bot_app_password", "secret")

    with pytest.raises(ValueError, match="couldn't locate"):
        await resolver.resolve_documents(
            user_message="draft.docx",
            user_aad_id="user-1",
            tenant_id="tenant-123",
            attachments=[],
        )

    assert captured["file_names"] == ["draft.docx"]
    assert captured["user_graph_token"] == ""
    assert captured["user_aad_id"] == "user-1"
    assert captured["tenant_id"] == "tenant-123"


@pytest.mark.asyncio
async def test_resolve_documents_requires_delegated_token_for_file_refs(monkeypatch) -> None:
    monkeypatch.setattr(resolver.settings, "graph_auth_mode", "delegated")

    with pytest.raises(ValueError, match="delegated Microsoft 365 access is not available"):
        await resolver.resolve_documents(
            user_message="draft.docx",
            attachments=[],
        )


@pytest.mark.asyncio
async def test_resolve_documents_passes_delegated_token_to_graph_search(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def fake_search_files_via_graph(
        file_names: list[str],
        user_graph_token: str = "",
        user_aad_id: str = "",
        tenant_id: str = "",
    ):
        captured["file_names"] = file_names
        captured["user_graph_token"] = user_graph_token
        captured["user_aad_id"] = user_aad_id
        captured["tenant_id"] = tenant_id
        return []

    monkeypatch.setattr(resolver, "search_files_via_graph", fake_search_files_via_graph)
    monkeypatch.setattr(resolver.settings, "graph_auth_mode", "delegated")

    with pytest.raises(ValueError, match="couldn't locate"):
        await resolver.resolve_documents(
            user_message="draft.docx",
            user_graph_token="delegated-token",
            user_aad_id="user-2",
            tenant_id="tenant-456",
            attachments=[],
        )

    assert captured["file_names"] == ["draft.docx"]
    assert captured["user_graph_token"] == "delegated-token"
    assert captured["user_aad_id"] == "user-2"
    assert captured["tenant_id"] == "tenant-456"


@pytest.mark.asyncio
async def test_search_files_via_graph_discovers_sites_in_delegated_mode(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def fake_get_all_sites(client, headers, graph_base, max_sites=10):
        captured["headers"] = headers
        captured["graph_base"] = graph_base
        captured["max_sites"] = max_sites
        return [{"id": "site-1", "displayName": "Research"}]

    async def fake_search_one_file(
        client,
        headers,
        graph_base,
        token,
        filename,
        known_site_ids,
        discovered_sites,
        user_aad_id,
        *,
        use_me=False,
        input_method="",
    ):
        captured["filename"] = filename
        captured["known_site_ids"] = known_site_ids
        captured["discovered_sites"] = discovered_sites
        captured["user_aad_id"] = user_aad_id
        captured["use_me"] = use_me
        captured["input_method"] = input_method
        return resolver.DocumentInput(
            filename=filename,
            file_type="pdf",
            content_bytes=b"pdf-bytes",
            input_method=input_method,
        )

    monkeypatch.setattr(resolver.settings, "graph_auth_mode", "delegated")
    monkeypatch.setattr(resolver.settings, "graph_delegated_scopes", "openid profile Files.Read Sites.Read.All")
    monkeypatch.setattr(resolver.settings, "graph_site_ids", "")
    monkeypatch.setattr(resolver, "_get_all_sites", fake_get_all_sites)
    monkeypatch.setattr(resolver, "_search_one_file", fake_search_one_file)

    docs = await resolver.search_files_via_graph(
        ["draft.pdf"],
        user_graph_token="delegated-token",
        user_aad_id="user-123",
    )

    assert [doc.filename for doc in docs] == ["draft.pdf"]
    assert captured["known_site_ids"] == []
    assert captured["discovered_sites"] == [{"id": "site-1", "displayName": "Research"}]
    assert captured["use_me"] is True
    assert captured["input_method"] == "graph_delegated_search"
