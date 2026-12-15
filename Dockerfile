# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# DiskwalaV1
# Browser Recovery V16
# Render Deployment
# ============================================================

LABEL maintainer="400NoobDeveloper"
LABEL application="DiskwalaV1"
LABEL browser-recovery="V16"

# ============================================================
# Python configuration
# ============================================================

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT=180000 \
    PORT=10000 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=Asia/Kolkata

# ============================================================
# Diskwala resolver configuration
# ============================================================

ENV DW_RESOLVE_TIMEOUT=120 \
    DW_BROWSER_WAIT=45 \
    DW_DATABASE_TIMEOUT=15 \
    DW_QUEUE_TIMEOUT=180 \
    DW_DOWNLOAD_CONNECTIONS=16 \
    DW_CONNECT_TIMEOUT=20 \
    DW_READ_TIMEOUT=60 \
    DW_DOWNLOAD_RETRIES=3 \
    DW_REFRESH_ATTEMPTS=3 \
    DW_PROGRESS_INTERVAL=5 \
    DW_FIRST_BYTE_TIMEOUT=90

# ============================================================
# Application directory
# ============================================================

WORKDIR /app

# ============================================================
# System dependencies
# ============================================================

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive \
    apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    g++ \
    make \
    libc6-dev \
    libffi-dev \
    libssl-dev \
    libjpeg62-turbo \
    libjpeg62-turbo-dev \
    zlib1g \
    zlib1g-dev \
    ffmpeg \
    mediainfo \
    libmediainfo0v5 \
    ca-certificates \
    curl \
    wget \
    fonts-liberation \
    fonts-dejavu-core \
    tzdata \
    tini \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Python version verification
# ============================================================

RUN python --version && \
    python -c "import sys; assert sys.version_info >= (3, 11)"

# ============================================================
# Install Python requirements
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN python -m pip install \
    --no-cache-dir \
    --upgrade \
    pip \
    setuptools \
    wheel

RUN python -m pip install \
    --no-cache-dir \
    --retries 5 \
    --timeout 180 \
    -r /app/requirements.txt

# ============================================================
# Check dependency compatibility
# ============================================================

RUN python -m pip check

# ============================================================
# Install Chromium and Playwright dependencies
# ============================================================

RUN python -m playwright install --with-deps chromium \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Verify Python packages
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

    print("[OK] Playwright async support available")
    print("[OK] All Python imports successful")

finally:
    loop.close()
PYTHON

# ============================================================
# Verify media processing dependencies
# ============================================================

RUN ffmpeg -version > /dev/null && \
    ffprobe -version > /dev/null && \
    mediainfo --Version && \
    echo "[OK] FFmpeg verified" && \
    echo "[OK] FFprobe verified" && \
    echo "[OK] MediaInfo verified"

# ============================================================
# Chromium offline browser test
# No external website is accessed
# ============================================================

RUN python - <<'PYTHON'
import asyncio

from playwright.async_api import async_playwright


async def browser_test():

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
                accept_downloads=True,
            )

            page = await context.new_page()

            page.set_default_timeout(10000)

            await page.set_content(
                """
                <!DOCTYPE html>
                <html>
                <head>
                    <title>DiskwalaV1 V16</title>
                </head>
                <body>

                    <button id="download">
                        Download (125 MB)
                    </button>

                    <div id="result"></div>

                    <script>

                    document.getElementById(
                        "download"
                    ).addEventListener(
                        "click",
                        function() {
                            document.getElementById(
                                "result"
                            ).textContent = "SUCCESS";
                        }
                    );

                    </script>

                </body>
                </html>
                """
            )

            title = await page.title()

            if title != "DiskwalaV1 V16":
                raise RuntimeError(
                    "Chromium rendering failed"
                )

            button = page.locator("#download")

            if not await button.is_visible():
                raise RuntimeError(
                    "Download button not visible"
                )

            if not await button.is_enabled():
                raise RuntimeError(
                    "Download button is disabled"
                )

            await button.click(timeout=10000)

            result = await page.locator(
                "#result"
            ).inner_text()

            if result != "SUCCESS":
                raise RuntimeError(
                    "Browser interaction failed"
                )

            print("[OK] Chromium launched")
            print("[OK] HTML rendering verified")
            print("[OK] JavaScript execution verified")
            print("[OK] Browser interaction verified")

            await context.close()

        finally:
            await browser.close()


