"""Tests for Pydantic data models and JSON schema validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.common.models import (
    AbstractEN,
    AbstractResponsePayload,
    ArticleBody,
    ArticlePlan,
    ArticleSection,
    AuthorInfo,
    BiblioInfo,
    DocumentEntry,
    DocumentRegistry,
    DocumentSummary,
    DeliveryJob,
    DeliveryJobKind,
    DeliveryJobStatus,
    Footnote,
    FootnoteSources,
    PipelineStatus,
    PlanSection,
    ReshitArticle,
    SectionGenerationPayload,
    SessionState,
    TitleBlock,
    TitleProposal,
)

SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "schemas"


class TestDocumentRegistry:
    def test_create_empty_registry(self):
        registry = DocumentRegistry()
        assert registry.documents == []
        assert registry.total_token_count == 0

    def test_create_registry_with_entries(self):
        entry = DocumentEntry(
            doc_id="doc_001",
            filename="test.docx",
            file_type="docx",
            role="source",
            language="hebrew",
            page_count=5,
            token_count=3000,
            summary=DocumentSummary(
                main_argument="Test argument",
                key_claims=["Claim 1", "Claim 2"],
            ),
        )
        registry = DocumentRegistry(documents=[entry], total_token_count=3000)
        assert len(registry.documents) == 1
        assert registry.documents[0].doc_id == "doc_001"
        assert registry.documents[0].role == "source"

    def test_document_with_biblio_info(self):
        entry = DocumentEntry(
            doc_id="doc_002",
            filename="reference.pdf",
            role="reference",
            summary=DocumentSummary(
                main_argument="Published work",
                key_claims=[],
                bibliographic_info=BiblioInfo(
                    author="Taylor, Charles",
                    title="A Secular Age",
                    journal_or_publisher="Harvard University Press",
                    year="2007",
                ),
            ),
        )
        assert entry.summary.bibliographic_info.author == "Taylor, Charles"
        assert entry.summary.bibliographic_info.year == "2007"


class TestArticlePlan:
    def test_create_plan(self):
        plan = ArticlePlan(
            title_proposal=TitleProposal(
                title_he="כותרת לדוגמה",
                title_en="Example Title",
            ),
            thesis="Test thesis statement",
            sections=[
                PlanSection(
                    header="מבוא",
                    role="introduction",
                    intent="State the thesis",
                    source_docs=["doc_001"],
                    key_points=["Point 1"],
                ),
                PlanSection(
                    header="א",
                    role="body",
                    intent="Develop argument",
                    source_docs=["doc_001"],
                    reference_docs=["doc_002"],
                    key_points=["Point 2", "Point 3"],
                ),
            ],
        )
        assert len(plan.sections) == 2
        assert plan.sections[0].role == "introduction"
        assert plan.sectioning_system == "hybrid"

    def test_plan_serialization(self):
        plan = ArticlePlan(
            title_proposal=TitleProposal(title_he="test", title_en="test"),
            thesis="test",
            sections=[],
        )
        data = plan.model_dump()
        assert "title_proposal" in data
        assert "thesis" in data
        assert "sections" in data


class TestReshitArticle:
    def test_create_article(self):
        article = ReshitArticle(
            title_block=TitleBlock(
                title_he="כותרת",
                title_en="Title",
                authors=[AuthorInfo(name_he="מחבר", name_en="Author")],
            ),
            body=ArticleBody(
                sections=[
                    ArticleSection(role="introduction", header="מבוא", text="Text here"),
                    ArticleSection(role="conclusion", header="סיכום", text="Conclusion"),
                ],
            ),
            footnotes=[
                Footnote(number=1, text="First footnote"),
                Footnote(number=2, text="Second footnote"),
            ],
            abstract_en=AbstractEN(text="This article argues..."),
        )
        assert len(article.body.sections) == 2
        assert len(article.footnotes) == 2
        assert article.abstract_en.text.startswith("This article")

    def test_article_json_roundtrip(self):
        article = ReshitArticle(
            title_block=TitleBlock(title_he="test", title_en="test"),
            body=ArticleBody(sections=[
                ArticleSection(role="body", header="א", text="content"),
            ]),
            footnotes=[],
            abstract_en=AbstractEN(text="abstract"),
        )
        data = article.model_dump()
        restored = ReshitArticle(**data)
        assert restored.title_block.title_he == "test"
        assert len(restored.body.sections) == 1

    def test_section_generation_payload_coerces_numbers_and_strings(self):
        payload = SectionGenerationPayload.model_validate(
            {
                "section": {
                    "role": "body",
                    "header": "א",
                    "text": "טקסט",
                },
                "footnotes": [{"number": "3", "text": 42}],
                "next_footnote_number": "4",
            }
        )

        assert payload.footnotes[0].number == 3
        assert payload.footnotes[0].text == "42"
        assert payload.next_footnote_number == 4

    def test_abstract_response_payload_coerces_text(self):
        payload = AbstractResponsePayload.model_validate({"abstract_en": {"text": 123}})
        assert payload.abstract_en.text == "123"


class TestSessionState:
    def test_create_session(self):
        session = SessionState(
            id="conv_123",
            conversation_id="conv_123",
            status=PipelineStatus.awaiting_docs,
        )
        assert session.status == PipelineStatus.awaiting_docs
        assert session.ttl == 86400

    def test_session_status_transitions(self):
        session = SessionState(id="test", conversation_id="test")
        assert session.status == PipelineStatus.awaiting_docs

        session.status = PipelineStatus.ingesting
        assert session.status == PipelineStatus.ingesting

        session.status = PipelineStatus.queued_for_delivery
        assert session.status == PipelineStatus.queued_for_delivery

        session.status = PipelineStatus.completed
        assert session.status == PipelineStatus.completed

    def test_session_can_store_delivery_job(self):
        session = SessionState(id="conv", conversation_id="conv")
        session.delivery_job = DeliveryJob(job_id="job-1", kind=DeliveryJobKind.fast_path)

        assert session.delivery_job is not None
        assert session.delivery_job.status == DeliveryJobStatus.queued


class TestSampleOutput:
    """Test that the sample output from the design zip conforms to our models."""

    def test_parse_sample_output(self):
        sample_path = Path(__file__).resolve().parent.parent / "examples" / "sample-output.json"
        if not sample_path.exists():
            pytest.skip("sample-output.json not found")

        with open(sample_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        # Should be parseable as a ReshitArticle
        article = ReshitArticle(**data)
        assert article.title_block.title_he
        assert len(article.body.sections) > 0
        assert article.abstract_en.text
