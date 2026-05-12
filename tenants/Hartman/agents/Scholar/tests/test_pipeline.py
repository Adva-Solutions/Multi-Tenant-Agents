"""Tests for the pipeline with a mocked LLM provider."""

from __future__ import annotations

import asyncio
import json
import importlib

import pytest

from src.common.models import (
    AbstractEN,
    ArticlePlan,
    ArticleSection,
    AbstractResponsePayload,
    DocumentEntry,
    DocumentRegistry,
    DocumentSummary,
    Footnote,
    PlanSection,
    ReshitArticle,
    SectionGenerationPayload,
    Stage0SummaryPayload,
    TitleProposal,
)
from src.llm.base import LLMProvider
from src.pipeline.context_budget import calculate_budget, trim_documents_to_budget


class MockProvider(LLMProvider):
    """Mock LLM provider that returns predefined responses."""

    def __init__(self, responses: list[dict | str | Exception] | None = None, model: str = "mock-model"):
        self._responses = responses or []
        self._call_count = 0
        self.response_models: list[type | None] = []
        self.user_messages: list[str] = []
        self._model = model

    async def complete(self, system_prompt, user_message, response_format="json",
                       max_tokens=4096, temperature=0.3, response_model=None):
        self.response_models.append(response_model)
        self.user_messages.append(user_message)
        if self._call_count < len(self._responses):
            result = self._responses[self._call_count]
            self._call_count += 1
            if isinstance(result, Exception):
                raise result
            return result
        self._call_count += 1
        return {"error": "no more mock responses"}

    def count_tokens(self, text: str) -> int:
        # Simple approximation
        return len(text) // 3

    @property
    def context_limit(self) -> int:
        return 200000

    @property
    def name(self) -> str:
        return "mock"

    @property
    def model(self) -> str:
        return self._model


class RetryableBusyError(RuntimeError):
    status_code = 429


class TestContextBudget:
    def test_budget_calculation(self):
        provider = MockProvider()
        budget = calculate_budget(provider, previous_sections_tokens=0)

        assert budget.total_available == 200000
        assert budget.fixed_overhead == 5500
        assert budget.output_reserve == 4096
        assert budget.source_docs_budget > 0
        assert budget.reference_docs_budget > 0
        assert budget.previous_sections_budget == 0

    def test_budget_with_previous_sections(self):
        provider = MockProvider()
        budget = calculate_budget(provider, previous_sections_tokens=10000)

        assert budget.previous_sections_budget == 10000
        # With previous sections, doc budgets should be smaller
        budget_no_prev = calculate_budget(provider, previous_sections_tokens=0)
        assert budget.source_docs_budget < budget_no_prev.source_docs_budget

    def test_budget_caps_previous_sections(self):
        provider = MockProvider()
        # Very large previous sections should be capped at 30% of remaining
        budget = calculate_budget(provider, previous_sections_tokens=100000)
        remaining = 200000 - 5500 - 4096
        max_prev = int(remaining * 0.3)
        assert budget.previous_sections_budget == max_prev


def test_stage0_strong_summary_budget_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.pipeline import stage0_ingest

    provider = MockProvider(model="claude-opus-4-6")
    monkeypatch.setattr(stage0_ingest.settings, "max_tokens_per_summary", 1200)
    monkeypatch.setattr(stage0_ingest.settings, "stage0_strong_fallback_min_tokens", 5000)

    assert (
        stage0_ingest._stage0_summary_max_tokens(
            active_provider=provider,
            primary_provider=provider,
            doc_tokens=7000,
        )
        == 1800
    )


class TestTrimDocuments:
    def test_no_trimming_needed(self):
        provider = MockProvider()
        docs = {"doc_001": "Short text"}
        result = trim_documents_to_budget(docs, 10000, provider)
        assert result["doc_001"] == "Short text"

    def test_trimming_applied(self):
        provider = MockProvider()
        # Create a document that's larger than budget
        long_text = "x" * 100000  # ~33K tokens
        docs = {"doc_001": long_text}
        result = trim_documents_to_budget(docs, 1000, provider)
        assert len(result["doc_001"]) < len(long_text)
        assert "truncated" in result["doc_001"]

    def test_empty_docs(self):
        provider = MockProvider()
        result = trim_documents_to_budget({}, 10000, provider)
        assert result == {}


