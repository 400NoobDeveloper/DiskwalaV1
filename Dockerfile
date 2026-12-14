# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# DiskwalaV1 - Speed and Recovery V8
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

ENV DW_RESOLVE_TIMEOUT=30 \
    DW_DATABASE_TIMEOUT=8 \
    DW_QUEUE_TIMEOUT=120 \
    DW_FIRST_BYTE_TIMEOUT=60 \
    DW_DOWNLOAD_CONNECTIONS=16 \
    DW_FORCE_MAX_SPEED=1 \
    DW_CONNECT_TIMEOUT=12 \
    DW_READ_TIMEOUT=35 \
    DW_DOWNLOAD_RETRIES=3 \
    DW_REFRESH_ATTEMPTS=1 \
    DW_PROGRESS_INTERVAL=5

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
# Python packages
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN python -m pip install --upgrade \
    pip setuptools wheel

RUN python -m pip install \
    --no-cache-dir \
    -r /app/requirements.txt

RUN python -m pip check

# ============================================================
# Chromium
# ============================================================

RUN python -m playwright install --with-deps chromium

# ============================================================
# Repository
# ============================================================

COPY . /app/

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/logs

RUN test -f /app/bot.py && \
    test -f /app/handlers/download.py && \
    test -f /app/handlers/resolver.py && \
    test -f /app/handlers/uploader.py && \
    test -f /app/handlers/toolkits.py && \
    test -f /app/core/client.py

RUN ffmpeg -version && ffprobe -version

# ============================================================
# Preserve earlier file size patch if present
# ============================================================

RUN if [ -f /app/fix_size.py ] && \
    grep -q "DISKWALA_FILE_SIZE_RECOVERY_V7" \
    /app/fix_size.py; then \
        echo "Installing existing V7 size recovery"; \
        python -u /app/fix_size.py; \
    else \
        echo "Using repository file size validation"; \
    fi

# ============================================================
# Install Speed Engine V8
# ============================================================

RUN python - <<'PYTHON'

import ast
import re
from pathlib import Path

ROOT = Path("/app")

BOT = ROOT / "bot.py"
DOWNLOAD = ROOT / "handlers/download.py"
RESOLVER = ROOT / "handlers/resolver.py"
UPLOADER = ROOT / "handlers/uploader.py"

MARKER = "# DISKWALA_SPEED_ENGINE_V8"

print("=" * 65)
print("DISKWALA SPEED ENGINE V8")
print("=" * 65)


def read(path):
    return path.read_text(encoding="utf-8")


def validate(source, path):
    ast.parse(source, filename=str(path))
    compile(source, str(path), "exec")


def replace_once(source, old, new):
    count = source.count(old)

    if count != 1:
        raise RuntimeError(
            f"Expected one source match, found {count}: "
            f"{old[:100]!r}"
        )

    return source.replace(old, new, 1)


def replace_assignment(source, key, value):
    tree = ast.parse(source)

    matches = []

    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue

        for target in node.targets:
            if (
                isinstance(target, ast.Name)
                and target.id == key
            ):
                matches.append(node)

    if len(matches) != 1:
        raise RuntimeError(
            f"Cannot locate configuration: {key}"
        )

    node = matches[0]

    lines = source.splitlines(keepends=True)

    lines[node.lineno - 1:node.end_lineno] = [
        f"{key} = {value}\n"
    ]

    return "".join(lines)


def replace_function(source, name, replacement):
    tree = ast.parse(source)

    matches = [
        node for node in tree.body
        if isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef),
        )
        and node.name == name
    ]

    if len(matches) != 1:
        raise RuntimeError(
            f"Cannot locate function: {name}"
        )

    node = matches[0]

    lines = source.splitlines(keepends=True)

    lines[node.lineno - 1:node.end_lineno] = [
        replacement.strip("\n") + "\n"
    ]

    return "".join(lines)


def replace_class(source, name, replacement):
    tree = ast.parse(source)

    matches = [
        node for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name == name
    ]

    if len(matches) != 1:
        raise RuntimeError(
            f"Cannot locate class: {name}"
        )

    node = matches[0]

    lines = source.splitlines(keepends=True)

    lines[node.lineno - 1:node.end_lineno] = [
        replacement.strip("\n") + "\n"
    ]

    return "".join(lines)


