# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# Environment
# ============================================================

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# ============================================================
# System dependencies
# ============================================================

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    ffmpeg \
    mediainfo \
    libmediainfo0v5 \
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
    fonts-liberation \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Python dependencies
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN python -m pip install --upgrade \
    pip \
    setuptools \
    wheel

RUN python -m pip install \
    --no-cache-dir \
    -r /app/requirements.txt

# ============================================================
# Chromium installation
# ============================================================

RUN python -m playwright install --with-deps chromium

# ============================================================
# Copy repository
# ============================================================

COPY . /app/

# ============================================================
# Verify required files
# ============================================================

RUN test -f /app/bot.py && \
    test -f /app/fix_video.py && \
    test -f /app/handlers/download.py && \
    test -f /app/handlers/resolver.py && \
    test -f /app/handlers/uploader.py && \
    test -f /app/handlers/toolkits.py

# ============================================================
# Verify multimedia tools
# ============================================================

RUN ffmpeg -version && \
    ffprobe -version && \
    mediainfo --Version

# ============================================================
# Create runtime directories
# ============================================================

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/logs

# ============================================================
# Video validation and repair
# ============================================================

RUN python -u /app/fix_video.py

# ============================================================
# Verify Python syntax
# ============================================================

RUN python -m compileall -q \
    /app/bot.py \
    /app/fix_video.py \
    /app/core \
    /app/handlers \
    /app/plugins

# ============================================================
# Verify repair installation
# ============================================================

RUN python -c "from pathlib import Path; source = Path('/app/handlers/uploader.py').read_text(); assert 'DISKWALA_VIDEO_VALIDATION_V2' in source; print('Uploader validation installed successfully.')"

# ============================================================
# Network
# ============================================================

EXPOSE 8080

# ============================================================
# Start Telegram bot
# ============================================================

CMD ["python", "-u", "/app/bot.py"]
