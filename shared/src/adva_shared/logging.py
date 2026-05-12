"""Structured logging setup using structlog.

Shared across all Adva agents. Provides JSON in production and pretty-print
locally, with context-var helpers for per-turn correlation.
"""

from __future__ import annotations

import logging
import os
import sys

import structlog


def _parse_log_level(level_name: str) -> int:
    return getattr(logging, level_name.upper(), logging.INFO)


def _should_render_json() -> bool:
    configured = os.getenv("LOG_JSON", "").strip().lower()
    if configured in {"1", "true", "yes", "on"}:
        return True
    if configured in {"0", "false", "no", "off"}:
        return False
    return not sys.stderr.isatty()


def bind_log_context(**values: object) -> None:
    """Bind contextvars so downstream logs for the turn stay correlated."""
    filtered = {k: v for k, v in values.items() if v not in ("", None, [], {})}
    if filtered:
        structlog.contextvars.bind_contextvars(**filtered)


def clear_log_context() -> None:
    """Clear all bound logging context for the current task."""
    structlog.contextvars.clear_contextvars()


def pipeline_audit(stage: str, status: str, **details: object) -> None:
    """Emit a normalized audit record for pipeline stage transitions."""
    filtered = {k: v for k, v in details.items() if v not in ("", None, [], {})}
    structlog.get_logger().info(
        "pipeline_audit",
        stage=stage,
        status=status,
        **filtered,
    )


def setup_logging() -> None:
    """Configure structlog with JSON logs in production and pretty logs locally."""
    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    renderer = (
        structlog.processors.JSONRenderer()
        if _should_render_json()
        else structlog.dev.ConsoleRenderer()
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        processor=renderer,
        foreign_pre_chain=shared_processors,
    )

    handler = logging.StreamHandler()
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(_parse_log_level(os.getenv("LOG_LEVEL", "INFO")))

    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx"):
        logger = logging.getLogger(logger_name)
        logger.handlers.clear()
        logger.propagate = True

    structlog.configure(
        processors=shared_processors + [structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
