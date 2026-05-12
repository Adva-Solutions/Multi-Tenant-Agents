"""Helpers for delegated Microsoft Graph access in bot turns.

The hosted app uses the Bot Framework user-token APIs plus an Azure Bot OAuth
connection to acquire Graph tokens on behalf of the signed-in Teams user.
Incoming Teams token-exchange invoke activities are exchanged into the OAuth
connection and then cached for the next message turn.
"""

from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import urlencode

import httpx
import structlog

from src.agent.channel import get_bot_token
from src.common.config import settings

logger = structlog.get_logger()

_GRAPH_TOKEN_CACHE: dict[str, str] = {}
_TOKEN_KEYS = (
    "graphAccessToken",
    "microsoftGraphAccessToken",
    "accessToken",
    "token",
    "oauthToken",
)


def _token_cache_key(activity: dict[str, Any]) -> str:
    conversation = activity.get("conversation")
    conversation_id = str(conversation.get("id") or "") if isinstance(conversation, dict) else ""

    from_user = activity.get("from")
    user_id = ""
    if isinstance(from_user, dict):
        user_id = str(from_user.get("aadObjectId") or from_user.get("id") or "").strip()

    channel_data = activity.get("channelData")
    tenant_id = ""
    if isinstance(channel_data, dict):
        tenant = channel_data.get("tenant")
        if isinstance(tenant, dict):
            tenant_id = str(tenant.get("id") or tenant.get("tenantId") or "").strip()
        tenant_id = tenant_id or str(channel_data.get("tenantId") or "").strip()

    if not tenant_id and isinstance(conversation, dict):
        tenant_id = str(conversation.get("tenantId") or "").strip()

    return "|".join((tenant_id, conversation_id, user_id))


def _normalize_token(value: object) -> str:
    if not isinstance(value, str):
        return ""
    token = value.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    return token


def _activity_channel_id(activity: dict[str, Any]) -> str:
    return str(activity.get("channelId") or "").strip()


def _activity_user_id(activity: dict[str, Any]) -> str:
    from_user = activity.get("from")
    if not isinstance(from_user, dict):
        return ""
    return str(from_user.get("id") or "").strip()


def build_token_lookup_activity(
    *,
    user_id: str,
    channel_id: str,
    tenant_id: str = "",
    conversation_id: str = "",
) -> dict[str, Any]:
    """Build the minimal activity shape required for Bot Framework token lookup."""
    activity: dict[str, Any] = {
        "channelId": channel_id,
        "from": {"id": user_id},
    }
    if conversation_id or tenant_id:
        activity["conversation"] = {
            "id": conversation_id,
            "tenantId": tenant_id,
        }
    if tenant_id:
        activity["channelData"] = {"tenant": {"id": tenant_id}}
    return activity


def _conversation_reference(activity: dict[str, Any]) -> dict[str, Any]:
    return {
        "activityId": str(activity.get("id") or ""),
        "bot": activity.get("recipient"),
        "channelId": _activity_channel_id(activity),
        "conversation": activity.get("conversation"),
        "locale": activity.get("locale"),
        "serviceUrl": activity.get("serviceUrl"),
        "user": activity.get("from"),
    }


def _build_token_exchange_state(activity: dict[str, Any], connection_name: str) -> str:
    payload = {
        "ConnectionName": connection_name,
        "Conversation": _conversation_reference(activity),
        "RelatesTo": activity.get("relatesTo"),
        "MsAppId": settings.bot_app_id,
    }
    return base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")


def _extract_token_from_mapping(mapping: dict[str, Any]) -> str:
    for key in _TOKEN_KEYS:
        token = _normalize_token(mapping.get(key))
        if token:
            return token

    authentication = mapping.get("authentication")
    if isinstance(authentication, dict):
        for key in _TOKEN_KEYS:
            token = _normalize_token(authentication.get(key))
            if token:
                return token

    return ""


def extract_graph_user_token(activity: dict[str, Any]) -> str:
    """Extract a delegated Microsoft Graph token from the activity or cache."""
    for container_key in ("value", "channelData"):
        container = activity.get(container_key)
        if isinstance(container, dict):
            token = _extract_token_from_mapping(container)
            if token:
                return token

    token = _extract_token_from_mapping(activity)
    if token:
        return token

    entities = activity.get("entities")
    if isinstance(entities, list):
        for entity in entities:
            if isinstance(entity, dict):
                token = _extract_token_from_mapping(entity)
                if token:
                    return token

    cache_key = _token_cache_key(activity)
    if cache_key:
        return _GRAPH_TOKEN_CACHE.get(cache_key, "")
    return ""


def cache_graph_user_token(activity: dict[str, Any], token: str) -> None:
    """Cache a delegated Graph token for the next message turn."""
    cache_key = _token_cache_key(activity)
    normalized = _normalize_token(token)
    if not cache_key or not normalized:
        return
    _GRAPH_TOKEN_CACHE[cache_key] = normalized
    logger.info("graph_user_token_cached", cache_key=cache_key)


def clear_graph_user_token(activity: dict[str, Any]) -> None:
    """Clear any cached Graph token for the current user/conversation."""
    cache_key = _token_cache_key(activity)
    if cache_key:
        _GRAPH_TOKEN_CACHE.pop(cache_key, None)


