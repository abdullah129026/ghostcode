# GhostCode API: FastAPI + the tree-sitter analysis pipeline.
# Build context is the repo root (render.yaml points here).

# The sandbox launcher is the one setuid binary in the image: it drops
# untrusted test code to a per-job UID (see autopr/sandbox_launch.c).
FROM python:3.12-slim AS launcher-build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY backend/autopr/sandbox_launch.c /tmp/sandbox_launch.c
RUN gcc -O2 -Wall -Wextra -Werror -o /ghostcode-sandbox-launch /tmp/sandbox_launch.c

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    GHOSTCODE_SANDBOX_LAUNCHER=/usr/local/bin/ghostcode-sandbox-launch

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/ghostcode/backend

COPY backend/requirements.txt .
RUN pip install -r requirements.txt

COPY backend/ .
COPY --from=launcher-build /ghostcode-sandbox-launch /usr/local/bin/ghostcode-sandbox-launch

# API runs as ghostcode (10001); untrusted tests drop to per-job UIDs
# 20000-20063 via the setuid launcher. Code is root-owned and only
# world-readable, so neither the API user nor test code can rewrite
# it; writable state lives in /tmp tempdirs only.
RUN useradd -m -u 10001 ghostcode \
    && chown root:root /usr/local/bin/ghostcode-sandbox-launch \
    && chmod 4755 /usr/local/bin/ghostcode-sandbox-launch \
    && chown -R root:root /srv/ghostcode \
    && chmod -R a+rX /srv/ghostcode
USER ghostcode

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD sh -c "python -c \"import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/health')\""

# single worker: the rate limiter is per-process by design (see api/security.py)
CMD ["sh", "-c", "uvicorn api.app:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
