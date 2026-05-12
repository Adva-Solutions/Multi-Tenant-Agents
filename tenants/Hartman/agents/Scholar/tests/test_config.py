from __future__ import annotations

import importlib


def test_explicit_environment_wins_over_dotenv(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "foundry")
    monkeypatch.setenv("CLAUDE_MODEL", "claude-opus-4-6")
    monkeypatch.setenv("FOUNDRY_RESOURCE_NAME", "benchmark-foundry")

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.llm_provider == "foundry"
    assert settings.claude_model == "claude-opus-4-6"
    assert settings.resolved_foundry_resource_name == "benchmark-foundry"


def test_stage_routing_defaults_prefers_sonnet_for_latency_sensitive_stages(monkeypatch):
    for env_name in (
        "CLAUDE_MODEL",
        "STAGE0_CLAUDE_MODEL",
        "STAGE1_CLAUDE_MODEL",
        "STAGE2_CLAUDE_MODEL",
        "FAST_PATH_CLAUDE_MODEL",
        "ABSTRACT_CLAUDE_MODEL",
        "CONVERSATION_CLAUDE_MODEL",
        "REPAIR_CLAUDE_MODEL",
    ):
        monkeypatch.delenv(env_name, raising=False)

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.model_for_stage("stage0") == "claude-sonnet-4-6"
    assert settings.model_for_stage("fast_path") == "claude-sonnet-4-6"
    assert settings.model_for_stage("abstract") == "claude-sonnet-4-6"
    assert settings.model_for_stage("stage1") == "claude-opus-4-6"
    assert settings.model_for_stage("stage2") == "claude-opus-4-6"


def test_reporting_defaults_are_configured(monkeypatch):
    for env_name in (
        "COSMOS_INTERACTION_AUDIT_CONTAINER",
        "COSMOS_MANAGER_REPORTS_CONTAINER",
        "MANAGER_REPORT_ENABLED",
        "MANAGER_REPORT_SEND_HOUR_UTC",
    ):
        monkeypatch.delenv(env_name, raising=False)

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.cosmos_interaction_audit_container == "interaction-audit"
    assert settings.cosmos_manager_reports_container == "manager-reports"
    assert settings.manager_report_enabled is False
    assert settings.manager_report_send_hour_utc == 5


def test_scholar_report_defaults_are_configured(monkeypatch):
    for env_name in (
        "COSMOS_SCHOLAR_REPORTS_CONTAINER",
        "SCHOLAR_REPORTS_TTL_SECONDS",
        "SCHOLAR_REPORT_ENABLED",
        "SCHOLAR_REPORT_SEND_HOUR_UTC",
        "SCHOLAR_REPORT_BACKFILL_LOOKBACK_WEEKS",
        "SCHOLAR_REPORT_LLM_MODEL",
        "SCHOLAR_REPORT_LLM_MAX_INTERACTIONS",
        "SCHOLAR_REPORT_ADMIN_TOKEN",
    ):
        monkeypatch.delenv(env_name, raising=False)

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.cosmos_scholar_reports_container == "scholar-reports"
    assert settings.scholar_reports_ttl_seconds == 31536000
    assert settings.scholar_report_enabled is False
    assert settings.scholar_report_send_hour_utc == 6
    assert settings.scholar_report_backfill_lookback_weeks == 4
    assert settings.scholar_report_llm_model == "claude-opus-4-6"
    assert settings.scholar_report_llm_max_interactions == 10
    assert settings.scholar_report_admin_token == ""
    assert settings.scholar_reports_delivery_enabled is False


def test_workflow_mode_defaults_to_agentic(monkeypatch):
    monkeypatch.delenv("WORKFLOW_MODE", raising=False)

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.workflow_mode == "agentic"


def test_openai_fallback_defaults_to_gpt_5_5(monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("CONVERSATION_FALLBACK_PROVIDER", raising=False)
    monkeypatch.delenv("CONVERSATION_FALLBACK_MODEL", raising=False)

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.openai_model == "gpt-5.5"
    assert settings.conversation_fallback_provider == "openai"
    assert settings.conversation_fallback_model == "gpt-5.5"
    assert settings.conversation_llm_retry_max_attempts == 1


def test_document_translation_defaults_to_unconfigured(monkeypatch):
    monkeypatch.delenv("DOCUMENT_TRANSLATION_ENDPOINT", raising=False)
    monkeypatch.delenv("DOCUMENT_TRANSLATION_KEY", raising=False)

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.document_translation_enabled is False
    assert settings.document_translation_api_version == "2024-05-01"


def test_delegated_graph_mode_disables_delivery_helpers(monkeypatch):
    monkeypatch.setenv("GRAPH_AUTH_MODE", "delegated")

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.is_delegated_graph_mode is True
    assert settings.doc_delivery_enabled is False
    assert settings.manager_reports_delivery_enabled is False


def test_delegated_graph_mode_can_enable_docx_delivery_explicitly(monkeypatch):
    monkeypatch.setenv("GRAPH_AUTH_MODE", "delegated")
    monkeypatch.setenv("ASYNC_DOCX_EMAIL_ENABLED", "true")
    monkeypatch.setenv("DELEGATED_DOCX_EMAIL_ENABLED", "true")

    config = importlib.import_module("src.common.config")
    settings = config.Settings(_env_file=None)

    assert settings.is_delegated_graph_mode is True
    assert settings.doc_delivery_enabled is True
    assert settings.manager_reports_delivery_enabled is False
