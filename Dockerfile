# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# DiskwalaV1
# Render Deployment - Browser Recovery V15
# ============================================================

LABEL maintainer="400NoobDeveloper"
LABEL application="DiskwalaV1"
LABEL browser-recovery="V15"

# ============================================================
# Python and system configuration
# ============================================================

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PORT=10000 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

# ============================================================
# DiskWala resolver configuration
# ============================================================

ENV DW_RESOLVE_TIMEOUT=90 \
    DW_BROWSER_WAIT=35 \
    DW_DATABASE_TIMEOUT=10 \
    DW_QUEUE_TIMEOUT=120 \
    DW_DOWNLOAD_CONNECTIONS=16 \
    DW_CONNECT_TIMEOUT=15 \
    DW_READ_TIMEOUT=45 \
    DW_DOWNLOAD_RETRIES=3 \
    DW_REFRESH_ATTEMPTS=3 \
    DW_PROGRESS_INTERVAL=5 \
    DW_FIRST_BYTE_TIMEOUT=60

# ============================================================
# Application directory
# ============================================================

WORKDIR /app

# ============================================================
# Install system dependencies
# ============================================================

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive \
    apt-get install -y --no-install-recommends \
    ffmpeg \
    mediainfo \
    libmediainfo0v5 \
    ca-certificates \
    curl \
    wget \
    gcc \
    g++ \
    make \
    build-essential \
    libc6-dev \
    libffi-dev \
    libssl-dev \
    libjpeg62-turbo \
    libjpeg62-turbo-dev \
    zlib1g \
    zlib1g-dev \
    fonts-liberation \
    fonts-dejavu-core \
    tini \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Verify Python version
# ============================================================

RUN python --version && \
    python -c "import sys; assert sys.version_info >= (3, 11)"

# ============================================================
# Copy Python requirements
# ============================================================

COPY requirements.txt /app/requirements.txt

# ============================================================
# Install Python build dependencies
# ============================================================

RUN python -m pip install \
    --upgrade \
    pip \
    setuptools \
    wheel

# ============================================================
# Install application requirements
# ============================================================

RUN python -m pip install \
    --no-cache-dir \
    --retries 5 \
    --timeout 120 \
    -r /app/requirements.txt

# ============================================================
# Verify dependency compatibility
# ============================================================

RUN python -m pip check

# ============================================================
# Install Playwright Chromium and browser dependencies
# ============================================================

RUN PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT=120000 \
    python -m playwright install --with-deps chromium \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Verify important Python imports
# ============================================================

RUN python - <<'PYTHON'
import asyncio
import importlib
import importlib.metadata

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

packages = {
    "aiohttp": "aiohttp",
    "aiofiles": "aiofiles",
    "pyrogram": "pyrofork",
    "tgcrypto": "TgCrypto",
    "motor": "motor",
    "pymongo": "pymongo",
    "playwright": "playwright",
    "PIL": "Pillow",
    "hachoir": "hachoir",
    "pymediainfo": "pymediainfo-pyrofork",
    "dotenv": "python-dotenv",
    "dns": "dnspython",
}

try:
    for module, package in packages.items():
        importlib.import_module(module)

        version = importlib.metadata.version(package)

        print(
            f"[OK] {package} installed: {version}"
        )

    from playwright.async_api import async_playwright

    print("[OK] Playwright asynchronous interface available")
    print("[OK] Python dependency verification passed")

finally:
    loop.close()
PYTHON

# ============================================================
# Chromium offline browser verification
# ============================================================

RUN python - <<'PYTHON'
import asyncio

from playwright.async_api import async_playwright


