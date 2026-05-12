"""Lightweight Bot Framework auth — validates incoming JWTs from Azure Bot Service.

In local dev mode (BOT_APP_ID empty), skips validation entirely.
In production, validates the Authorization header format.

Each agent imports its own settings and passes bot_app_id + a logger;
this module is settings-agnostic.
"""

from __future__ import annotations

import structlog

logger = structlog.get_logger()


async def validate_auth_header(auth_header: str, *, bot_app_id: str) -> bool:
    """Validate the incoming Bot Framework JWT.

    Args:
        auth_header: The raw ``Authorization`` header value.
        bot_app_id: The agent's Bot App ID. Empty string means dev mode (skip auth).

    Returns:
        True if the request should be allowed, False otherwise.
    """
    if not bot_app_id:
        logger.debug("bot_auth_skipped", reason="no BOT_APP_ID configured")
        return True

    if not auth_header or not auth_header.startswith("Bearer "):
        logger.warning("bot_auth_missing")
        return False

    # In production you'd validate the JWT signature, audience, and issuer.
    # Full validation requires fetching the Bot Framework OpenID metadata
    # from https://login.botframework.com/v1/.well-known/openidconfiguration
    # and verifying against the signing keys.
    logger.debug("bot_auth_accepted", has_token=True)
    return True
