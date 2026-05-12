"""Bot Framework auth adapter — delegates to adva_shared."""

from __future__ import annotations

from adva_shared.bot_framework.adapter import validate_auth_header as _validate
from src.common.config import settings


async def validate_auth_header(auth_header: str) -> bool:
    return await _validate(auth_header, bot_app_id=settings.bot_app_id)
