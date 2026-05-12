# Build from repo root:
#   docker build -f tenants/Hartman/agents/Scholar/Dockerfile -t hartman-scholar .

FROM python:3.12-slim

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Install shared package
COPY shared/ /shared/
RUN uv pip install --system --no-cache /shared

# Copy agent source
COPY tenants/Hartman/agents/Scholar/pyproject.toml ./
COPY tenants/Hartman/agents/Scholar/src/ src/
COPY tenants/Hartman/agents/Scholar/prompts/ prompts/
COPY tenants/Hartman/agents/Scholar/schemas/ schemas/
COPY tenants/Hartman/agents/Scholar/docs/ docs/

RUN uv pip install --system --no-cache .

EXPOSE 8000

CMD ["uvicorn", "src.agent.app:app", "--host", "0.0.0.0", "--port", "8000"]
