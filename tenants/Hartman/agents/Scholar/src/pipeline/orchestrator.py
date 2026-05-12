"""Pipeline orchestrator — workflow-based execution with fast/staged routing.

Provides both:
  - Individual stage functions (for multi-turn bot flow)
  - Full workflow graph (for end-to-end generation)

The workflow uses Agent Framework's WorkflowBuilder for graph-based orchestration
with conditional routing between fast path and staged generation.
"""

from __future__ import annotations

from importlib import import_module
from time import perf_counter

import structlog

from src.common.config import settings
from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports
from src.common.logging import pipeline_audit
from src.common.models import (
    AbstractEN,
    ArticleBody,
    ArticlePlan,
    ArticleSection,
    AuthorInfo,
    DocumentRegistry,
    Footnote,
    ReshitArticle,
    SessionState,
    TitleBlock,
)
from src.documents.resolver import DocumentInput
from src.llm.factory import create_provider, create_stage0_fallback_provider
from src.llm.base import LLMProvider
from src.pipeline.prompts import load_fast_path_prompt
from src.pipeline.stage0_ingest import ingest_documents
from src.pipeline.stage1_plan import generate_plan
from src.pipeline.stage2_generate import generate_staged, generate_staged_parallel, validate_reshit_article

logger = structlog.get_logger()


def _ensure_agent_framework_version() -> None:
    """Seed a safe version for broken Agent Framework package layouts."""
    bootstrap_agent_framework_root_exports()


def _load_workflow_builder():
    """Import WorkflowBuilder across Agent Framework package layouts."""
    _ensure_agent_framework_version()
    try:
        from agent_framework import WorkflowBuilder
    except ImportError:
        module = import_module("agent_framework._workflows._workflow_builder")
        WorkflowBuilder = module.WorkflowBuilder
    return WorkflowBuilder


def _load_switch_case_symbols():
    """Import switch-case helpers across Agent Framework package layouts."""
    _ensure_agent_framework_version()
    try:
        from agent_framework import Case, Default
    except ImportError:
        module = import_module("agent_framework._workflows._edge")
        Case = module.Case
        Default = module.Default
    return Case, Default


def _load_in_memory_checkpoint_storage():
    """Import checkpoint storage across Agent Framework package layouts."""
    _ensure_agent_framework_version()
    try:
        from agent_framework import InMemoryCheckpointStorage
    except ImportError:
        module = import_module("agent_framework._workflows._checkpoint")
        InMemoryCheckpointStorage = module.InMemoryCheckpointStorage
    return InMemoryCheckpointStorage


def compute_fast_path_threshold(provider: LLMProvider) -> int:
    """Compute the shared fast-path threshold used by direct and workflow orchestration."""
    return min(
        int(provider.context_limit * settings.fast_path_threshold_ratio),
        settings.fast_path_max_input_tokens,
    )


def should_use_fast_path(registry: DocumentRegistry, provider: LLMProvider) -> bool:
    """Return whether the registry should take the fast path."""
    return registry.total_token_count < compute_fast_path_threshold(provider)


# ── Individual stage functions (for multi-turn bot flow) ──


async def run_stage0(
    documents: list[DocumentInput],
    provider: LLMProvider | None = None,
    fallback_provider: LLMProvider | None = None,
) -> tuple[DocumentRegistry, dict[str, str]]:
    """Run Stage 0 only — for the first turn where we ingest and show a summary."""
    stage0_provider = provider or create_provider(stage="stage0")
    return await ingest_documents(documents, stage0_provider, fallback_provider=fallback_provider)


async def run_stage1(
    registry: DocumentRegistry,
    user_prompt: str,
    provider: LLMProvider | None = None,
    external_context: str = "",
) -> ArticlePlan:
    """Run Stage 1 only — generate the article plan for scholar approval."""
    stage1_provider = provider or create_provider(stage="stage1")
    return await generate_plan(registry, user_prompt, stage1_provider, external_context=external_context)


