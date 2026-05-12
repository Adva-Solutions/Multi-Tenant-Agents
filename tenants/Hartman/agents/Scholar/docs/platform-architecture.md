# Platform Architecture — Azure Foundation + Flexible LLM Layer

## Current Runtime Note

For the current deployed Azure Container Apps + Foundry-backed Claude setup, verification flow, and known runtime issues, see `docs/foundry-runbook.md`.

## Overview

The system lives inside the Microsoft/Azure ecosystem. SharePoint is the document source, Azure provides the compute and orchestration, and the LLM layer abstracts over multiple providers so the model can be swapped without touching pipeline logic.

```
┌─────────────────────────────────────────────────────────────┐
│  Microsoft 365 Copilot Chat                                 │
│                                                             │
│  Scholar: /draft.docx /ref.pdf "Write a Reshit article..."  │
│           ─── or ───                                        │
│           "Use my Research folder to write about X"          │
│                        │                                    │
│                        ▼                                    │
│  ┌──────────────────────────────────────────────────────┐   │
│  │  Reshit Co-Pilot Plugin                              │   │
│  │  (Azure Function, triggered by Copilot)              │   │
│  │                                                      │   │
│  │  ┌────────────────────────────────────────────────┐  │   │
│  │  │  Document Resolution                           │  │   │
│  │  │  • / and + attachments → fetch via contentUrl  │  │   │
│  │  │  • Folder names → Graph API search + fetch     │  │   │
│  │  │  • Both at once → merge + deduplicate          │  │   │
│  │  └────────────────────────────────────────────────┘  │   │
│  │                         │                            │   │
│  │                         ▼                            │   │
│  │  ┌────────────────────────────────────────────────┐  │   │
│  │  │  LLM Abstraction Layer                         │  │   │
│  │  │                                                │  │   │
│  │  │  ┌────────────┐ ┌─────────────┐               │  │   │
│  │  │  │Azure OpenAI│ │Anthropic API│               │  │   │
│  │  │  │(GPT-4o)    │ │(Claude)     │               │  │   │
│  │  │  └────────────┘ └─────────────┘               │  │   │
│  │  │  ┌────────────────────────────┐               │  │   │
│  │  │  │Azure AI Model Catalog     │               │  │   │
│  │  │  │(Claude-on-Azure, etc.)    │               │  │   │
│  │  │  └────────────────────────────┘               │  │   │
│  │  └────────────────────────────────────────────────┘  │   │
│  │                         │                            │   │
│  │                         ▼                            │   │
│  │  Output → Copilot chat (inline)                      │   │
│  │         → SharePoint (save .docx)                    │   │
│  └──────────────────────────────────────────────────────┘   │
│                                                             │
│  Auth: Scholar's Entra ID → delegated Graph API access      │
│  No per-scholar config. SharePoint permissions = access.    │
└─────────────────────────────────────────────────────────────┘
```

---

## 1. Azure Services Map

| Component | Azure Service | Why |
|-----------|--------------|-----|
| Pipeline orchestrator | **Azure Functions** (Python/Node) or **Azure Logic Apps** | Serverless, scales to zero, native SharePoint connectors |
| Document storage (temp) | **Azure Blob Storage** | Staging area for extracted text between pipeline stages |
| SharePoint access | **Microsoft Graph API** | Native auth via Azure AD / Entra ID, read files from any SharePoint site |
| LLM calls (Azure-hosted) | **Azure OpenAI Service** | GPT-4o, GPT-4-turbo — deployed in your Azure tenant |
| LLM calls (Anthropic) | **Anthropic API** (direct) or **Azure AI Model Catalog** | Claude models — either via Anthropic's API or via Azure AI Studio serverless endpoints |
| Text extraction | **Azure AI Document Intelligence** (optional) or **in-code** (pdfplumber/python-docx) | PDF/DOCX extraction. Document Intelligence is overkill for clean academic PDFs; in-code extraction is simpler |
| OCR fallback | **Azure AI Document Intelligence** or **pytesseract** | For scanned PDFs only |
| Secrets | **Azure Key Vault** | API keys for Anthropic, Azure OpenAI endpoints |
| Logging / monitoring | **Application Insights** | Track pipeline runs, token usage, latency per stage |

