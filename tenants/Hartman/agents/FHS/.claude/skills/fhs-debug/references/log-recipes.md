# FHS log + diagnostic recipes

Each recipe has an ID matching the failure-modes table. Run them as-is.
PowerShell-friendly. Read-only unless explicitly noted as mutating.

## L1 — Confirm deployed image tag

```bash
az containerapp show \
  --name hartman-fhs \
  --resource-group rg-agents-payg \
  --query "properties.template.containers[0].image" \
  --output tsv
```

Expected output: `acragentspayg.azurecr.io/hartman-fhs:vN`. Bump suspicion
that the user is on stale info if `N` is much higher than they think.

## L2 — Check replica status

```bash
az containerapp replica list \
  --name hartman-fhs \
  --resource-group rg-agents-payg \
  --output table
```

If empty: app is scaled to zero (cold start expected on next request) or
revision is unhealthy. Follow with L3.

## L3 — Recent container logs

```bash
az containerapp logs show \
  --name hartman-fhs \
  --resource-group rg-agents-payg \
  --tail 300 \
  --format text
```

Grep targets (case-sensitive):

- `bot_message_received` — incoming request
- `hybrid_search_complete` — Azure AI Search returned results (count in payload)
- `llm_response` — Foundry/Claude returned (token counts in payload)
- `rag_response_generated` — full pipeline complete
- `conversation_save_failed` — Cosmos write failed
- `error` — generic error event
- `Traceback` — Python stack trace

## L4 — Last error from container

```bash
az containerapp logs show \
  --name hartman-fhs \
  --resource-group rg-agents-payg \
  --tail 1000 \
  --format text \
  | Select-String -Pattern "ERROR|Traceback|Exception" -Context 0,5 \
  | Select-Object -Last 30
```

## L5 — Cosmos env-var sanity (truthiness only)

```bash
az containerapp show \
  --name hartman-fhs \
  --resource-group rg-agents-payg \
  --query "properties.template.containers[0].env[?name=='COSMOS_ENDPOINT' || name=='COSMOS_KEY'].name" \
  --output tsv
```

Expected output: both names listed. If `COSMOS_KEY` is missing → most
common cause of `conversation_save_failed`.

## L7 — Azure AI Search index health

```bash
python -X utf8 - <<'PY'
import os
from dotenv import load_dotenv
load_dotenv()
from src.common.azure_clients import get_search_client
import asyncio

async def main():
    client = get_search_client()
    results = await client.search(
        search_text="*",
        top=1,
        include_total_count=True,
    )
    print("Total docs:", await results.get_count())

asyncio.run(main())
PY
```

If total docs is 0 → index is empty (re-ingest needed).
If error → service is down or auth is broken.

## L8 — Embeddings health

```bash
python -X utf8 - <<'PY'
import os, httpx
from dotenv import load_dotenv
load_dotenv()
endpoint = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
key = os.environ["AZURE_OPENAI_API_KEY"]
deploy = os.environ["AZURE_OPENAI_EMBEDDING_DEPLOYMENT"]
url = f"{endpoint}/openai/deployments/{deploy}/embeddings?api-version=2024-06-01"
r = httpx.post(url, headers={"api-key": key}, json={"input": "test"}, timeout=30)
print(r.status_code, len(r.json().get("data", [{}])[0].get("embedding", [])))
PY
```

Expected: `200 3072`.

## L9 — Fetch a specific conversation

```bash
python -X utf8 scripts/daily_audit_report.py \
  --conversation-id "<conversation_id>" \
  --output-dir reports
```

Read the resulting JSON's `focus.latest_conversation.messages` array.

## L10 — Verify Graph token + user-name resolution

```bash
python -X utf8 - <<'PY'
import asyncio
from dotenv import load_dotenv
load_dotenv()
from src.common.graph_client import get_graph_token, lookup_user_display_name

async def main():
    tok = await get_graph_token(tenant_id="<tenant-id-here>")
    print("token len:", len(tok or ""))
    name = await lookup_user_display_name("<user-id-here>", tenant_id="<tenant-id-here>")
    print("name:", name)

asyncio.run(main())
PY
```

If token is empty → app registration / cert / secret problem.
If name is empty but token works → missing `User.Read.All` consent in that tenant.

## L11 — Cosmos `fhs-audit-log` direct count for last 24 h

```bash
python -X utf8 - <<'PY'
import asyncio, datetime as dt
from dotenv import load_dotenv
load_dotenv()
from src.mcp_server import query_audit_log

async def main():
    items = await query_audit_log(days_back=1, limit=500)
    print("event count last 24h:", len(items))

asyncio.run(main())
PY
```

If 0 → confirms "no audit events" symptom; combine with L2/L3 to determine
whether the bot is receiving traffic.

## L12 — Foundry latency probe

```bash
python -X utf8 - <<'PY'
import asyncio, time
from dotenv import load_dotenv
load_dotenv()
from src.retrieval.response_generator import generate_response

async def main():
    t0 = time.time()
    result = await generate_response("test ping", conversation_history=[])
    print("ok:", bool(result.answer), "ms:", int((time.time() - t0) * 1000))

asyncio.run(main())
PY
```

Expected: < 8000 ms for a trivial query. > 20000 ms = Foundry slow.

## L13 — Search latency probe

```bash
python -X utf8 - <<'PY'
import asyncio, time
from dotenv import load_dotenv
load_dotenv()
from src.retrieval.hybrid_search import hybrid_search

async def main():
    t0 = time.time()
    results = await hybrid_search("democracy", top_k=5)
    print("hits:", len(results), "ms:", int((time.time() - t0) * 1000))

asyncio.run(main())
PY
```

Expected: < 1500 ms for a typical query.

## L14 — Container app ingress test

```bash
$fqdn = az containerapp show --name hartman-fhs --resource-group rg-agents-payg --query properties.configuration.ingress.fqdn -o tsv
curl -i "https://$fqdn/healthz"
```

Expected: HTTP 200. Anything else → ingress / health probe / startup
failure.
