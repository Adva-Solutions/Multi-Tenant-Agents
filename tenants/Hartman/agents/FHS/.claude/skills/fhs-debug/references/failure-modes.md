# FHS failure-modes decision table

Match the symptom in column 1 to the likely layer in column 2. Run the
recipes in column 3 in order; stop as soon as one of them shows the failure.

| Symptom | Likely layer | Recipes to run (from log-recipes.md) |
|---------|--------------|--------------------------------------|
| Bot doesn't respond at all to new messages | Container app down / scaled to zero / image broken | L1 (image tag), L2 (replica status), L3 (recent logs), L4 (last error) |
| Bot returns "I couldn't find anything" for known-good queries | Azure AI Search degraded OR embeddings auth | L3 (recent logs grep `hybrid_search_complete`), L7 (Search index health), L8 (embeddings health) |
| Bot returns text but no citations / "Sources rendering badly" | `_format_response` regression OR LLM omitted markers | L3 (recent logs grep `rag_response_generated`), L9 (fetch latest assistant turn for affected conversation) |
| Bot remembers the wrong context across messages | Conversation history mismatched OR Cosmos `fhs-conversations` write failed | L3 (grep `conversation_save_failed`), L5 (Cosmos env vars), L9 (conversation history dump) |
| `input_tokens` on second turn ≈ first turn (memory not loading) | Cosmos read failing silently OR new `conversation_id` per turn | L9 (conversation history), L5 (Cosmos env vars), L10 (Graph token resolves user_id correctly) |
| Daily report shows zero events for last 24 h | Bot not receiving traffic OR audit-log write broken OR replica down | L2 (replica status), L3 (recent logs), L11 (Cosmos `fhs-audit-log` direct count) |
| Slow responses (`duration_ms > 25 s`) widespread | Cosmos memory load slow OR Voxtral cold start (ingest only) OR Foundry slow | L3 (grep `llm_response` `input_tokens`), L12 (Foundry latency probe), L13 (Search latency probe) |
| Single-user slow response | Their conversation has unbounded history | L9 (conversation history dump — check turn count and total chars) |
| Negative feedback complaining about facts | Likely RAG retrieval gap or prompt regression — run `fhs-daily-ops` to surface, then debug per-query | L9 (the failing conversation), L7 (Search hits for the user query) |
| Welcome card never appears | Bot Framework activity routing OR manifest error | L3 (grep `welcome` events), check [appPackage/manifest.json](../../../appPackage/manifest.json) is the version you uploaded |
| Bot sends responses but Teams shows "Couldn't reach app" | Container app health probe failing OR ingress mis-configured | L1, L2, L14 (ingress test) |
| Conversation throws on Hebrew/RTL or smart-quote characters | Encoding bug in stdout (rare prod issue, common when running scripts locally) | L9 (run with `python -X utf8`) |

## Layer ownership reference

| Layer | Owner | Where to look |
|-------|-------|---------------|
| Container app | Azure / `hartman-fhs` in `rg-agents-payg` | `az containerapp ...` |
| Vector index | Azure AI Search `fhs-podcast-index` | Search service in Azure portal, or `infrastructure/scripts/create_search_index.py` for schema |
| Embeddings | Azure OpenAI `text-embedding-3-large` | Direct HTTP, no SDK; auth via env var |
| LLM (RAG generation) | Microsoft Foundry, Claude Sonnet 4.6 | Direct HTTP; check Foundry status page |
| Audio transcription | Voxtral Mini (Mistral) | Ingest pipeline only — never on the live request path |
| Manifest store | Cosmos DB `fhs-episodes` (db `hartman-rag`) | [src/ingestion/manifest.py](../../../src/ingestion/manifest.py) |
| Conversation memory | Cosmos DB `fhs-conversations` | [src/agent/bot.py](../../../src/agent/bot.py) `_save_conversation` |
| Audit log | Cosmos DB `fhs-audit-log` | [src/mcp_server.py](../../../src/mcp_server.py) `query_audit_log` |
| Audio cache | SharePoint document library `Episodes` | Graph SDK calls in ingestion pipeline |
| User name resolution | Microsoft Graph `User.Read.All` (per-tenant) | [src/common/graph_client.py](../../../src/common/graph_client.py) `lookup_user_display_name` |
