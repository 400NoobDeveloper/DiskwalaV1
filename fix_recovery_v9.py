"""
DiskwalaV1 Recovery V9

Install:
    python fix_recovery_v9.py

Restore:
    python fix_recovery_v9.py --restore

This patch preserves the existing downloader, uploader,
URL validation, disk checks and video validation.
"""

import ast
import os
import shutil
import sys
import tempfile
import textwrap

from pathlib import Path


ROOT = Path(__file__).resolve().parent

BOT = ROOT / "bot.py"

RESOLVER = ROOT / "handlers" / "resolver.py"

DOWNLOAD = ROOT / "handlers" / "download.py"

UPLOADER = ROOT / "handlers" / "uploader.py"

BACKUP = ROOT / ".recovery_v9_backup"

MARKER = "# DISKWALA_RECOVERY_V9"

FILES = (
    BOT,
    RESOLVER,
)


# ============================================================
# Improved URL selection
# ============================================================

NEW_FIND_URL = r'''
def improved_find_url(payload):
    """
    Prefer explicit file download information.

    Avoid treating an arbitrary URL from unrelated
    metadata as the requested file.
    """

    if not isinstance(payload, (dict, list)):
        return None

    try:
        nodes = [
            node
            for node in resolver._walk(payload)
            if isinstance(node, dict)
        ]

    except (TypeError, ValueError, AttributeError):
        return None

    explicit_keys = (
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

    def acceptable(value):
        if not isinstance(value, str):
            return False

        value = value.strip()

        if not value:
            return False

        if not valid_download_url(value, resolver):
            return False

        try:
            parsed = urlsplit(value)

            if parsed.scheme not in ("https", "http"):
                return False

            if not parsed.hostname:
                return False

            if (
                parsed.username is not None
                or parsed.password is not None
            ):
                return False

            path = parsed.path.lower()

            if path.endswith(REJECTED_EXTENSIONS):
                return False

            if any(
                marker in path
                for marker in REJECTED_PATHS
            ):
                return False

            if resolver._is_temp_info_url(value):
                return False

            download._check_url(value)

        except (
            ValueError,
            TypeError,
            AttributeError,
            download.DownloadError,
        ):
            return False

        return True

    file_nodes = []

    for node in nodes:
        for key in (
            "fileInfo",
            "file_info",
            "file",
        ):
            child = node.get(key)

            if isinstance(child, dict):
                file_nodes.append(child)

    # Priority 1: explicit URL belonging to file metadata.

    for node in file_nodes:
        for key in explicit_keys:
            value = node.get(key)

            if acceptable(value):
                log.info(
                    "V9 FILE URL | field=%s host=%s",
                    key,
                    safe_host(value),
                )

                return value.strip()

    # Priority 2: fileInfo.url.

    for node in file_nodes:
        value = node.get("url")

        if acceptable(value):
            log.info(
                "V9 FILE INFO URL | host=%s",
                safe_host(value),
            )

            return value.strip()

    # Priority 3: explicit download fields in the payload.

    for node in nodes:
        for key in explicit_keys:
            value = node.get(key)

            if acceptable(value):
                log.info(
                    "V9 EXPLICIT URL | field=%s host=%s",
                    key,
                    safe_host(value),
                )

                return value.strip()

    # Priority 4: recognizable file URLs with metadata.

    for node in nodes:
        name = (
            node.get("name")
            or node.get("filename")
            or node.get("fileName")
        )

        metadata = (
            node.get("size")
            or node.get("file_size")
            or node.get("fileSize")
            or node.get("sizeBytes")
            or node.get("mimeType")
        )

        if not name or not metadata:
            continue

        for key in (
            "url",
            "media_url",
            "mediaUrl",
            "link",
        ):
            value = node.get(key)

            if not acceptable(value):
                continue

            path = urlsplit(value.strip()).path.lower()

            if (
                path.endswith(MEDIA_EXTENSIONS)
                or "/download/" in path
            ):
                log.info(
                    "V9 METADATA URL | host=%s",
                    safe_host(value),
                )

                return value.strip()

    return None
'''