async def get_stored_graph_user_token(activity: dict[str, Any], connection_name: str = "") -> str:
    """Read the stored Graph token from the Bot Framework OAuth connection."""
    connection_name = connection_name or settings.graph_oauth_connection_name
    if not connection_name:
        return ""

    user_id = _activity_user_id(activity)
    channel_id = _activity_channel_id(activity)
    if not user_id:
        return ""

    params = {"userId": user_id, "connectionName": connection_name}
    if channel_id:
        params["channelId"] = channel_id

    bot_token = await get_bot_token()
    async with httpx.AsyncClient(base_url="https://api.botframework.com/") as client:
        response = await client.get(
            "api/usertoken/GetToken",
            params=params,
            headers={"Authorization": f"Bearer {bot_token}"},
            timeout=30.0,
        )
        if response.status_code == 404:
            return ""
        response.raise_for_status()
        data = response.json()

    token = _normalize_token(data.get("token"))
    if token:
        cache_graph_user_token(activity, token)
    return token


async def get_stored_graph_user_token_for_identity(
    *,
    user_id: str,
    channel_id: str,
    connection_name: str = "",
    tenant_id: str = "",
    conversation_id: str = "",
) -> str:
    """Read a stored Graph token using explicit Bot Framework identity fields."""
    activity = build_token_lookup_activity(
        user_id=user_id,
        channel_id=channel_id,
        tenant_id=tenant_id,
        conversation_id=conversation_id,
    )
    return await get_stored_graph_user_token(activity, connection_name=connection_name)


async def get_graph_user_token_by_code(
    activity: dict[str, Any],
    magic_code: str,
    connection_name: str = "",
) -> str:
    """Redeem a Teams signin/verifyState magic code into a stored Graph token."""
    connection_name = connection_name or settings.graph_oauth_connection_name
    code = str(magic_code or "").strip()
    if not connection_name or not code or code == "CancelledByUser":
        return ""

    user_id = _activity_user_id(activity)
    channel_id = _activity_channel_id(activity)
    if not user_id:
        return ""

    params = {
        "userId": user_id,
        "connectionName": connection_name,
        "code": code,
    }
    if channel_id:
        params["channelId"] = channel_id

    bot_token = await get_bot_token()
    async with httpx.AsyncClient(base_url="https://api.botframework.com/") as client:
        response = await client.get(
            "api/usertoken/GetToken",
            params=params,
            headers={"Authorization": f"Bearer {bot_token}"},
            timeout=30.0,
        )
        if response.status_code == 404:
            return ""
        response.raise_for_status()
        data = response.json()

    token = _normalize_token(data.get("token"))
    if token:
        cache_graph_user_token(activity, token)
        return token

    return await get_stored_graph_user_token(activity, connection_name=connection_name)


async def get_graph_sign_in_resource(activity: dict[str, Any], connection_name: str = "") -> dict[str, Any]:
    """Generate the sign-in resource for the configured OAuth connection."""
    connection_name = connection_name or settings.graph_oauth_connection_name
    if not connection_name:
        raise RuntimeError("GRAPH_OAUTH_CONNECTION_NAME is not configured")

    bot_token = await get_bot_token()
    query = urlencode({"state": _build_token_exchange_state(activity, connection_name)})
    async with httpx.AsyncClient(base_url="https://api.botframework.com/") as client:
        response = await client.get(
            f"api/botsignin/GetSignInResource?{query}",
            headers={"Authorization": f"Bearer {bot_token}"},
            timeout=30.0,
        )
        response.raise_for_status()
        return response.json()


async def exchange_graph_user_token(activity: dict[str, Any], connection_name: str = "") -> str:
    """Exchange an incoming Teams token into the bot OAuth connection."""
    connection_name = connection_name or settings.graph_oauth_connection_name
    if not connection_name:
        return ""

    user_id = _activity_user_id(activity)
    channel_id = _activity_channel_id(activity)
    value = activity.get("value")
    if not isinstance(value, dict) or not user_id or not channel_id:
        return ""

    exchange_request: dict[str, str] = {}
    incoming_token = _normalize_token(value.get("token"))
    if incoming_token:
        exchange_request["token"] = incoming_token
    incoming_uri = str(value.get("uri") or "").strip()
    if incoming_uri:
        exchange_request["uri"] = incoming_uri
    if not exchange_request:
        return ""

    bot_token = await get_bot_token()
    params = {
        "userId": user_id,
        "connectionName": connection_name,
        "channelId": channel_id,
    }
    async with httpx.AsyncClient(base_url="https://api.botframework.com/") as client:
        response = await client.post(
            "api/usertoken/exchange",
            params=params,
            headers={"Authorization": f"Bearer {bot_token}"},
            json=exchange_request,
            timeout=30.0,
        )
        if response.status_code == 404:
            return ""
        response.raise_for_status()
        data = response.json()

    token = _normalize_token(data.get("token"))
    if token:
        cache_graph_user_token(activity, token)
        return token

    return await get_stored_graph_user_token(activity, connection_name=connection_name)


def build_oauth_card_attachment(connection_name: str, sign_in_resource: dict[str, Any]) -> dict[str, Any]:
    """Build a Bot Framework OAuth card attachment."""
    sign_in_link = str(sign_in_resource.get("signInLink") or "").strip()
    token_exchange_resource = sign_in_resource.get("tokenExchangeResource") or {}
    return {
        "contentType": "application/vnd.microsoft.card.oauth",
        "content": {
            "text": "Sign in to Microsoft 365 to let me read files you reference by name.",
            "connectionName": connection_name,
            "tokenExchangeResource": token_exchange_resource,
            "buttons": [
                {
                    "type": "signin",
                    "title": "Sign in to Microsoft 365",
                    "text": "Sign in to Microsoft 365",
                    "value": sign_in_link,
                }
            ],
        },
    }