async def verify_browser():
    async with async_playwright() as playwright:

        browser = await playwright.chromium.launch(
            headless=True,
            args=[
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )

        try:
            context = await browser.new_context(
                java_script_enabled=True,
                ignore_https_errors=False,
            )

            page = await context.new_page()

            await page.set_content(
                """
                <!DOCTYPE html>
                <html>
                    <head>
                        <title>DiskwalaV1 V15</title>
                    </head>
                    <body>
                        <button id="download">
                            Download
                        </button>
                        <div id="result"></div>
                        <script>
                            document.getElementById("download")
                            .addEventListener("click", function() {
                                document.getElementById("result")
                                .textContent = "SUCCESS";
                            });
                        </script>
                    </body>
                </html>
                """
            )

            title = await page.title()

            if title != "DiskwalaV1 V15":
                raise RuntimeError(
                    "Chromium rendering verification failed"
                )

            button = page.locator("#download")

            if not await button.is_visible():
                raise RuntimeError(
                    "Chromium button visibility test failed"
                )

            await button.click(timeout=5000)

            result = await page.locator(
                "#result"
            ).inner_text()

            if result != "SUCCESS":
                raise RuntimeError(
                    "Chromium JavaScript interaction failed"
                )

            print("[OK] Chromium launched successfully")
            print("[OK] Chromium rendering verified")
            print("[OK] JavaScript execution verified")
            print("[OK] Browser button interaction verified")

            await context.close()

        finally:
            await browser.close()


asyncio.run(verify_browser())

print("[OK] Chromium offline test completed")
PYTHON

# ============================================================
# Copy repository into Docker image
# ============================================================

COPY . /app/

# ============================================================
# Create required directories
# ============================================================

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/logs

# ============================================================
# Verify required application files
# ============================================================

RUN set -eu; \
    for file in \
        /app/bot.py \
        /app/requirements.txt \
        /app/fix_r15.py \
        /app/core/client.py \
        /app/handlers/resolver.py \
        /app/handlers/download.py \
        /app/handlers/uploader.py \
        /app/handlers/toolkits.py; \
    do \
        if [ ! -f "$file" ]; then \
            echo "[ERROR] Required file missing: $file"; \
            exit 1; \
        fi; \
        echo "[OK] Found: $file"; \
    done

# ============================================================
# Verify FFmpeg and MediaInfo
# ============================================================

RUN ffmpeg -version > /dev/null && \
    ffprobe -version > /dev/null && \
    mediainfo --Version && \
    echo "[OK] FFmpeg available" && \
    echo "[OK] FFprobe available" && \
    echo "[OK] MediaInfo available"

# ============================================================
# Check original application syntax
# ============================================================

RUN python -m compileall -q \
    /app/bot.py \
    /app/fix_r15.py \
    /app/core \
    /app/handlers

# ============================================================
# IMPORTANT: Install Browser Recovery V15
# ============================================================

RUN echo "==================================================" && \
    echo "INSTALLING DISKWALA BROWSER RECOVERY V15" && \
    echo "==================================================" && \
    python -u /app/fix_r15.py

# ============================================================
# Install Diskwala Browser Recovery V16
# ============================================================


RUN echo "==================================================" && \
    echo "INSTALLING DISKWALA BROWSER RECOVERY V16" && \
    echo "==================================================" && \
    test -f /app/fix_r16.py && \
    python -u /app/fix_r16.py


# ============================================================
# Verify V16 Python syntax
# ============================================================


RUN python -m py_compile \
    /app/fix_r16.py \
    /app/handlers/resolver.py


# ============================================================
# Verify V16 installation
# ============================================================


RUN set -eu; \
    RESOLVER="/app/handlers/resolver.py"; \
    for marker in \
        "DISKWALA_BROWSER_RECOVERY_V16" \
        "V16 BROWSER RECOVERY ACTIVE" \
        "V16 FILE METADATA SAVED" \
        "V16 CONTROL SCAN" \
        "V16 CLICK SUCCESS" \
        "V16 CLICK FAILED" \
        "V16 DOWNLOAD URL ACCEPTED" \
        "V16 FIRST PARTY HTTP ERROR" \
        "V16 FINAL SUMMARY"; \
    do \
        if ! grep -Fq "$marker" "$RESOLVER"; then \
            echo "[ERROR] Missing V16 marker: $marker"; \
            exit 1; \
        fi; \
        echo "[OK] Verified: $marker"; \
    done


# ============================================================
# Verify repeated installation
# ============================================================


RUN python -u /app/fix_r16.py


# ============================================================
# Verify complete resolver
# ============================================================


RUN python - <<'PYTHON'
import ast
from pathlib import Path


path = Path("/app/handlers/resolver.py")


source = path.read_text(encoding="utf-8")


tree = ast.parse(source)


compile(source, str(path), "exec")


functions = {
    node.name
    for node in ast.walk(tree)
    if isinstance(
        node,
        (ast.FunctionDef, ast.AsyncFunctionDef)
    )
}


required = {
    "v15_click_download",
    "v15_download_received",
    "v15_response_received",
    "v16_allowed_url",
    "v16_store_candidate",
    "v16_http_diagnostic",
    "resolve_with_browser",
    "process_response",
    "resolve",
    "refresh_url",
}


missing = required - functions


if missing:
    raise RuntimeError(
        "Missing resolver functions: "
        + ", ".join(sorted(missing))
    )


if source.count(
    "# DISKWALA_BROWSER_RECOVERY_V16"
) != 1:
    raise RuntimeError(
        "Invalid V16 installation"
    )


print("[OK] V16 browser functions verified")
print("[OK] V16 syntax verified")
print("[OK] V16 installation verified")
PYTHON

# ============================================================
# Verify patched resolver syntax
# ============================================================

RUN python -m py_compile \
    /app/handlers/resolver.py

# ============================================================
# Verify V15 installation markers
# ============================================================

RUN set -eu; \
    RESOLVER="/app/handlers/resolver.py"; \
    for marker in \
        "DISKWALA_BROWSER_RECOVERY_V15" \
        "V15 BROWSER RECOVERY ACTIVE" \
        "V15 NETWORK RESPONSE" \
        "V15 HTTP ERROR" \
        "V15 DOWNLOAD ACTION" \
        "V15 DOWNLOAD EVENT" \
        "V15 PAGE REGISTERED" \
        "V15 METADATA ONLY" \
        "V15 REQUEST FAILED" \
        "V15 BROWSER SUMMARY" \
        "V15 OTHER JSON"; \
    do \
        if ! grep -Fq "$marker" "$RESOLVER"; then \
            echo "[ERROR] Missing V15 marker: $marker"; \
            exit 1; \
        fi; \
        echo "[OK] Verified: $marker"; \
    done

# ============================================================
# Verify resolver compatibility and browser integration
# ============================================================

RUN python - <<'PYTHON'
import ast

from pathlib import Path


resolver_path = Path(
    "/app/handlers/resolver.py"
)

source = resolver_path.read_text(
    encoding="utf-8"
)

tree = ast.parse(
    source,
    filename=str(resolver_path),
)

compile(
    source,
    str(resolver_path),
    "exec",
)

required_functions = {
    "_build_item",
    "_find_url",
    "_walk",
    "_is_temp_info_url",
    "_file_candidates",
    "_file_nodes",
    "_find_size",
    "_valid_file_url",
    "_normalize_payload",
    "_decode_json",
    "_host_matches",
    "_safe_host",
    "resolve",
    "refresh_url",
    "source_of",
}

available_functions = {
    node.name
    for node in tree.body
    if isinstance(
        node,
        (
            ast.FunctionDef,
            ast.AsyncFunctionDef,
        ),
    )
}

missing = required_functions - available_functions

if missing:
    raise RuntimeError(
        "Missing resolver functions: "
        + ", ".join(sorted(missing))
    )

required_browser_functions = {
    "resolve_with_browser",
    "process_response",
    "on_response",
    "has_result",
    "wait_for_result",
    "v15_allowed_page",
    "v15_register_page",
    "v15_download_received",
    "v15_request_failed",
    "v15_response_received",
    "v15_click_download",
}

all_functions = {
    node.name
    for node in ast.walk(tree)
    if isinstance(
        node,
        (
            ast.FunctionDef,
            ast.AsyncFunctionDef,
        ),
    )
}

missing_browser_functions = (
    required_browser_functions - all_functions
)

if missing_browser_functions:
    raise RuntimeError(
        "Missing browser recovery functions: "
        + ", ".join(
            sorted(missing_browser_functions)
        )
    )

classes = {
    node.name
    for node in tree.body
    if isinstance(node, ast.ClassDef)
}

if "DiskwalaResolver" not in classes:
    raise RuntimeError(
        "DiskwalaResolver class missing"
    )

if "ResolveError" not in classes:
    raise RuntimeError(
        "ResolveError class missing"
    )

if source.count(
    "# DISKWALA_BROWSER_RECOVERY_V15"
) != 1:
    raise RuntimeError(
        "Missing or duplicated V15 installation"
    )

print("[OK] Resolver syntax verified")
print("[OK] Resolver interface verified")
print("[OK] Resolver classes verified")
print("[OK] V15 browser functions verified")
print("[OK] Original resolver functions preserved")
print("[OK] Duplicate installation check passed")
PYTHON

# ============================================================
# Run offline metadata parser tests
# No live DiskWala request is made during the build.
# ============================================================

RUN python - <<'PYTHON'
import ast
import json
import logging
import os
import re

from pathlib import Path

from urllib.parse import (
    urljoin,
    urlsplit,
    unquote,
)


path = Path("/app/handlers/resolver.py")

source = path.read_text(
    encoding="utf-8"
)

tree = ast.parse(source)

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

# Synthetic URL validator for isolated parser tests only.
# Runtime URL validation is not modified.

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
    compile(
        module,
        "<resolver-offline-tests>",
        "exec",
    ),
    namespace,
)

