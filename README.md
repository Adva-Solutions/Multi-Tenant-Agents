# Multi-Tenant Agents

Monorepo for Adva Solutions AI agents, organized by tenant. Each tenant owns one or more M365 Copilot Custom Engine Agents (CEAs). Shared infrastructure lives in `shared/` and is installed as a Python package by every agent.

## Repository layout

```
Multi-Tenant-Agents/
├── shared/                          # adva-shared Python package (common to all agents)
│   ├── src/adva_shared/
│   │   ├── logging.py               # structlog setup, bind_log_context, pipeline_audit
│   │   └── bot_framework/
│   │       └── adapter.py           # Bot Framework JWT validation
│   └── pyproject.toml
│
└── tenants/
    └── Hartman/                     # Shalom Hartman Institute
        └── agents/
            ├── Scholar/             # Reshit scholarly-article generation agent
            └── FHS/                 # "For Heaven's Sake" podcast RAG agent
```

## Tenants

### Hartman — Shalom Hartman Institute

| Agent | Description | Stack |
|-------|-------------|-------|
| [Scholar](tenants/Hartman/agents/Scholar/) | Generates peer-reviewed–style scholarly articles in the Reshit journal format | FastAPI · MAF multi-agent mesh · Azure Cosmos · Claude via Foundry |
| [FHS](tenants/Hartman/agents/FHS/) | Conversational search over the *For Heaven's Sake* podcast with timestamped YouTube citations | FastAPI · Azure AI Search · RAG · Claude Sonnet |

## Shared package

`shared/` is a pip-installable package (`adva-shared`) that both agents depend on.

| Module | Provides |
|--------|----------|
| `adva_shared.logging` | `setup_logging()`, `bind_log_context()`, `clear_log_context()`, `pipeline_audit()` |
| `adva_shared.bot_framework.adapter` | `validate_auth_header(auth_header, *, bot_app_id)` |

### Installing shared locally (dev)

```bash
# From any agent directory:
uv pip install --system -e ../../../shared
```

## Docker builds

All images must be built from the **repo root** so Docker can reach `shared/`:

```bash
# Scholar
docker build -f tenants/Hartman/agents/Scholar/Dockerfile -t hartman-scholar .

# FHS
docker build -f tenants/Hartman/agents/FHS/Dockerfile -t hartman-fhs .
```

## Adding a new tenant or agent

1. Create `tenants/<TenantName>/agents/<AgentName>/` with the agent's source.
2. Add `"adva-shared @ file://${PROJECT_ROOT}/../../../shared"` to its `pyproject.toml`.
3. Replace `src/common/logging.py` with the shim that re-exports from `adva_shared`.
4. Replace `src/agent/adapter.py` with the thin wrapper over `adva_shared.bot_framework.adapter`.
5. Copy the Dockerfile pattern from an existing agent (build from repo root).
6. Add an entry to this README.
