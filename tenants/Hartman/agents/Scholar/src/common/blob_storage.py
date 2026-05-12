"""Blob Storage helpers for durable document translation jobs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import structlog

from src.common.azure_clients import get_credential
from src.common.config import settings

logger = structlog.get_logger()


def _parse_connection_string(value: str) -> dict[str, str]:
    parts: dict[str, str] = {}
    for segment in value.split(";"):
        if not segment or "=" not in segment:
            continue
        key, raw = segment.split("=", 1)
        parts[key] = raw
    return parts


def _account_name_from_url(account_url: str) -> str:
    host = urlparse(account_url).hostname or ""
    if not host:
        return ""
    return host.split(".")[0]


def _storage_account_name() -> str:
    if settings.document_translation_storage_connection_string:
        parsed = _parse_connection_string(settings.document_translation_storage_connection_string)
        return parsed.get("AccountName", "")
    return _account_name_from_url(settings.document_translation_storage_account_url)


def _storage_account_key() -> str:
    if not settings.document_translation_storage_connection_string:
        return ""
    parsed = _parse_connection_string(settings.document_translation_storage_connection_string)
    return parsed.get("AccountKey", "")


def get_blob_service_client():
    """Create an async BlobServiceClient for translation staging."""
    from azure.storage.blob.aio import BlobServiceClient

    if settings.document_translation_storage_connection_string:
        return BlobServiceClient.from_connection_string(
            settings.document_translation_storage_connection_string
        )
    if not settings.document_translation_storage_account_url:
        raise RuntimeError(
            "Document translation Blob Storage is not configured. Set "
            "DOCUMENT_TRANSLATION_STORAGE_ACCOUNT_URL or "
            "DOCUMENT_TRANSLATION_STORAGE_CONNECTION_STRING."
        )
    return BlobServiceClient(
        account_url=settings.document_translation_storage_account_url,
        credential=get_credential(),
    )


async def ensure_translation_containers() -> None:
    """Ensure source and target containers exist for batch translation."""
    client = get_blob_service_client()
    try:
        for container_name in {
            settings.document_translation_source_container,
            settings.document_translation_target_container,
        }:
            container = client.get_container_client(container_name)
            try:
                await container.create_container()
            except Exception as exc:
                if "ContainerAlreadyExists" not in type(exc).__name__ and "ContainerAlreadyExists" not in str(exc):
                    raise
            logger.info("translation_blob_container_ready", container=container_name)
    finally:
        await client.close()


async def upload_translation_source_blob(
    *,
    blob_name: str,
    content_bytes: bytes,
    content_type: str,
) -> None:
    """Upload one source file for Azure batch document translation."""
    from azure.storage.blob import ContentSettings

    client = get_blob_service_client()
    try:
        blob = client.get_blob_client(
            container=settings.document_translation_source_container,
            blob=blob_name,
        )
        await blob.upload_blob(
            content_bytes,
            overwrite=True,
            content_settings=ContentSettings(content_type=content_type),
        )
        logger.info(
            "translation_source_blob_uploaded",
            blob_name=blob_name,
            bytes_len=len(content_bytes),
            content_type=content_type,
        )
    finally:
        await client.close()


async def download_translation_target_blob(*, blob_name: str) -> bytes:
    """Download a translated document from the target container."""
    client = get_blob_service_client()
    try:
        blob = client.get_blob_client(
            container=settings.document_translation_target_container,
            blob=blob_name,
        )
        stream = await blob.download_blob()
        content = await stream.readall()
        logger.info(
            "translation_target_blob_downloaded",
            blob_name=blob_name,
            bytes_len=len(content),
        )
        return bytes(content)
    finally:
        await client.close()


async def build_translation_blob_sas_url(
    *,
    container_name: str,
    blob_name: str,
    permission: str,
) -> str:
    """Build a short-lived SAS URL for Translator batch access."""
    from azure.storage.blob import (
        BlobSasPermissions,
        ContainerSasPermissions,
        generate_blob_sas,
        generate_container_sas,
    )

    account_name = _storage_account_name()
    if not account_name:
        raise RuntimeError("Cannot create a Blob SAS URL without a storage account name.")

    starts_on = datetime.now(UTC) - timedelta(minutes=5)
    expires_on = datetime.now(UTC) + timedelta(
        minutes=settings.document_translation_sas_ttl_minutes
    )
    account_key = _storage_account_key()
    user_delegation_key = None
    if not account_key:
        client = get_blob_service_client()
        try:
            user_delegation_key = await client.get_user_delegation_key(
                key_start_time=starts_on,
                key_expiry_time=expires_on,
            )
        finally:
            await client.close()

    if "l" in permission:
        permissions = ContainerSasPermissions(
            read="r" in permission,
            add="a" in permission,
            create="c" in permission,
            write="w" in permission,
            delete="d" in permission,
            list=True,
        )
        sas = generate_container_sas(
            account_name=account_name,
            container_name=container_name,
            account_key=account_key or None,
            user_delegation_key=user_delegation_key,
            permission=permissions,
            start=starts_on,
            expiry=expires_on,
        )
    else:
        permissions = BlobSasPermissions(
            read="r" in permission,
            add="a" in permission,
            create="c" in permission,
            write="w" in permission,
            delete="d" in permission,
        )
        sas = generate_blob_sas(
            account_name=account_name,
            container_name=container_name,
            blob_name=blob_name,
            account_key=account_key or None,
            user_delegation_key=user_delegation_key,
            permission=permissions,
            start=starts_on,
            expiry=expires_on,
        )

    account_url = settings.document_translation_storage_account_url.strip()
    if not account_url and settings.document_translation_storage_connection_string:
        parsed = _parse_connection_string(settings.document_translation_storage_connection_string)
        account_url = parsed.get("BlobEndpoint", "")
        if not account_url:
            suffix = parsed.get("EndpointSuffix", "core.windows.net")
            account_url = f"https://{account_name}.blob.{suffix}"
    return f"{account_url.rstrip('/')}/{container_name}/{blob_name}?{sas}"