def add_import(source, name):
    tree = ast.parse(source)

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == name and alias.asname is None:
                    return source

    index = 0

    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        index = tree.body[0].end_lineno

    for node in tree.body:
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
        ):
            index = node.end_lineno

    lines = source.splitlines(keepends=True)
    lines.insert(index, f"import {name}\n")

    return "".join(lines)


sources = {
    path: read(path)
    for path in (BOT, DOWNLOAD, RESOLVER, UPLOADER)
}

if all(MARKER in source for source in sources.values()):
    print("Speed Engine V8 already installed.")
    raise SystemExit(0)

if any(MARKER in source for source in sources.values()):
    raise RuntimeError(
        "Partial V8 installation found. "
        "Restore the original source files first."
    )

# ============================================================
# 1. Downloader settings
# ============================================================

source = sources[DOWNLOAD]

source = add_import(source, "os")

download_settings = {
    "MAX_CONNECTIONS": "16",
    "MAX_RETRIES": (
        'max(1, min(5, int(os.getenv('
        '"DW_DOWNLOAD_RETRIES", "3"))))'
    ),
    "CONNECT_TIMEOUT": (
        'max(5, min(60, int(os.getenv('
        '"DW_CONNECT_TIMEOUT", "12"))))'
    ),
    "READ_TIMEOUT": (
        'max(15, min(180, int(os.getenv('
        '"DW_READ_TIMEOUT", "35"))))'
    ),
    "BLOCK_SIZE": "1024 * 1024",
    "MIN_SPLIT_SIZE": "8 * 1024 * 1024",
    "MIN_SEGMENT": "4 * 1024 * 1024",
    "MAX_SEGMENT": "32 * 1024 * 1024",
    "SPEED_CONNECTIONS": (
        '{"normal": 1, "fast": 8, "max": 16}'
    ),
}

for key, value in download_settings.items():
    source = replace_assignment(source, key, value)

    print("[DOWNLOAD]", key, "updated")

sources[DOWNLOAD] = source

# ============================================================
# 2. Browser resolver speed
# ============================================================

source = sources[RESOLVER]

source = add_import(source, "os")

source = replace_once(
    source,
    "    WAIT_SECONDS = 60",
    "    WAIT_SECONDS = 8",
)

source = replace_once(
    source,
    "timeout=45_000,",
    "timeout=15_000,",
)

start_marker = (
    "                await page.wait_for_timeout(5_000)"
)

end_marker = (
    "                # Check browser performance resources."
)

if (
    source.count(start_marker) != 1
    or source.count(end_marker) != 1
):
    raise RuntimeError(
        "Unsupported resolver browser wait structure."
    )

start = source.index(start_marker)
end = source.index(end_marker, start)

fast_browser_wait = '''
                # Speed V8: return as soon as useful
                # download information becomes available.

                loop = asyncio.get_running_loop()

                def has_download_info():
                    for entry in reversed(captured_temp_info):
                        try:
                            payload = entry.get("payload")

                            if _find_url(payload):
                                return True
                        except Exception:
                            continue

                    return False

                async def wait_for_result(seconds):
                    deadline = loop.time() + seconds

                    while loop.time() < deadline:
                        if has_download_info():
                            return True

                        await asyncio.sleep(0.15)

                    return has_download_info()

                ready = await wait_for_result(1.0)

                if not ready:
                    selectors = (
                        "button:has-text('Download')",
                        "a:has-text('Download')",
                        "button:has-text('Watch')",
                        "button:has-text('Play')",
                        "a:has-text('Watch')",
                        "a:has-text('Play')",
                        "[id*='download']",
                        "[class*='download']",
                    )

                    interaction_deadline = (
                        loop.time() + 4.0
                    )

                    for selector in selectors:
                        if has_download_info():
                            ready = True
                            break

                        if loop.time() >= interaction_deadline:
                            break

                        try:
                            element = page.locator(
                                selector
                            ).first

                            if not await element.is_visible():
                                continue

                            await element.click(
                                timeout=1200,
                            )

                            ready = await wait_for_result(
                                0.8
                            )

                            if ready:
                                break

                        except asyncio.CancelledError:
                            raise

                        except Exception:
                            continue

                if not ready:
                    deadline = (
                        loop.time() + self.WAIT_SECONDS
                    )

                    while loop.time() < deadline:
                        if has_download_info():
                            break

                        if captured_media_urls:
                            # Give file metadata a short
                            # chance to arrive first.
                            await wait_for_result(0.5)
                            break

                        await asyncio.sleep(0.2)

                log.info(
                    "Browser resolution phase completed "
                    "| metadata=%d media=%d",
                    len(captured_temp_info),
                    len(captured_media_urls),
                )

'''

