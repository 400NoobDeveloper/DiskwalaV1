# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# DiskwalaV1 - Render Stable V13
# ============================================================

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# ============================================================
# Resolver configuration
# ============================================================

ENV DW_RESOLVE_TIMEOUT=75 \
    DW_BROWSER_WAIT=25 \
    DW_DATABASE_TIMEOUT=10 \
    DW_QUEUE_TIMEOUT=120 \
    DW_DOWNLOAD_CONNECTIONS=16 \
    DW_CONNECT_TIMEOUT=15 \
    DW_READ_TIMEOUT=45 \
    DW_DOWNLOAD_RETRIES=3 \
    DW_REFRESH_ATTEMPTS=2 \
    DW_PROGRESS_INTERVAL=5 \
    DW_FIRST_BYTE_TIMEOUT=60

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
# Python requirements
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN python -m pip install \
    --upgrade \
    pip \
    setuptools \
    wheel

RUN python -m pip install \
    --no-cache-dir \
    -r /app/requirements.txt

RUN python -m pip check

# ============================================================
# Install Chromium
# ============================================================

RUN python -m playwright install --with-deps chromium

# ============================================================
# Copy application
# ============================================================

COPY . /app/

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/logs

# ============================================================
# Required file verification
# ============================================================

RUN test -f /app/bot.py && \
    test -f /app/handlers/resolver.py && \
    test -f /app/handlers/download.py && \
    test -f /app/handlers/uploader.py && \
    test -f /app/handlers/toolkits.py && \
    test -f /app/core/client.py

# ============================================================
# Verify media dependencies
# ============================================================

RUN ffmpeg -version && \
    ffprobe -version && \
    mediainfo --Version

# ============================================================
# Validate Python files
# ============================================================

RUN python -m compileall -q \
    /app/bot.py \
    /app/core \
    /app/handlers

# ============================================================
# Verify V13 resolver
# ============================================================

RUN grep -q \
    'VERSION = "13.0"' \
    /app/handlers/resolver.py

RUN grep -q \
    "V13 RESOLVER START" \
    /app/handlers/resolver.py

RUN grep -q \
    "V13 METADATA ANALYSIS" \
    /app/handlers/resolver.py

# ============================================================
# Resolver compatibility and offline parser tests
# ============================================================

RUN python - <<'PYTHON'

import ast
import logging
import json
import os
import re

from pathlib import Path
from urllib.parse import urljoin, urlsplit, unquote

path = Path("/app/handlers/resolver.py")

source = path.read_text(encoding="utf-8")

tree = ast.parse(source)

required_functions = {
    "_build_item",
    "_find_url",
    "_walk",
    "_is_temp_info_url",
    "_file_candidates",
    "_file_nodes",
    "_find_size",
    "_valid_file_url",
    "resolve",
    "refresh_url",
    "source_of",
}

available = {
    node.name
    for node in tree.body
    if isinstance(
        node,
        (ast.FunctionDef, ast.AsyncFunctionDef),
    )
}

missing = required_functions - available

if missing:
    raise RuntimeError(
        f"Missing resolver functions: {sorted(missing)}"
    )

print("[OK] Resolver interface check passed")

function_names = {
    "_walk",
    "_decode_json",
    "_normalize_payload",
    "_find_value",
    "_file_nodes",
    "_normalize_url",
    "_file_candidates",
    "_positive_size",
    "_find_size",
}

constant_names = {
    "DIRECT_URL_KEYS",
    "EXPLICIT_URL_KEYS",
    "NAME_KEYS",
    "SIZE_KEYS",
    "FILE_CONTAINER_KEYS",
    "MAX_METADATA_BYTES",
}

selected_nodes = []

for node in tree.body:
    if (
        isinstance(node, ast.FunctionDef)
        and node.name in function_names
    ):
        selected_nodes.append(node)

    elif isinstance(node, ast.Assign):
        if any(
            isinstance(target, ast.Name)
            and target.id in constant_names
            for target in node.targets
        ):
            selected_nodes.append(node)