class TestMockPipeline:
    @pytest.mark.asyncio
    async def test_stage0_summarization(self):
        """Test that Stage 0 calls the LLM for each document."""
        mock_summary = {
            "role": "source",
            "language": "hebrew",
            "summary": {
                "main_argument": "Test argument about Kiddush HaShem",
                "key_claims": ["Claim 1", "Claim 2"],
                "sources_cited": ["Source 1"],
                "sections": ["Introduction", "Analysis"],
            }
        }
        provider = MockProvider(responses=[mock_summary])

        from src.documents.resolver import DocumentInput
        from src.pipeline.stage0_ingest import ingest_documents

        doc = DocumentInput(
            filename="test.docx",
            file_type="docx",
            content_bytes=_make_simple_docx("Test content for summarization"),
        )

        registry, full_texts = await ingest_documents([doc], provider)

        assert len(registry.documents) == 1
        assert registry.documents[0].role == "source"
        assert registry.documents[0].summary.main_argument == "Test argument about Kiddush HaShem"
        assert "doc_001" in full_texts
        assert provider.response_models == [Stage0SummaryPayload]

    @pytest.mark.asyncio
    async def test_stage0_retries_after_invalid_json(self):
        from src.documents.resolver import DocumentInput
        from src.pipeline.stage0_ingest import ingest_documents

        valid_summary = {
            "role": "source",
            "language": "hebrew",
            "summary": {
                "main_argument": "טענה מרכזית",
                "key_claims": ["טענה 1"],
                "sources_cited": [],
                "sections": ["מבוא"],
            },
        }
        provider = MockProvider(
            responses=[
                json.JSONDecodeError("Could not extract JSON from LLM response", "{", 0),
                valid_summary,
            ]
        )
        doc = DocumentInput(
            filename="retry.docx",
            file_type="docx",
            content_bytes=_make_simple_docx("Retry this summary"),
        )

        registry, _ = await ingest_documents([doc], provider)

        assert provider._call_count == 2
        assert registry.documents[0].summary.main_argument == "טענה מרכזית"

    @pytest.mark.asyncio
    async def test_stage0_respects_configured_concurrency_limit(self, monkeypatch):
        from src.documents.resolver import DocumentInput
        from src.pipeline.stage0_ingest import ingest_documents
        from src.pipeline import stage0_ingest

        class SlowProvider(MockProvider):
            def __init__(self):
                super().__init__(
                    responses=[
                        {
                            "role": "source",
                            "language": "hebrew",
                            "summary": {
                                "main_argument": "טענה א",
                                "key_claims": ["א"],
                                "sources_cited": [],
                                "sections": ["מבוא"],
                            },
                        },
                        {
                            "role": "source",
                            "language": "hebrew",
                            "summary": {
                                "main_argument": "טענה ב",
                                "key_claims": ["ב"],
                                "sources_cited": [],
                                "sections": ["סיכום"],
                            },
                        },
                    ]
                )
                self.in_flight = 0
                self.max_in_flight = 0

            async def complete(self, *args, **kwargs):
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
                try:
                    await asyncio.sleep(0)
                    return await super().complete(*args, **kwargs)
                finally:
                    self.in_flight -= 1

        provider = SlowProvider()
        monkeypatch.setattr(stage0_ingest.settings, "stage0_max_concurrency", 1)

        docs = [
            DocumentInput(
                filename="one.docx",
                file_type="docx",
                content_bytes=_make_simple_docx("First document"),
            ),
            DocumentInput(
                filename="two.docx",
                file_type="docx",
                content_bytes=_make_simple_docx("Second document"),
            ),
        ]

        registry, _ = await ingest_documents(docs, provider)

        assert len(registry.documents) == 2
        assert provider.max_in_flight == 1

    @pytest.mark.asyncio
    async def test_stage0_recovers_with_text_json_after_structured_failure(self):
        from src.documents.resolver import DocumentInput
        from src.pipeline.stage0_ingest import ingest_documents

        valid_summary = {
            "role": "source",
            "language": "hebrew",
            "summary": {
                "main_argument": "טענה מתוקנת",
                "key_claims": ["טענה 1"],
                "sources_cited": [],
                "sections": ["מבוא"],
            },
        }
        provider = MockProvider(
            responses=[
                json.JSONDecodeError("Could not extract JSON from LLM response", "{", 0),
                valid_summary,
            ]
        )
        doc = DocumentInput(
            filename="recover.docx",
            file_type="docx",
            content_bytes=_make_simple_docx("Recover this summary"),
        )

        registry, _ = await ingest_documents([doc], provider)

        assert provider._call_count == 2
        assert provider.response_models == [Stage0SummaryPayload, None]
        assert registry.documents[0].summary.main_argument == "טענה מתוקנת"

    @pytest.mark.asyncio
    async def test_stage0_recovers_with_text_json_after_invalid_structured_payload(self):
        from src.documents.resolver import DocumentInput
        from src.pipeline.stage0_ingest import ingest_documents

        invalid_summary = {
            "role": "source",
            "language": "english",
            "summary": {
                "main_argument": "",
                "key_claims": ["Claim"],
                "sources_cited": [],
                "sections": ["Intro"],
            },
        }
        valid_summary = {
            "role": "source",
            "language": "english",
            "summary": {
                "main_argument": "Recovered summary",
                "key_claims": ["Claim"],
                "sources_cited": [],
                "sections": ["Intro"],
            },
        }
        provider = MockProvider(responses=[invalid_summary, valid_summary])
        doc = DocumentInput(
            filename="recover-invalid.docx",
            file_type="docx",
            content_bytes=_make_simple_docx("Recover invalid structured payload"),
        )

        registry, _ = await ingest_documents([doc], provider)

        assert provider._call_count == 2
        assert provider.response_models == [Stage0SummaryPayload, None]
        assert registry.documents[0].summary.main_argument == "Recovered summary"

    @pytest.mark.asyncio
    async def test_stage0_falls_back_after_invalid_payloads(self):
        from src.documents.resolver import DocumentInput
        from src.pipeline.stage0_ingest import ingest_documents

        invalid_summary = {
            "role": "source",
            "language": "english",
            "summary": {
                "main_argument": "",
                "key_claims": ["Claim"],
                "sources_cited": [],
                "sections": ["Intro"],
            },
        }
        fallback_summary = {
            "role": "source",
            "language": "english",
            "summary": {
                "main_argument": "Recovered summary",
                "key_claims": ["Claim"],
                "sources_cited": [],
                "sections": ["Intro"],
            },
        }
        provider = MockProvider(responses=[invalid_summary, invalid_summary])
        fallback_provider = MockProvider(responses=[fallback_summary])
        doc = DocumentInput(
            filename="fallback.docx",
            file_type="docx",
            content_bytes=_make_simple_docx("Fallback this summary"),
        )

        registry, _ = await ingest_documents([doc], provider, fallback_provider=fallback_provider)

        assert provider._call_count == 4
        assert provider.response_models == [
            Stage0SummaryPayload,
            None,
            Stage0SummaryPayload,
            None,
        ]
        assert fallback_provider._call_count == 1
        assert registry.documents[0].summary.main_argument == "Recovered summary"

    @pytest.mark.asyncio
    async def test_stage0_routes_large_docx_to_stronger_provider_first(self, monkeypatch):
        from src.documents.resolver import DocumentInput
        from src.pipeline import stage0_ingest

        primary_provider = MockProvider(
            responses=[
                {
                    "role": "source",
                    "language": "english",
                    "summary": {
                        "main_argument": "Should not be used",
                        "key_claims": ["Claim"],
                        "sources_cited": [],
                        "sections": ["Intro"],
                    },
                }
            ],
            model="claude-sonnet-4-6",
        )
        fallback_provider = MockProvider(
            responses=[
                {
                    "role": "source",
                    "language": "hebrew",
                    "summary": {
                        "main_argument": "Strong model summary",
                        "key_claims": ["טענה"],
                        "sources_cited": [],
                        "sections": ["מבוא"],
                    },
                }
            ],
            model="claude-opus-4-1",
        )
        monkeypatch.setattr(stage0_ingest.settings, "stage0_strong_fallback_min_tokens", 100)

        doc = DocumentInput(
            filename="large-hebrew.docx",
            file_type="docx",
            content_bytes=_make_simple_docx("טקסט עברי " * 400),
        )

        registry, _ = await stage0_ingest.ingest_documents([doc], primary_provider, fallback_provider=fallback_provider)

        assert primary_provider._call_count == 0
        assert fallback_provider._call_count == 1
        assert registry.documents[0].summary.main_argument == "Strong model summary"

    @pytest.mark.asyncio
    async def test_stage0_falls_back_after_retryable_service_errors(self):
        from src.documents.resolver import DocumentInput
        from src.pipeline.stage0_ingest import ingest_documents

        fallback_summary = {
            "role": "source",
            "language": "english",
            "summary": {
                "main_argument": "Recovered after provider busy",
                "key_claims": ["Claim"],
                "sources_cited": [],
                "sections": ["Intro"],
            },
        }
        provider = MockProvider(responses=[RetryableBusyError("rate limit"), RetryableBusyError("rate limit")])
        fallback_provider = MockProvider(responses=[fallback_summary])
        doc = DocumentInput(
            filename="busy.docx",
            file_type="docx",
            content_bytes=_make_simple_docx("Busy provider summary"),
        )

        registry, _ = await ingest_documents([doc], provider, fallback_provider=fallback_provider)

        assert provider._call_count == 2
        assert fallback_provider._call_count == 1
        assert registry.documents[0].summary.main_argument == "Recovered after provider busy"

    @pytest.mark.asyncio
    async def test_stage0_keeps_successful_documents_when_one_ingest_fails(self, monkeypatch):
        from src.documents.resolver import DocumentInput
        from src.pipeline import stage0_ingest

        valid_summary = {
            "role": "source",
            "language": "english",
            "summary": {
                "main_argument": "Healthy summary",
                "key_claims": ["Claim"],
                "sources_cited": [],
                "sections": ["Intro"],
            },
        }
        provider = MockProvider(
            responses=[valid_summary, RetryableBusyError("rate limit"), RetryableBusyError("rate limit")]
        )
        monkeypatch.setattr(stage0_ingest.settings, "stage0_max_concurrency", 1)

        docs = [
            DocumentInput(
                filename="one.docx",
                file_type="docx",
                content_bytes=_make_simple_docx("Healthy document"),
            ),
            DocumentInput(
                filename="two.docx",
                file_type="docx",
                content_bytes=_make_simple_docx("Busy document"),
            ),
        ]

        registry, full_texts = await stage0_ingest.ingest_documents(docs, provider)

        assert len(registry.documents) == 1
        assert registry.documents[0].filename == "one.docx"
        assert "doc_001" in full_texts

    def test_workflow_builds(self):
        """Smoke test that the Agent Framework workflow graph builds successfully."""
        from src.pipeline.orchestrator import build_pipeline_workflow

        workflow = build_pipeline_workflow()
        assert workflow is not None

    def test_workflow_builds_with_private_import_fallback(self, monkeypatch):
        """Workflow construction should survive missing top-level AF exports."""
        import agent_framework
        from src.pipeline.orchestrator import build_pipeline_workflow, build_stage2_workflow

        for symbol in (
            "AGENT_FRAMEWORK_USER_AGENT",
            "Agent",
            "AgentResponse",
            "AgentSession",
            "BaseChatClient",
            "ChatResponse",
            "WorkflowBuilder",
            "Case",
            "Default",
            "InMemoryCheckpointStorage",
            "Content",
            "SupportsAgentRun",
            "WorkflowCheckpoint",
            "__version__",
        ):
            monkeypatch.delattr(agent_framework, symbol, raising=False)

        assert build_pipeline_workflow() is not None
        assert build_stage2_workflow() is not None

    def test_agent_framework_bootstrap_restores_missing_root_exports(self, monkeypatch):
        """Bootstrap helper should restore the root exports private workflows expect."""
        import agent_framework

        from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports

        for symbol in (
            "AGENT_FRAMEWORK_USER_AGENT",
            "Agent",
            "AgentResponse",
            "AgentSession",
            "BaseChatClient",
            "ChatResponse",
            "WorkflowBuilder",
            "Case",
            "Default",
            "InMemoryCheckpointStorage",
            "Content",
            "SupportsAgentRun",
            "WorkflowCheckpoint",
            "__version__",
        ):
            monkeypatch.delattr(agent_framework, symbol, raising=False)

        bootstrap_agent_framework_root_exports()

        for symbol in (
            "AGENT_FRAMEWORK_USER_AGENT",
            "Agent",
            "AgentResponse",
            "AgentSession",
            "BaseChatClient",
            "ChatResponse",
            "WorkflowBuilder",
            "Case",
            "Default",
            "InMemoryCheckpointStorage",
            "Content",
            "SupportsAgentRun",
            "WorkflowCheckpoint",
            "__version__",
        ):
            assert hasattr(agent_framework, symbol)

    @pytest.mark.asyncio
    async def test_run_stage2_bypasses_workflow_when_progress_callback_present(self, monkeypatch):
        from src.pipeline import orchestrator

        plan = _make_plan()
        registry = _make_registry()
        provider = MockProvider(responses=[])
        workflow_called = False
        sequential_called = False
        parallel_called = False

        async def fake_workflow(*args, **kwargs):
            nonlocal workflow_called
            workflow_called = True
            raise AssertionError("Workflow path should not be used")

        async def fake_generate_staged(*args, **kwargs):
            nonlocal sequential_called
            sequential_called = True
            return _make_article(
                sections=[
                    ArticleSection(role="introduction", header="מבוא", text="זהו מבוא."),
                    ArticleSection(role="conclusion", header="סיכום", text="זהו סיכום."),
                ],
                footnotes=[Footnote(number=1, text="הערת שוליים אחת")],
            )

        async def fake_generate_staged_parallel(*args, **kwargs):
            nonlocal parallel_called
            parallel_called = True
            raise AssertionError("Parallel path should not be used for interactive turns")

        monkeypatch.setattr(orchestrator.settings, "use_generation_workflow", True)
        monkeypatch.setattr(orchestrator, "generate_stage2_workflow", fake_workflow)
        monkeypatch.setattr(orchestrator, "generate_staged", fake_generate_staged)
        monkeypatch.setattr(orchestrator, "generate_staged_parallel", fake_generate_staged_parallel)

        async def noop_progress(_message: str) -> None:
            return None

        article = await orchestrator.run_stage2(
            plan=plan,
            registry=registry,
            full_texts={"doc_001": "טקסט מקור בעברית"},
            user_prompt="Write the article",
            provider=provider,
            abstract_provider=provider,
            progress_callback=noop_progress,
        )

        assert workflow_called is False
        assert sequential_called is True
        assert parallel_called is False
        assert isinstance(article, ReshitArticle)
        assert len(article.body.sections) == 2

    @pytest.mark.asyncio
    async def test_stage1_retries_after_invalid_json(self):
        from src.pipeline.stage1_plan import generate_plan

        registry = DocumentRegistry(
            documents=[
                DocumentEntry(
                    doc_id="doc_001",
                    filename="source.docx",
                    file_type="docx",
                    role="source",
                    language="hebrew",
                    token_count=1000,
                    summary=DocumentSummary(
                        main_argument="Main argument",
                        key_claims=["Claim"],
                        sources_cited=[],
                        sections=["Intro"],
                    ),
                )
            ],
            total_token_count=1000,
        )
        valid_plan = {
            "title_proposal": {
                "title_he": "כותרת",
                "subtitle_he": "",
                "title_en": "Title",
                "subtitle_en": "",
            },
            "authors": [],
            "thesis": "Test thesis",
            "article_type": "research_article",
            "language": "hebrew",
            "sectioning_system": "hybrid",
            "sections": [
                {
                    "header": "מבוא",
                    "role": "introduction",
                    "intent": "Introduce the argument",
                    "source_docs": ["doc_001"],
                    "reference_docs": [],
                    "key_points": ["Point 1"],
                },
                {
                    "header": "סיכום",
                    "role": "conclusion",
                    "intent": "Conclude the argument",
                    "source_docs": ["doc_001"],
                    "reference_docs": [],
                    "key_points": ["Point 2"],
                },
            ],
            "acknowledgment": "",
        }
        provider = MockProvider(
            responses=[
                json.JSONDecodeError("Could not extract JSON from LLM response", "{", 0),
                valid_plan,
            ]
        )

        plan = await generate_plan(registry, "Write a plan", provider)

        assert isinstance(plan, ArticlePlan)
        assert provider._call_count == 2
        assert provider.response_models == [ArticlePlan, ArticlePlan]
        assert plan.thesis == "Test thesis"

    @pytest.mark.asyncio
    async def test_stage2_retries_after_invalid_english_section(self):
        from src.pipeline.stage2_generate import generate_sections_parallel

        plan = _make_plan()
        registry = _make_registry()
        provider = MockProvider(
            responses=[
                {
                    "section": {
                        "role": "introduction",
                        "header": "Introduction",
                        "text": "This section is fully in English and should be rejected.[^1]",
                    },
                    "footnotes": [{"number": 1, "text": "English citation"}],
                    "next_footnote_number": 2,
                },
                {
                    "section": {
                        "role": "introduction",
                        "header": "מבוא",
                        "text": "זהו מבוא אקדמי בעברית עם טענה מרכזית והפניה [^1] להערת שוליים נוספת.",
                    },
                    "footnotes": [{"number": 1, "text": "הערה בעברית"}],
                    "next_footnote_number": 2,
                },
                {
                    "section": {
                        "role": "conclusion",
                        "header": "סיכום",
                        "text": "זהו סיכום בעברית עם מסקנה מחקרית והפניה [^2] למקור נוסף בהמשך.",
                    },
                    "footnotes": [{"number": 2, "text": "הערת סיכום"}],
                    "next_footnote_number": 3,
                },
            ]
        )

        sections, footnotes = await generate_sections_parallel(
            plan=plan,
            registry=registry,
            full_texts={"doc_001": "טקסט מקור בעברית"},
            provider=provider,
        )

        assert provider._call_count == 3
        assert provider.response_models == [SectionGenerationPayload, SectionGenerationPayload, SectionGenerationPayload]
        assert [section.header for section in sections] == ["מבוא", "סיכום"]
        assert len(footnotes) == 2

    @pytest.mark.asyncio
    async def test_stage2_retries_after_invalid_json(self):
        from src.pipeline.stage2_generate import generate_sections_parallel

        plan = _make_plan()
        registry = _make_registry()
        provider = MockProvider(
            responses=[
                json.JSONDecodeError("Could not extract JSON from LLM response", "{", 0),
                {
                    "section": {
                        "role": "introduction",
                        "header": "מבוא",
                        "text": "זהו מבוא אקדמי בעברית עם טענה מרכזית והפניה [^1] להערת שוליים נוספת.",
                    },
                    "footnotes": [{"number": 1, "text": "הערה בעברית"}],
                    "next_footnote_number": 2,
                },
                {
                    "section": {
                        "role": "conclusion",
                        "header": "סיכום",
                        "text": "זהו סיכום בעברית עם מסקנה מחקרית והפניה [^2] למקור נוסף בהמשך.",
                    },
                    "footnotes": [{"number": 2, "text": "הערת סיכום"}],
                    "next_footnote_number": 3,
                },
            ]
        )

        sections, footnotes = await generate_sections_parallel(
            plan=plan,
            registry=registry,
            full_texts={"doc_001": "טקסט מקור בעברית"},
            provider=provider,
        )

        assert provider._call_count == 3
        assert provider.response_models == [SectionGenerationPayload, SectionGenerationPayload, SectionGenerationPayload]
        assert "Keep this retry compact" in provider.user_messages[1]
        assert [section.header for section in sections] == ["מבוא", "סיכום"]
        assert len(footnotes) == 2

    def test_section_retry_guidance_gets_stricter(self):
        from src.pipeline.stage2_generate import _section_retry_guidance

        assert _section_retry_guidance(1) == ""
        assert "Keep this retry compact" in _section_retry_guidance(2)
        assert "compact recovery mode" in _section_retry_guidance(3)

    @pytest.mark.asyncio
    async def test_stage2_pacing_waits_between_opus_sections(self, monkeypatch):
        from src.pipeline import stage2_generate

        waited: list[float] = []

        async def fake_sleep(delay: float) -> None:
            waited.append(delay)

        monkeypatch.setattr(stage2_generate.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(stage2_generate.settings, "stage2_opus_inter_section_delay_seconds", 12.0)

        await stage2_generate._maybe_wait_before_next_section(
            MockProvider(model="claude-opus-4-6"),
            completed_sections=1,
            total_sections=3,
        )

        assert waited == [12.0]

    @pytest.mark.asyncio
    async def test_stage2_progress_callback_emits_milestones(self):
        from src.pipeline.stage2_generate import generate_staged_parallel

        plan = ArticlePlan(
            title_proposal=TitleProposal(title_he="כותרת", title_en="Title"),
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
                ),
                PlanSection(
                    header="א",
                    role="body",
                    intent="Develop the argument",
                    source_docs=["doc_001"],
                    key_points=["Point 2"],
                ),
                PlanSection(
                    header="סיכום",
                    role="conclusion",
                    intent="Conclude the argument",
                    source_docs=["doc_001"],
                    key_points=["Point 3"],
                ),
            ],
        )
        registry = _make_registry()
        provider = MockProvider(
            responses=[
                {
                    "section": {
                        "role": "introduction",
                        "header": "מבוא",
                        "text": "זהו מבוא בעברית עם טענה מרכזית והפניה [^1] להערת שוליים אחת לפחות.",
                    },
                    "footnotes": [{"number": 1, "text": "הערת מבוא"}],
                    "next_footnote_number": 2,
                },
                {
                    "section": {
                        "role": "body",
                        "header": "א",
                        "text": "זהו דיון עברי מפורט עם טענה נוספת והפניה [^2] למקור מחקרי רלוונטי.",
                    },
                    "footnotes": [{"number": 2, "text": "הערת גוף"}],
                    "next_footnote_number": 3,
                },
                {
                    "section": {
                        "role": "conclusion",
                        "header": "סיכום",
                        "text": "זהו סיכום בעברית עם מסקנה כוללת והפניה [^3] למקור מסכם נוסף.",
                    },
                    "footnotes": [{"number": 3, "text": "הערת סיכום"}],
                    "next_footnote_number": 4,
                },
                {"abstract_en": {"text": "This article argues that the Hebrew article remains contract-compliant."}},
            ]
        )
        messages: list[str] = []

        async def capture_progress(message: str) -> None:
            messages.append(message)

        article = await generate_staged_parallel(
            plan=plan,
            registry=registry,
            full_texts={"doc_001": "טקסט מקור בעברית"},
            user_prompt="Write the article",
            provider=provider,
            progress_callback=capture_progress,
        )

        assert article.abstract_en.text
        assert provider.response_models == [
            SectionGenerationPayload,
            SectionGenerationPayload,
            SectionGenerationPayload,
            AbstractResponsePayload,
        ]
        assert messages == [
            "I've finished the opening section and I'm moving through the rest (1 of 3).",
            "I've drafted all 3 sections and I'm preparing the abstract and final structure now.",
            "I've drafted the sections. I'm preparing the abstract and final structure now.",
        ]

    def test_article_validation_rejects_english_body(self):
        from src.pipeline.stage2_generate import validate_reshit_article

        article = _make_article(
            sections=[
                ArticleSection(role="introduction", header="Introduction", text="English body only [^1]"),
                ArticleSection(role="conclusion", header="Conclusion", text="Still English [^2]"),
            ],
            footnotes=[
                Footnote(number=1, text="Citation 1"),
                Footnote(number=2, text="Citation 2"),
            ],
        )

        with pytest.raises(ValueError, match="predominantly Hebrew"):
            validate_reshit_article(article)

    def test_section_validation_allows_references_to_earlier_footnotes(self):
        from src.pipeline.stage2_generate import _validate_generated_section

        plan = _make_plan()
        plan_section = plan.sections[1]
        section = ArticleSection(
            role="conclusion",
            header="סיכום",
            text="דיון מסכם בעברית עם הפניות קודמות [^3] והערה חדשה [^7].",
        )
        footnotes = [Footnote(number=7, text="הערת סיכום חדשה")]

        errors = _validate_generated_section(
            plan,
            plan_section,
            section,
            footnotes,
            starting_footnote_number=7,
        )

        assert errors == []

    def test_fast_path_threshold_is_capped(self):
        from src.pipeline.orchestrator import compute_fast_path_threshold

        provider = MockProvider()
        assert compute_fast_path_threshold(provider) == 4000

    @pytest.mark.asyncio
    async def test_fast_path_uses_structured_article_schema(self):
        from src.pipeline.orchestrator import _generate_fast_path

        provider = MockProvider(
            responses=[
                {
                    "title_block": {
                        "title_he": "כותרת",
                        "title_en": "Title",
                        "language": "hebrew",
                        "article_type": "research_article",
                        "authors": [],
                    },
                    "acknowledgment": "",
                    "body": {
                        "sectioning_system": "hybrid",
                        "sections": [
                            {
                                "role": "introduction",
                                "header": "מבוא",
                                "text": "זהו מבוא בעברית עם הפניה [^1] למקור ראשון.",
                                "subsections": [],
                            },
                            {
                                "role": "conclusion",
                                "header": "סיכום",
                                "text": "זהו סיכום בעברית עם הפניה [^2] למקור נוסף.",
                                "subsections": [],
                            },
                        ],
                    },
                    "footnotes": [
                        {"number": 1, "text": "הערת שוליים אחת"},
                        {"number": 2, "text": "הערת שוליים שתיים"},
                    ],
                    "abstract_en": {"text": "This article argues that the Hebrew article remains valid."},
                }
            ]
        )

        article = await _generate_fast_path(
            registry=_make_registry(),
            full_texts={"doc_001": "טקסט מקור בעברית"},
            user_prompt="Write the article",
            provider=provider,
        )

        assert isinstance(article, ReshitArticle)
        assert provider.response_models == [ReshitArticle]
        assert len(article.body.sections) == 2

    def test_stage1_registry_payload_is_compact(self):
        from src.pipeline.stage1_plan import _serialize_registry_for_prompt

        payload = _serialize_registry_for_prompt(_make_registry())

        assert "\n  " not in payload
        assert '"doc_id":"doc_001"' in payload
        assert '"main_argument":"Main argument"' in payload

    def test_abstract_context_is_condensed(self):
        from src.pipeline.stage2_generate import _build_abstract_context

        plan = _make_plan()
        sections = [
            ArticleSection(
                role="introduction",
                header="מבוא",
                text="פסקה בעברית. " * 300,
            ),
            ArticleSection(
                role="conclusion",
                header="סיכום",
                text="סיום בעברית. " * 300,
            ),
        ]

        context = _build_abstract_context(plan, sections)

        assert "THESIS:" in context
        assert "SECTION DIGEST:" in context
        assert "מבוא" in context
        assert len(context) < sum(len(section.text) for section in sections)