# ============================================================
# Improved download recovery
# ============================================================

NEW_FETCH = r'''
async def improved_fetch(
    item,
    dest,
    connections=8,
    progress=None,
):
    """
    DiskwalaV1 Recovery V9.

    Preserve the existing verified download engine and
    retry only recoverable failures.
    """

    if not isinstance(item, dict):
        raise download.DownloadError(
            "Invalid download information."
        )

    if not item.get("url"):
        raise download.DownloadError(
            "The resolver did not return a download URL."
        )

    current = dict(item)

    if not is_diskwala(current):
        return await fetch_with_profiles(
            current,
            dest,
            connections,
            progress,
            direct=False,
        )

    def number_setting(name, default, minimum, maximum):
        try:
            value = int(os.getenv(name, str(default)))
        except (TypeError, ValueError):
            value = default

        return max(minimum, min(maximum, value))

    refresh_limit = number_setting(
        "DW_V9_REFRESH_ATTEMPTS",
        2,
        1,
        3,
    )

    refresh_timeout = number_setting(
        "DW_V9_REFRESH_TIMEOUT",
        30,
        10,
        90,
    )

    max_connections = number_setting(
        "DW_DOWNLOAD_CONNECTIONS",
        16,
        1,
        16,
    )

    try:
        connections = max(
            1,
            min(int(connections), max_connections),
        )

    except (TypeError, ValueError):
        connections = min(8, max_connections)

    recoverable = (
        FileNotFoundHTTP,
        download.LinkExpired,
        download._BadRequest,
    )

    failure_history = []

    def classify_error(exc):
        """
        Convert internal failures into safe public codes.

        Never include private URLs, credentials, cookies
        or raw response data in Telegram messages.
        """

        import re

        if isinstance(exc, FileNotFoundHTTP):
            return "HTTP_404"

        if isinstance(exc, download._BadRequest):
            return "HTTP_400"

        current_error = exc
        visited = set()

        while (
            current_error is not None
            and id(current_error) not in visited
        ):
            visited.add(id(current_error))

            status = getattr(
                current_error,
                "status",
                None,
            )

            if isinstance(status, int):
                if status in {
                    400,
                    401,
                    403,
                    404,
                    408,
                    410,
                    416,
                    429,
                    431,
                    500,
                    502,
                    503,
                    504,
                    520,
                    521,
                    522,
                    523,
                    524,
                }:
                    return f"HTTP_{status}"

            message = str(current_error).lower()

            if (
                "file size" in message
                or "size conflict" in message
                or "conflicting" in message
                or "byte count" in message
                or "size mismatch" in message
            ):
                return "SIZE_MISMATCH"

            match = re.search(
                r"http\s*[:(=-]?\s*(\d{3})\b",
                message,
            )

            if match:
                return "HTTP_" + match.group(1)

            if (
                isinstance(current_error, TimeoutError)
                or "timed out" in message
                or "timeout" in message
            ):
                return "TIMEOUT"

            if (
                "rate limit" in message
                or "too many requests" in message
            ):
                return "HTTP_429"

            if "disk space" in message:
                return "NO_DISK_SPACE"

            if (
                "html" in message
                or "web page" in message
            ):
                return "HTML_RESPONSE"

            current_error = (
                current_error.__cause__
                or current_error.__context__
            )

        if isinstance(exc, download.LinkExpired):
            return "LINK_REJECTED"

        return "DOWNLOAD_FAILED"

    def public_message(code):
        messages = {
            "HTTP_400": (
                "DiskWala rejected the download request "
                "(HTTP 400). Please send the original "
                "share link again."
            ),
            "HTTP_401": (
                "This file requires authentication "
                "(HTTP 401)."
            ),
            "HTTP_403": (
                "DiskWala denied access to this file "
                "(HTTP 403). Please check its permissions."
            ),
            "HTTP_404": (
                "The file server could not find the "
                "requested file (HTTP 404)."
            ),
            "HTTP_408": (
                "The file server timed out "
                "(HTTP 408). Please retry later."
            ),
            "HTTP_410": (
                "The file is no longer available "
                "(HTTP 410)."
            ),
            "HTTP_416": (
                "The server rejected the requested "
                "file range (HTTP 416)."
            ),
            "HTTP_429": (
                "DiskWala is temporarily rate limiting "
                "downloads (HTTP 429). Please wait "
                "before trying again."
            ),
            "HTTP_431": (
                "The file server rejected the request "
                "headers (HTTP 431)."
            ),
            "HTTP_500": (
                "DiskWala returned an internal server "
                "error (HTTP 500)."
            ),
            "HTTP_502": (
                "The download server returned a bad "
                "gateway response (HTTP 502)."
            ),
            "HTTP_503": (
                "The download server is temporarily "
                "unavailable (HTTP 503)."
            ),
            "HTTP_504": (
                "The download gateway timed out "
                "(HTTP 504)."
            ),
            "SIZE_MISMATCH": (
                "The server returned a different file "
                "size from the expected original. "
                "The incomplete or incorrect file "
                "was not uploaded."
            ),
            "TIMEOUT": (
                "The download server took too long "
                "to respond. Please try again."
            ),
            "HTML_RESPONSE": (
                "The server returned a web page instead "
                "of the requested file."
            ),
            "NO_DISK_SPACE": (
                "The bot server does not have enough "
                "free disk space."
            ),
            "LINK_REJECTED": (
                "DiskWala rejected the download URL. "
                "Please check the original share link."
            ),
            "REFRESH_FAILED": (
                "DiskWala did not provide a usable "
                "refreshed download URL."
            ),
            "REFRESH_TIMEOUT": (
                "Refreshing the DiskWala link timed out."
            ),
        }

        if code in messages:
            return messages[code]

        if code.startswith("HTTP_"):
            return (
                "The file server returned HTTP "
                + code.split("_", 1)[1]
                + ". Please try again later."
            )

        return (
            "The download could not be completed. "
            "Please try again later."
        )

    def record_failure(stage, exc):
        code = classify_error(exc)

        failure_history.append(code)

        log.warning(
            "V9 FAILURE | stage=%s code=%s type=%s",
            stage,
            code,
            type(exc).__name__,
        )

        return code

    async def attempt_download(
        candidate,
        direct,
        stage,
    ):
        download._check_url(candidate.get("url"))

        toolkits.remove_file(dest)

        started = time.monotonic()

        log.info(
            "V9 TRANSFER START | stage=%s "
            "host=%s direct=%s connections=%d "
            "expected=%d",
            stage,
            safe_host(candidate.get("url")),
            direct,
            1 if direct else connections,
            safe_size(candidate.get("size")),
        )

        try:
            written = await fetch_with_profiles(
                candidate,
                dest,
                1 if direct else connections,
                progress,
                direct=direct,
            )

            if not written or written <= 0:
                raise download.DownloadError(
                    "The downloaded file is empty."
                )

            if not os.path.isfile(dest):
                raise download.DownloadError(
                    "The downloaded file does not exist."
                )

            actual = os.path.getsize(dest)

            if actual != written:
                raise download.DownloadError(
                    "Downloaded byte count mismatch."
                )

            expected = safe_size(
                candidate.get("size")
            )

            if expected and expected != actual:
                raise download.DownloadError(
                    "The downloaded file size does "
                    "not match the expected size."
                )

            elapsed = max(
                0.001,
                time.monotonic() - started,
            )

            speed = (
                actual / 1024 / 1024 / elapsed
            )

            item.update(candidate)

            log.info(
                "V9 TRANSFER SUCCESS | stage=%s "
                "bytes=%d seconds=%.2f "
                "average=%.2f MiB/s",
                stage,
                actual,
                elapsed,
                speed,
            )

            return actual

        except asyncio.CancelledError:
            toolkits.remove_file(dest)
            raise

        except Exception:
            toolkits.remove_file(dest)
            raise

    async def try_candidate(
        candidate,
        direct,
        stage,
    ):
        try:
            return await attempt_download(
                candidate,
                direct,
                stage,
            )

        except asyncio.CancelledError:
            raise

        except recoverable as exc:
            code = record_failure(stage, exc)

            if code in {
                "HTTP_401",
                "HTTP_403",
                "HTTP_429",
                "HTTP_410",
                "NO_DISK_SPACE",
            }:
                raise download.DownloadError(
                    public_message(code)
                ) from exc

            return None

        except download.DownloadError as exc:
            code = record_failure(stage, exc)

            if code in {
                "SIZE_MISMATCH",
                "HTTP_400",
                "HTTP_404",
                "HTTP_416",
                "HTML_RESPONSE",
            }:
                return None

            if code != "DOWNLOAD_FAILED":
                raise download.DownloadError(
                    public_message(code)
                ) from exc

            raise

    # --------------------------------------------------------
    # Attempt 1: Existing download engine
    # --------------------------------------------------------

    result = await try_candidate(
        current,
        False,
        "initial",
    )

    if result is not None:
        return result

    # --------------------------------------------------------
    # Attempt 2: Normal GET without a separate range probe
    # --------------------------------------------------------

    if (
        not failure_history
        or failure_history[-1] != "SIZE_MISMATCH"
    ):
        result = await try_candidate(
            current,
            True,
            "single",
        )

        if result is not None:
            return result

    # --------------------------------------------------------
    # Attempt 3: Refresh the original share URL
    # --------------------------------------------------------

    attempted = {
        request_fingerprint(current)
    }

    repeated_request_retried = False

    for attempt in range(1, refresh_limit + 1):
        delay = min(attempt, 3)

        log.info(
            "V9 REFRESH START | attempt=%d/%d",
            attempt,
            refresh_limit,
        )

        await asyncio.sleep(delay)

        try:
            async with asyncio.timeout(
                refresh_timeout
            ):
                fresh = await refresh_diskwala_item(
                    current,
                    resolver,
                    download,
                )

        except asyncio.CancelledError:
            raise

        except TimeoutError:
            failure_history.append(
                "REFRESH_TIMEOUT"
            )

            log.warning(
                "V9 REFRESH TIMEOUT | attempt=%d",
                attempt,
            )

            continue

        except Exception as exc:
            failure_history.append(
                "REFRESH_FAILED"
            )

            log.warning(
                "V9 REFRESH ERROR | attempt=%d "
                "type=%s",
                attempt,
                type(exc).__name__,
            )

            continue

        if not isinstance(fresh, dict):
            failure_history.append(
                "REFRESH_FAILED"
            )

            log.warning(
                "V9 REFRESH EMPTY | attempt=%d",
                attempt,
            )

            continue

        fresh_url = fresh.get("url")

        if not valid_download_url(
            fresh_url,
            resolver,
        ):
            failure_history.append(
                "REFRESH_FAILED"
            )

            log.warning(
                "V9 REFRESH INVALID | attempt=%d",
                attempt,
            )

            continue

        download._check_url(fresh_url)

        original_size = safe_size(
            item.get("size")
        )

        fresh_size = safe_size(
            fresh.get("size")
        )

        if (
            original_size
            and fresh_size
            and original_size != fresh_size
        ):
            failure_history.append(
                "SIZE_MISMATCH"
            )

            log.warning(
                "V9 REFRESH SIZE CONFLICT | "
                "original=%d fresh=%d",
                original_size,
                fresh_size,
            )

            continue

        fingerprint = request_fingerprint(
            fresh
        )

        repeated = fingerprint in attempted

        if repeated:
            if repeated_request_retried:
                log.info(
                    "V9 DUPLICATE REFRESH STOP"
                )

                break

            if (
                failure_history
                and failure_history[-1]
                == "SIZE_MISMATCH"
            ):
                log.info(
                    "V9 SAME FILE SIZE CONFLICT"
                )

                break

            repeated_request_retried = True

            log.info(
                "V9 SAME URL | one bounded retry"
            )

        attempted.add(fingerprint)

        current = fresh

        result = await try_candidate(
            current,
            True,
            f"refresh_{attempt}",
        )

        if result is not None:
            log.info(
                "V9 RECOVERY SUCCESS | attempt=%d",
                attempt,
            )

            return result

    # --------------------------------------------------------
    # Final useful error
    # --------------------------------------------------------

    toolkits.remove_file(dest)

    if failure_history:
        final_code = failure_history[-1]
    else:
        final_code = "DOWNLOAD_FAILED"

    if final_code in {
        "REFRESH_FAILED",
        "REFRESH_TIMEOUT",
    }:
        previous = next(
            (
                code
                for code in reversed(failure_history)
                if code not in {
                    "REFRESH_FAILED",
                    "REFRESH_TIMEOUT",
                }
            ),
            None,
        )

        if previous:
            final_code = previous

    log.error(
        "V9 RECOVERY EXHAUSTED | "
        "code=%s history=%s",
        final_code,
        ",".join(failure_history),
    )

    raise download.DownloadError(
        public_message(final_code)
        + "\n\nError code: "
        + final_code
    )
'''