source = (
    source[:start]
    + fast_browser_wait
    + source[end:]
)

# Avoid including private response data in Telegram errors.
diagnostic_start = (
    "        # 4. Return a useful diagnostic error."
)

diagnostic_end = (
    "    async def resolve(self, share_url):"
)

if (
    diagnostic_start in source
    and diagnostic_end in source
):
    start = source.index(diagnostic_start)
    end = source.index(diagnostic_end, start)

    source = (
        source[:start]
        + '''
        log.warning(
            "No usable download URL | "
            "metadata=%d json=%d media=%d",
            len(captured_temp_info),
            len(captured_payloads),
            len(captured_media_urls),
        )

        raise ResolveError(
            "DiskWala did not return a downloadable file. "
            "Please check whether the link is still available."
        )

'''
        + source[end:]
    )

# Bound browser resolution for initial requests and URL refresh.

source = replace_function(
    source,
    "resolve",
    '''
async def resolve(url):
    timeout = max(
        10,
        min(
            90,
            int(os.getenv("DW_RESOLVE_TIMEOUT", "30")),
        ),
    )

    started = asyncio.get_running_loop().time()

    try:
        async with asyncio.timeout(timeout):
            engine = DiskwalaResolver()
            result = await engine.resolve(url)

        elapsed = (
            asyncio.get_running_loop().time() - started
        )

        log.info(
            "V8 RESOLVE SUCCESS | seconds=%.2f",
            elapsed,
        )

        return result

    except asyncio.CancelledError:
        raise

    except TimeoutError as exc:
        log.warning(
            "V8 RESOLVE TIMEOUT | seconds=%d",
            timeout,
        )

        raise ResolveError(
            f"Link checking timed out after {timeout} seconds. "
            "The source server may be slow or unavailable. "
            "Please try again."
        ) from exc
''',
)

sources[RESOLVER] = source

print("[OK] Browser resolver optimized")

# ============================================================
# 3. Bot recovery settings
# ============================================================

source = sources[BOT]

source = add_import(source, "os")

source = replace_assignment(
    source,
    "MAX_REFRESH_ATTEMPTS",
    'max(1, min(3, int(os.getenv('
    '"DW_REFRESH_ATTEMPTS", "1"))))',
)

source = replace_assignment(
    source,
    "REFRESH_DELAYS",
    "(1, 2, 4)",
)

sources[BOT] = source

print("[OK] URL recovery attempts optimized")

# ============================================================
# 4. Telegram progress engine
# ============================================================

source = sources[UPLOADER]

source = add_import(source, "os")
source = add_import(source, "time")
source = add_import(source, "asyncio")

reporter_code = '''
class _Reporter:
    """
    Non-blocking Telegram progress reporter.

    Only one progress edit may run at a time.
    Download and upload callbacks do not wait for
    Telegram message edits.
    """

    def __init__(
        self,
        bot,
        chat_id,
        message_id,
        job_id,
    ):
        self.bot = bot
        self.chat_id = chat_id
        self.message_id = message_id
        self.job_id = job_id

        self.action = ""
        self.name = ""
        self.position = ""

        self.meter = toolkits.SpeedMeter()

        self.interval = max(
            3,
            int(os.getenv("DW_PROGRESS_INTERVAL", "5")),
        )

        self.last_edit = 0.0
        self.pending = None
        self.closed = False

    def phase(self, action, name, position=""):
        self.action = action
        self.name = name
        self.position = position

        self.meter = toolkits.SpeedMeter()

        self.last_edit = 0.0

    async def _edit(self, text):
        try:
            async with asyncio.timeout(5):
                await _safe_edit(
                    self.bot,
                    self.chat_id,
                    self.message_id,
                    text,
                    _cancel_markup(self.job_id),
                )

        except asyncio.CancelledError:
            raise

        except Exception as exc:
            log.debug(
                "Progress edit skipped: %s",
                type(exc).__name__,
            )

    async def status(self, text):
        if self.closed:
            return

        if self.pending and not self.pending.done():
            self.pending.cancel()

            await asyncio.gather(
                self.pending,
                return_exceptions=True,
            )

        self.pending = None

        await self._edit(text)

    async def update(self, done, total):
        if self.closed:
            return

        now = time.monotonic()

        if now - self.last_edit < self.interval:
            return

        if self.pending and not self.pending.done():
            return

        self.last_edit = now

        try:
            speed, eta = self.meter.stats(
                done,
                total,
            )

            text = toolkits.progress_text(
                self.action,
                self.name,
                done,
                total,
                speed,
                eta,
                self.position,
            )

            self.pending = asyncio.create_task(
                self._edit(text)
            )

        except Exception as exc:
            log.debug(
                "Progress formatting error: %s",
                type(exc).__name__,
            )

    async def close(self):
        self.closed = True

        if self.pending and not self.pending.done():
            self.pending.cancel()

            await asyncio.gather(
                self.pending,
                return_exceptions=True,
            )

        self.pending = None
'''