def _make_simple_docx(text: str) -> bytes:
    """Create a minimal DOCX with the given text."""
    import io
    from docx import Document
    doc = Document()
    doc.add_paragraph(text)
    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer.getvalue()


def _make_registry() -> DocumentRegistry:
    return DocumentRegistry(
        documents=[
            DocumentEntry(
                doc_id="doc_001",
                filename="source.docx",
                file_type="docx",
                role="source",
                language="hebrew",
                token_count=1000,
                summary=DocumentSummary(
                    main_argument="Main argument",
                    key_claims=["Claim"],
                    sources_cited=[],
                    sections=["Intro"],
                ),
            )
        ],
        total_token_count=1000,
    )


def _make_plan() -> ArticlePlan:
    return ArticlePlan(
        title_proposal=TitleProposal(
            title_he="כותרת",
            title_en="Title",
        ),
        authors=[],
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
                reference_docs=[],
                key_points=["Point 1"],
            ),
            PlanSection(
                header="סיכום",
                role="conclusion",
                intent="Conclude the argument",
                source_docs=["doc_001"],
                reference_docs=[],
                key_points=["Point 2"],
            ),
        ],
    )


def _make_article(
    sections: list[ArticleSection],
    footnotes: list[Footnote],
):
    from src.common.models import ArticleBody, ReshitArticle, TitleBlock

    return ReshitArticle(
        title_block=TitleBlock(title_he="כותרת", title_en="Title"),
        body=ArticleBody(sectioning_system="hybrid", sections=sections),
        footnotes=footnotes,
        abstract_en=AbstractEN(text="This article argues that the Hebrew body remains primary."),
    )
