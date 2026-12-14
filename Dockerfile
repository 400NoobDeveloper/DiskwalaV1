FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV PIP_NO_CACHE_DIR=1
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    ffmpeg \
    mediainfo \
    libmediainfo0v5 \
    ca-certificates \
    gcc \
    g++ \
    build-essential \
    curl \
    wget \
    git \
    fonts-liberation \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt /app/requirements.txt

RUN python -m pip install --upgrade pip setuptools wheel && \
    python -m pip install \
    --no-cache-dir \
    -r /app/requirements.txt

# Install Chromium with browser dependencies
RUN python -m playwright install --with-deps chromium

# Copy repository
COPY . /app/

# Check required files
RUN test -f /app/bot.py && \
    test -f /app/fix_video.py && \
    test -f /app/handlers/download.py && \
    test -f /app/handlers/resolver.py && \
    test -f /app/handlers/uploader.py

# Install automatic video repair
RUN python /app/fix_video.py

# Verify FFmpeg and FFprobe
RUN ffmpeg -version && \
    ffprobe -version

# Verify repaired Python files
RUN python -m compileall -q \
    /app/bot.py \
    /app/core \
    /app/handlers \
    /app/plugins

# Create temporary download directories
RUN mkdir -p /app/downloads && \
    mkdir -p /app/temp

EXPOSE 8080

# Start Telegram bot
CMD ["python", "-u", "/app/bot.py"]
