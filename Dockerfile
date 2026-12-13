# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Required system packages:
# - ffmpeg: media information/conversion support
# - curl and certificates: network requests
# - Playwright installs Chromium dependencies below
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ffmpeg \
        curl \
        ca-certificates \
        gcc \
        g++ \
        libc6-dev \
        libffi-dev \
        libssl-dev \
        libjpeg62-turbo \
        zlib1g \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt

RUN python -m pip install --upgrade pip setuptools wheel && \
    python -m pip install -r /app/requirements.txt && \
    python -m playwright install --with-deps chromium

COPY . /app

RUN mkdir -p /app/downloads /app/temp /app/logs

EXPOSE 8080

CMD ["python", "bot.py"]
