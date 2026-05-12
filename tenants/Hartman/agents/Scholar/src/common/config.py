"""Environment configuration loaded via pydantic-settings."""

from dotenv import load_dotenv
load_dotenv(override=False)

from urllib.parse import urlparse

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings — all loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ── LLM Provider ──
    llm_provider: str = "foundry"  # "foundry" | "anthropic" | "azure_openai"
    foundry_resource_name: str = Field(
        default="",
        validation_alias=AliasChoices("FOUNDRY_RESOURCE_NAME", "ANTHROPIC_FOUNDRY_RESOURCE"),
    )
    foundry_project_endpoint: str = Field(
        default="",
        validation_alias=AliasChoices("FOUNDRY_PROJECT_ENDPOINT", "AZURE_AI_PROJECT_ENDPOINT"),
    )
    foundry_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_API_KEY"),
    )
    claude_model: str = "claude-opus-4-6"
    stage0_claude_model: str = "claude-sonnet-4-6"
    stage0_strong_fallback_claude_model: str = ""
    stage1_claude_model: str = ""
    stage2_claude_model: str = ""
    fast_path_claude_model: str = "claude-sonnet-4-6"
    abstract_claude_model: str = "claude-sonnet-4-6"
    intent_claude_model: str = ""
    conversation_claude_model: str = ""
    repair_claude_model: str = "claude-sonnet-4-6"
    anthropic_api_key: str = ""  # Only for direct Anthropic API
    openai_api_key: str = ""
    openai_model: str = "gpt-5.5"
    openai_context_limit: int = 400000
    openai_reasoning_effort: str = "low"
    openai_text_verbosity: str = "medium"
    conversation_fallback_provider: str = "openai"
    conversation_fallback_model: str = "gpt-5.5"
    inline_translation_provider: str = ""
    inline_translation_model: str = ""
    inline_translation_fallback_enabled: bool = True
    document_translation_endpoint: str = ""
    document_translation_key: str = ""
    document_translation_api_version: str = "2024-05-01"
    document_translation_timeout_seconds: float = 120.0
    document_translation_worker_enabled: bool = True
    document_translation_worker_poll_seconds: float = 5.0
    document_translation_job_lease_seconds: int = 3600
    document_translation_poll_interval_seconds: float = 3.0
    document_translation_poll_timeout_seconds: float = 900.0
    document_translation_max_attempts: int = 3
    document_translation_storage_account_url: str = ""
    document_translation_storage_connection_string: str = ""
    document_translation_source_container: str = "translation-source"
    document_translation_target_container: str = "translation-target"
    document_translation_sas_ttl_minutes: int = 60
    context_limit: int = 200000

    # ── Azure Cosmos DB (session state) ──
    cosmos_endpoint: str = ""
    cosmos_key: str = ""  # Primary key; if empty, Cosmos DB is skipped
    cosmos_database: str = "hartman-scholar"
    cosmos_sessions_container: str = "sessions"
    cosmos_interaction_audit_container: str = "interaction-audit"
    cosmos_manager_reports_container: str = "manager-reports"
    cosmos_scholar_reports_container: str = "scholar-reports"
    cosmos_scholars_container: str = "scholars"
    cosmos_projects_container: str = "projects"
    cosmos_workflow_checkpoints_container: str = "workflow-checkpoints"
    cosmos_workflow_checkpoints_ttl_seconds: int = 1209600  # 14 days

    # ── Microsoft Graph / SharePoint ──
    graph_auth_mode: str = "app"  # "app" | "delegated"
    graph_tenant_id: str = ""
    graph_client_id: str = ""
    graph_site_ids: str = ""  # Comma-separated SharePoint site IDs for file search
    graph_oauth_connection_name: str = ""
    graph_delegated_scopes: str = ""
    graph_mail_sender_user_id: str = ""
    docx_email_additional_recipient: str = ""
    manager_report_archive_user_id: str = ""
    manager_report_archive_folder: str = "Hartman Scholar Reports/Daily"
    manager_report_recipient_email: str = ""
    tavily_api_key: str = ""
    source_web_search_max_results: int = 5
    source_web_search_depth: str = "advanced"

    # ── Bot / CEA ──
    bot_app_id: str = ""
    bot_app_password: str = ""
    public_app_base_url: str = ""

    # ── Pipeline settings ──
    fast_path_threshold_ratio: float = 0.6
    fast_path_max_input_tokens: int = 4000
    fast_path_max_output_tokens: int = 12000
    max_tokens_per_summary: int = 1200
    stage0_summary_temperature: float = 0.2
    stage0_summary_retry_limit: int = 2
    stage0_max_concurrency: int = 1
    stage0_strong_fallback_min_tokens: int = 5000
    stage1_plan_max_tokens: int = 6144
    stage1_plan_temperature: float = 0.1
    stage1_plan_retry_limit: int = 2
    stage1_registry_key_claim_limit: int = 4
    stage1_registry_section_limit: int = 6
    stage1_registry_argument_chars: int = 600
    stage1_external_context_max_chars: int = 3000
    section_generation_temperature: float = 0.3
    section_generation_retry_limit: int = 3
    section_generation_max_tokens: int = 4096
    max_parallel_section_generations: int = 3
    stage2_opus_inter_section_delay_seconds: float = 10.0
    stage2_plan_section_window: int = 1
    stage2_external_context_max_chars: int = 3000
    abstract_excerpt_chars_per_section: int = 900
    abstract_max_sections_in_context: int = 6
    use_generation_workflow: bool = True
    workflow_checkpointing_enabled: bool = False
    max_sections: int = 10
    target_footnote_density: int = 40
    async_docx_email_enabled: bool = True
    delegated_docx_email_enabled: bool = False
    delivery_worker_enabled: bool = True
    delivery_worker_poll_seconds: float = 5.0
    delivery_job_lease_seconds: int = 14400
    delivery_email_attachment_max_bytes: int = 3000000
    interaction_audit_enabled: bool = True
    interaction_audit_ttl_seconds: int = 7776000
    manager_reports_ttl_seconds: int = 31536000
    manager_report_enabled: bool = False
    manager_report_send_hour_utc: int = 5
    manager_report_poll_seconds: float = 300.0
    manager_report_max_digest_items: int = 10
    scholar_reports_ttl_seconds: int = 31536000
    scholar_report_enabled: bool = False
    scholar_report_send_hour_utc: int = 6
    scholar_report_poll_seconds: float = 300.0
    scholar_report_backfill_lookback_weeks: int = 4
    scholar_report_archive_user_id: str = ""
    scholar_report_archive_folder: str = "Hartman Scholar Reports/Weekly"
    scholar_report_recipient_email: str = ""
    scholar_report_llm_model: str = "claude-opus-4-6"
    scholar_report_llm_max_interactions: int = 10
    scholar_report_admin_token: str = ""
    llm_retry_max_attempts: int = 3
    llm_retry_base_delay_seconds: float = 1.0
    llm_retry_max_delay_seconds: float = 8.0
    llm_retry_budget_seconds: float = 20.0
    conversation_llm_retry_max_attempts: int = 1
    conversation_llm_retry_budget_seconds: float = 6.0
    intent_classifier_min_confidence: float = 0.55

    # ── Conversational workflow (agentic mode) ──
    workflow_mode: str = "agentic"  # "agentic" | "legacy"
    reflection_loop_enabled: bool = True
    reflection_turn_interval: int = 5
    workflow_history_max_messages: int = 30
    workflow_streaming_replies: bool = False

    # ── Logging / observability ──
    log_level: str = "INFO"
    log_json: bool = False
    log_user_content_max_chars: int = 4000
    log_attachment_payload_max_chars: int = 6000

    @property
    def resolved_foundry_resource_name(self) -> str:
        """Resolve the Foundry resource name from either a direct name or project endpoint."""
        if self.foundry_resource_name:
            return self.foundry_resource_name
        if not self.foundry_project_endpoint:
            return ""

        host = urlparse(self.foundry_project_endpoint).hostname or ""
        if host.endswith(".services.ai.azure.com"):
            return host.split(".")[0]
        return ""

    @property
    def has_foundry_config(self) -> bool:
        """Whether enough config is present to target Azure Foundry."""
        return bool(self.resolved_foundry_resource_name or self.foundry_project_endpoint)

    @property
    def foundry_base_url(self) -> str:
        resource = self.resolved_foundry_resource_name
        if not resource:
            return ""
        return f"https://{resource}.services.ai.azure.com/anthropic/v1"

    def model_for_stage(self, stage: str) -> str:
        """Resolve the configured model for a given stage."""
        overrides = {
            "stage0": self.stage0_claude_model,
            "stage1": self.stage1_claude_model,
            "stage2": self.stage2_claude_model,
            "fast_path": self.fast_path_claude_model,
            "abstract": self.abstract_claude_model,
            "intent": self.intent_claude_model or self.stage0_claude_model,
            "conversation": self.conversation_claude_model,
            "repair": self.repair_claude_model,
        }
        return overrides.get(stage, "") or self.claude_model

    @property
    def is_delegated_graph_mode(self) -> bool:
        """Whether Graph access should use per-user delegated tokens."""
        return self.graph_auth_mode.strip().lower() == "delegated"

    @property
    def graph_site_id_list(self) -> list[str]:
        """Configured SharePoint site IDs, accepting ';' or ',' separators."""
        raw = self.graph_site_ids.replace(",", ";")
        return [value.strip() for value in raw.split(";") if value.strip()]

    @property
    def graph_delegated_scope_set(self) -> set[str]:
        """Normalized delegated Graph scopes configured for the bot OAuth connection."""
        return {scope.strip().lower() for scope in self.graph_delegated_scopes.split() if scope.strip()}

    @property
    def doc_delivery_enabled(self) -> bool:
        """Whether DOCX delivery is enabled for the active Graph auth mode."""
        if not self.async_docx_email_enabled:
            return False
        if not self.is_delegated_graph_mode:
            return True
        return self.delegated_docx_email_enabled

    @property
    def document_translation_enabled(self) -> bool:
        """Whether Microsoft document translation is configured."""
        return bool(self.document_translation_endpoint.strip() and self.document_translation_key.strip())

    @property
    def document_translation_batch_enabled(self) -> bool:
        """Whether batch document translation can stage files in Blob Storage."""
        return self.document_translation_enabled and bool(
            self.document_translation_storage_connection_string.strip()
            or self.document_translation_storage_account_url.strip()
        )

    @property
    def manager_reports_delivery_enabled(self) -> bool:
        """Manager report delivery depends on app-only Graph mail and drive access."""
        return self.manager_report_enabled and not self.is_delegated_graph_mode

    @property
    def scholar_reports_delivery_enabled(self) -> bool:
        """Scholar report delivery depends on app-only Graph mail and drive access."""
        return self.scholar_report_enabled and not self.is_delegated_graph_mode


# Singleton instance
settings = Settings()