---

## 2. LLM Abstraction Layer

### Design Principle
The pipeline code never calls a specific LLM API directly. It calls the abstraction layer, which routes to the configured provider. Switching models = changing config, not code.

### Interface

```python
# The only interface the pipeline sees
class LLMProvider:
    """Abstract LLM provider — all pipeline code calls this."""

    async def complete(
        self,
        system_prompt: str,
        user_message: str,
        response_format: str = "json",   # "json" or "text"
        max_tokens: int = 4096,
        temperature: float = 0.3
    ) -> dict | str:
        """Send a completion request. Returns parsed JSON or raw text."""
        ...

    @property
    def context_limit(self) -> int:
        """Max input tokens for this provider."""
        ...

    @property
    def name(self) -> str:
        """Provider identifier for logging."""
        ...
```

### Implementations

```python
class AzureOpenAIProvider(LLMProvider):
    """Azure OpenAI (GPT-4o, GPT-4-turbo)"""

    def __init__(self, config):
        self.endpoint = config["azure_openai_endpoint"]       # https://<resource>.openai.azure.com
        self.deployment = config["azure_openai_deployment"]    # e.g., "gpt-4o"
        self.api_version = config["azure_openai_api_version"]  # e.g., "2024-10-21"
        self.api_key = config["azure_openai_api_key"]          # from Key Vault
        self._context_limit = config.get("context_limit", 128000)

    async def complete(self, system_prompt, user_message, response_format="json", **kwargs):
        # Uses: openai.AzureOpenAI client
        # Endpoint: POST {endpoint}/openai/deployments/{deployment}/chat/completions?api-version={version}
        # For JSON mode: response_format={"type": "json_object"}
        ...

    @property
    def context_limit(self):
        return self._context_limit


class AnthropicProvider(LLMProvider):
    """Anthropic API (Claude)"""

    def __init__(self, config):
        self.api_key = config["anthropic_api_key"]             # from Key Vault
        self.model = config.get("anthropic_model", "claude-sonnet-4-20250514")
        self._context_limit = config.get("context_limit", 200000)

    async def complete(self, system_prompt, user_message, response_format="json", **kwargs):
        # Uses: anthropic.Anthropic client
        # Endpoint: POST https://api.anthropic.com/v1/messages
        # For JSON: instruct in system prompt + parse response
        ...

    @property
    def context_limit(self):
        return self._context_limit


class AzureAICatalogProvider(LLMProvider):
    """Azure AI Model Catalog — for Claude-on-Azure, Llama, Mistral, etc."""

    def __init__(self, config):
        self.endpoint = config["azure_ai_endpoint"]            # serverless endpoint from AI Studio
        self.api_key = config["azure_ai_api_key"]
        self.model = config["azure_ai_model"]
        self._context_limit = config.get("context_limit", 200000)

    async def complete(self, system_prompt, user_message, response_format="json", **kwargs):
        # Uses: azure-ai-inference SDK
        # Endpoint: model-specific serverless endpoint
        ...

    @property
    def context_limit(self):
        return self._context_limit
```

### Provider Factory

```python
def create_provider(config: dict) -> LLMProvider:
    """Create the right provider based on config."""
    provider_type = config["llm_provider"]

    if provider_type == "azure_openai":
        return AzureOpenAIProvider(config)
    elif provider_type == "anthropic":
        return AnthropicProvider(config)
    elif provider_type == "azure_ai_catalog":
        return AzureAICatalogProvider(config)
    else:
        raise ValueError(f"Unknown provider: {provider_type}")
```

### Configuration

