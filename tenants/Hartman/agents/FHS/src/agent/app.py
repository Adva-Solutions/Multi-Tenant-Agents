"""Unified FastAPI app — serves both the RAG API and Bot Framework /api/messages endpoint."""

from __future__ import annotations

import sys
import time
from dotenv import load_dotenv
load_dotenv(override=True)

# Fix Windows cp1255 encoding for Hebrew text in logs
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import structlog

from src.agent.adapter import validate_auth_header
from src.agent.bot import handle_activity
from src.api.routes import audit, episodes, health, query
from src.common.logging import setup_logging

setup_logging()
logger = structlog.get_logger()

app = FastAPI(
    title="Hartman FHS Podcast Agent",
    description="RAG API + M365 Copilot Custom Engine Agent for the For Heaven's Sake podcast",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── RAG API routes ──
app.include_router(health.router, tags=["health"])
app.include_router(query.router, prefix="/api", tags=["query"])
app.include_router(episodes.router, prefix="/api", tags=["episodes"])
app.include_router(audit.router, prefix="/api", tags=["audit"])


# ── Bot Framework endpoint ──
@app.post("/api/messages")
async def messages(req: Request) -> Response:
    """Receive activities from Azure Bot Service / M365 Copilot."""
    started_at = time.perf_counter()
    auth_header = req.headers.get("Authorization", "")
    if not await validate_auth_header(auth_header):
        return JSONResponse(status_code=401, content={"error": "Unauthorized"})

    activity = await req.json()
    activity_type = activity.get("type", "")
    logger.info(
        "bot_webhook_received",
        activity_type=activity_type,
        delivery_mode=activity.get("deliveryMode", ""),
    )
    try:
        result = await handle_activity(activity)
    except Exception:
        logger.exception("bot_webhook_failed", activity_type=activity_type)
        raise

    status_code = result.get("status", 200) if result else 200
    logger.info(
        "bot_webhook_completed",
        activity_type=activity_type,
        delivery_mode=activity.get("deliveryMode", ""),
        status_code=status_code,
        duration_ms=int((time.perf_counter() - started_at) * 1000),
    )

    if result:
        return JSONResponse(status_code=status_code, content=result.get("body", {}))

    return Response(status_code=status_code)
