"""Cached singleton factories for Azure SDK clients.

Local dev: uses API keys from .env (AZURE_OPENAI_KEY, AZURE_SEARCH_ADMIN_KEY).
Production: uses DefaultAzureCredential (Managed Identity).
"""

from __future__ import annotations

import inspect
import os
from functools import lru_cache

from src.common.config import settings


def _use_api_keys() -> bool:
    """Return True if we should use API keys instead of DefaultAzureCredential."""
    return bool(os.getenv("AZURE_OPENAI_KEY"))


@lru_cache(maxsize=1)
def get_credential():
    """Shared Azure credential (Managed Identity in production, CLI locally)."""
    from azure.identity import DefaultAzureCredential
    return DefaultAzureCredential()


# ── Azure AI Search ──


def get_search_client():
    """Search client for querying the podcast index."""
    from azure.search.documents.aio import SearchClient

    if settings.azure_search_admin_key:
        from azure.core.credentials import AzureKeyCredential
        return SearchClient(
            endpoint=settings.azure_search_endpoint,
            index_name=settings.azure_search_index_name,
            credential=AzureKeyCredential(settings.azure_search_admin_key),
        )

    return SearchClient(
        endpoint=settings.azure_search_endpoint,
        index_name=settings.azure_search_index_name,
        credential=get_credential(),
    )


def get_search_index_client():
    """Index management client (for creating/updating the index schema)."""
    from azure.search.documents.indexes.aio import SearchIndexClient

    if settings.azure_search_admin_key:
        from azure.core.credentials import AzureKeyCredential
        return SearchIndexClient(
            endpoint=settings.azure_search_endpoint,
            credential=AzureKeyCredential(settings.azure_search_admin_key),
        )

    return SearchIndexClient(
        endpoint=settings.azure_search_endpoint,
        credential=get_credential(),
    )


# ── Azure Cosmos DB ──


@lru_cache(maxsize=1)
def get_cosmos_client():
    """Cosmos DB async client."""
    from azure.cosmos.aio import CosmosClient

    if settings.cosmos_key:
        return CosmosClient(url=settings.cosmos_endpoint, credential=settings.cosmos_key)

    return CosmosClient(url=settings.cosmos_endpoint, credential=get_credential())


async def get_manifest_container():
    """Get the Cosmos DB container for episode manifests."""
    client = get_cosmos_client()
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_manifest_container)


async def get_conversations_container():
    """Get the Cosmos DB container for conversation history."""
    client = get_cosmos_client()
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_conversations_container)


# ── Azure Blob Storage ──


@lru_cache(maxsize=1)
def get_blob_service_client():
    """Blob service client for audio file storage."""
    from azure.storage.blob.aio import BlobServiceClient

    return BlobServiceClient(
        account_url=settings.storage_account_url,
        credential=get_credential(),
    )


async def _close_cached_client(client: object) -> None:
    """Close a cached client/credential if it exposes close or aclose."""
    aclose = getattr(client, "aclose", None)
    if callable(aclose):
        await aclose()
        return

    close = getattr(client, "close", None)
    if callable(close):
        result = close()
        if inspect.isawaitable(result):
            await result


async def close_azure_clients() -> None:
    """Close cached async Azure clients so CLI scripts can exit cleanly."""
    if get_blob_service_client.cache_info().currsize:
        await _close_cached_client(get_blob_service_client())
        get_blob_service_client.cache_clear()

    if get_cosmos_client.cache_info().currsize:
        await _close_cached_client(get_cosmos_client())
        get_cosmos_client.cache_clear()

    if get_credential.cache_info().currsize:
        await _close_cached_client(get_credential())
        get_credential.cache_clear()


async def generate_blob_sas_url(blob_url: str, expiry_hours: int = 2) -> str:
    """Generate a read-only SAS URL for a blob using user delegation key."""
    from datetime import datetime, timedelta, timezone
    from urllib.parse import urlparse

    from azure.storage.blob import BlobSasPermissions, generate_blob_sas

    parsed = urlparse(blob_url)
    account_name = parsed.hostname.split(".")[0]
    path_parts = parsed.path.lstrip("/").split("/", 1)
    container_name = path_parts[0]
    blob_name = path_parts[1] if len(path_parts) > 1 else ""

    now = datetime.now(timezone.utc)
    expiry = now + timedelta(hours=expiry_hours)

    blob_service = get_blob_service_client()
    async with blob_service:
        delegation_key = await blob_service.get_user_delegation_key(
            key_start_time=now,
            key_expiry_time=expiry,
        )

    sas_token = generate_blob_sas(
        account_name=account_name,
        container_name=container_name,
        blob_name=blob_name,
        user_delegation_key=delegation_key,
        permission=BlobSasPermissions(read=True),
        expiry=expiry,
    )

    return f"{blob_url}?{sas_token}"