asyncio.run(browser_test())

print("[OK] Offline Chromium test completed")
PYTHON

# ============================================================
# Copy application source code
# ============================================================

COPY . /app/

# ============================================================
# Create runtime directories
# ============================================================

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/logs

# ============================================================
# Verify repository files
# ============================================================

RUN set -eu; \
    for file in \
        /app/bot.py \
        /app/requirements.txt \
        /app/fix_r15.py \
        /app/fix_r16.py \
        /app/core/client.py \
        /app/handlers/resolver.py \
        /app/handlers/download.py \
        /app/handlers/uploader.py \
        /app/handlers/toolkits.py; \
    do \
        if [ ! -s "$file" ]; then \
            echo "[ERROR] Missing or empty file: $file"; \
            exit 1; \
        fi; \
        echo "[OK] Found: $file"; \
    done

# ============================================================
# Verify original Python syntax
# ============================================================

RUN python -m compileall -q \
    /app/bot.py \
    /app/fix_r15.py \
    /app/fix_r16.py \
    /app/core \
    /app/handlers

# ============================================================
# STEP 1: Install Browser Recovery V15
# ============================================================

RUN echo "==================================================" && \
    echo "INSTALLING DISKWALA BROWSER RECOVERY V15" && \
    echo "==================================================" && \
    python -u /app/fix_r15.py

# ============================================================
# Verify V15 installation
# ============================================================

RUN python -m py_compile /app/handlers/resolver.py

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
# STEP 2: Install Browser Recovery V16
#
# Compatibility correction:
#
# The original resolver contains this statement twice:
#
# nodes = list(_file_nodes(payload))
#
# One exists inside _find_size().
# The other exists inside process_response().
#
# V16 metadata capture must only be inserted into
# process_response().
#
# Override the installer helper during this build without
# changing the GitHub source file.
# ============================================================

RUN python -u - <<'PYTHON'
import ast

from pathlib import Path
from textwrap import dedent, indent

import fix_r16


print("=" * 60)
print("INSTALLING DISKWALA BROWSER RECOVERY V16")
print("=" * 60)


original_insert_after = fix_r16.insert_after


def corrected_insert_after(source, marker, block):

    metadata_marker = (
        "nodes = list(_file_nodes(payload))"
    )

    if marker != metadata_marker:
        return original_insert_after(
            source,
            marker,
            block,
        )

    tree = ast.parse(source)

    functions = [
        node
        for node in ast.walk(tree)
        if isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
            ),
        )
        and node.name == "process_response"
    ]

    if len(functions) != 1:
        raise RuntimeError(
            "Expected exactly one process_response function. "
            f"Found {len(functions)}"
        )

    function = functions[0]

    matches = []

    for node in ast.walk(function):

        if not isinstance(node, ast.Assign):
            continue

        if len(node.targets) != 1:
            continue

        target = node.targets[0]

        if not isinstance(target, ast.Name):
            continue

        if target.id != "nodes":
            continue

        statement = ast.get_source_segment(
            source,
            node,
        )

        if not statement:
            continue

        if ast.dump(
            ast.parse(statement.strip())
        ) == ast.dump(
            ast.parse(metadata_marker)
        ):
            matches.append(node)

    if len(matches) != 1:
        raise RuntimeError(
            "Cannot uniquely identify metadata extraction "
            "inside process_response. "
            f"Found {len(matches)} matching statements."
        )

    node = matches[0]

    lines = source.splitlines(
        keepends=True
    )

    formatted = indent(
        dedent(block).strip("\n"),
        " " * node.col_offset,
    )

    lines.insert(
        node.end_lineno,
        "\n" + formatted + "\n",
    )

    updated = "".join(lines)

    ast.parse(updated)

    print(
        "[OK] V16 metadata insertion point corrected"
    )

    print(
        "[OK] Metadata capture scoped to process_response"
    )

    return updated


fix_r16.insert_after = corrected_insert_after

fix_r16.install()


resolver = Path(
    "/app/handlers/resolver.py"
)

source = resolver.read_text(
    encoding="utf-8"
)

compile(
    source,
    str(resolver),
    "exec",
)

print("[OK] V16 resolver compilation successful")
print("[OK] V16 installer completed")
PYTHON

# ============================================================
# Verify V16 syntax
# ============================================================

RUN python -m py_compile \
    /app/handlers/resolver.py \
    /app/fix_r15.py \
    /app/fix_r16.py