```yaml
# Option A: Azure OpenAI (GPT-4o)
llm_provider: "azure_openai"
azure_openai_endpoint: "https://myresource.openai.azure.com"
azure_openai_deployment: "gpt-4o"
azure_openai_api_version: "2024-10-21"
context_limit: 128000

# Option B: Anthropic API (Claude) — direct
llm_provider: "anthropic"
anthropic_model: "claude-sonnet-4-20250514"
context_limit: 200000

# Option C: Claude via Azure AI Model Catalog
llm_provider: "azure_ai_catalog"
azure_ai_endpoint: "https://Claude-sonnet-xxxxx.eastus.models.ai.azure.com"
azure_ai_model: "claude-sonnet-4-20250514"
context_limit: 200000

# Pipeline config (same regardless of provider)
fast_path_threshold_ratio: 0.6
max_tokens_per_summary: 800
max_sections: 10
```

### Why This Design

1. **Pipeline code is provider-agnostic.** The orchestrator calls `provider.complete()` and `provider.context_limit` — nothing else. It doesn't know or care which model is behind the call.

2. **The fast path threshold auto-adjusts.** When using GPT-4o (128K context), the threshold is lower, so the staged path kicks in more often. When using Claude (200K), more fits in a single call. The pipeline math handles this automatically because it reads `provider.context_limit`.

3. **You can mix providers per stage.** Nothing stops you from using a cheaper/faster model for Stage 0 (summarization) and a stronger model for Stage 2 (generation). The config could support per-stage provider selection:

```yaml
providers:
  stage0_summarize: "azure_openai"     # GPT-4o-mini — cheap, fast, good enough for summaries
  stage1_plan: "anthropic"             # Claude — strong at structured planning
  stage2_generate: "anthropic"         # Claude — strong Hebrew, long context
  stage2_abstract: "azure_openai"      # GPT-4o — English abstract, doesn't need huge context
```

---

## 3. SharePoint Integration — Copilot Chat Plugin

### How It Works

The agent runs as a **Copilot plugin** (declarative agent or API plugin). The scholar interacts via natural language in Microsoft 365 Copilot chat. Documents come in through native Copilot attachment (`/` or `+`), folder references in the prompt, or both at once. The scholar's identity and permissions come from their existing Microsoft login — zero per-scholar configuration.

### Authentication — Delegated Only

The agent acts on behalf of the signed-in scholar. Copilot provides an OAuth token scoped to their identity. No per-scholar config, no admin setup per user.

- Scholar's Entra ID identity determines what they can access
- SharePoint permissions are enforced by SharePoint, not by the agent
- A scholar in Philosophy can't accidentally pull Law department documents

Required Graph API permissions (delegated):
- `Files.Read.All` — read files the scholar has access to
- `Sites.Read.All` — resolve SharePoint site/folder paths
- `Mail.Send` — send the generated DOCX to the signed-in scholar when delegated email delivery is enabled

### Document Input — Three Native Copilot Methods

Scholars provide documents however feels natural. The agent merges all methods seamlessly, including within the same message:

```
Method 1: Attach files in chat (/ or +)
┌──────────────────────────────────────────────────────┐
│  Scholar types / or clicks + in Copilot chat →       │
│  picks files from OneDrive / SharePoint →            │
│  files arrive as attachments in the message.         │
│                                                      │
│  "Here are my sources /research_draft.docx           │
│   /taylor_secular_age.pdf /gans_2016.pdf             │
│   Write a Reshit article about Kiddush HaShem"       │
│                                                      │
│  Agent receives: file references as message           │
│  attachments — content fetched via contentUrl         │
│  using the scholar's delegated token.                │
└──────────────────────────────────────────────────────┘

Method 2: Reference a SharePoint folder by name
┌──────────────────────────────────────────────────────┐
│  Scholar: "Use the files in my Hartman Research       │
│           folder to write a Reshit article about X"   │
│                                                      │
│  Agent: resolves folder via Graph API search →        │
│         fetches all .docx/.pdf files inside           │
└──────────────────────────────────────────────────────┘

Method 3: Mix both
┌──────────────────────────────────────────────────────┐
│  Scholar: "Use my Research folder, and also this      │
│           /extra_reference.pdf I just found"          │
│                                                      │
│  Agent: fetches folder contents via Graph API         │
│         + picks up the attached file                  │
│         → merges into one deduplicated document set   │
└──────────────────────────────────────────────────────┘
```

