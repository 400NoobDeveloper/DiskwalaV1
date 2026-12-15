# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# DiskwalaV1 - Resolver Recovery V12
# ============================================================

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# ============================================================
# Performance configuration
# ============================================================

ENV DW_RESOLVE_TIMEOUT=75 \
    DW_DATABASE_TIMEOUT=10 \
    DW_QUEUE_TIMEOUT=120 \
    DW_FIRST_BYTE_TIMEOUT=60 \
    DW_DOWNLOAD_CONNECTIONS=16 \
    DW_FORCE_MAX_SPEED=1 \
    DW_CONNECT_TIMEOUT=15 \
    DW_READ_TIMEOUT=45 \
    DW_DOWNLOAD_RETRIES=3 \
    DW_REFRESH_ATTEMPTS=2 \
    DW_PROGRESS_INTERVAL=5 \
    DW_BROWSER_WAIT=25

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
# Python dependencies
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN python -m pip install --upgrade pip setuptools wheel

RUN python -m pip install \
    --no-cache-dir \
    -r /app/requirements.txt

RUN python -m pip check

# ============================================================
# Chromium browser
# ============================================================

RUN python -m playwright install --with-deps chromium

# ============================================================
# Copy repository
# ============================================================

COPY . /app/

# ============================================================
# DISKWALA BROWSER RECOVERY V15
# ============================================================

RUN test -f /app/fix_r15.py

RUN python -u /app/fix_r15.py

RUN python -m py_compile /app/handlers/resolver.py

RUN grep -Fq \
    "DISKWALA_BROWSER_RECOVERY_V15" \
    /app/handlers/resolver.py

RUN grep -Fq \
    "V15 BROWSER RECOVERY ACTIVE" \
    /app/handlers/resolver.py

RUN grep -Fq \
    "V15 DOWNLOAD ACTION" \
    /app/handlers/resolver.py

RUN grep -Fq \
    "V15 HTTP ERROR" \
    /app/handlers/resolver.py

RUN echo "========================================" && \
    echo "DISKWALA V15 BROWSER RECOVERY INSTALLED" && \
    echo "Browser context monitoring enabled" && \
    echo "Dynamic download detection enabled" && \
    echo "HTTP diagnostics enabled" && \
    echo "Existing resolver validation preserved" && \
    echo "========================================"

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/logs

RUN test -f /app/bot.py && \
    test -f /app/handlers/resolver.py && \
    test -f /app/handlers/download.py && \
    test -f /app/handlers/uploader.py && \
    test -f /app/handlers/toolkits.py && \
    test -f /app/core/client.py

RUN ffmpeg -version && ffprobe -version

# ============================================================
# Resolver Recovery V12
# ============================================================

RUN python - <<'PYTHON'

import ast
import os
from pathlib import Path

ROOT = Path("/app")
RESOLVER = ROOT / "handlers" / "resolver.py"

source = RESOLVER.read_text(encoding="utf-8")

MARKER = "# DISKWALA_RESOLVER_RECOVERY_V12"

print("=" * 60)
print("INSTALLING DISKWALA RESOLVER RECOVERY V12")
print("=" * 60)

if MARKER in source:
    print("V12 already installed")
    raise SystemExit(0)

if 'VERSION = "11.0"' not in source:
    raise RuntimeError(
        "This Dockerfile requires the repository's V11 resolver."
    )


def replace_once(text, old, new):
    count = text.count(old)

    if count != 1:
        raise RuntimeError(
            "Expected exactly one matching section: "
            + repr(old[:100])
            + f"; found {count}"
        )

    return text.replace(old, new, 1)


def replace_block(text, start_marker, end_marker, replacement):
    if text.count(start_marker) != 1:
        raise RuntimeError(
            "Missing or duplicate start marker: "
            + repr(start_marker)
        )

    start = text.index(start_marker)

    try:
        end = text.index(end_marker, start)
    except ValueError:
        raise RuntimeError(
            "Missing end marker: "
            + repr(end_marker)
        )

    return text[:start] + replacement + text[end:]


# ============================================================
# 1. Resolver version
# ============================================================

source = replace_once(
    source,
    'VERSION = "11.0"',
    'VERSION = "12.0"',
)

