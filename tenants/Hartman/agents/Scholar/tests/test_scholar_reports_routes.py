from __future__ import annotations

from fastapi.testclient import TestClient

from src.agent.app import app
from src.common.models import ScholarReport


def test_run_endpoint_requires_admin_token(monkeypatch) -> None:
    monkeypatch.setattr("src.api.routes.scholar_reports.settings.scholar_report_admin_token", "secret")

    client = TestClient(app)
    response = client.post("/api/reports/scholar/run", json={"window": "last_week"})

    assert response.status_code == 401


def test_run_endpoint_503_when_admin_token_unset(monkeypatch) -> None:
    monkeypatch.setattr("src.api.routes.scholar_reports.settings.scholar_report_admin_token", "")

    client = TestClient(app)
    response = client.post("/api/reports/scholar/run", json={"window": "last_week"})

    assert response.status_code == 503


def test_run_endpoint_with_window_last_week_returns_report(monkeypatch) -> None:
    async def fake_compile(**kwargs):
        return ScholarReport(
            id="scholar-report:2026-04-19:2026-04-25",
            window_start="2026-04-19",
            window_end="2026-04-25",
            summary_text="summary",
        )

    monkeypatch.setattr("src.api.routes.scholar_reports.settings.scholar_report_admin_token", "secret")
    monkeypatch.setattr("src.api.routes.scholar_reports.compile_scholar_report", fake_compile)

    client = TestClient(app)
    response = client.post(
        "/api/reports/scholar/run",
        headers={"Authorization": "Bearer secret"},
        json={"window": "last_week"},
    )

    assert response.status_code == 200
    assert response.json()["id"] == "scholar-report:2026-04-19:2026-04-25"


def test_run_endpoint_deliver_true_invokes_delivery(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_compile(**kwargs):
        return ScholarReport(
            id="scholar-report:2026-04-19:2026-04-25",
            window_start="2026-04-19",
            window_end="2026-04-25",
        )

    async def fake_deliver(report):
        calls.append(report.id)
        return report

    monkeypatch.setattr("src.api.routes.scholar_reports.settings.scholar_report_admin_token", "secret")
    monkeypatch.setattr("src.api.routes.scholar_reports.compile_scholar_report", fake_compile)
    monkeypatch.setattr("src.api.routes.scholar_reports.deliver_scholar_report", fake_deliver)

    client = TestClient(app)
    response = client.post(
        "/api/reports/scholar/run",
        headers={"Authorization": "Bearer secret"},
        json={"window": "last_week", "deliver": True},
    )

    assert response.status_code == 200
    assert calls == ["scholar-report:2026-04-19:2026-04-25"]
