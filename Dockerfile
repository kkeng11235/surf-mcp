FROM ghcr.io/astral-sh/uv:0.13.0-python3.12-trixie-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-trixie
# Debian fixes can come out before the base image is rebuilt with them.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
COPY --from=build /app/.venv /app/.venv
# Config is mounted at runtime and is never part of the image.
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    SURF_MCP_SPOTS=/config/spots.yaml \
    SURF_MCP_PROFILES=/config/profiles.yaml \
    SURF_MCP_LOG=/data/forecasts.db
# A new volume mounted here takes this owner, so the forecast log can write to it.
RUN install -d -o 10001 -g 10001 /data
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
CMD ["surf-mcp", "--http", "--bind", "0.0.0.0"]