print("[OK] Resolver version updated")


# ============================================================
# 2. Improve metadata extraction
# ============================================================

metadata_code = '''
def _file_nodes(payload):
    """
    Recognize explicitly identified file dictionaries
    and nested dictionaries containing file metadata.
    """

    seen = set()

    file_keys = (
        "fileInfo",
        "file_info",
        "file",
        "fileDetails",
        "file_details",
    )

    metadata_keys = (
        "size",
        "sizeBytes",
        "size_bytes",
        "fileSize",
        "file_size",
        "fileSizeBytes",
        "file_size_bytes",
        "mimeType",
        "mime_type",
        "extension",
        "mime",
    )

    explicit_url_keys = (
        "download_url",
        "downloadUrl",
        "downloadURL",
        "download_link",
        "downloadLink",
        "direct_download_url",
        "directDownloadUrl",
        "direct_url",
        "directUrl",
        "direct_link",
        "directLink",
        "file_url",
        "fileUrl",
        "file_link",
        "fileLink",
    )

    for node in _walk(payload):

        for key in file_keys:
            child = node.get(key)

            if not isinstance(child, dict):
                continue

            if id(child) in seen:
                continue

            seen.add(id(child))
            yield child

        if id(node) in seen:
            continue

        has_name = any(
            isinstance(node.get(key), str)
            and node.get(key).strip()
            for key in NAME_KEYS
        )

        has_metadata = any(
            key in node
            for key in metadata_keys
        )

        has_explicit_url = any(
            isinstance(node.get(key), str)
            and node.get(key).strip()
            for key in explicit_url_keys
        )

        if has_name and has_metadata and has_explicit_url:
            seen.add(id(node))
            yield node

        elif (
            node is payload
            and has_name
            and has_metadata
        ):
            seen.add(id(node))
            yield node


'''

source = replace_block(
    source,
    "def _file_nodes(payload):",
    "def _file_candidates(payload, share_url=None):",
    metadata_code,
)

print("[OK] Nested file metadata recognition updated")


# ============================================================
# 3. Support JSON responses from GET and POST
# ============================================================

old_method = '''                    if response.request.method != "GET":
                        if not is_metadata:
                            return
'''

new_method = '''                    method = response.request.method.upper()

                    if method not in ("GET", "POST"):
                        return

                    if method == "POST" and not is_metadata:
                        if (
                            "json" not in mime
                            or resource_type not in ("xhr", "fetch")
                            or not _host_matches(_safe_host(url))
                        ):
                            return

'''

source = replace_once(
    source,
    old_method,
    new_method,
)

print("[OK] GET and POST JSON handling enabled")


# ============================================================
# 4. Improve metadata diagnostics
# ============================================================

old_json = '''                        try:
                            payload = await response.json()

                        except Exception:
                            return
'''

new_json = '''                        try:
                            payload = await response.json()

                        except Exception as exc:
                            if is_metadata:
                                log.warning(
                                    "V12 METADATA JSON ERROR | "
                                    "status=%d type=%s error=%s",
                                    status,
                                    mime,
                                    type(exc).__name__,
                                )
                            return

                        if is_metadata:
                            log.info(
                                "V12 METADATA PARSED | "
                                "status=%d format=%s",
                                status,
                                type(payload).__name__,
                            )

'''

source = replace_once(
    source,
    old_json,
    new_json,
)

print("[OK] Metadata diagnostics installed")


# ============================================================
# 5. Recognize additional file metadata containers
# ============================================================

file_check = '''                        if not is_metadata:
                            has_file_info = any(
                                any(
                                    isinstance(node.get(key), dict)
                                    for key in (
                                        "fileInfo",
                                        "file_info",
                                        "file",
                                        "fileDetails",
                                        "file_details",
                                    )
                                )
                                for node in _walk(payload)
                            )

                            if not has_file_info:
                                has_file_info = any(
                                    candidate["field"] in (
                                        "download_url",
                                        "downloadUrl",
                                        "downloadURL",
                                        "download_link",
                                        "downloadLink",
                                        "direct_download_url",
                                        "directDownloadUrl",
                                        "direct_url",
                                        "directUrl",
                                        "file_url",
                                        "fileUrl",
                                    )
                                    for candidate in candidates
                                )

                            if not has_file_info:
                                return

'''