module = ast.Module(
    body=selected_nodes,
    type_ignores=[],
)

# Isolated parser tests use synthetic URLs only.
# Live URL validation remains in handlers/resolver.py.

namespace = {
    "json": json,
    "os": os,
    "re": re,
    "urljoin": urljoin,
    "urlsplit": urlsplit,
    "unquote": unquote,
    "log": logging.getLogger("resolver-test"),
    "_valid_file_url": lambda url, share=None: (
        isinstance(url, str)
        and url.startswith("https://example.invalid/")
    ),
}

exec(
    compile(module, "<resolver-parser-tests>", "exec"),
    namespace,
)

normalize = namespace["_normalize_payload"]
decode = namespace["_decode_json"]
candidates = namespace["_file_candidates"]
find_size = namespace["_find_size"]

test_url = "https://example.invalid/file.mp4"

payload = {
    "success": True,
    "data": {
        "fileInfo": {
            "name": "test.mp4",
            "url": test_url,
            "size": 123456,
        },
    },
}

result = list(candidates(payload))

assert len(result) == 1
assert result[0]["url"] == test_url
assert find_size(payload) == 123456

print("[OK] Standard metadata test passed")

nested = {
    "data": {
        "result": {
            "fileDetails": {
                "fileName": "nested.mp4",
                "downloadUrl": test_url,
                "fileSize": "123456",
            },
        },
    },
}

result = list(candidates(nested))

assert len(result) == 1
assert result[0]["url"] == test_url

print("[OK] Nested metadata test passed")

encoded = {
    "data": json.dumps(payload),
}

result = list(candidates(normalize(encoded)))

assert len(result) == 1
assert result[0]["url"] == test_url

print("[OK] Encoded JSON test passed")

relative = {
    "fileInfo": {
        "name": "relative.mp4",
        "url": "/file.mp4",
    },
}

result = list(
    candidates(
        relative,
        base_url="https://example.invalid/api/info",
    )
)

assert len(result) == 1
assert result[0]["url"] == test_url

print("[OK] Relative URL test passed")

unrelated = {
    "advertisement": {
        "url": test_url,
    },
}

assert not list(candidates(unrelated))

print("[OK] Unrelated JSON test passed")

print("=" * 60)
print("DISKWALA V13 OFFLINE PARSER TESTS PASSED")
print("=" * 60)

PYTHON

# ============================================================
# Verify Python dependencies
# ============================================================

RUN python - <<'PYTHON'

import asyncio

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

import aiohttp
import aiofiles
import pyrogram
import tgcrypto

from playwright.async_api import async_playwright

print("[OK] aiohttp installed")
print("[OK] aiofiles installed")
print("[OK] Pyrogram installed")
print("[OK] TgCrypto installed")
print("[OK] Playwright installed")

loop.close()

PYTHON

# ============================================================
# Chromium offline test
# ============================================================

RUN python - <<'PYTHON'

import asyncio

from playwright.async_api import async_playwright


async def main():
    async with async_playwright() as playwright:

        browser = await playwright.chromium.launch(
            headless=True,
            args=[
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )

        try:
            page = await browser.new_page()

            await page.set_content(
                "<html>"
                "<head><title>DiskWala V13</title></head>"
                "<body>Browser working</body>"
                "</html>"
            )

            title = await page.title()

            if title != "DiskWala V13":
                raise RuntimeError(
                    "Chromium rendering test failed."
                )

            print("[OK] Chromium browser test passed")

        finally:
            await browser.close()


asyncio.run(main())

PYTHON

# ============================================================
# Build completion
# ============================================================

RUN echo "========================================" && \
    echo "DISKWALA V13 BUILD COMPLETE" && \
    echo "Python syntax verified" && \
    echo "Resolver interface verified" && \
    echo "Offline parser tests completed" && \
    echo "Chromium rendering verified" && \
    echo "========================================"

EXPOSE 10000

CMD ["python", "-u", "/app/bot.py"]