# ============================================================
# Verify V16 installation markers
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
# Verify duplicate installation protection
# V16 should recognize its existing installation.
# ============================================================

RUN python -u /app/fix_r16.py

# ============================================================
# Verify resolver structure and compatibility
# ============================================================

RUN python - <<'PYTHON'
import ast

from pathlib import Path


path = Path("/app/handlers/resolver.py")

source = path.read_text(
    encoding="utf-8"
)

tree = ast.parse(
    source,
    filename=str(path),
)

compile(
    source,
    str(path),
    "exec",
)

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
    "v16_allowed_url",
    "v16_store_candidate",
    "v16_http_diagnostic",
}

missing = required_functions - all_functions

if missing:
    raise RuntimeError(
        "Missing resolver functions: "
        + ", ".join(sorted(missing))
    )

classes = {
    node.name
    for node in tree.body
    if isinstance(node, ast.ClassDef)
}

required_classes = {
    "DiskwalaResolver",
    "ResolveError",
}

missing_classes = required_classes - classes

if missing_classes:
    raise RuntimeError(
        "Missing classes: "
        + ", ".join(sorted(missing_classes))
    )

for version in ("V15", "V16"):

    marker = (
        "# DISKWALA_BROWSER_RECOVERY_"
        + version
    )

    count = source.count(marker)

    if count != 1:
        raise RuntimeError(
            f"{version} installation count invalid: "
            f"{count}"
        )

    print(
        f"[OK] {version} installed exactly once"
    )


def get_function(name):

    matches = [
        node
        for node in ast.walk(tree)
        if isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
            ),
        )
        and node.name == name
    ]

    if len(matches) != 1:
        raise RuntimeError(
            f"Invalid function count for {name}"
        )

    return ast.get_source_segment(
        source,
        matches[0],
    )


process_response = get_function(
    "process_response"
)

find_size = get_function(
    "_find_size"
)

click_handler = get_function(
    "v15_click_download"
)

download_handler = get_function(
    "v15_download_received"
)

if "v16_file_info.update" not in process_response:
    raise RuntimeError(
        "V16 metadata capture missing from process_response"
    )

if "v16_file_info" in find_size:
    raise RuntimeError(
        "V16 metadata incorrectly inserted into _find_size"
    )

if "V16 CONTROL SCAN" not in click_handler:
    raise RuntimeError(
        "V16 control scanning missing"
    )

if "v16_store_candidate" not in download_handler:
    raise RuntimeError(
        "V16 download event recovery missing"
    )

print("[OK] Resolver classes verified")
print("[OK] Original resolver functions preserved")
print("[OK] Browser recovery functions verified")
print("[OK] Metadata capture location verified")
print("[OK] Download event handler verified")
print("[OK] Dynamic control scanning verified")
print("[OK] Duplicate installation check passed")
PYTHON

# ============================================================
# Offline resolver metadata tests
#
# No Telegram, MongoDB or DiskWala connection is required.
# Synthetic URL validation is used only within these tests.
# Runtime validation is not modified.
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


path = Path(
    "/app/handlers/resolver.py"
)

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

selected = []

for node in tree.body:

    if (
        isinstance(node, ast.FunctionDef)
        and node.name in function_names
    ):
        selected.append(node)

    elif isinstance(node, ast.Assign):

        if any(
            isinstance(target, ast.Name)
            and target.id in constant_names
            for target in node.targets
        ):
            selected.append(node)

module = ast.Module(
    body=selected,
    type_ignores=[],
)

namespace = {
    "json": json,
    "os": os,
    "re": re,
    "urljoin": urljoin,
    "urlsplit": urlsplit,
    "unquote": unquote,
    "log": logging.getLogger(
        "resolver-offline-test"
    ),
    "_valid_file_url": lambda url, share=None: (
        isinstance(url, str)
        and url.startswith(
            "https://example.invalid/"
        )
    ),
}

exec(
    compile(
        module,
        "<resolver-offline-test>",
        "exec",
    ),
    namespace,
)

normalize = namespace["_normalize_payload"]

candidates = namespace["_file_candidates"]

find_size = namespace["_find_size"]

test_url = "https://example.invalid/file.mp4"


# Test 1: Standard file metadata

payload = {
    "success": True,
    "data": {
        "fileInfo": {
            "name": "test.mp4",
            "url": test_url,
            "size": 123456,
        }
    },
}