source = replace_class(
    source,
    "_Reporter",
    reporter_code,
)

print("[OK] Background progress reporting installed")

# ============================================================
# 5. Fast download and upload handler
# ============================================================

handle_item_code = '''
async def _handle_item(
    bot,
    user,
    chat_id,
    job_id,
    item,
    settings,
    reporter,
    position,
):
    name = toolkits.clean_filename(
        item.get("name"),
        "file",
    )

    path = toolkits.new_temp_path(
        job_id,
        name,
    )

    configured_connections = max(
        1,
        min(
            16,
            int(
                os.getenv(
                    "DW_DOWNLOAD_CONNECTIONS",
                    "16",
                )
            ),
        ),
    )

    force_max = os.getenv(
        "DW_FORCE_MAX_SPEED",
        "1",
    ).lower() in ("1", "true", "yes", "on")

    if force_max:
        connections = configured_connections
    else:
        connections = min(
            configured_connections,
            download.SPEED_CONNECTIONS.get(
                settings.get("speed_mode"),
                8,
            ),
        )

    first_timeout = max(
        15,
        min(
            180,
            int(
                os.getenv(
                    "DW_FIRST_BYTE_TIMEOUT",
                    "60",
                )
            ),
        ),
    )

    try:
        reporter.phase(
            "Downloading",
            name,
            position,
        )

        await reporter.status(
            "⬇️ Starting download...\\n\\n"
            f"📁 File: {name[:150]}\\n"
            f"⚡ Maximum connections: {connections}\\n"
            "🔗 Connecting to file server..."
        )

        log.info(
            "V8 DOWNLOAD START | "
            "job=%s connections=%d",
            job_id,
            connections,
        )

        started = time.monotonic()

        received_data = False

        deadline = asyncio.timeout(first_timeout)

        async def progress(done, total):
            nonlocal received_data

            if done > 0 and not received_data:
                received_data = True

                if not deadline.expired():
                    deadline.reschedule(None)

                log.info(
                    "V8 FIRST DATA | "
                    "job=%s seconds=%.2f",
                    job_id,
                    time.monotonic() - started,
                )

            await reporter.update(done, total)

        try:
            async with deadline:
                size = await download.fetch(
                    item,
                    path,
                    connections,
                    progress,
                )

        except TimeoutError as exc:
            if not received_data:
                raise JobError(
                    "The file server did not start sending "
                    f"data within {first_timeout} seconds. "
                    "Please try again later."
                ) from exc

            raise JobError(
                "The download connection timed out."
            ) from exc

        if not size or size <= 0:
            raise JobError(
                "The server returned an empty file."
            )

        actual_size = os.path.getsize(path)

        if actual_size != size:
            raise JobError(
                "The downloaded file is incomplete."
            )

        elapsed = max(
            0.001,
            time.monotonic() - started,
        )

        download_speed = (
            size / 1024 / 1024 / elapsed
        )

        log.info(
            "V8 DOWNLOAD COMPLETE | "
            "job=%s bytes=%d seconds=%.2f "
            "average=%.2f MiB/s",
            job_id,
            size,
            elapsed,
            download_speed,
        )

        await reporter.status(
            "✅ Download completed!\\n\\n"
            f"📁 File: {name[:150]}\\n"
            f"📦 Size: {toolkits.human_size(size)}\\n"
            f"⚡ Average: {download_speed:.2f} MiB/s\\n\\n"
            "⬆️ Preparing Telegram upload..."
        )

        upload_started = time.monotonic()

        await _send_file(
            bot,
            chat_id,
            path,
            name,
            size,
            item,
            settings,
            reporter,
            position,
        )

        upload_elapsed = max(
            0.001,
            time.monotonic() - upload_started,
        )

        upload_speed = (
            size / 1024 / 1024 / upload_elapsed
        )

        log.info(
            "V8 UPLOAD COMPLETE | "
            "job=%s bytes=%d seconds=%.2f "
            "average=%.2f MiB/s",
            job_id,
            size,
            upload_elapsed,
            upload_speed,
        )

        try:
            async with asyncio.timeout(8):
                limit, premium = (
                    await core_client.get_limit()
                )

                await _log_event(
                    bot,
                    user,
                    name,
                    size,
                    premium
                    and size > core_client.LIMIT_NORMAL,
                )

        except asyncio.CancelledError:
            raise

        except Exception as exc:
            log.warning(
                "Post-upload log skipped: %s",
                type(exc).__name__,
            )

    finally:
        toolkits.remove_file(path)
'''