source = replace_block(
    source,
    "                        if not is_metadata:\n"
    "                            has_file_info = any(",
    "                        for candidate in candidates:",
    file_check,
)

print("[OK] File container recognition updated")


# ============================================================
# 6. Report rejected metadata without exposing private data
# ============================================================

old_candidates = '''                        if not candidates:
                            return
'''

new_candidates = '''                        if not candidates:
                            if is_metadata:
                                nodes = list(_file_nodes(payload))

                                url_fields = sorted({
                                    key
                                    for node in nodes
                                    for key in DIRECT_URL_KEYS
                                    if key in node
                                })

                                log.warning(
                                    "V12 NO VALID CANDIDATES | "
                                    "file_nodes=%d url_fields=%s",
                                    len(nodes),
                                    ",".join(url_fields) or "none",
                                )

                            return
'''

source = replace_once(
    source,
    old_candidates,
    new_candidates,
)

print("[OK] Candidate diagnostics installed")


# ============================================================
# 7. Browser waiting engine
# ============================================================

browser_wait = '''
                loop = asyncio.get_running_loop()

                try:
                    browser_wait = int(
                        os.getenv("DW_BROWSER_WAIT", "25")
                    )
                except (ValueError, TypeError):
                    browser_wait = 25

                browser_wait = max(
                    8,
                    min(40, browser_wait),
                )

                deadline = loop.time() + browser_wait

                def has_usable_metadata():
                    for entry in reversed(captured_temp_info):
                        candidate = entry.get("candidate") or {}
                        candidate_url = candidate.get("url")

                        if not candidate_url:
                            continue

                        if (
                            candidate_url in failed_urls
                            and candidate_url not in observed_files
                        ):
                            continue

                        if _valid_file_url(
                            candidate_url,
                            share_url,
                        ):
                            return True

                    return False

                def has_verified_attachment():
                    for media_url in captured_media_urls:
                        observed = observed_files.get(media_url)

                        if not observed:
                            continue

                        if media_url in failed_urls:
                            continue

                        if not observed.get("attachment"):
                            continue

                        if not _host_matches(
                            _safe_host(media_url)
                        ):
                            continue

                        if _valid_file_url(
                            media_url,
                            share_url,
                        ):
                            return True

                    return False

                async def wait_for_file(seconds):
                    until = min(
                        deadline,
                        loop.time() + seconds,
                    )

                    while loop.time() < until:
                        if has_usable_metadata():
                            return True

                        await asyncio.sleep(0.25)

                    return has_usable_metadata()

                log.info(
                    "V12 BROWSER WAIT START | seconds=%d",
                    browser_wait,
                )

                ready = await wait_for_file(3)

                selectors = (
                    "button:has-text('Download')",
                    "a:has-text('Download')",
                    "button:has-text('Watch')",
                    "button:has-text('Play')",
                )

                if not ready and not has_verified_attachment():

                    for selector in selectors:

                        if loop.time() >= deadline:
                            break

                        if has_usable_metadata():
                            break

                        if has_verified_attachment():
                            break

                        try:
                            element = page.locator(
                                selector
                            ).first

                            if not await element.is_visible():
                                continue

                            if not await element.is_enabled():
                                continue

                            log.info(
                                "V12 SHARE PAGE ACTION | selector=%s",
                                selector,
                            )

                            await element.click(
                                timeout=2000,
                            )

                            ready = await wait_for_file(2)

                            if ready:
                                break

                        except asyncio.CancelledError:
                            raise

                        except PlaywrightError as exc:
                            log.info(
                                "V12 PAGE ACTION SKIPPED | "
                                "error=%s",
                                type(exc).__name__,
                            )

                attachment_seen = None

                while loop.time() < deadline:

                    if has_usable_metadata():
                        break

                    if has_verified_attachment():

                        if attachment_seen is None:
                            attachment_seen = loop.time()

                        if loop.time() - attachment_seen >= 3:
                            break

                    await asyncio.sleep(0.25)

                log.info(
                    "V12 BROWSER COMPLETE | "
                    "metadata=%d media=%d rejected=%d "
                    "statuses=%s",
                    len(captured_temp_info),
                    len(captured_media_urls),
                    len(failed_urls),
                    metadata_statuses[-10:],
                )

'''

