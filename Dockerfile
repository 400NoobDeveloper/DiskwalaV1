# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# DiskwalaV1 - Simplified Render Deployment
# ============================================================

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=UTF-8 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=180 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT=180000 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

# ============================================================
# Application settings
# ============================================================

ENV DW_DOWNLOAD_CONNECTIONS=4 \
    DW_DOWNLOAD_RETRIES=3 \
    DW_CONNECT_TIMEOUT=20 \
    DW_READ_TIMEOUT=60 \
    DW_RESOLVE_TIMEOUT=60 \
    DW_RECOVERY_ATTEMPTS=2 \
    DW_RECOVERY_TIMEOUT=60 \
    DW_REFRESH_ATTEMPTS=2 \
    DW_DATABASE_TIMEOUT=15 \
    DW_FIRST_BYTE_TIMEOUT=120 \
    DW_PROGRESS_INTERVAL=5 \
    DW_QUEUE_TIMEOUT=180 \
    DW_FORCE_MAX_SPEED=0

WORKDIR /app

# ============================================================
# System dependencies
# ============================================================

RUN apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 install -y \
    --no-install-recommends \
    ca-certificates \
    curl \
    wget \
    git \
    gcc \
    g++ \
    build-essential \
    libc6-dev \
    libffi-dev \
    libssl-dev \
    libjpeg62-turbo \
    zlib1g \
    ffmpeg \
    mediainfo \
    libmediainfo0v5 \
    fonts-liberation \
    fonts-dejavu-core \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Python dependencies
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN python -m pip install \
    --no-cache-dir \
    --retries 5 \
    --timeout 180 \
    --upgrade pip setuptools wheel

RUN python -m pip install \
    --no-cache-dir \
    --retries 5 \
    --timeout 180 \
    -r /app/requirements.txt

# ============================================================
# Playwright system dependencies
# ============================================================

RUN python -m playwright install-deps chromium \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Chromium installation with automatic retries
# ============================================================

RUN set -eu; \
    attempt=1; \
    while [ "$attempt" -le 3 ]; do \
        echo "Installing Chromium: attempt $attempt/3"; \
        if python -m playwright install chromium; then \
            echo "Chromium installation completed."; \
            break; \
        fi; \
        if [ "$attempt" -eq 3 ]; then \
            echo "ERROR: Chromium installation failed."; \
            exit 1; \
        fi; \
        attempt=$((attempt + 1)); \
        sleep 10; \
    done

# ============================================================
# Copy application files
# ============================================================

COPY . /app/

# ============================================================
# Create working directories
# ============================================================

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/cache \
    /app/logs \
    /app/sessions

# ============================================================
# Check required application files
# ============================================================

RUN set -eu; \
    for file in \
        bot.py \
        requirements.txt \
        handlers/download.py \
        handlers/resolver.py \
        handlers/uploader.py \
        handlers/toolkits.py; \
    do \
        if [ ! -f "/app/$file" ]; then \
            echo "ERROR: Missing required file: $file"; \
            exit 1; \
        fi; \
        echo "Verified: $file"; \
    done

# ============================================================
# Check original bot module when required
# ============================================================

RUN set -eu; \
    if grep -Eq '^(import bot_original|from bot_original import)' \
        /app/bot.py; then \
        if [ ! -f /app/bot_original.py ]; then \
            echo "ERROR: Missing bot_original.py"; \
            echo "Restore your original bot.py as bot_original.py"; \
            exit 1; \
        fi; \
        echo "Original bot module verified."; \
    fi

# ============================================================
# Python syntax validation
# ============================================================

RUN python -m py_compile /app/bot.py \
    && python -m compileall -q /app/handlers

RUN set -eu; \
    if [ -f /app/bot_original.py ]; then \
        python -m py_compile /app/bot_original.py; \
    fi; \
    if [ -d /app/core ]; then \
        python -m compileall -q /app/core; \
    fi; \
    if [ -d /app/plugins ]; then \
        python -m compileall -q /app/plugins; \
    fi

# ============================================================
# Verify installed executables
# ============================================================

RUN command -v ffmpeg \
    && command -v ffprobe \
    && command -v mediainfo \
    && python -m playwright --version

# ============================================================
# Verify Chromium installation
# ============================================================

RUN python - <<'PYTHON'
import asyncio
import os

from playwright.async_api import async_playwright


async def verify():
    async with async_playwright() as playwright:
        executable = playwright.chromium.executable_path

        if not os.path.isfile(executable):
            raise RuntimeError(
                "Chromium executable was not installed."
            )

        if not os.access(executable, os.X_OK):
            raise RuntimeError(
                "Chromium executable lacks permission."
            )

        print("=" * 60)
        print("CHROMIUM INSTALLATION VERIFIED")
        print("Executable:", executable)
        print("=" * 60)


asyncio.run(verify())
PYTHON

# ============================================================
# Final build information
# ============================================================

RUN echo "==================================================" \
    && echo "DISKWALA BUILD CHECKS COMPLETED" \
    && echo "Python syntax verified" \
    && echo "Chromium executable verified" \
    && echo "FFmpeg executable verified" \
    && echo "MediaInfo executable verified" \
    && echo "Source patching disabled" \
    && echo "=================================================="

# ============================================================
# Render configuration
# ============================================================

EXPOSE 8080

STOPSIGNAL SIGTERM

# ============================================================
# Start Telegram bot
# ============================================================

CMD ["python", "-u", "/app/bot.py"]
