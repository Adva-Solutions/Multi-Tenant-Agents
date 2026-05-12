# Build from repo root:
#   docker build -f tenants/Hartman/agents/FHS/Dockerfile -t hartman-fhs .

FROM python:3.12-slim

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Install shared package
COPY shared/ /shared/
RUN uv pip install --system --no-cache /shared

# Copy agent source
COPY tenants/Hartman/agents/FHS/pyproject.toml ./
COPY tenants/Hartman/agents/FHS/src/ src/

RUN uv pip install --system --no-cache .

EXPOSE 8000

CMD ["uvicorn", "src.agent.app:app", "--host", "0.0.0.0", "--port", "8000"]
