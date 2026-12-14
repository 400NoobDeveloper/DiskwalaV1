"""
DiskwalaV1
HTTP Recovery V12

Requires the repository's original bot.py to be renamed:
    bot_original.py

Run:
    python bot.py
"""

import asyncio
import hashlib
import logging
import os
import sys

from contextvars import ContextVar
from urllib.parse import urlsplit

import bot_original as base


# ============================================================
# Configuration
# ============================================================

VERSION = "12.0"

log = logging.getLogger("diskwala.recovery")

os.environ.setdefault(
    "DW_RECOVERY_ATTEMPTS",
    "2",
)

os.environ.setdefault(
    "DW_RECOVERY_TIMEOUT",
    "60",
)

os.environ.setdefault(
    "DW_DOWNLOAD_CONNECTIONS",
    "4",
)


# ============================================================
# Per-download recovery state
# ============================================================

ACTIVE_JOB = ContextVar(
    "diskwala_active_download",
    default=None,
)

REFRESH_MODE = ContextVar(
    "diskwala_refresh_mode",
    default=False,
)


# ============================================================
# URL fields
# ============================================================

DOWNLOAD_FIELDS = (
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
)

FILE_FIELDS = (
    "file_url",
    "fileUrl",
    "file_link",
    "fileLink",
    "media_url",
    "mediaUrl",
)

FILE_OBJECTS = (
    "fileInfo",
    "file_info",
    "file",
)


# ============================================================
# Utility functions
# ============================================================

def safe_host(url):
    try:
        return (
            urlsplit(str(url)).hostname
            or "unknown"
        )
    except (TypeError, ValueError):
        return "unknown"


def url_fingerprint(url):
    return hashlib.sha256(
        str(url).strip().encode(
            "utf-8",
            errors="replace",
        )
    ).hexdigest()