source = replace_function(
    source,
    "_handle_item",
    handle_item_code,
)

print("[OK] Transfer speed handler installed")

# ============================================================
# 6. Link checking and job processing
# ============================================================

process_code = '''
async def _process(
    bot,
    user,
    chat_id,
    url,
    job_id,
    status_id,
):
    reporter = _Reporter(
        bot,
        chat_id,
        status_id,
        job_id,
    )

    resolve_timeout = max(
        10,
        min(
            90,
            int(os.getenv("DW_RESOLVE_TIMEOUT", "30")),
        ),
    )

    database_timeout = max(
        3,
        min(
            30,
            int(os.getenv("DW_DATABASE_TIMEOUT", "8")),
        ),
    )

    sent = 0
    errors = []

    try:
        log.info(
            "V8 LINK CHECK START | job=%s",
            job_id,
        )

        await reporter.status(
            "🔍 Checking your link...\\n\\n"
            "⚡ Fast resolver enabled\\n"
            f"⏱ Link timeout: {resolve_timeout}s\\n"
            "📡 Fetching file information..."
        )

        started = time.monotonic()

        async def load_settings():
            try:
                async with asyncio.timeout(
                    database_timeout
                ):
                    return (
                        await dbmain.get_user_settings(
                            user.id
                        )
                    )

            except TimeoutError as exc:
                raise JobError(
                    "Database settings lookup timed out. "
                    "Please try again."
                ) from exc

        async def load_items():
            try:
                async with asyncio.timeout(
                    resolve_timeout
                ):
                    return await _resolve(url)

            except TimeoutError as exc:
                raise JobError(
                    "Link checking timed out after "
                    f"{resolve_timeout} seconds. "
                    "Please try again."
                ) from exc

        # Resolve the link and load settings concurrently.
        settings_task = asyncio.create_task(
            load_settings()
        )

        items_task = asyncio.create_task(
            load_items()
        )

        try:
            settings, items = await asyncio.gather(
                settings_task,
                items_task,
            )

        finally:
            for task in (settings_task, items_task):
                if not task.done():
                    task.cancel()

            await asyncio.gather(
                settings_task,
                items_task,
                return_exceptions=True,
            )

        if not isinstance(settings, dict):
            raise JobError(
                "Could not load your user settings."
            )

        if not items:
            raise JobError(
                "No downloadable files were found."
            )

        total = len(items)

        log.info(
            "V8 LINK CHECK COMPLETE | "
            "job=%s files=%d seconds=%.2f",
            job_id,
            total,
            time.monotonic() - started,
        )

        for index, item in enumerate(items, 1):
            position = (
                f"{index}/{total}"
                if total > 1 else ""
            )

            name = toolkits.clean_filename(
                item.get("name"),
                "file",
            )

            try:
                await _handle_item(
                    bot,
                    user,
                    chat_id,
                    job_id,
                    item,
                    settings,
                    reporter,
                    position,
                )

                sent += 1

            except asyncio.CancelledError:
                raise

            except (
                JobError,
                download.DownloadError,
                resolver.ResolveError,
            ) as exc:
                errors.append((name, str(exc)))

            except FloodWait as exc:
                errors.append(
                    (
                        name,
                        "Telegram requested a wait of "
                        f"{exc.value} seconds.",
                    )
                )

            except RPCError as exc:
                log.warning(
                    "Telegram upload failed: %s",
                    type(exc).__name__,
                )

                errors.append(
                    (
                        name,
                        "Telegram refused the upload "
                        f"({type(exc).__name__}).",
                    )
                )

            except Exception as exc:
                log.exception(
                    "Unexpected transfer failure"
                )

                errors.append(
                    (
                        name,
                        "Transfer failed "
                        f"({type(exc).__name__}).",
                    )
                )

    finally:
        await reporter.close()

    if total == 1:
        if sent:
            try:
                await bot.delete_messages(
                    chat_id,
                    status_id,
                )
            except RPCError:
                pass
        else:
            await _safe_edit(
                bot,
                chat_id,
                status_id,
                "❌ " + errors[0][1],
            )

        return

    lines = [
        f"✅ Sent {sent} of {total} files."
    ]

    if errors:
        lines.append("")
        lines.append("❌ Failed files:")

        for name, reason in errors[:MAX_ERROR_LINES]:
            lines.append(
                f"• {name[:100]}: {reason[:250]}"
            )

        if len(errors) > MAX_ERROR_LINES:
            lines.append(
                f"And {len(errors) - MAX_ERROR_LINES} more."
            )

    await _safe_edit(
        bot,
        chat_id,
        status_id,
        "\\n".join(lines)[:4000],
    )
'''

