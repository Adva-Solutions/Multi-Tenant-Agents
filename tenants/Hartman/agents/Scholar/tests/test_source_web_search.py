from __future__ import annotations

import httpx
import pytest

from src.agent.agents import tools as agent_tools
from src.agent.agents.context import TurnContext, turn_context
from src.common.config import settings
from src.common.models import Project, SourceRef


@pytest.mark.asyncio
async def test_suggest_web_sources_returns_candidates_without_mutating_project(monkeypatch) -> None:
    project = Project(
        scholar_id="aad-1",
        project_id="kiddush-hashem",
        title="Kiddush HaShem",
        source_inventory=[SourceRef(filename="existing.docx")],
    )
    upsert_called = False

    async def fake_require_active_project():
        return "aad-1", project, ""

    async def fail_upsert(_project):
        nonlocal upsert_called
        upsert_called = True

    async def handler(request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        assert b"kiddush hashem secular Israeli discourse" in body
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Kiddush Hashem in Israeli Public Culture",
                        "url": "https://example.org/kiddush-hashem",
                        "content": "A useful article about sanctification in public discourse.",
                    }
                ]
            },
        )

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(settings, "tavily_api_key", "test-key")
    monkeypatch.setattr(settings, "source_web_search_max_results", 3)
    monkeypatch.setattr(agent_tools, "_require_active_project", fake_require_active_project)
    monkeypatch.setattr(agent_tools, "upsert_project", fail_upsert)
    monkeypatch.setattr(
        "src.common.web_search.httpx.AsyncClient",
        lambda timeout=20.0: real_async_client(transport=httpx.MockTransport(handler)),
    )

    ctx = TurnContext(scholar_id="aad-1", active_project_id="kiddush-hashem")
    with turn_context(ctx):
        result = await agent_tools.suggest_web_sources.func(
            query="kiddush hashem secular Israeli discourse",
        )

    assert "Candidate web sources" in result
    assert "Kiddush Hashem in Israeli Public Culture" in result
    assert "https://example.org/kiddush-hashem" in result
    assert "not been added" in result
    assert len(project.source_inventory) == 1
    assert upsert_called is False


@pytest.mark.asyncio
async def test_suggest_web_sources_reports_missing_tavily_configuration(monkeypatch) -> None:
    project = Project(scholar_id="aad-1", project_id="p", title="Project")

    async def fake_require_active_project():
        return "aad-1", project, ""

    monkeypatch.setattr(settings, "tavily_api_key", "")
    monkeypatch.setattr(agent_tools, "_require_active_project", fake_require_active_project)

    ctx = TurnContext(scholar_id="aad-1", active_project_id="p")
    with turn_context(ctx):
        result = await agent_tools.suggest_web_sources.func(query="Yom Kippur antiquity")

    assert "Web source search is not configured" in result