async def run_stage2(
    plan: ArticlePlan,
    registry: DocumentRegistry,
    full_texts: dict[str, str],
    user_prompt: str,
    provider: LLMProvider | None = None,
    external_context: str = "",
    progress_callback=None,
    abstract_provider: LLMProvider | None = None,
) -> ReshitArticle:
    """Run Stage 2 — generate the article from an approved plan.

    Interactive turns prefer sequential generation for reliability.
    """
    stage2_provider = provider or create_provider(stage="stage2")
    resolved_abstract_provider = abstract_provider or create_provider(stage="abstract")
    if settings.use_generation_workflow and progress_callback is None:
        return await generate_stage2_workflow(
            plan,
            registry,
            full_texts,
            stage2_provider,
            abstract_provider=resolved_abstract_provider,
            external_context=external_context,
            progress_callback=progress_callback,
            enable_checkpointing=settings.workflow_checkpointing_enabled,
        )
    if settings.use_generation_workflow and progress_callback is not None:
        logger.info(
            "stage2_workflow_bypassed",
            reason="progress_callback_not_serializable",
            sections=len(plan.sections),
        )
        pipeline_audit(
            "stage2_workflow",
            "bypassed",
            reason="progress_callback_not_serializable",
            sections=len(plan.sections),
        )
    logger.info(
        "stage2_parallel_generation_bypassed",
        reason="interactive_turn_reliability",
        sections=len(plan.sections),
        model=getattr(stage2_provider, "model", ""),
    )
    pipeline_audit(
        "stage2_execution",
        "sequential",
        reason="interactive_turn_reliability",
        sections=len(plan.sections),
        model=getattr(stage2_provider, "model", ""),
    )
    return await generate_staged(
        plan,
        registry,
        full_texts,
        user_prompt,
        stage2_provider,
        external_context=external_context,
        progress_callback=progress_callback,
        abstract_provider=resolved_abstract_provider,
    )


# ── Full pipeline (end-to-end) ──


async def generate_article(
    documents: list[DocumentInput],
    user_prompt: str,
    provider: LLMProvider,
    external_context: str = "",
) -> ReshitArticle:
    """Run the full pipeline: ingest → plan/fast-path → generate.

    Uses the workflow graph with conditional routing and parallel section generation.
    """
    started = perf_counter()
    logger.info("pipeline_started", documents=len(documents))
    pipeline_audit(
        "pipeline",
        "started",
        documents=len(documents),
        user_prompt_chars=len(user_prompt),
        external_context_chars=len(external_context),
    )
    stage0_provider = create_provider(stage="stage0")
    stage1_provider = create_provider(stage="stage1")
    stage2_provider = create_provider(stage="stage2")
    abstract_provider = create_provider(stage="abstract")
    fast_path_provider = create_provider(stage="fast_path")
    stage0_fallback_provider = create_stage0_fallback_provider(getattr(stage0_provider, "model", ""))

    registry, full_texts = await ingest_documents(
        documents,
        stage0_provider,
        fallback_provider=stage0_fallback_provider,
    )

    threshold = compute_fast_path_threshold(fast_path_provider)

    if registry.total_token_count < threshold:
        logger.info(
            "fast_path_selected",
            total_tokens=registry.total_token_count,
            threshold=int(threshold),
        )
        pipeline_audit(
            "router",
            "completed",
            selected_path="fast",
            total_tokens=registry.total_token_count,
            threshold=int(threshold),
        )
        article = await _generate_fast_path(
            registry,
            full_texts,
            user_prompt,
            fast_path_provider,
            external_context=external_context,
        )
        logger.info("pipeline_wall_clock", elapsed_ms=int((perf_counter() - started) * 1000))
        pipeline_audit(
            "pipeline",
            "completed",
            path="fast",
            sections=len(article.body.sections),
            footnotes=len(article.footnotes),
            elapsed_ms=int((perf_counter() - started) * 1000),
        )
        return article

    logger.info(
        "staged_path_selected",
        total_tokens=registry.total_token_count,
        threshold=int(threshold),
    )
    pipeline_audit(
        "router",
        "completed",
        selected_path="staged",
        total_tokens=registry.total_token_count,
        threshold=int(threshold),
    )

    plan = await generate_plan(registry, user_prompt, stage1_provider, external_context=external_context)
    article = await generate_staged_parallel(
        plan,
        registry,
        full_texts,
        user_prompt,
        stage2_provider,
        external_context=external_context,
        abstract_provider=abstract_provider,
    )

    logger.info(
        "pipeline_complete",
        path="staged",
        sections=len(article.body.sections),
        footnotes=len(article.footnotes),
        elapsed_ms=int((perf_counter() - started) * 1000),
    )
    pipeline_audit(
        "pipeline",
        "completed",
        path="staged",
        sections=len(article.body.sections),
        footnotes=len(article.footnotes),
        elapsed_ms=int((perf_counter() - started) * 1000),
    )

    return article


# ── Workflow graph construction ──


