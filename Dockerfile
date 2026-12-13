# syntax=docker/dockerfile:1
# Multi-stage build.  Three logical stages:
#   base        – pinned Python image, shared env, appuser
#   build-app   – uv, deps (no extras)
#   build-worker – uv, deps (--extra embed)
#   app         – runtime for api/streamlit
#   worker      – runtime for jobs/evals (includes embed stack)
#
# Pin: python:3.12.16-slim-trixie, published 2026-11-28, >= 14 days before 2026-12-13.
# Digest fetched from Docker Hub (read-only anonymous GET) on 2026-12-13.

# ── base ────────────────────────────────────────────────────────────────────────
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /srv

# Create the application user early so the venv path is consistent across stages.
RUN useradd --create-home --uid 1000 appuser

# ── build-app ───────────────────────────────────────────────────────────────────
FROM base AS build-app

RUN pip install --no-cache-dir uv==0.13.6

COPY pyproject.toml uv.lock ./

# Dependency layer (cached when only application code changes).
RUN uv sync --frozen --no-install-project --no-editable

# Copy application code and install the project itself.
COPY . .
RUN uv sync --frozen --no-editable

# ── build-worker ─────────────────────────────────────────────────────────────────
FROM base AS build-worker

RUN pip install --no-cache-dir uv==0.13.6

COPY pyproject.toml uv.lock ./

# Dependency layer with the embed extra (cached when only code changes).
RUN uv sync --frozen --no-install-project --no-editable --extra embed

# Copy application code and install with the embed extra.
COPY . .
RUN uv sync --frozen --no-editable --extra embed

# ── app target ───────────────────────────────────────────────────────────────────
FROM base AS app

COPY --from=build-app /srv/.venv /srv/.venv

COPY ingest/ ingest/
COPY rag/ rag/
COPY llm/ llm/
COPY pipeline/ pipeline/
COPY agent/ agent/
COPY jobs/ jobs/
COPY db/ db/
COPY app/ app/
COPY crm/ crm/
COPY evals/ evals/
COPY prompts/ prompts/
COPY kb/ kb/
COPY docs/COMPANY.md docs/COMPANY.md
COPY infra/entrypoint.sh /srv/infra/entrypoint.sh

RUN chmod +x /srv/infra/entrypoint.sh

ARG GIT_COMMIT=unknown
ENV APP_GIT_COMMIT=$GIT_COMMIT
LABEL org.opencontainers.image.revision=$GIT_COMMIT

ENV PATH=/srv/.venv/bin:$PATH

USER appuser

ENTRYPOINT ["/srv/infra/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# ── worker target ─────────────────────────────────────────────────────────────────
FROM base AS worker

COPY --from=build-worker /srv/.venv /srv/.venv

COPY ingest/ ingest/
COPY rag/ rag/
COPY llm/ llm/
COPY pipeline/ pipeline/
COPY agent/ agent/
COPY jobs/ jobs/
COPY db/ db/
COPY app/ app/
COPY crm/ crm/
COPY evals/ evals/
COPY prompts/ prompts/
COPY kb/ kb/
COPY docs/COMPANY.md docs/COMPANY.md
COPY infra/entrypoint.sh /srv/infra/entrypoint.sh

RUN chmod +x /srv/infra/entrypoint.sh

ARG GIT_COMMIT=unknown
ENV APP_GIT_COMMIT=$GIT_COMMIT
ENV MODEL_CACHE_DIR=/models
LABEL org.opencontainers.image.revision=$GIT_COMMIT

ENV PATH=/srv/.venv/bin:$PATH

USER appuser

ENTRYPOINT ["/srv/infra/entrypoint.sh"]