source = replace_function(
    source,
    "_process",
    process_code,
)

print("[OK] Link checking deadline installed")

# ============================================================
# 7. Queue protection
# ============================================================

old_queue = (
    "        async with _slots:\n"
    "            await _process(bot, user, chat_id, "
    "url, job_id, status_id)"
)

new_queue = '''
        queue_timeout = max(
            15,
            min(
                600,
                int(os.getenv("DW_QUEUE_TIMEOUT", "120")),
            ),
        )

        try:
            async with asyncio.timeout(queue_timeout):
                await _slots.acquire()

        except TimeoutError as exc:
            raise JobError(
                "The download queue is currently full. "
                "Please try again shortly."
            ) from exc

        try:
            await _process(
                bot,
                user,
                chat_id,
                url,
                job_id,
                status_id,
            )
        finally:
            _slots.release()
'''

source = replace_once(
    source,
    old_queue,
    new_queue.rstrip(),
)

sources[UPLOADER] = source

print("[OK] Queue timeout installed")

# ============================================================
# 8. Validate and save
# ============================================================

for path, source in sources.items():
    source = source.rstrip() + "\n\n" + MARKER + "\n"

    validate(source, path)

    sources[path] = source

    print(
        "[SYNTAX OK]",
        path.relative_to(ROOT),
    )

for path, source in sources.items():
    path.write_text(
        source,
        encoding="utf-8",
    )

print("=" * 65)
print("DISKWALA SPEED ENGINE V8 INSTALLED")
print("=" * 65)
print("Resolver deadline: 30 seconds")
print("Database deadline: 8 seconds")
print("Download connections: up to 16")
print("Background Telegram progress: enabled")
print("First data deadline: 60 seconds")
print("Existing validation: preserved")
print("=" * 65)

PYTHON

# ============================================================
# Validate Python files
# ============================================================

RUN python -m compileall -q \
    /app/bot.py \
    /app/core \
    /app/handlers \
    /app/plugins

# ============================================================
# Verify required dependency imports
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

print("=" * 60)
print("DEPENDENCY CHECK PASSED")
print("=" * 60)

print("Telegram version:", pyrogram.__version__)
print("HTTP version:", aiohttp.__version__)
print("TgCrypto: installed")
print("Playwright: installed")

loop.close()

PYTHON

# ============================================================
# Health check port
# ============================================================

EXPOSE 8080

# ============================================================
# Start bot
# ============================================================

CMD ["python", "-u", "/app/bot.py"]