# ============================================================
# Improved resolver error handling
# ============================================================

NEW_REFRESH_URL = r'''
async def refresh_url(item):
    """
    Refresh the original share URL without losing
    the original file metadata.
    """

    if not isinstance(item, dict):
        return None

    reference = item.get("ref") or {}

    if not isinstance(reference, dict):
        return None

    share_url = reference.get("share")

    if not share_url:
        log.warning(
            "V9 REFRESH | original share URL missing"
        )
        return None

    if not DiskwalaResolver.validate_share_url(
        share_url
    ):
        log.warning(
            "V9 REFRESH | invalid original share URL"
        )
        return None

    try:
        items = await resolve(share_url)

    except asyncio.CancelledError:
        raise

    except ResolveError:
        log.warning(
            "V9 REFRESH | resolver did not find file"
        )
        return None

    except Exception as exc:
        log.warning(
            "V9 REFRESH | resolver error=%s",
            type(exc).__name__,
        )
        return None

    if not isinstance(items, (list, tuple)):
        return None

    if not items:
        return None

    candidates = [
        entry
        for entry in items
        if (
            isinstance(entry, dict)
            and _is_http_url(entry.get("url"))
            and not _is_temp_info_url(
                entry.get("url")
            )
        )
    ]

    if not candidates:
        log.warning(
            "V9 REFRESH | no valid file candidates"
        )
        return None

    original_name = str(
        item.get("name") or ""
    ).strip().casefold()

    def parse_size(value):
        try:
            return max(0, int(value or 0))
        except (
            ValueError,
            TypeError,
            OverflowError,
        ):
            return 0

    original_size = parse_size(
        item.get("size")
    )

    matching = []

    for candidate in candidates:
        candidate_name = str(
            candidate.get("name") or ""
        ).strip().casefold()

        candidate_size = parse_size(
            candidate.get("size")
        )

        if (
            original_size
            and candidate_size
            and original_size != candidate_size
        ):
            log.warning(
                "V9 REFRESH | size conflict "
                "original=%d fresh=%d",
                original_size,
                candidate_size,
            )

            continue

        if (
            original_name
            and candidate_name
            and original_name != candidate_name
            and len(candidates) > 1
        ):
            continue

        matching.append(candidate)

    if len(matching) != 1:
        log.warning(
            "V9 REFRESH | ambiguous or missing "
            "file match count=%d",
            len(matching),
        )

        return None

    fresh = matching[0]

    updated = dict(item)

    updated["url"] = fresh["url"]

    updated["headers"] = dict(
        fresh.get("headers") or {}
    )

    updated["name"] = (
        item.get("name")
        or fresh.get("name")
        or "file"
    )

    updated["size"] = (
        parse_size(fresh.get("size"))
        or original_size
    )

    updated["media"] = (
        item.get("media")
        or fresh.get("media")
    )

    updated["content_type"] = (
        fresh.get("content_type")
        or item.get("content_type")
        or ""
    )

    updated["source"] = "diskwala"

    updated["ref"] = dict(reference)

    log.info(
        "V9 REFRESH RESOLVED | "
        "changed_url=%s changed_headers=%s "
        "size=%d",
        item.get("url") != updated["url"],
        (item.get("headers") or {})
        != updated["headers"],
        updated["size"],
    )

    return updated
'''


