# Responsible AI Impact Assessment

**Application**: For Heaven's Sake Podcast Assistant
**Publisher**: Adva Solutions
**Date**: 2026-04-03
**Version**: 2.0.0

---

## 1. Application Overview

The For Heaven's Sake (FHS) Podcast Assistant is an AI-powered Custom Engine Agent for Microsoft 365 Copilot. It enables conversational search across all episodes of the "For Heaven's Sake" podcast by the Shalom Hartman Institute.

**Primary function**: Answer user questions about podcast content by retrieving relevant transcript excerpts and generating grounded responses with timestamped YouTube citations.

**Target audience**: Shalom Hartman Institute staff, researchers, educators, and podcast listeners.

---

## 2. AI Models and Their Roles

| Model | Provider | Role | Data Access |
|---|---|---|---|
| Claude Sonnet 4.6 | Anthropic (via direct API) | RAG response generation: synthesizes answers from transcript excerpts | Read-only access to retrieved transcript chunks |
| Claude Haiku 4.5 | Anthropic (via direct API) | Intent classification: routes greetings/thanks away from the RAG pipeline | User message text only (no transcript data) |
| text-embedding-3-large | Azure OpenAI | Generates vector embeddings for semantic search | Transcript chunk text (ingestion-time only) |

**No model has**:
- Access to user personal data, email, calendar, or files
- Ability to perform actions (create, update, delete) in any external system
- Access to the internet or real-time information beyond the indexed transcripts
- Training on user interactions (no user data is used for model training)

---

## 3. Data Sources and Endpoints

### 3.1 Internal Data Sources

| Source | Type | Purpose | Justification |
|---|---|---|---|
| Azure AI Search (`fhs-podcast-index`) | Vector + keyword index | Stores transcript chunks, including the plain-text `content` field and embeddings, for hybrid search | Core retrieval layer for RAG pipeline |
| Azure Cosmos DB (`fhs-conversations`) | Document store | Stores conversation history (max 10 turns) per session | Enables follow-up questions with context |
| Azure Cosmos DB (`fhs-episodes`) | Document store | Episode manifest: ingestion status, metadata, chunk counts, and speaker mapping | Ingestion tracking only; does not store transcript chunk text and is not accessed at query time |

### 3.2 External API Endpoints

| Endpoint | Purpose | Data Sent | Data Received |
|---|---|---|---|
| `api.anthropic.com/v1/messages` | LLM inference (Claude) | System prompt + transcript excerpts + user question | Generated text answer |
| Azure OpenAI embedding endpoint | Vector embeddings | Transcript chunk text (ingestion only) | 3072-dimensional float vectors |
| Azure Bot Framework connector | Reply delivery to Teams/Copilot | Bot response text + optional Adaptive Card | Delivery confirmation |
| `login.microsoftonline.com` | OAuth2 token acquisition | Client credentials (app ID + secret) | Bearer token |

### 3.3 Source Media (Ingestion Only)

| Source | Purpose | Notes |
|---|---|---|
| SharePoint folder `Episodes` | Stores uploaded `.m4a` audio files and yt-dlp `.info.json` metadata used during ingestion | Episode media cache; not queried at runtime |
| Google Cloud Storage (`gs://hartman-rag-sources/`) | MP4 source files for audio extraction | Read-only; batch processing; no user data |
| YouTube | Public episode URLs for citation deep links | URLs are constructed, not fetched at runtime |

---

## 4. Risk Assessment

### 4.1 Content Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Inaccurate answer about podcast content | Medium | Low | All answers grounded in transcript excerpts with citations; AI disclaimer on every response |
| Hallucinated episode or timestamp | Low | Medium | RAG system prompt instructs "use ONLY provided context"; citations link to verifiable YouTube timestamps |
| Offensive or harmful content surfaced from transcripts | Low | Low | Podcast content is from a respected academic institution; content is editorial, not user-generated |
| User attempts to elicit harmful content via prompt injection | Low | Low | Intent classifier filters non-search queries; system prompt constrains output to podcast content; no tool use or external actions |

### 4.2 Privacy Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| User queries stored indefinitely | N/A | N/A | Conversation history limited to 10 turns per session; stored in Cosmos DB with standard Azure encryption at rest |
| PII in transcripts | Very Low | Low | Transcripts contain only publicly available podcast content (published on YouTube); no private or personal data |
| User identity exposure | Very Low | Low | Bot receives only conversation ID and message text from Bot Framework; no access to user profile, email, or directory |

### 4.3 Security Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Unauthorized access to bot endpoint | Low | Medium | Bot Framework JWT validation on all incoming activities; HTTPS/TLS 1.2+ enforced |
| API key exposure | Low | High | All secrets stored as Azure Container Apps environment variables; never in code or logs |
| Prompt injection via user message | Low | Low | Agent has no tool-use or action capabilities; worst case is an off-topic text response |

---

## 5. Responsible AI Safeguards

### 5.1 AI Disclosure

Every substantive AI-generated response includes a visible disclaimer:

> *This response was generated by AI based on podcast transcripts and may not be fully accurate.*

The welcome message identifies the assistant as "an AI-powered search tool."

### 5.2 Groundedness

- The RAG system prompt explicitly instructs: "Base every answer strictly on the provided transcript excerpts. Do not use external knowledge."
- Every factual claim must include a `[chunk_id]` citation that maps to a specific transcript segment.
- If context is insufficient, the model is instructed to say so and suggest related topics.

### 5.3 User Feedback

- Every RAG response includes an Adaptive Card with thumbs-up / thumbs-down buttons.
- Feedback events are logged (`user_feedback_received`) for monitoring quality.

### 5.4 Error Handling

- Failed RAG queries return a graceful message: "I'm sorry, I encountered an error..."
- Intent classifier failures default to the full RAG pipeline (fail-open to search, not to error).
- Typing indicators and status messages keep users informed during processing.

### 5.5 Content Safety

- The agent has **no generative capabilities beyond answering podcast questions**. It cannot write arbitrary content, generate code, create images, or perform actions.
- The system prompt constrains the agent's persona to the podcast assistant role.
- The agent does not access user data, files, email, or any Microsoft Graph resources.

---

## 6. Monitoring and Incident Response

### 6.1 Logging

All key pipeline events are logged via structlog (JSON format):

- `bot_message_received` — incoming query
- `intent_classified` — Haiku classification result
- `hybrid_search_complete` — search result count
- `llm_response` — token usage metrics
- `rag_response_generated` — citation count
- `user_feedback_received` — positive/negative feedback
- `rag_query_failed` — pipeline errors

### 6.2 Availability

- Hosted on Azure Container Apps with automatic scaling
- Health endpoint (`/health`) for uptime monitoring
- Bot Framework token caching to reduce auth latency

### 6.3 Incident Response

- Log monitoring via `az containerapp logs show`
- Conversation history in Cosmos DB enables post-incident replay
- No destructive actions possible (read-only agent), limiting blast radius of any incident

---

## 7. Compliance Summary

| Requirement | Status |
|---|---|
| AI-generated content disclosure | Implemented (per-response disclaimer) |
| User feedback mechanism | Implemented (Adaptive Card thumbs up/down) |
| Citation of sources | Implemented (timestamped YouTube links) |
| Data minimization | Implemented (10-turn history cap, no PII collection) |
| HTTPS/TLS 1.2+ | Enforced on all endpoints |
| No harmful content generation | Enforced by system prompt + read-only design |
| Prompt injection resilience | No tool use, no actions, no external data access |
| Transparency about AI limitations | Disclosed in every response footer |
