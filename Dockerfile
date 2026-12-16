# The image the hosted bot runs (B5: Render builds it from this file). Same pattern as
# eventer-mcp's Dockerfile.
#
# Build and try it locally (Docker Desktop running) - it needs the hosted settings:
#   docker build -t eventer-agent .
#   docker run --rm -p 8000:8000 --env-file .env.docker eventer-agent
# where .env.docker holds TELEGRAM_BOT_TOKEN ... plus WEBHOOK_URL / WEBHOOK_SECRET. Without
# a public https WEBHOOK_URL Telegram can't reach a local container, so the real test is on
# Render; `docker run --rm eventer-agent eventer-agent --version` checks the image itself.
#
# Two stages: "build" has uv and installs the app into /app/.venv; the final image gets
# only that folder - no uv, no source tree, no dev tools: smaller, less to attack.

# --- Stage 1: install the app + its dependencies into /app/.venv ------------------------
# python:3.12-slim in BOTH stages: the venv points at /usr/local/bin/python3, which must
# be the same Python in the final image. Pulled from AWS's public mirror of Docker Hub's
# official images (the same image): Docker Hub refused GitHub's anonymous pulls with 401
# three times in a row on 2026-12-16, and has pull limits.
FROM public.ecr.aws/docker/library/python:3.12-slim AS build

# uv, pinned (copied in as a single binary).
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /bin/uv

# COMPILE_BYTECODE: .pyc files now, so the bot starts faster (matters when Render wakes it).
# LINK_MODE=copy: real files in the venv (uv's cache isn't in the final image).
# PYTHON_DOWNLOADS=never: use the image's Python, never download another one.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /src

# Dependencies first, in their own layer: rebuilt only when pyproject.toml / uv.lock change.
# --locked: exact versions from uv.lock; --no-dev: no pytest/ruff/pyright/eventer-mcp.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# Then the app itself, as a normal (non-editable) package, so the final image needs no /src.
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# --- Stage 2: the image that runs -------------------------------------------------------
FROM public.ecr.aws/docker/library/python:3.12-slim

# Run as an ordinary user, not root: a bug in the bot can't take over the container.
RUN useradd --create-home --uid 10001 eventer

COPY --from=build /app/.venv /app/.venv

# PATH: `eventer-agent` is the command the package installs into the venv.
# PYTHONUNBUFFERED: logs show up at once in Render's log view.
# PORT: Render sets its own; 8000 for local runs. (No secrets here - they're Render settings.)
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PORT=8000

USER eventer
WORKDIR /home/eventer
EXPOSE 8000

# Docker's own "is it alive?" check. Render uses its own setting (Health Check Path = /health).
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/health', timeout=4)"]

# The webhook web app: sets the webhook with Telegram at start, answers on PORT.
CMD ["eventer-agent", "serve"]