# ============================================================
# Patch utilities
# ============================================================

def read_file(path):
    return path.read_text(
        encoding="utf-8"
    )


def validate(source, path):
    ast.parse(
        source,
        filename=str(path),
    )

    compile(
        source,
        str(path),
        "exec",
    )


def atomic_write(path, source):
    temporary = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".v9_",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary = Path(file.name)

            file.write(source)

            file.flush()

            os.fsync(file.fileno())

        shutil.copymode(
            path,
            temporary,
        )

        os.replace(
            temporary,
            path,
        )

    finally:
        if (
            temporary is not None
            and temporary.exists()
        ):
            temporary.unlink()


def replace_function(
    source,
    name,
    replacement,
    parent=None,
):
    tree = ast.parse(source)

    if parent:
        parents = [
            node
            for node in tree.body
            if isinstance(
                node,
                (
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                ),
            )
            and node.name == parent
        ]

        if len(parents) != 1:
            raise RuntimeError(
                f"Cannot locate parent: {parent}"
            )

        search_nodes = parents[0].body

    else:
        search_nodes = tree.body

    matches = [
        node
        for node in search_nodes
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
            f"Expected one function named {name}; "
            f"found {len(matches)}"
        )

    target = matches[0]

    indent = " " * target.col_offset

    replacement = textwrap.indent(
        textwrap.dedent(
            replacement
        ).strip("\n"),
        indent,
    )

    lines = source.splitlines(
        keepends=True
    )

    lines[
        target.lineno - 1:
        target.end_lineno
    ] = [
        replacement + "\n"
    ]

    return "".join(lines)