def build_pipeline_workflow(checkpoint_storage=None):
    """Build the full pipeline as an Agent Framework Workflow.

    Returns a Workflow that can be run with:
        events = await workflow.run(pipeline_data_dict)

    The graph routes between fast path and staged generation based on
    total document token count.

    Args:
        checkpoint_storage: Optional CheckpointStorage for resilience.
            If Stage 2 fails mid-generation, the workflow can resume from
            the last completed stage instead of restarting entirely.
    """
    WorkflowBuilder = _load_workflow_builder()
    Case, Default = _load_switch_case_symbols()

    from src.pipeline.executors import (
        AbstractExecutor,
        AssemblerExecutor,
        FastPathExecutor,
        IngestExecutor,
        PlanExecutor,
        RouterExecutor,
        SectionGeneratorExecutor,
    )

    ingest = IngestExecutor()
    router = RouterExecutor()
    fast_path = FastPathExecutor()
    planner = PlanExecutor()
    section_gen = SectionGeneratorExecutor()
    abstract = AbstractExecutor()
    assembler = AssemblerExecutor()

    def is_fast_path(data: dict) -> bool:
        return data.get("use_fast_path", False)

    builder = WorkflowBuilder(
        start_executor=ingest,
        checkpoint_storage=checkpoint_storage,
        name="scholar-article-pipeline",
    )

    workflow = (
        builder
        .add_edge(ingest, router)
        .add_switch_case_edge_group(
            router,
            [
                Case(condition=is_fast_path, target=fast_path),
                Default(target=planner),
            ],
        )
        .add_edge(planner, section_gen)
        .add_edge(section_gen, abstract)
        .add_edge(abstract, assembler)
        .add_edge(fast_path, assembler)
        .build()
    )

    return workflow


def build_stage2_workflow(checkpoint_storage=None):
    """Build a workflow for approved-plan generation only."""
    WorkflowBuilder = _load_workflow_builder()

    from src.pipeline.executors import (
        AbstractExecutor,
        AssemblerExecutor,
        SectionGeneratorExecutor,
    )

    section_gen = SectionGeneratorExecutor()
    abstract = AbstractExecutor()
    assembler = AssemblerExecutor()

    return (
        WorkflowBuilder(
            start_executor=section_gen,
            checkpoint_storage=checkpoint_storage,
            name="scholar-approved-plan-generation",
        )
        .add_edge(section_gen, abstract)
        .add_edge(abstract, assembler)
        .build()
    )


async def generate_article_workflow(
    documents: list[DocumentInput],
    user_prompt: str,
    provider: LLMProvider | None = None,
    external_context: str = "",
    enable_checkpointing: bool = False,
) -> ReshitArticle:
    """Run the full pipeline using the Agent Framework Workflow graph.

    Alternative to generate_article() that uses explicit workflow execution
    with streaming events and optional checkpointing.

    Args:
        enable_checkpointing: If True, saves workflow state after each stage.
            Allows resuming from the last completed stage on failure.
    """
    checkpoint_storage = None
    if enable_checkpointing:
        InMemoryCheckpointStorage = _load_in_memory_checkpoint_storage()
        checkpoint_storage = InMemoryCheckpointStorage()

    workflow = build_pipeline_workflow(checkpoint_storage=checkpoint_storage)

    input_data = {
        "documents": documents,
        "user_prompt": user_prompt,
        "external_context": external_context,
    }
    if provider is not None:
        input_data["provider"] = provider

    events = await workflow.run(input_data)
    outputs = events.get_outputs()

    if not outputs:
        raise RuntimeError("Workflow produced no outputs")

    result_data = outputs[0]
    return result_data["article"]


async def generate_stage2_workflow(
    plan: ArticlePlan,
    registry: DocumentRegistry,
    full_texts: dict[str, str],
    provider: LLMProvider,
    *,
    abstract_provider: LLMProvider | None = None,
    external_context: str = "",
    progress_callback=None,
    enable_checkpointing: bool = False,
) -> ReshitArticle:
    """Run approved-plan generation through the workflow graph."""
    started = perf_counter()
    logger.info(
        "stage2_workflow_started",
        sections=len(plan.sections),
        checkpointing=enable_checkpointing,
    )
    checkpoint_storage = None
    if enable_checkpointing:
        InMemoryCheckpointStorage = _load_in_memory_checkpoint_storage()
        checkpoint_storage = InMemoryCheckpointStorage()

    workflow = build_stage2_workflow(checkpoint_storage=checkpoint_storage)
    events = await workflow.run(
        {
            "plan": plan,
            "registry": registry,
            "full_texts": full_texts,
            "external_context": external_context,
        }
    )
    outputs = events.get_outputs()
    if not outputs:
        raise RuntimeError("Stage 2 workflow produced no outputs")
    article = outputs[0]["article"]
    logger.info(
        "stage2_workflow_completed",
        sections=len(article.body.sections),
        footnotes=len(article.footnotes),
        elapsed_ms=int((perf_counter() - started) * 1000),
    )
    return article