### Document Resolution

```python
async def resolve_documents(
    user_message: str,
    user_token: str,
    attachments: list[dict] | None = None    # From Copilot message context
) -> list[dict]:
    """
    Merge documents from all input methods into a single list.
    
    - attachments: provided natively by Copilot when scholar uses / or +.
      Each has: name, contentType, contentUrl (Graph API driveItem URL).
    - folder references: extracted from natural language, resolved via Graph.
    - Both can appear in the same message — results are merged and deduplicated.
    """
    documents = []

    # ── Method 1: Native Copilot attachments (/ or +) ──────────
    # Copilot passes these as part of the message payload.
    # contentUrl points to Graph API — fetch with the scholar's token.
    if attachments:
        for att in attachments:
            if att["name"].endswith(('.docx', '.pdf')):
                content = await fetch_attachment_content(att, user_token)
                documents.append({
                    "filename": att["name"],
                    "file_type": att["name"].rsplit('.', 1)[-1],
                    "content_bytes": content,
                    "input_method": "attachment",
                })

    # ── Method 2: Folder reference in natural language ─────────
    if folder_reference := extract_folder_reference(user_message):
        client = GraphServiceClient(delegated_credentials(user_token))
        site_id, folder_path = await search_for_folder(client, folder_reference)
        folder_docs = await fetch_folder_contents(client, site_id, folder_path)
        for doc in folder_docs:
            doc["input_method"] = "sharepoint_folder"
        documents.extend(folder_docs)

    # ── Method 3: Specific file names mentioned in message ─────
    if file_names := extract_file_names(user_message):
        client = GraphServiceClient(delegated_credentials(user_token))
        named_docs = await search_files_by_name(client, file_names)
        for doc in named_docs:
            doc["input_method"] = "sharepoint_search"
        documents.extend(named_docs)

    # ── Deduplicate (same file attached AND in a referenced folder) ──
    documents = deduplicate_by_filename(documents)

    if not documents:
        raise NeedsDocumentSelection(
            "I don't see any documents yet. You can:\n"
            "• Attach files with / or +\n"
            "• Tell me which SharePoint folder to use\n"
            "• Or both!"
        )

    return documents


async def fetch_attachment_content(attachment: dict, user_token: str) -> bytes:
    """
    Retrieve binary content of a Copilot chat attachment.
    
    Attachments from SharePoint/OneDrive include a contentUrl
    pointing to Graph API — fetch with the scholar's token.
    """
    async with httpx.AsyncClient() as http:
        resp = await http.get(
            attachment["contentUrl"],
            headers={"Authorization": f"Bearer {user_token}"}
        )
        return resp.content


async def fetch_folder_contents(client, site_id: str, folder_path: str) -> list[dict]:
    """Fetch all .docx and .pdf files from a SharePoint folder."""
    items = await client.sites.by_site_id(site_id) \
        .drive.root.item_with_path(folder_path) \
        .children.get()

    documents = []
    for item in items.value:
        if item.name.endswith(('.docx', '.pdf')):
            content = await client.sites.by_site_id(site_id) \
                .drive.items.by_drive_item_id(item.id) \
                .content.get()
            documents.append({
                "filename": item.name,
                "file_type": item.name.split('.')[-1],
                "content_bytes": content,
                "sharepoint_item_id": item.id,
                "size_bytes": item.size
            })
    return documents
```

### Conversational Flow — Multi-Turn with Incremental Attachments

The agent supports natural back-and-forth. Scholars can add more documents in later turns:

