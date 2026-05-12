"""Unified FastAPI app — serves both the REST API and Bot Framework /api/messages endpoint."""

# ruff: noqa: E402

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from dotenv import load_dotenv

load_dotenv(override=False)

# Fix Windows cp1255 encoding for Hebrew text in logs
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.agent.adapter import validate_auth_header
from src.agent.bot import handle_activity
from src.agent.delivery import start_delivery_worker, stop_delivery_worker
from src.agent.document_translation_delivery import (
    start_document_translation_worker,
    stop_document_translation_worker,
)
from src.agent.manager_reports import start_manager_report_worker, stop_manager_report_worker
from src.agent.scholar_reports import start_scholar_report_worker, stop_scholar_report_worker
from src.api.routes import feedback, health, scholar_reports
from src.common.azure_clients import ensure_cosmos_containers
from src.common.blob_storage import ensure_translation_containers
from src.common.config import settings
from src.common.logging import bind_log_context, clear_log_context, setup_logging

setup_logging()
logger = structlog.get_logger()


@asynccontextmanager
async def app_lifespan(_app: FastAPI):
    try:
        await ensure_cosmos_containers()
    except Exception as exc:
        logger.warning("cosmos_bootstrap_failed", error=str(exc))
    if settings.document_translation_batch_enabled:
        try:
            await ensure_translation_containers()
        except Exception as exc:
            logger.warning("translation_blob_bootstrap_failed", error=str(exc))
    start_delivery_worker()
    start_document_translation_worker()
    start_manager_report_worker()
    start_scholar_report_worker()
    try:
        yield
    finally:
        await stop_delivery_worker()
        await stop_document_translation_worker()
        await stop_manager_report_worker()
        await stop_scholar_report_worker()


app = FastAPI(
    title="Hartman Scholar Agent",
    description="Reshit article generation via M365 Copilot Custom Engine Agent",
    version="0.1.0",
    lifespan=app_lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── API routes ──
app.include_router(health.router, tags=["health"])
app.include_router(feedback.router, tags=["feedback"])
app.include_router(scholar_reports.router, tags=["scholar-reports"])


@app.middleware("http")
async def log_requests(req: Request, call_next):
    request_id = req.headers.get("x-request-id") or str(uuid4())
    clear_log_context()
    bind_log_context(
        request_id=request_id,
        http_method=req.method,
        http_path=req.url.path,
    )
    start = perf_counter()
    logger.info("http_request_started", query=str(req.url.query)[:1000])
    try:
        response = await call_next(req)
    except Exception:
        elapsed_ms = int((perf_counter() - start) * 1000)
        logger.exception("http_request_failed", elapsed_ms=elapsed_ms)
        clear_log_context()
        raise

    elapsed_ms = int((perf_counter() - start) * 1000)
    logger.info(
        "http_request_completed",
        status_code=response.status_code,
        elapsed_ms=elapsed_ms,
    )
    response.headers["x-request-id"] = request_id
    clear_log_context()
    return response


# ── Bot Framework endpoint ──
@app.post("/api/messages")
async def messages(req: Request) -> Response:
    """Receive activities from Azure Bot Service / M365 Copilot."""
    auth_header = req.headers.get("Authorization", "")
    if not await validate_auth_header(auth_header):
        return JSONResponse(status_code=401, content={"error": "Unauthorized"})

    activity = await req.json()
    result = await handle_activity(activity)

    if result:
        return JSONResponse(status_code=result.get("status", 200), content=result.get("body", {}))

    return Response(status_code=200)
