"""Shared Microsoft Graph helpers for app-only calls."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import quote

import httpx
import structlog

from src.common.config import settings

logger = structlog.get_logger()

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

_token_cache: dict[str, dict[str, Any]] = {}


async def get_graph_token(tenant_id: str | None = None) -> str:
    """Acquire a Graph API token via client credentials flow (cached)."""
    tenant = tenant_id or settings.graph_tenant_id
    if not tenant:
        raise RuntimeError("GRAPH_TENANT_ID not set")

    cache_entry = _token_cache.get(tenant, {"access_token": "", "expires_at": 0.0})
    if cache_entry["access_token"] and cache_entry["expires_at"] > time.time() + 60:
        return str(cache_entry["access_token"])

    if not settings.bot_app_id or not settings.bot_app_password:
        raise RuntimeError("BOT_APP_ID / BOT_APP_PASSWORD not set")

    token_url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": settings.bot_app_id,
                "client_secret": settings.bot_app_password,
                "scope": "https://graph.microsoft.com/.default",
            },
        )
        response.raise_for_status()
        payload = response.json()

    _token_cache[tenant] = {
        "access_token": payload["access_token"],
        "expires_at": time.time() + payload.get("expires_in", 3600),
    }
    return str(payload["access_token"])


async def lookup_user_display_name(user_id: str, tenant_id: str | None = None) -> str:
    """Resolve a user ID to a display name via Graph.

    This is a best-effort fallback for audit rows that lack `user_name`.
    Requires Microsoft Graph application permission `User.Read.All`
    (or broader directory-read permission) with admin consent.
    """
    if not user_id:
        return ""

    try:
        token = await get_graph_token(tenant_id=tenant_id)
    except RuntimeError:
        logger.warning("graph_user_lookup_skipped", user_id=user_id, tenant_id=tenant_id or "")
        return ""

    url = f"{GRAPH_BASE}/users/{quote(user_id)}?$select=displayName"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
            )
    except httpx.HTTPError:
        logger.warning("graph_user_lookup_failed", user_id=user_id, tenant_id=tenant_id or "")
        return ""

    if response.status_code in (401, 403, 404):
        logger.warning(
            "graph_user_lookup_unavailable",
            user_id=user_id,
            tenant_id=tenant_id or "",
            status_code=response.status_code,
        )
        return ""

    response.raise_for_status()
    payload = response.json()
    return str(payload.get("displayName") or "")