```
Turn 1 — Scholar provides prompt + docs via /
    Scholar: /draft.docx /taylor.pdf /gans.pdf
             "Generate a Reshit article about Kiddush HaShem using these"
    Agent:   Ingests 3 files → runs Stage 0 → presents summary:
             "I have 3 files: 1 draft (source) and 2 references.
              Here's my proposed outline: [plan].
              Should I proceed?"

Turn 2 — Scholar adjusts + adds a file
    Scholar: /lubin_2011.pdf
             "Yes, but make it a researchers' desk piece. Also use this."
    Agent:   Ingests the new attachment → merges into registry →
             adjusts plan → generates

Turn 3 — Scholar requests revisions
    Scholar: "The introduction is too long. Shorten it and add a footnote
             about Leibowitz"
    Agent:   Regenerates just the introduction section

Turn 4 — Scholar approves
    Scholar: "Looks good. Save it to my Outputs folder"
    Agent:   Formats as .docx → saves to SharePoint via Graph API
```

This means the pipeline must support:
- **Incremental document addition** — new / or + attachments in later turns get merged into the existing registry
- **Partial execution** — run Stage 0, pause for scholar confirmation, then run Stage 1+2
- **Plan editing** — scholar can modify the plan between Stage 1 and Stage 2
- **Section regeneration** — redo a single section without restarting everything
- **State across turns** — document registry, plan, and generated sections persist in the Copilot conversation state (or Azure Blob keyed by conversation ID)

### Saving Output Back to SharePoint

```python
async def save_output(user_token: str, folder_path: str, filename: str, content: bytes):
    client = GraphServiceClient(delegated_credentials(user_token))
    site_id = await resolve_user_default_site(client)
    await client.sites.by_site_id(site_id) \
        .drive.root.item_with_path(f"{folder_path}/{filename}") \
        .content.put(content)
```

The agent can save to:
- The same folder the source docs came from (default)
- A subfolder like `/Outputs/`
- A scholar-specified location ("save it to my Drafts folder")

---

## 4. Token Counting

Different models tokenize Hebrew differently. The abstraction layer should include a token counter per provider:

```python
class LLMProvider:
    def count_tokens(self, text: str) -> int:
        """Estimate token count for this provider's model."""
        ...

class AzureOpenAIProvider(LLMProvider):
    def count_tokens(self, text: str) -> int:
        # Use tiktoken with the model's encoding
        import tiktoken
        enc = tiktoken.encoding_for_model("gpt-4o")
        return len(enc.encode(text))

class AnthropicProvider(LLMProvider):
    def count_tokens(self, text: str) -> int:
        # Use Anthropic's token counting API or approximate
        # Approximation: ~2 chars per token for Hebrew, ~4 for English
        # For production: use anthropic.count_tokens()
        return len(text) // 2  # conservative for Hebrew-heavy content
```

This matters because the fast-path/staged-path decision depends on accurate token counts, and Hebrew tokenizes very differently across models.

---

## 5. Deployment Options

### Option A: Azure Functions (recommended for v1)
- Single Python Function App with HTTP trigger
- Triggered by Copilot or a simple web UI
- Scales to zero when idle
- Cold start: ~2-5 seconds

### Option B: Azure Container Apps
- For more complex setups or when you need persistent state
- Better for long-running pipelines (articles with many stages)
- Can run background jobs

### Option C: Azure Logic Apps
- No-code orchestration with built-in SharePoint connector
- Call Azure Functions or HTTP endpoints for each pipeline stage
- Good for non-developers to modify the flow
- Less flexible for complex logic

### Recommended: Start with Azure Functions, move to Container Apps if needed.

---

## 6. Secrets & Keys

Store in Azure Key Vault:

| Secret | Description |
|--------|-------------|
| `anthropic-api-key` | Anthropic API key (if using direct Anthropic) |
| `azure-openai-api-key` | Azure OpenAI key (if not using managed identity) |
| `azure-ai-catalog-key` | Azure AI Model Catalog key (if using Claude-on-Azure) |

For Azure OpenAI specifically, prefer **Managed Identity** over API keys — the Azure Function authenticates to Azure OpenAI via Entra ID without storing any key.
