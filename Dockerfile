# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# DiskwalaV1 - Stable Deployment
# Python 3.11 / Chromium / FFmpeg / Telegram
# No automatic source-code modification
# ============================================================

LABEL application="DiskwalaV1"

# ============================================================
# Python configuration
# ============================================================

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PYTHONIOENCODING=UTF-8 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

# ============================================================
# Application configuration
# ============================================================

ENV DW_RESOLVE_TIMEOUT=60 \
    DW_DATABASE_TIMEOUT=15 \
    DW_QUEUE_TIMEOUT=180 \
    DW_FIRST_BYTE_TIMEOUT=120 \
    DW_DOWNLOAD_CONNECTIONS=4 \
    DW_FORCE_MAX_SPEED=0 \
    DW_CONNECT_TIMEOUT=20 \
    DW_READ_TIMEOUT=60 \
    DW_DOWNLOAD_RETRIES=3 \
    DW_REFRESH_ATTEMPTS=2 \
    DW_RECOVERY_ATTEMPTS=2 \
    DW_RECOVERY_TIMEOUT=60 \
    DW_PROGRESS_INTERVAL=5

# ============================================================
# Working directory
# ============================================================

WORKDIR /app

# ============================================================
# Install system dependencies
# ============================================================

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y \
    --no-install-recommends \
    ca-certificates \
    curl \
    wget \
    ffmpeg \
    mediainfo \
    libmediainfo0v5 \
    gcc \
    g++ \
    build-essential \
    libc6-dev \
    libffi-dev \
    libssl-dev \
    libjpeg62-turbo \
    zlib1g \
    fonts-liberation \
    fonts-dejavu-core \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Install Python dependencies
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN python -m pip install --upgrade \
    pip \
    setuptools \
    wheel

RUN python -m pip install \
    --no-cache-dir \
    --retries 5 \
    --timeout 120 \
    -r /app/requirements.txt

# ============================================================
# Verify Python dependency compatibility
# ============================================================

RUN python -m pip check

# ============================================================
# Install Playwright Chromium
# ============================================================

RUN python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Copy repository
# ============================================================

COPY . /app/

# ============================================================
# Create required directories
# ============================================================

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/logs \
    /app/cache \
    /app/sessions

# ============================================================
# Verify required files
# ============================================================

RUN set -eu; \
    for file in \
        bot.py \
        requirements.txt \
        handlers/download.py \
        handlers/resolver.py \
        handlers/uploader.py \
        handlers/toolkits.py \
        core/client.py; \
    do \
        if [ ! -f "/app/$file" ]; then \
            echo "ERROR: Required file missing: $file"; \
            exit 1; \
        fi; \
        echo "OK: $file"; \
    done

# ============================================================
# Check whether bot_original.py is required
# ============================================================

RUN set -eu; \
    if grep -Eq '^(import bot_original|from bot_original import)' \
        /app/bot.py; then \
        if [ ! -f /app/bot_original.py ]; then \
            echo "ERROR: bot_original.py is missing."; \
            echo "Restore the original bot.py as bot_original.py."; \
            exit 1; \
        fi; \
        echo "Original bot module detected."; \
    else \
        echo "Standalone bot.py detected."; \
    fi

# ============================================================
# Verify FFmpeg and MediaInfo
# ============================================================

RUN ffmpeg -version && \
    ffprobe -version && \
    mediainfo --Version

# ============================================================
# Validate Python syntax
# ============================================================

RUN python -m py_compile /app/bot.py

RUN if [ -f /app/bot_original.py ]; then \
        python -m py_compile /app/bot_original.py; \
    fi

RUN python -m compileall -q -f \
    /app/core \
    /app/handlers

RUN if [ -d /app/plugins ]; then \
        python -m compileall -q -f /app/plugins; \
    fi

# ============================================================
# Verify required Python imports
# ============================================================

RUN python - <<'PYTHON'
import asyncio
import os
import sys

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

try:
    import aiohttp
    import aiofiles
    import pyrogram
    import tgcrypto

    from playwright.async_api import async_playwright

    print("=" * 65)
    print("DISKWALA DEPENDENCY VERIFICATION")
    print("=" * 65)

    print("Python:", sys.version.split()[0])
    print("Aiohttp:", aiohttp.__version__)
    print("Pyrogram:", pyrogram.__version__)
    print("Aiofiles: installed")
    print("TgCrypto: installed")
    print("Playwright: installed")

    print(
        "Browser directory:",
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
    )

    print("Dependency verification passed.")
    print("=" * 65)

finally:
    loop.close()
PYTHON

# ============================================================
# Verify Chromium executable
# ============================================================

RUN python - <<'PYTHON'
import asyncio
import os

from playwright.async_api import async_playwright


async def verify_browser():
    async with async_playwright() as playwright:
        executable = playwright.chromium.executable_path

        if not os.path.isfile(executable):
            raise RuntimeError(
                "Chromium executable is missing."
            )

        if not os.access(executable, os.X_OK):
            raise RuntimeError(
                "Chromium executable is not executable."
            )

        print("Chromium verification passed.")
        print("Chromium executable:", executable)


asyncio.run(verify_browser())
PYTHON

# ============================================================
# Build information
# ============================================================

RUN echo "===================================================" \
    && echo "DISKWALA BUILD VALIDATION PASSED" \
    && echo "Python syntax verified" \
    && echo "Dependencies verified" \
    && echo "Chromium executable verified" \
    && echo "FFmpeg verified" \
    && echo "Automatic source patching disabled" \
    && echo "==================================================="

# ============================================================
# Render health-check port
# ============================================================

EXPOSE 8080

# ============================================================
# Graceful termination
# ============================================================

STOPSIGNAL SIGTERM

# ============================================================
# Start application
# ============================================================

CMD ["python", "-u", "/app/bot.py"]
