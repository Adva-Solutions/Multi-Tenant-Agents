from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from src.agent.reporting_shared import resolve_window
from src.agent.scholar_reports import (
    _load_scholar_report,
    compile_scholar_report,
    deliver_scholar_report,
)
from src.common.config import settings

router = APIRouter(prefix="/api/reports/scholar")
_requests_by_token: dict[str, deque[float]] = defaultdict(deque)


class ScholarReportRunRequest(BaseModel):
    window: str = ""
    start_date: str = ""
    end_date: str = ""
    user_aad_id: str = ""
    user_display_name: str = ""
    deliver: bool = False
    reuse_existing: bool = False


def _require_admin(authorization: str) -> None:
    if not settings.scholar_report_admin_token:
        raise HTTPException(status_code=503, detail="Scholar report admin token is not configured.")
    expected = f"Bearer {settings.scholar_report_admin_token}"
    if authorization != expected:
        raise HTTPException(status_code=401, detail="Unauthorized")

    now = time.time()
    bucket = _requests_by_token[settings.scholar_report_admin_token]
    while bucket and bucket[0] < now - 60:
        bucket.popleft()
    if len(bucket) >= 5:
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    bucket.append(now)


def _resolve_request_window(request: ScholarReportRunRequest) -> tuple[str, str]:
    if request.start_date and request.end_date:
        return request.start_date, request.end_date
    if request.window:
        return resolve_window(request.window).as_tuple()
    raise HTTPException(status_code=400, detail="Provide either window or start_date/end_date.")


@router.post("/run")
async def run_scholar_report(
    request: ScholarReportRunRequest,
    authorization: str = Header(default=""),
):
    _require_admin(authorization)
    start_date, end_date = _resolve_request_window(request)
    if request.reuse_existing:
        existing = await _load_scholar_report(start_date, end_date, request.user_aad_id)
        if existing is not None:
            return existing

    report = await compile_scholar_report(
        start_date=start_date,
        end_date=end_date,
        schedule_kind="custom",
        user_aad_id=request.user_aad_id,
        user_display_name=request.user_display_name,
    )
    if request.deliver:
        report = await deliver_scholar_report(report)
    return report


@router.get("/{report_id}")
async def get_scholar_report(report_id: str, authorization: str = Header(default="")):
    _require_admin(authorization)
    parts = report_id.split(":")
    if len(parts) < 3:
        raise HTTPException(status_code=400, detail="Invalid report id.")
    start_date = parts[1]
    end_date = parts[2]
    user_aad_id = parts[4] if len(parts) >= 5 and parts[3] == "user" else ""
    report = await _load_scholar_report(start_date, end_date, user_aad_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found.")
    return report
