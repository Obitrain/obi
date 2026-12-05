# syntax=docker/dockerfile:1
# check=error=true
FROM python:3.14-alpine AS builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-dev --extra mcp

COPY pyproject.toml uv.lock README.md ./
COPY src/ src/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --extra mcp


FROM python:3.14-alpine

LABEL org.opencontainers.image.title="obi" \
      org.opencontainers.image.description="Obitrain MCP server (streamable HTTP)" \
      org.opencontainers.image.source="https://github.com/Obitrain/obi"

RUN adduser -D -u 1000 obi
COPY --from=builder --chown=obi:obi /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

USER obi
EXPOSE 8000
# OBI_BASE_URL picks the API; OBI_MCP_ALLOWED_HOSTS lists the public hostname(s).
ENTRYPOINT ["obi", "mcp", "--http", "--host", "0.0.0.0", "--port", "8000"]
