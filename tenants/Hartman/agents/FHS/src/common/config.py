"""Environment configuration loaded via pydantic-settings."""

from dotenv import load_dotenv
load_dotenv(override=True)

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings — all loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # GCS (source media)
    gcs_bucket_name: str = "hartman-rag-sources"
    gcs_video_prefix: str = "video-sources/"

    # Azure AI Search
    azure_search_endpoint: str = ""
    azure_search_index_name: str = "fhs-podcast-index"
    azure_search_admin_key: str = ""

    # Azure OpenAI (embeddings only)
    azure_openai_endpoint: str = ""
    azure_openai_embedding_deployment: str = "text-embedding-3-large"

    # Claude via Microsoft Foundry
    foundry_resource_name: str = ""
    claude_sonnet_model: str = "claude-sonnet-4-6"
    claude_haiku_model: str = "claude-haiku-4-5-20251001"

    # Azure AI Speech (ingestion only)
    speech_endpoint: str = ""
    speech_region: str = ""

    # Azure Cosmos DB (ingestion only)
    cosmos_endpoint: str = ""
    cosmos_database: str = "hartman-rag"
    cosmos_key: str = ""
    cosmos_manifest_container: str = "fhs-episodes"
    cosmos_conversations_container: str = "fhs-conversations"

    # Azure Blob Storage (ingestion only)
    storage_account_url: str = ""
    storage_raw_container: str = "fhs-audio"

    # SharePoint (episode media storage)
    sharepoint_site_id: str = ""
    sharepoint_drive_id: str = ""
    sharepoint_folder: str = "Episodes"

    # Bot / CEA
    bot_app_id: str = ""
    bot_app_password: str = ""
    graph_tenant_id: str = ""

    @property
    def foundry_base_url(self) -> str:
        return f"https://{self.foundry_resource_name}.services.ai.azure.com/anthropic/v1"


# Singleton instance
settings = Settings()
