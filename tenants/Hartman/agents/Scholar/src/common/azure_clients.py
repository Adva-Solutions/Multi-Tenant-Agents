"""Cached singleton factories for Azure SDK clients.

Local dev can use API keys from `.env`.
Production prefers managed identity / Entra auth where supported.

All heavy SDK imports are deferred to function bodies to avoid slow module-level loading.
"""

from __future__ import annotations

from functools import lru_cache

import structlog

from src.common.config import settings

logger = structlog.get_logger()


@lru_cache(maxsize=1)
def get_credential():
    """Shared Azure credential (Managed Identity in production, CLI locally)."""
    from azure.identity import DefaultAzureCredential
    return DefaultAzureCredential()


# ── Azure Cosmos DB (session state) ──


@lru_cache(maxsize=1)
def get_cosmos_client():
    """Cosmos DB async client.

    Uses key-based auth if `COSMOS_KEY` is set. Otherwise falls back to
    `DefaultAzureCredential` so Azure App Service / managed identity deployments
    match the infrastructure role assignment.

    Returns None only when `COSMOS_ENDPOINT` is missing.
    """
    if not settings.cosmos_endpoint:
        logger.warning("cosmos_disabled", reason="COSMOS_ENDPOINT not set")
        return None

    from azure.cosmos.aio import CosmosClient

    if settings.cosmos_key:
        credential = settings.cosmos_key
        auth_mode = "key"
    else:
        credential = get_credential()
        auth_mode = "managed_identity"

    logger.info("cosmos_client_created", endpoint=settings.cosmos_endpoint, auth_mode=auth_mode)
    return CosmosClient(
        url=settings.cosmos_endpoint,
        credential=credential,
    )


async def get_sessions_container():
    """Get the Cosmos DB container for conversation sessions.

    Returns None if Cosmos DB is not configured.
    """
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_sessions_container)


async def get_interaction_audit_container():
    """Get the Cosmos DB container for durable interaction audit records."""
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_interaction_audit_container)


async def get_manager_reports_container():
    """Get the Cosmos DB container for compiled manager reports."""
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_manager_reports_container)


async def get_scholar_reports_container():
    """Get the Cosmos DB container for compiled scholar reports."""
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_scholar_reports_container)


async def get_scholars_container():
    """Get the Cosmos DB container for per-scholar persistent profiles."""
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_scholars_container)


async def get_projects_container():
    """Get the Cosmos DB container for scholar projects."""
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_projects_container)


async def get_workflow_checkpoints_container():
    """Get the Cosmos DB container for MAF workflow checkpoints."""
    client = get_cosmos_client()
    if client is None:
        return None
    database = client.get_database_client(settings.cosmos_database)
    return database.get_container_client(settings.cosmos_workflow_checkpoints_container)


async def ensure_cosmos_containers() -> None:
    """Create the database and all required containers if they don't already exist.

    Safe to call repeatedly at startup. Each container is created with the right
    partition key and TTL configuration. Skipped silently when Cosmos is not configured.
    """
    client = get_cosmos_client()
    if client is None:
        return

    from azure.cosmos import PartitionKey
    from azure.cosmos.exceptions import CosmosResourceExistsError

    try:
        database = await client.create_database_if_not_exists(id=settings.cosmos_database)
    except CosmosResourceExistsError:
        database = client.get_database_client(settings.cosmos_database)

    container_specs: list[dict] = [
        {
            "id": settings.cosmos_sessions_container,
            "partition_key": PartitionKey(path="/conversation_id"),
            "default_ttl": -1,  # opt-in TTL via the document `ttl` field
        },
        {
            "id": settings.cosmos_interaction_audit_container,
            "partition_key": PartitionKey(path="/conversation_id"),
            "default_ttl": settings.interaction_audit_ttl_seconds,
        },
        {
            "id": settings.cosmos_manager_reports_container,
            "partition_key": PartitionKey(path="/report_date"),
            "default_ttl": settings.manager_reports_ttl_seconds,
        },
        {
            "id": settings.cosmos_scholar_reports_container,
            "partition_key": PartitionKey(path="/window_start"),
            "default_ttl": settings.scholar_reports_ttl_seconds,
        },
        {
            "id": settings.cosmos_scholars_container,
            "partition_key": PartitionKey(path="/scholar_id"),
            "default_ttl": -1,
        },
        {
            "id": settings.cosmos_projects_container,
            "partition_key": PartitionKey(path="/scholar_id"),
            "default_ttl": -1,
        },
        {
            "id": settings.cosmos_workflow_checkpoints_container,
            "partition_key": PartitionKey(path="/workflow_id"),
            "default_ttl": settings.cosmos_workflow_checkpoints_ttl_seconds,
        },
    ]

    for spec in container_specs:
        try:
            await database.create_container_if_not_exists(
                id=spec["id"],
                partition_key=spec["partition_key"],
                default_ttl=spec["default_ttl"],
            )
            logger.info("cosmos_container_ready", container=spec["id"])
        except CosmosResourceExistsError:
            continue
        except Exception as exc:
            # Don't crash startup — log and let runtime calls surface real errors.
            logger.warning(
                "cosmos_container_bootstrap_failed",
                container=spec["id"],
                error=str(exc),
            )


@lru_cache(maxsize=1)
def get_foundry_token_provider():
    """Bearer token provider for Azure AI Foundry Anthropic deployments."""
    from azure.identity import get_bearer_token_provider

    return get_bearer_token_provider(
        get_credential(),
        "https://cognitiveservices.azure.com/.default",
    )