normalize = namespace["_normalize_payload"]

candidates = namespace["_file_candidates"]

find_size = namespace["_find_size"]

test_url = "https://example.invalid/file.mp4"

# ------------------------------------------------------------
# Test 1: Standard file metadata
# ------------------------------------------------------------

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

# ------------------------------------------------------------
# Test 2: Nested file metadata
# ------------------------------------------------------------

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

# ------------------------------------------------------------
# Test 3: JSON-encoded metadata
# ------------------------------------------------------------

encoded = {
    "data": json.dumps(payload),
}

result = list(
    candidates(normalize(encoded))
)

assert len(result) == 1
assert result[0]["url"] == test_url

print("[OK] Encoded JSON test passed")

# ------------------------------------------------------------
# Test 4: Relative URL
# ------------------------------------------------------------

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

# ------------------------------------------------------------
# Test 5: Unrelated advertisement JSON
# ------------------------------------------------------------

unrelated = {
    "advertisement": {
        "url": test_url,
    },
}

assert not list(candidates(unrelated))

print("[OK] Unrelated JSON rejection passed")

# ------------------------------------------------------------
# Test 6: Metadata-only response matching reported R13-05
# ------------------------------------------------------------

metadata_only = {
    "fileInfo": {
        "_id": "offline-test-file",
        "extension": "mp4",
        "name": "sample.mp4",
        "size": 123456,
        "type": "video",
    },
    "uploader": {},
}

