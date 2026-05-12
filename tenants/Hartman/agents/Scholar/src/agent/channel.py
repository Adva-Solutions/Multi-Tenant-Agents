"""Bot Framework channel helpers shared by the request path and background worker."""

from __future__ import annotations

import time

import httpx
import structlog

from src.common.config import settings

logger = structlog.get_logger()

_token_cache: dict[str, float | str] = {"access_token": "", "expires_at": 0.0}


async def get_bot_token() -> str:
    """Acquire a bearer token for Bot Framework connector calls."""
    cached_token = str(_token_cache["access_token"])
    expires_at = float(_token_cache["expires_at"])
    if cached_token and expires_at > time.time() + 60:
        return cached_token

    tenant_id = settings.graph_tenant_id or "botframework.com"
    token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": settings.bot_app_id,
                "client_secret": settings.bot_app_password,
                "scope": "https://api.botframework.com/.default",
            },
        )
        resp.raise_for_status()
        data = resp.json()

    _token_cache["access_token"] = data["access_token"]
    _token_cache["expires_at"] = time.time() + data.get("expires_in", 3600)
    logger.info("bot_token_acquired", expires_in=data.get("expires_in"))
    return str(data["access_token"])


async def send_reply(
    service_url: str,
    conversation_id: str,
    reply_to_id: str,
    text: str,
    text_format: str = "markdown",
    attachments: list[dict] | None = None,
    recipient: dict | None = None,
) -> str:
    """Send a reply activity and return the sent activity ID."""
    token = await get_bot_token()
    use_conversation_endpoint = bool(attachments)
    if use_conversation_endpoint:
        url = f"{service_url.rstrip('/')}/v3/conversations/{conversation_id}/activities"
    else:
        url = f"{service_url.rstrip('/')}/v3/conversations/{conversation_id}/activities/{reply_to_id}"
    payload = {
        "type": "message",
        "text": text,
        "textFormat": text_format,
        "replyToId": reply_to_id,
    }
    if attachments:
        payload["attachments"] = attachments
    if recipient:
        payload["recipient"] = recipient

    logger.info(
        "bot_reply_sending",
        conversation_id=conversation_id,
        reply_to_id=reply_to_id,
        service_url=service_url,
        text_format=text_format,
        text_length=len(text),
        text_preview=text[:1500],
        attachment_count=len(attachments or []),
        use_conversation_endpoint=use_conversation_endpoint,
        has_recipient=bool(recipient),
    )

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
            timeout=30.0,
        )
        if resp.is_error:
            logger.error(
                "bot_reply_failed",
                conversation_id=conversation_id,
                reply_to_id=reply_to_id,
                status_code=resp.status_code,
                response_text=resp.text[:2000],
            )
            resp.raise_for_status()
        data = resp.json() if resp.content else {}

    logger.info(
        "bot_reply_sent",
        conversation_id=conversation_id,
        reply_to_id=reply_to_id,
        sent_activity_id=data.get("id", ""),
        status_code=resp.status_code,
    )
    return data.get("id", "")


async def send_typing(
    service_url: str,
    conversation_id: str,
    *,
    activity_id: str = "",
    user_id: str = "",
    user_name: str = "",
    user_aad_id: str = "",
) -> None:
    """Send a typing indicator."""
    token = await get_bot_token()
    url = f"{service_url.rstrip('/')}/v3/conversations/{conversation_id}/activities"
    payload = {
        "type": "typing",
        "conversation": {"id": conversation_id},
        "from": {"id": settings.bot_app_id},
    }
    if activity_id:
        payload["replyToId"] = activity_id
    if user_id:
        recipient = {"id": user_id}
        if user_name:
            recipient["name"] = user_name
        if user_aad_id:
            recipient["aadObjectId"] = user_aad_id
        payload["recipient"] = recipient
    logger.debug("bot_typing_sending", conversation_id=conversation_id, service_url=service_url)
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
            timeout=5.0,
        )
    logger.debug(
        "bot_typing_sent",
        conversation_id=conversation_id,
        status_code=resp.status_code,
    )