def backup_file(path):
    backup = (
        BACKUP / path.relative_to(ROOT)
    )

    backup.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    if not backup.exists():
        shutil.copy2(
            path,
            backup,
        )

        print(
            "[BACKUP]",
            path.relative_to(ROOT),
        )


def restore():
    for path in FILES:
        backup = (
            BACKUP
            / path.relative_to(ROOT)
        )

        if not backup.exists():
            raise RuntimeError(
                f"Missing backup: {backup}"
            )

    for path in FILES:
        backup = (
            BACKUP
            / path.relative_to(ROOT)
        )

        source = read_file(backup)

        validate(
            source,
            path,
        )

        atomic_write(
            path,
            source,
        )

        print(
            "[RESTORED]",
            path.relative_to(ROOT),
        )

    print(
        "Original files restored successfully."
    )


# ============================================================
# Installation
# ============================================================

def main():
    print("=" * 65)

    print(
        "DISKWALA V1 - RECOVERY V9"
    )

    print("=" * 65)

    for path in (
        BOT,
        DOWNLOAD,
        RESOLVER,
        UPLOADER,
    ):
        if not path.is_file():
            raise RuntimeError(
                f"Missing project file: {path}"
            )

    if "--restore" in sys.argv:
        restore()
        return

    originals = {
        path: read_file(path)
        for path in FILES
    }

    if all(
        MARKER in source
        for source in originals.values()
    ):
        print(
            "Recovery V9 is already installed."
        )
        return

    if any(
        MARKER in source
        for source in originals.values()
    ):
        raise RuntimeError(
            "Partial V9 installation detected. "
            "Restore original files before retrying."
        )

    bot = originals[BOT]

    resolver = originals[RESOLVER]

    # --------------------------------------------------------
    # Replace URL selection
    # --------------------------------------------------------

    bot = replace_function(
        bot,
        "improved_find_url",
        NEW_FIND_URL,
        parent="install_http_recovery",
    )

    print(
        "[OK] Download URL selection updated"
    )

    # --------------------------------------------------------
    # Replace recovery engine
    # --------------------------------------------------------

    bot = replace_function(
        bot,
        "improved_fetch",
        NEW_FETCH,
        parent="install_http_recovery",
    )

    print(
        "[OK] Download recovery updated"
    )

    # --------------------------------------------------------
    # Replace resolver refresh
    # --------------------------------------------------------

    resolver = replace_function(
        resolver,
        "refresh_url",
        NEW_REFRESH_URL,
    )

    print(
        "[OK] Resolver refresh updated"
    )

    # --------------------------------------------------------
    # Remove unsafe raw resolver diagnostics if present
    # --------------------------------------------------------

    diagnostic_start = (
        "        # 4. Return a useful diagnostic error."
    )

    diagnostic_end = (
        "    async def resolve(self, share_url):"
    )

    if (
        diagnostic_start in resolver
        and diagnostic_end in resolver
    ):
        start = resolver.index(
            diagnostic_start
        )

        end = resolver.index(
            diagnostic_end,
            start,
        )

        resolver = (
            resolver[:start]
            + '''
        log.warning(
            "V9 RESOLVER EMPTY | "
            "metadata=%d json=%d media=%d",
            len(captured_temp_info),
            len(captured_payloads),
            len(captured_media_urls),
        )

        raise ResolveError(
            "DiskWala did not return usable file "
            "information. Please check the share link."
        )

'''
            + resolver[end:]
        )

        print(
            "[OK] Raw resolver diagnostics removed"
        )

    # --------------------------------------------------------
    # Avoid logging complete private share URLs
    # --------------------------------------------------------

    resolver = resolver.replace(
        'log.info("Opening DiskWala share page: %s", share_url)',
        'log.info("Opening DiskWala share page")',
    )

    resolver = resolver.replace(
        '"Captured DiskWala temp_info response: %s",\n'
        '                            response_url,',
        '"Captured DiskWala temp_info response",',
    )

    # --------------------------------------------------------
    # Finish modifications
    # --------------------------------------------------------

    bot = (
        bot.rstrip()
        + "\n\n"
        + MARKER
        + "\n"
    )

    resolver = (
        resolver.rstrip()
        + "\n\n"
        + MARKER
        + "\n"
    )

    patched = {
        BOT: bot,
        RESOLVER: resolver,
    }

    # --------------------------------------------------------
    # Validate before installation
    # --------------------------------------------------------

    for path, source in patched.items():
        validate(
            source,
            path,
        )

        print(
            "[SYNTAX OK]",
            path.relative_to(ROOT),
        )

    for path in FILES:
        backup_file(path)

    # --------------------------------------------------------
    # Install with rollback
    # --------------------------------------------------------

    try:
        for path, source in patched.items():
            atomic_write(
                path,
                source,
            )

            print(
                "[INSTALLED]",
                path.relative_to(ROOT),
            )

    except BaseException:
        print(
            "Installation failed. Rolling back."
        )

        for path, source in originals.items():
            atomic_write(
                path,
                source,
            )

        raise

    print()
    print("=" * 65)
    print("DISKWALA RECOVERY V9 INSTALLED")
    print("=" * 65)
    print("Improved URL selection: enabled")
    print("Fresh URL recovery: enabled")
    print("Specific error reporting: enabled")
    print("Duplicate error emoji: removed")
    print("File size validation: preserved")
    print("Video validation: preserved")
    print("Parallel downloads: preserved")
    print("Telegram uploader: unchanged")
    print("MongoDB: unchanged")
    print("=" * 65)


if __name__ == "__main__":
    try:
        main()

    except Exception as exc:
        print()
        print("=" * 65)
        print("RECOVERY V9 INSTALLATION FAILED")
        print("=" * 65)

        print(
            f"{type(exc).__name__}: {exc}"
        )

        sys.exit(1)