result = list(candidates(payload))

assert len(result) == 1

assert result[0]["url"] == test_url

assert find_size(payload) == 123456

print("[OK] Standard metadata test passed")


# Test 2: Nested metadata

nested = {
    "data": {
        "result": {
            "fileDetails": {
                "fileName": "nested.mp4",
                "downloadUrl": test_url,
                "fileSize": "123456",
            }
        }
    }
}

result = list(candidates(nested))

assert len(result) == 1

assert result[0]["url"] == test_url

print("[OK] Nested metadata test passed")


# Test 3: JSON encoded metadata

encoded = {
    "data": json.dumps(payload),
}

result = list(
    candidates(normalize(encoded))
)

assert len(result) == 1

assert result[0]["url"] == test_url

print("[OK] Encoded metadata test passed")


# Test 4: Relative download URL

relative = {
    "fileInfo": {
        "name": "relative.mp4",
        "url": "/file.mp4",
    }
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


# Test 5: Ignore unrelated URLs

unrelated = {
    "advertisement": {
        "url": test_url
    }
}

assert not list(candidates(unrelated))

print("[OK] Unrelated URL rejection passed")


# Test 6: Actual R13-05 metadata shape

metadata_only = {
    "fileInfo": {
        "_id": "offline-test",
        "extension": "mp4",
        "name": "example.mp4",
        "size": 123456789,
        "type": "video",
    },
    "uploader": {},
}

result = list(
    candidates(metadata_only)
)

assert result == []

assert find_size(
    metadata_only
) == 123456789

print("[OK] Metadata-only response handled correctly")
print("[OK] No fake download URL generated")


# Test 7: Download URL attached to saved metadata

recovered = {
    "fileInfo": dict(
        metadata_only["fileInfo"]
    )
}

recovered["fileInfo"]["download_url"] = test_url

result = list(
    candidates(recovered)
)

assert len(result) == 1

assert result[0]["url"] == test_url

assert find_size(
    recovered
) == 123456789

print("[OK] Recovered metadata structure verified")


# Test 8: Signed URL preservation

signed_url = (
    "https://example.invalid/file.mp4"
    "?signature=abc%2F123%3D&expires=9999999999"
)

signed = {
    "fileInfo": {
        "name": "signed.mp4",
        "downloadUrl": signed_url,
        "size": 123456,
    }
}

result = list(
    candidates(signed)
)

assert len(result) == 1

assert result[0]["url"] == signed_url

print("[OK] Signed URL preservation passed")


# Test 9: Invalid URL rejection

invalid = {
    "fileInfo": {
        "name": "invalid.mp4",
        "size": 123456,
        "downloadUrl": "javascript:alert(1)",
    }
}

assert not list(
    candidates(invalid)
)

print("[OK] Invalid URL test passed")

print("=" * 60)
print("ALL OFFLINE METADATA TESTS PASSED")
print("=" * 60)
PYTHON

# ============================================================
# Final application syntax verification
# ============================================================

RUN python -m compileall -q -f \
    /app/bot.py \
    /app/core \
    /app/handlers

# ============================================================
# Remove installer backup files and Python cache
# ============================================================

RUN rm -f \
    /app/handlers/resolver.py.before-v15 \
    /app/handlers/resolver.py.before-v16 \
    && find /app -type d -name "__pycache__" \
       -prune -exec rm -rf '{}' +

# ============================================================
# Final build verification
# ============================================================

RUN echo "==================================================" && \
    echo "DISKWALAV1 V16 BUILD COMPLETE" && \
    echo "==================================================" && \
    echo "[OK] Python 3.11 verified" && \
    echo "[OK] Python packages verified" && \
    echo "[OK] Chromium installed" && \
    echo "[OK] Chromium offline test passed" && \
    echo "[OK] Playwright installed" && \
    echo "[OK] FFmpeg available" && \
    echo "[OK] FFprobe available" && \
    echo "[OK] MediaInfo available" && \
    echo "[OK] V15 browser recovery installed" && \
    echo "[OK] V16 browser recovery installed" && \
    echo "[OK] Metadata insertion point verified" && \
    echo "[OK] Download event handler verified" && \
    echo "[OK] Dynamic browser controls installed" && \
    echo "[OK] HTTP diagnostics installed" && \
    echo "[OK] Offline metadata tests passed" && \
    echo "[OK] Resolver syntax verified" && \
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
