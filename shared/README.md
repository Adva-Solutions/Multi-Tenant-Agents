# adva-shared

Shared Python utilities used by all Adva Solutions agents.

## Contents

| Module | Description |
|--------|-------------|
| `adva_shared.logging` | Structlog setup — JSON in prod, pretty-print locally; `bind_log_context`, `clear_log_context`, `pipeline_audit` helpers |
| `adva_shared.bot_framework.adapter` | Lightweight Bot Framework JWT validation for M365 Copilot CEA agents |

## Installation (from agent pyproject.toml)

```toml
dependencies = [
    "adva-shared @ file:///${PROJECT_ROOT}/../../shared",
    ...
]
```

Or in dev mode:
```bash
uv pip install --system -e ../../shared
```
