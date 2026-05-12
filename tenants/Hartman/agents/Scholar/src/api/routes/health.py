"""Health check endpoint."""

from fastapi import APIRouter

router = APIRouter()


@router.get("/")
async def root():
    return {"status": "ok"}


@router.get("/api/health")
async def health_check():
    return {"status": "ok", "service": "hartman-scholar-agent"}