assert not list(candidates(metadata_only))

assert find_size(metadata_only) == 123456

print("[OK] Metadata-only response handled correctly")
print("[OK] Missing download URL not fabricated")

# ------------------------------------------------------------
# Test 7: Signed URL preservation
# ------------------------------------------------------------

signed_url = (
    "https://example.invalid/file.mp4"
    "?signature=test123&expires=9999999999"
)

signed_payload = {
    "fileInfo": {
        "name": "signed.mp4",
        "downloadUrl": signed_url,
        "size": 123456,
    },
}

result = list(candidates(signed_payload))

assert len(result) == 1

assert result[0]["url"] == signed_url

print("[OK] Signed URL preservation test passed")

print("=" * 60)
print("DISKWALA OFFLINE PARSER TESTS PASSED")
print("=" * 60)
PYTHON

# ============================================================
# Verify repeated installer execution is safe
# ============================================================

RUN python -u /app/fix_r15.py && \
    python -m py_compile /app/handlers/resolver.py

# ============================================================
# Final application compilation
# ============================================================

RUN python -m compileall -q \
    /app/bot.py \
    /app/core \
    /app/handlers

# ============================================================
# Remove temporary build files
# ============================================================

RUN rm -f \
    /app/handlers/resolver.py.before-v15 \
    /app/handlers/resolver.py.v13.bak \
    && find /app -type d \
    -name "__pycache__" \
    -prune -exec rm -rf '{}' +

# ============================================================
# Final build verification
# ============================================================

RUN echo "==================================================" && \
    echo "DISKWALA V15 BUILD COMPLETE" && \
    echo "==================================================" && \
    echo "[OK] Python 3.11 verified" && \
    echo "[OK] Python dependencies verified" && \
    echo "[OK] FFmpeg verified" && \
    echo "[OK] FFprobe verified" && \
    echo "[OK] MediaInfo verified" && \
    echo "[OK] Playwright installed" && \
    echo "[OK] Chromium rendering verified" && \
    echo "[OK] Browser interaction verified" && \
    echo "[OK] V15 recovery installed" && \
    echo "[OK] Browser context monitoring installed" && \
    echo "[OK] Dynamic download detection installed" && \
    echo "[OK] HTTP diagnostics installed" && \
    echo "[OK] Resolver compatibility verified" && \
    echo "[OK] Offline parser tests passed" && \
    echo "[OK] Application syntax verified" && \
    echo "==================================================" && \
    echo "DISKWALAV1 READY FOR RENDER DEPLOYMENT" && \
    echo "=================================================="

# ============================================================
# Render web service port
# ============================================================

EXPOSE 10000

# ============================================================
# Process management
# ============================================================

ENTRYPOINT ["/usr/bin/tini", "--"]

# ============================================================
# Start Telegram bot
# ============================================================

CMD ["python", "-u", "/app/bot.py"]
