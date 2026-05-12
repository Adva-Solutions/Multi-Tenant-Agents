"""Workflow Executors — wrap each pipeline stage as an Agent Framework Executor.

Each executor is a node in the workflow graph. Data flows between executors
as PipelineData dicts through edges defined in the WorkflowBuilder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import structlog

from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports
try:
    from agent_framework import Executor, WorkflowContext, handler
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework import Executor, WorkflowContext, handler

from src.common.config import settings
from src.common.models import AbstractEN, ArticlePlan, ArticleSection, DocumentRegistry, Footnote, ReshitArticle
from src.documents.resolver import DocumentInput
from src.llm.factory import create_provider, create_stage0_fallback_provider
from src.llm.base import LLMProvider

logger = structlog.get_logger()


@dataclass
class PipelineData:
    """Accumulated state flowing through the pipeline workflow."""

    documents: list[DocumentInput] = field(default_factory=list)
    user_prompt: str = ""
    external_context: str = ""
    registry: DocumentRegistry | None = None
    full_texts: dict[str, str] = field(default_factory=dict)
    plan: ArticlePlan | None = None
    generated_sections: list[ArticleSection] = field(default_factory=list)
    footnotes: list[Footnote] = field(default_factory=list)
    abstract: AbstractEN | None = None
    article: ReshitArticle | None = None
    provider: Any = None  # LLMProvider — typed as Any to avoid serialization issues
    abstract_provider: Any = None
    progress_callback: Any = None


class IngestExecutor(Executor):
    """Stage 0: Extract text, classify, and summarize all documents."""

    def __init__(self, id: str = "ingest") -> None:
        super().__init__(id=id)

    @handler
    async def ingest(self, data: dict, ctx: WorkflowContext) -> None:
        from src.pipeline.stage0_ingest import ingest_documents

        pipeline = PipelineData(**data)
        if pipeline.documents and isinstance(pipeline.documents[0], dict):
            documents = [
                DocumentInput(
                    filename=d["filename"],
                    file_type=d["file_type"],
                    content_bytes=d["content_bytes"],
                    input_method=d.get("input_method", ""),
                )
                for d in pipeline.documents
            ]
        else:
            documents = pipeline.documents

        stage0_provider = pipeline.provider or create_provider(stage="stage0")
        fallback_provider = create_stage0_fallback_provider(getattr(stage0_provider, "model", ""))

        registry, full_texts = await ingest_documents(
            documents,
            stage0_provider,
            fallback_provider=fallback_provider,
        )
        data["registry"] = registry
        data["full_texts"] = full_texts
        await ctx.send_message(data)


class RouterExecutor(Executor):
    """Decide between fast path (single LLM call) and staged path (plan + generate)."""

    def __init__(self, id: str = "router") -> None:
        super().__init__(id=id)

    @handler
    async def route(self, data: dict, ctx: WorkflowContext) -> None:
        from src.pipeline.orchestrator import compute_fast_path_threshold

        registry: DocumentRegistry = data["registry"]
        provider: LLMProvider = data.get("provider") or create_provider(stage="fast_path")
        threshold = compute_fast_path_threshold(provider)

        data["use_fast_path"] = registry.total_token_count < threshold
        logger.info(
            "route_decision",
            path="fast" if data["use_fast_path"] else "staged",
            total_tokens=registry.total_token_count,
            threshold=int(threshold),
        )
        await ctx.send_message(data)


class FastPathExecutor(Executor):
    """Generate the complete article in a single LLM call."""

    def __init__(self, id: str = "fast_path") -> None:
        super().__init__(id=id)

    @handler
    async def generate(self, data: dict, ctx: WorkflowContext) -> None:
        from src.pipeline.orchestrator import _generate_fast_path

        fast_path_provider = data.get("provider") or create_provider(stage="fast_path")
        article = await _generate_fast_path(
            data["registry"],
            data["full_texts"],
            data["user_prompt"],
            fast_path_provider,
            external_context=data.get("external_context", ""),
        )
        data["article"] = article
        await ctx.send_message(data)


class PlanExecutor(Executor):
    """Stage 1: Generate the article plan from document summaries."""

    def __init__(self, id: str = "planner") -> None:
        super().__init__(id=id)

    @handler
    async def plan(self, data: dict, ctx: WorkflowContext) -> None:
        from src.pipeline.stage1_plan import generate_plan

        plan_provider = data.get("provider") or create_provider(stage="stage1")
        plan = await generate_plan(
            data["registry"],
            data["user_prompt"],
            plan_provider,
            external_context=data.get("external_context", ""),
        )
        data["plan"] = plan
        await ctx.send_message(data)


class SectionGeneratorExecutor(Executor):
    """Stage 2: Generate all article sections."""

    def __init__(self, id: str = "section_gen") -> None:
        super().__init__(id=id)

    @handler
    async def generate_sections(self, data: dict, ctx: WorkflowContext) -> None:
        from src.pipeline.stage2_generate import generate_sections_parallel

        section_provider = data.get("provider") or create_provider(stage="stage2")
        generated_sections, footnotes = await generate_sections_parallel(
            plan=data["plan"],
            registry=data["registry"],
            full_texts=data["full_texts"],
            provider=section_provider,
            external_context=data.get("external_context", ""),
            progress_callback=data.get("progress_callback"),
        )
        data["generated_sections"] = generated_sections
        data["footnotes"] = footnotes
        await ctx.send_message(data)


class AbstractExecutor(Executor):
    """Generate the English abstract once sections are complete."""

    def __init__(self, id: str = "abstract") -> None:
        super().__init__(id=id)

    @handler
    async def generate_abstract(self, data: dict, ctx: WorkflowContext) -> None:
        from src.pipeline.stage2_generate import generate_article_abstract

        abstract_provider = data.get("abstract_provider") or create_provider(stage="abstract")
        stage2_provider = data.get("provider") or create_provider(stage="stage2")
        data["abstract"] = await generate_article_abstract(
            plan=data["plan"],
            generated_sections=data["generated_sections"],
            provider=abstract_provider,
            fallback_provider=stage2_provider if abstract_provider is not stage2_provider else None,
        )
        await ctx.send_message(data)


class AssemblerExecutor(Executor):
    """Final step: yield the completed article as workflow output."""

    def __init__(self, id: str = "assembler") -> None:
        super().__init__(id=id)

    @handler
    async def assemble(self, data: dict, ctx: WorkflowContext) -> None:
        from src.pipeline.stage2_generate import assemble_article

        article = assemble_article(
            plan=data["plan"],
            generated_sections=data["generated_sections"],
            all_footnotes=data["footnotes"],
            abstract=data["abstract"],
        )
        data["article"] = article
        logger.info(
            "pipeline_complete",
            sections=len(article.body.sections),
            footnotes=len(article.footnotes),
        )
        await ctx.yield_output(data)
