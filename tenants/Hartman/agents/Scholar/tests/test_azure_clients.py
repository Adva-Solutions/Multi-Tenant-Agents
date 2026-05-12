"""Tests for Azure client factory behavior."""

from __future__ import annotations

import sys
import types

import pytest

from src.common.azure_clients import (
    get_cosmos_client,
    get_interaction_audit_container,
    get_manager_reports_container,
    get_scholar_reports_container,
)
from src.common.config import settings


class _FakeCosmosClient:
    def __init__(self, url, credential, **kwargs):
        self.url = url
        self.credential = credential
        self.kwargs = kwargs


def _install_fake_cosmos_module(monkeypatch):
    fake_aio = types.ModuleType("azure.cosmos.aio")
    fake_aio.CosmosClient = _FakeCosmosClient
    monkeypatch.setitem(sys.modules, "azure.cosmos.aio", fake_aio)


def test_cosmos_client_uses_key_when_present(monkeypatch):
    get_cosmos_client.cache_clear()
    _install_fake_cosmos_module(monkeypatch)

    monkeypatch.setattr(settings, "cosmos_endpoint", "https://example.documents.azure.com:443/")
    monkeypatch.setattr(settings, "cosmos_key", "secret-key")

    client = get_cosmos_client()

    assert isinstance(client, _FakeCosmosClient)
    assert client.url == "https://example.documents.azure.com:443/"
    assert client.credential == "secret-key"

    get_cosmos_client.cache_clear()


def test_cosmos_client_falls_back_to_managed_identity(monkeypatch):
    get_cosmos_client.cache_clear()
    _install_fake_cosmos_module(monkeypatch)

    sentinel_credential = object()
    monkeypatch.setattr(settings, "cosmos_endpoint", "https://example.documents.azure.com:443/")
    monkeypatch.setattr(settings, "cosmos_key", "")
    monkeypatch.setattr("src.common.azure_clients.get_credential", lambda: sentinel_credential)

    client = get_cosmos_client()

    assert isinstance(client, _FakeCosmosClient)
    assert client.credential is sentinel_credential

    get_cosmos_client.cache_clear()


@pytest.mark.asyncio
async def test_reporting_container_helpers_use_configured_names(monkeypatch):
    class _FakeDatabase:
        def get_container_client(self, name):
            return {"container": name}

    class _FakeClient:
        def get_database_client(self, name):
            assert name == "hartman-scholar"
            return _FakeDatabase()

    monkeypatch.setattr("src.common.azure_clients.get_cosmos_client", lambda: _FakeClient())
    monkeypatch.setattr(settings, "cosmos_database", "hartman-scholar")
    monkeypatch.setattr(settings, "cosmos_interaction_audit_container", "interaction-audit")
    monkeypatch.setattr(settings, "cosmos_manager_reports_container", "manager-reports")
    monkeypatch.setattr(settings, "cosmos_scholar_reports_container", "scholar-reports")

    assert await get_interaction_audit_container() == {"container": "interaction-audit"}
    assert await get_manager_reports_container() == {"container": "manager-reports"}
    assert await get_scholar_reports_container() == {"container": "scholar-reports"}
