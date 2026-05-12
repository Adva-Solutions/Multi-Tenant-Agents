"""Custom Agent Framework middleware for observability."""

from __future__ import annotations

import time

import structlog

from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports
try:
    from agent_framework import AgentContext, AgentMiddleware
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework import AgentContext, AgentMiddleware

logger = structlog.get_logger()


class TimingMiddleware(AgentMiddleware):
    """Measure end-to-end agent invocation latency."""

    async def process(self, context: AgentContext, call_next) -> None:
        start = time.perf_counter()
        await call_next()
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        logger.info(
            "agent_run_timing",
            agent=getattr(context.agent, "name", "unknown"),
            stream=context.stream,
            elapsed_ms=elapsed_ms,
        )


class StructlogMiddleware(AgentMiddleware):
    """Log request and response metadata for chat agent calls."""

    async def process(self, context: AgentContext, call_next) -> None:
        logger.info(
            "agent_run_started",
            agent=getattr(context.agent, "name", "unknown"),
            message_count=len(context.messages),
            stream=context.stream,
            session_id=context.session.session_id if context.session else None,
        )
        await call_next()
        result = context.result
        logger.info(
            "agent_run_completed",
            agent=getattr(context.agent, "name", "unknown"),
            has_result=result is not None,
        )

