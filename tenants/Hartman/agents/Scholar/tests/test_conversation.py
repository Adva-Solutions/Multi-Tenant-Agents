from __future__ import annotations

from src.agent.conversation import format_document_summary, format_plan_summary, format_registry_summary
from src.common.models import (
    ArticlePlan,
    BiblioInfo,
    DocumentEntry,
    DocumentRegistry,
    DocumentSummary,
    PlanSection,
    TitleProposal,
)


def test_format_plan_summary_renders_html_with_explicit_direction() -> None:
    plan = ArticlePlan(
        title_proposal=TitleProposal(
            title_he="צלם אלוהים",
            title_en="In the Image of God",
        ),
        thesis="טענת המאמר בעברית.",
        article_type="research_article",
        sectioning_system="hybrid",
        sections=[
            PlanSection(
                header="מבוא",
                role="introduction",
                intent="Frame the question in English for reviewers.",
                source_docs=["source.docx"],
            )
        ],
    )

    rendered = format_plan_summary(plan)

    assert rendered.startswith("<section>")
    assert '<p dir="ltr"><strong>Proposed Article Plan</strong></p>' in rendered
    assert '<p dir="rtl"><strong>כותרת:</strong> צלם אלוהים</p>' in rendered
    assert '<p dir="ltr"><strong>English title:</strong> In the Image of God</p>' in rendered
    assert '<div dir="ltr"><small>Role: introduction</small></div>' in rendered
    assert "<li>Ask me to adjust the plan</li>" in rendered


def test_format_registry_summary_renders_html_listing() -> None:
    registry = DocumentRegistry(
        documents=[
            DocumentEntry(
                doc_id="doc_001",
                filename="Mijal-Bitton_Identity-Politics.pdf",
                file_type="pdf",
                role="source",
                language="english",
                page_count=11,
                token_count=4254,
                summary=DocumentSummary(
                    main_argument="This document develops a modern account of dignity and covenant.",
                    key_claims=[],
                    sources_cited=[],
                    bibliographic_info=BiblioInfo(),
                ),
            )
        ],
        total_token_count=4254,
    )

    rendered = format_registry_summary(registry)

    assert rendered.startswith("<section>")
    assert 'dir="ltr"><strong>I\'ve ingested 1 documents (4,254 tokens total).</strong>' in rendered
    assert '<p dir="ltr"><strong>Sources</strong> (your research — 1 files):</p>' in rendered
    assert "<li>Mijal-Bitton_Identity-Politics.pdf (11pp, english):" in rendered


def test_format_document_summary_renders_scholar_facing_summary() -> None:
    registry = DocumentRegistry(
        documents=[
            DocumentEntry(
                doc_id="doc_001",
                filename="Mijal-Bitton_Identity-Politics.pdf",
                file_type="pdf",
                role="source",
                language="english",
                page_count=11,
                token_count=4254,
                summary=DocumentSummary(
                    main_argument="This document develops a modern account of dignity and covenant.",
                    key_claims=[
                        "Jewish belonging is formed through overlapping communal identities.",
                        "Public discourse turns religious language into civic vocabulary.",
                    ],
                    sections=["Opening frame", "Identity politics"],
                    sources_cited=["Genesis 1", "Mishnah Sanhedrin 4:5"],
                    bibliographic_info=BiblioInfo(author="Mijal Bitton", year="2020"),
                ),
            )
        ],
        total_token_count=4254,
    )

    rendered = format_document_summary(registry)

    assert rendered.startswith("<section>")
    assert "<strong>Document Summary</strong>" in rendered
    assert "I've ingested" not in rendered
    assert "Mijal-Bitton_Identity-Politics.pdf" in rendered
    assert "This document develops a modern account of dignity and covenant." in rendered
    assert "Jewish belonging is formed through overlapping communal identities." in rendered
    assert "Genesis 1" in rendered