def safe_size(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def download_error_code(exc):
    text = str(exc).upper()

    if "HTTP_404" in text:
        return "HTTP_404"

    if "HTTP 404" in text:
        return "HTTP_404"

    if "HTTP_400" in text:
        return "HTTP_400"

    if "HTTP_403" in text:
        return "HTTP_403"

    if "HTTP_410" in text:
        return "HTTP_410"

    if "HTTP_429" in text:
        return "HTTP_429"

    if "REFRESH_TIMEOUT" in text:
        return "REFRESH_TIMEOUT"

    if "REFRESH_FAILED" in text:
        return "REFRESH_FAILED"

    return "DOWNLOAD_FAILED"


def valid_url(value, resolver, download):
    if not isinstance(value, str):
        return False

    value = value.strip()

    if not value:
        return False

    if len(value) > 16384:
        return False

    if any(
        ord(char) < 32 or ord(char) == 127
        for char in value
    ):
        return False

    try:
        parsed = urlsplit(value)

        if parsed.scheme not in {
            "http",
            "https",
        }:
            return False

        if not parsed.hostname:
            return False

        if (
            parsed.username is not None
            or parsed.password is not None
        ):
            return False

        if not base.valid_download_url(
            value,
            resolver,
        ):
            return False

        download._check_url(value)

        return True

    except (
        TypeError,
        ValueError,
        AttributeError,
        download.DownloadError,
    ):
        return False


# ============================================================
# File metadata detection
# ============================================================

def find_file_objects(payload, resolver):
    objects = []
    seen = set()

    try:
        for node in resolver._walk(payload):
            if not isinstance(node, dict):
                continue

            for key in FILE_OBJECTS:
                child = node.get(key)

                if not isinstance(child, dict):
                    continue

                identity = id(child)

                if identity in seen:
                    continue

                seen.add(identity)

                objects.append(child)

                if len(objects) >= 20:
                    return objects

    except (
        TypeError,
        ValueError,
        AttributeError,
        RecursionError,
    ):
        return objects

    return objects


def metadata_size(node):
    for key in (
        "size",
        "fileSize",
        "file_size",
        "sizeBytes",
        "size_bytes",
    ):
        size = safe_size(node.get(key))

        if size:
            return size

    return 0


def metadata_name(node):
    for key in (
        "name",
        "filename",
        "fileName",
        "file_name",
    ):
        value = node.get(key)

        if isinstance(value, str) and value.strip():
            return value.strip()

    return ""


def compatible_metadata(node, job):
    if not job:
        return True

    expected = safe_size(
        job.get("expected_size")
    )

    actual = metadata_size(node)

    if expected and actual and expected != actual:
        return False

    return True


# ============================================================
# Alternative download URL selection
# ============================================================

def find_alternative_url(
    payload,
    resolver,
    download,
    job,
):
    if not isinstance(payload, (dict, list)):
        return None

    objects = find_file_objects(
        payload,
        resolver,
    )

    compatible = [
        node
        for node in objects
        if compatible_metadata(node, job)
    ]

    # Do not switch between ambiguous files.
    if len(compatible) != 1:
        return None

    node = compatible[0]

    failed = job.get("failed_urls", set())

    fields = (
        *DOWNLOAD_FIELDS,
        *FILE_FIELDS,
        "url",
    )

    for field in fields:
        value = node.get(field)

        if not valid_url(
            value,
            resolver,
            download,
        ):
            continue

        value = value.strip()

        fingerprint = url_fingerprint(value)

        if fingerprint in failed:
            continue

        log.info(
            "V12 ALTERNATIVE SELECTED | "
            "field=%s host=%s",
            field,
            safe_host(value),
        )

        return value

    return None


# ============================================================
# Original recovery installer
# ============================================================

ORIGINAL_INSTALLER = base.install_http_recovery


# ============================================================
# Install V12 recovery
# ============================================================

def install_recovery_v12(
    download,
    resolver,
    toolkits,
):
    if getattr(
        download,
        "_diskwala_recovery_v12",
        False,
    ):
        return

    # Preserve the repository's original recovery engine.
    ORIGINAL_INSTALLER(
        download,
        resolver,
        toolkits,
    )

    original_fetch = download.fetch
    original_find_url = resolver._find_url
    original_refresh = resolver.refresh_url
    original_check_status = download._check_status

    # --------------------------------------------------------
    # HTTP status diagnostics
    # --------------------------------------------------------

    def check_status_v12(
        response,
        ranged=False,
    ):
        status = getattr(
            response,
            "status",
            0,
        )

        if status == 404:
            response_url = getattr(
                response,
                "url",
                "",
            )

            headers = getattr(
                response,
                "headers",
                {},
            ) or {}

            content_type = str(
                headers.get(
                    "Content-Type",
                    "unknown",
                )
            ).split(";")[0][:80]

            log.warning(
                "V12 HTTP 404 | "
                "host=%s ranged=%s "
                "content_type=%s",
                safe_host(response_url),
                ranged,
                content_type,
            )

            job = ACTIVE_JOB.get()

            if job is not None:
                job["saw_404"] = True

                if not ranged:
                    job["plain_404"] = True

                    current_url = job.get(
                        "current_url"
                    )

                    if current_url:
                        job["failed_urls"].add(
                            url_fingerprint(
                                current_url
                            )
                        )

                    if response_url:
                        job["failed_urls"].add(
                            url_fingerprint(
                                response_url
                            )
                        )

            if ranged:
                log.warning(
                    "V12 RANGE FALLBACK | "
                    "normal GET required"
                )

        return original_check_status(
            response,
            ranged=ranged,
        )

    # --------------------------------------------------------
    # URL selection
    # --------------------------------------------------------

    def find_url_v12(payload):
        selected = original_find_url(
            payload
        )

        job = ACTIVE_JOB.get()

        if job is None:
            return selected

        if not REFRESH_MODE.get():
            return selected

        if not job.get("plain_404"):
            return selected

        failed = job["failed_urls"]

        if selected and valid_url(
            selected,
            resolver,
            download,
        ):
            fingerprint = url_fingerprint(
                selected
            )

            if fingerprint not in failed:
                log.info(
                    "V12 FRESH URL SELECTED | "
                    "host=%s",
                    safe_host(selected),
                )

                return selected

            log.warning(
                "V12 STALE URL DETECTED | "
                "host=%s",
                safe_host(selected),
            )

        alternative = find_alternative_url(
            payload,
            resolver,
            download,
            job,
        )

        if alternative:
            return alternative

        # Return the original candidate to let the
        # existing resolver refresh its cookies and
        # request headers. Duplicate requests are
        # checked at the refresh stage.
        return selected

    # --------------------------------------------------------
    # Share-link refresh
    # --------------------------------------------------------

    async def refresh_url_v12(item):
        job = ACTIVE_JOB.get()

        if job is None:
            return await original_refresh(item)

        if not isinstance(item, dict):
            return None

        reference = item.get("ref") or {}

        if not isinstance(reference, dict):
            return None

        share_url = reference.get("share")

        if not share_url:
            log.warning(
                "V12 REFRESH FAILED | "
                "missing original share link"
            )
            return None

        previous_url = item.get("url")

        if (
            job.get("plain_404")
            and previous_url
        ):
            job["failed_urls"].add(
                url_fingerprint(previous_url)
            )

        job["refresh_count"] += 1

        log.info(
            "V12 SHARE REFRESH | "
            "attempt=%d failed_urls=%d",
            job["refresh_count"],
            len(job["failed_urls"]),
        )

        token = REFRESH_MODE.set(True)

        try:
            fresh = await original_refresh(
                item
            )

        finally:
            REFRESH_MODE.reset(token)

        if not isinstance(fresh, dict):
            log.warning(
                "V12 REFRESH EMPTY"
            )
            return None

        fresh_url = fresh.get("url")

        if not valid_url(
            fresh_url,
            resolver,
            download,
        ):
            log.warning(
                "V12 INVALID REFRESH URL"
            )
            return None

        fresh_url = fresh_url.strip()

        expected = safe_size(
            job.get("expected_size")
        )

        fresh_size = safe_size(
            fresh.get("size")
        )

        if (
            expected
            and fresh_size
            and expected != fresh_size
        ):
            log.warning(
                "V12 REFRESH SIZE MISMATCH | "
                "expected=%d received=%d",
                expected,
                fresh_size,
            )

            return None

        fresh["url"] = fresh_url

        old_request = base.request_fingerprint(
            item
        )

        new_request = base.request_fingerprint(
            fresh
        )

        duplicate_url = (
            url_fingerprint(fresh_url)
            in job["failed_urls"]
        )

        if (
            duplicate_url
            and old_request == new_request
            and job.get("plain_404")
        ):
            log.warning(
                "V12 DUPLICATE FAILED REQUEST | "
                "host=%s",
                safe_host(fresh_url),
            )

            job["duplicate_count"] += 1

            return None

        job["current_url"] = fresh_url
        job["plain_404"] = False

        log.info(
            "V12 REFRESH ACCEPTED | "
            "host=%s changed_url=%s "
            "changed_request=%s",
            safe_host(fresh_url),
            previous_url != fresh_url,
            old_request != new_request,
        )

        return fresh

    # --------------------------------------------------------
    # Download wrapper
    # --------------------------------------------------------

    async def fetch_v12(
        item,
        dest,
        connections=8,
        progress=None,
    ):
        if not isinstance(item, dict):
            raise download.DownloadError(
                "Invalid download information."
            )

        if not base.is_diskwala(item):
            return await original_fetch(
                item,
                dest,
                connections,
                progress,
            )

        initial_url = item.get("url")

        if not valid_url(
            initial_url,
            resolver,
            download,
        ):
            raise download.DownloadError(
                "The resolver returned an invalid "
                "download URL."
            )

        job = {
            "current_url": initial_url,
            "failed_urls": set(),
            "expected_size": safe_size(
                item.get("size")
            ),
            "saw_404": False,
            "plain_404": False,
            "refresh_count": 0,
            "duplicate_count": 0,
        }

        token = ACTIVE_JOB.set(job)

        try:
            log.info(
                "V12 DOWNLOAD START | "
                "host=%s expected_size=%d",
                safe_host(initial_url),
                job["expected_size"],
            )

            try:
                result = await original_fetch(
                    item,
                    dest,
                    connections,
                    progress,
                )

            except download.DownloadError as exc:
                code = download_error_code(exc)

                if (
                    job["saw_404"]
                    and code in {
                        "HTTP_404",
                        "REFRESH_FAILED",
                        "REFRESH_TIMEOUT",
                    }
                ):
                    log.error(
                        "V12 HTTP 404 RECOVERY FAILED | "
                        "refreshes=%d duplicates=%d "
                        "failed_urls=%d final_code=%s",
                        job["refresh_count"],
                        job["duplicate_count"],
                        len(job["failed_urls"]),
                        code,
                    )

                    toolkits.remove_file(dest)

                    if job["duplicate_count"]:
                        raise download.DownloadError(
                            "DiskWala returned the same "
                            "unavailable download link "
                            "after refreshing.\n\n"
                            "Please verify that the file "
                            "can still be downloaded from "
                            "the original share page.\n\n"
                            "Error code: HTTP_404"
                        ) from exc

                raise

            if not os.path.isfile(dest):
                raise download.DownloadError(
                    "The downloaded file is missing."
                )

            actual_size = os.path.getsize(dest)

            if actual_size <= 0:
                toolkits.remove_file(dest)

                raise download.DownloadError(
                    "The download server returned "
                    "an empty file."
                )

            expected_size = job["expected_size"]

            if (
                expected_size
                and actual_size != expected_size
            ):
                toolkits.remove_file(dest)

                raise download.DownloadError(
                    "The downloaded file size "
                    "does not match the original."
                )

            log.info(
                "V12 DOWNLOAD SUCCESS | "
                "bytes=%d refreshes=%d",
                actual_size,
                job["refresh_count"],
            )

            return result

        except asyncio.CancelledError:
            toolkits.remove_file(dest)

            log.info(
                "V12 DOWNLOAD CANCELLED"
            )

            raise

        finally:
            ACTIVE_JOB.reset(token)

    # --------------------------------------------------------
    # Register V12 handlers
    # --------------------------------------------------------

    download._check_status = check_status_v12

    resolver._find_url = find_url_v12

    resolver.refresh_url = refresh_url_v12

    download.fetch = fetch_v12

    download._diskwala_recovery_v12 = True

    log.info("=" * 60)

    log.info(
        "DISKWALA HTTP RECOVERY V12 INSTALLED"
    )

    log.info(
        "Alternative file URL selection enabled"
    )

    log.info(
        "Failed URL tracking enabled"
    )

    log.info(
        "Duplicate request detection enabled"
    )

    log.info(
        "Range fallback enabled"
    )

    log.info(
        "Original download verification retained"
    )

    log.info("=" * 60)


# ============================================================
# Update existing startup configuration
# ============================================================

base.VERSION = VERSION

base.HTTP_RECOVERY_VERSION = VERSION

base.install_http_recovery = install_recovery_v12


# ============================================================
# Application startup
# ============================================================

async def main():
    await base.main()


# ============================================================
# Graceful event-loop shutdown
# ============================================================

def close_loop(loop):
    if loop.is_closed():
        return

    pending = [
        task
        for task in asyncio.all_tasks(loop)
        if not task.done()
    ]

    for task in pending:
        task.cancel()

    if pending:
        loop.run_until_complete(
            asyncio.gather(
                *pending,
                return_exceptions=True,
            )
        )

    loop.run_until_complete(
        loop.shutdown_asyncgens()
    )

    loop.run_until_complete(
        loop.shutdown_default_executor()
    )

    loop.close()


# ============================================================
# Entry point
# ============================================================

if __name__ == "__main__":
    exit_code = 0

    loop = base.loop

    try:
        loop.run_until_complete(
            main()
        )

    except KeyboardInterrupt:
        log.info(
            "Bot interrupted."
        )

    except SystemExit:
        raise

    except Exception:
        log.exception(
            "DiskwalaV1 stopped unexpectedly."
        )

        exit_code = 1

    finally:
        close_loop(loop)

    sys.exit(exit_code)