source = replace_block(
    source,
    "                await page.wait_for_timeout(5_000)",
    "                # Check browser performance resources.",
    browser_wait,
)

print("[OK] Browser waiting engine installed")


# ============================================================
# 8. Improve response error visibility
# ============================================================

source = source.replace(
    'log.debug(\n'
    '                        "V11 RESPONSE SKIPPED | error=%s",',
    'log.warning(\n'
    '                        "V12 RESPONSE SKIPPED | error=%s",',
)

# ============================================================
# 9. Improve generic resolution error
# ============================================================

old_error = '''                raise ResolveError(
                    "DiskWala did not return a usable "
                    "file download URL. Check that the "
                    "original link still works."
                )
'''

new_error = '''                if captured_temp_info:
                    raise ResolveError(
                        "DiskWala returned file information, "
                        "but the download URL was rejected. "
                        "Please try again later. [R12-03]"
                    )

                if captured_media_urls:
                    raise ResolveError(
                        "DiskWala returned media but no verified "
                        "downloadable file. [R12-02]"
                    )

                if metadata_statuses:
                    raise ResolveError(
                        "DiskWala returned a response without "
                        "valid downloadable file information. "
                        "[R12-01]"
                    )

                raise ResolveError(
                    "No DiskWala file metadata was received. "
                    "Please check the share link and permissions. "
                    "[R12-00]"
                )
'''

source = replace_once(
    source,
    old_error,
    new_error,
)

print("[OK] Diagnostic error codes installed")


# ============================================================
# 10. Update resolver logging
# ============================================================

source = source.replace(
    '"V11 ',
    '"V12 ',
)

source = source.rstrip() + "\n\n" + MARKER + "\n"

# ============================================================
# 11. Validate before saving
# ============================================================

ast.parse(source, filename=str(RESOLVER))

compile(
    source,
    str(RESOLVER),
    "exec",
)

temporary = RESOLVER.with_suffix(".py.tmp")

temporary.write_text(
    source,
    encoding="utf-8",
)

os.replace(
    temporary,
    RESOLVER,
)

print("=" * 60)
print("DISKWALA RESOLVER RECOVERY V12 INSTALLED")
print("Resolver version: 12.0")
print("Overall timeout: 75 seconds by default")
print("Browser waiting: 25 seconds by default")
print("Nested metadata: enabled")
print("POST JSON responses: enabled")
print("URL safety validation: preserved")
print("Diagnostic errors: enabled")
print("Python syntax validation: passed")
print("=" * 60)

PYTHON

# ============================================================
# Validate installed resolver
# ============================================================

RUN grep -q \
    "DISKWALA_RESOLVER_RECOVERY_V12" \
    /app/handlers/resolver.py

RUN grep -q \
    "V12 BROWSER COMPLETE" \
    /app/handlers/resolver.py

# ============================================================
# Validate Python source files
# ============================================================

RUN python -m compileall -q \
    /app/bot.py \
    /app/handlers \
    /app/core

# ============================================================
# Test Chromium installation
# ============================================================

RUN python - <<'PYTHON'

import asyncio
from playwright.async_api import async_playwright


async def main():
    async with async_playwright() as playwright:

        browser = await playwright.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )

        try:
            page = await browser.new_page()

            await page.set_content(
                "<html><head>"
                "<title>DiskWala V12</title>"
                "</head><body>OK</body></html>"
            )

            title = await page.title()

            if title != "DiskWala V12":
                raise RuntimeError(
                    "Chromium rendering test failed"
                )

            print("[OK] Chromium browser working")

        finally:
            await browser.close()


asyncio.run(main())

PYTHON

# ============================================================
# Cleanup
# ============================================================

RUN find /app \
    -type d \
    -name "__pycache__" \
    -prune \
    -exec rm -rf {} +

RUN echo "========================================" && \
    echo "DISKWALA V12 BUILD COMPLETE" && \
    echo "========================================"

# ============================================================
# Start Telegram bot
# ============================================================

EXPOSE 10000

CMD ["python", "-u", "/app/bot.py"]