# ── Fast path (unchanged) ──


async def _generate_fast_path(
    registry: DocumentRegistry,
    full_texts: dict[str, str],
    user_prompt: str,
    provider: LLMProvider,
    external_context: str = "",
    progress_callback=None,
) -> ReshitArticle:
    """Generate the complete article in a single LLM call (fast path)."""
    started = perf_counter()
    system_prompt = load_fast_path_prompt()
    pipeline_audit(
        "fast_path",
        "started",
        documents=len(registry.documents),
        total_tokens=registry.total_token_count,
        provider=provider.name,
        provider_model=getattr(provider, "model", ""),
        response_schema="ReshitArticle",
    )

    source_block = ""
    ref_block = ""
    for entry in registry.documents:
        text = full_texts.get(entry.doc_id, "")
        doc_block = f"--- {entry.doc_id}: {entry.filename} (role: {entry.role}) ---\n{text}\n--- END ---\n\n"
        if entry.role == "source":
            source_block += doc_block
        else:
            ref_block += doc_block

    context_block = ""
    if external_context:
        context_block = (
            f"CONVERSATION CONTEXT:\n"
            f"The following messages preceded this request and may contain "
            f"relevant context about the scholar's intentions, thesis ideas, "
            f"or feedback on earlier work:\n\n"
            f"{external_context}\n\n"
        )

    article: ReshitArticle | None = None
    for attempt in range(1, 3):
        if progress_callback is not None:
            if attempt == 1:
                await progress_callback(
                    "I'm drafting the full article now and will share the result as soon as the first complete pass finishes."
                )
            else:
                await progress_callback(
                    "The first draft came back malformed, so I'm running one compact recovery pass now."
                )
        retry_block = ""
        if attempt > 1:
            retry_block = (
                "RETRY INSTRUCTIONS:\n"
                "- Keep the body and section headers in Hebrew unless a full English article was explicitly requested.\n"
                "- Return only clean JSON conforming to the schema.\n"
                "- Do not add commentary or markdown fences.\n\n"
            )

        user_message = (
            f"SOURCE DOCUMENTS:\n{source_block or 'None'}\n\n"
            f"REFERENCE DOCUMENTS:\n{ref_block or 'None'}\n\n"
            f"{retry_block}"
            f"{context_block}"
            f"USER PROMPT:\n{user_prompt}\n\n"
            f"Write the complete article. Return JSON conforming to the article schema."
        )

        result = await provider.complete(
            system_prompt=system_prompt,
            user_message=user_message,
            response_format="json",
            max_tokens=settings.fast_path_max_output_tokens,
            temperature=0.0 if attempt > 1 else 0.4,
            response_model=ReshitArticle,
        )

        article = _parse_fast_path_result(result)
        try:
            validate_reshit_article(article)
            break
        except ValueError as exc:
            pipeline_audit(
                "fast_path",
                "failed_attempt",
                attempt=attempt,
                error_type=type(exc).__name__,
                response_schema="ReshitArticle",
            )
            logger.warning(
                "fast_path_article_invalid",
                attempt=attempt,
                retrying=attempt < 2,
                error=str(exc),
            )
            if attempt == 2:
                raise

    if progress_callback is not None:
        await progress_callback(
            "I finished the full article draft and I'm preparing the final structure now."
        )
    logger.info(
        "pipeline_complete",
        path="fast",
        sections=len(article.body.sections),
        footnotes=len(article.footnotes),
        elapsed_ms=int((perf_counter() - started) * 1000),
    )
    pipeline_audit(
        "fast_path",
        "completed",
        sections=len(article.body.sections),
        footnotes=len(article.footnotes),
        elapsed_ms=int((perf_counter() - started) * 1000),
        response_schema="ReshitArticle",
    )

    return article


def _parse_fast_path_result(data: dict) -> ReshitArticle:
    """Parse the fast path LLM response into a ReshitArticle."""
    article = ReshitArticle.model_validate(data)
    validate_reshit_article(article)
    return article
