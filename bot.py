"""
DiskwalaV1 - HTTP Recovery V5

Preserves the original HTTP Recovery V4 implementation.

Additional features:
- Multiple bounded DiskWala URL refresh attempts
- Failed URL and header tracking
- Explicit download URL prioritization
- Single-connection recovery without a separate probe
- Existing video validation
- Existing HTTP 431 recovery
- Existing Telegram upload pipeline
- Existing MongoDB support
- Existing Premium account support
- Graceful shutdown
"""

import asyncio
import hashlib
import json
import logging
import os
import sys

from pathlib import Path
from urllib.parse import urlsplit

import bot_v4 as legacy


# ============================================================
# Configuration
# ============================================================

VERSION = "5.0"

MAX_REFRESH_ATTEMPTS = 3

REFRESH_DELAYS = (
    1,
    3,
    6,
)

log = logging.getLogger("diskwala.recovery.v5")


# ============================================================
# URL helpers
# ============================================================

def valid_url(value, resolver):
    if not isinstance(value, str):
        return False

    value = value.strip()

    if not value:
        return False

    try:
        if not legacy.valid_download_url(value, resolver):
            return False

        parsed = urlsplit(value)

        if parsed.scheme not in ("http", "https"):
            return False

        if not parsed.hostname:
            return False

        if parsed.username or parsed.password:
            return False

        return True

    except (ValueError, TypeError, AttributeError):
        return False


def request_fingerprint(item):
    """
    Identify a URL and header combination without logging
    private download URLs, cookies or authorization data.
    """

    url = str(item.get("url") or "")

    headers = {
        str(key).lower(): str(value)
        for key, value in (
            item.get("headers") or {}
        ).items()
    }

    data = json.dumps(
        {
            "url": url,
            "headers": headers,
        },
        sort_keys=True,
        ensure_ascii=True,
    )

    return hashlib.sha256(
        data.encode("utf-8")
    ).hexdigest()


def safe_host(url):
    try:
        return urlsplit(
            str(url)
        ).hostname or "unknown"

    except (ValueError, TypeError):
        return "unknown"


def safe_size(value):
    try:
        return max(0, int(value or 0))

    except (ValueError, TypeError, OverflowError):
        return 0


def is_diskwala(item):
    if not isinstance(item, dict):
        return False

    source = str(
        item.get("source") or ""
    ).lower()

    reference = item.get("ref") or {}

    return (
        source == "diskwala"
        and isinstance(reference, dict)
        and bool(reference.get("share"))
    )


# ============================================================
# Improved URL selection
# ============================================================

def find_download_url(payload, resolver):
    """
    Prefer explicit download fields before generic metadata URLs.
    """

    try:
        nodes = [
            node
            for node in resolver._walk(payload)
            if isinstance(node, dict)
        ]

    except (TypeError, ValueError, AttributeError):
        return None

    download_keys = (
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

    file_keys = (
        "file_url",
        "fileUrl",
        "file_link",
        "fileLink",
        "media_url",
        "mediaUrl",
    )

    file_nodes = []

    for node in nodes:
        for key in (
            "fileInfo",
            "file_info",
            "file",
        ):
            info = node.get(key)

            if isinstance(info, dict):
                file_nodes.append(info)

    # Priority 1: explicit download links.

    for node in file_nodes + nodes:
        for key in download_keys:
            value = node.get(key)

            if valid_url(value, resolver):
                log.info(
                    "Selected explicit download field: %s",
                    key,
                )

                return value.strip()

    # Priority 2: explicit file links.

    for node in file_nodes + nodes:
        for key in file_keys:
            value = node.get(key)

            if valid_url(value, resolver):
                log.info(
                    "Selected file URL field: %s",
                    key,
                )

                return value.strip()

    # Priority 3: file metadata URL.

    for node in file_nodes:
        value = node.get("url")

        if valid_url(value, resolver):
            log.info(
                "Selected file metadata URL."
            )

            return value.strip()

    # Priority 4: retain the original V4 fallback.

    try:
        return legacy.find_best_download_url(
            payload,
            resolver,
        )

    except (TypeError, ValueError, AttributeError):
        return None


# ============================================================
# Video detection
# ============================================================

def video_expected(item):
    name = str(
        item.get("name") or ""
    )

    extension = Path(name).suffix.lower()

    media = str(
        item.get("media") or ""
    ).lower()

    content_type = str(
        item.get("content_type") or ""
    ).lower()

    return (
        media == "video"
        or extension in legacy.VIDEO_EXTENSIONS
        or content_type.startswith("video/")
    )


# ============================================================
# Single-connection recovery
# ============================================================

async def direct_recovery_download(
    item,
    dest,
    progress,
    download,
    toolkits,
):
    """
    Download without first issuing a separate probe.

    Uses the repository's existing network checks,
    single-connection downloader and progress tracking.
    """

    url = item.get("url")

    if not url:
        raise download.DownloadError(
            "The refreshed download URL is missing."
        )

    # Preserve existing URL safety checks.

    download._check_url(url)

    headers = download._clean_headers(
        item.get("headers") or {}
    )

    size = safe_size(
        item.get("size")
    )

    if size and not toolkits.disk_fits(size):
        raise download.DownloadError(
            "Not enough free disk space."
        )

    state = download._State(
        size,
        progress,
    )

    log.info(
        "V5 direct recovery | host=%s | size=%d",
        safe_host(url),
        size,
    )

    toolkits.remove_file(dest)

    try:
        async with download._session(
            limit=2
        ) as session:

            await download._single(
                session,
                url,
                headers,
                dest,
                size,
                False,
                state,
            )

    except asyncio.CancelledError:
        raise

    except download._Blocked as exc:
        raise download._expired_or_limited(
            exc.status
        ) from exc

    except download._BadRequest as exc:
        raise download.LinkExpired(
            "DiskWala rejected the refreshed URL "
            "(HTTP 400)."
        ) from exc

    except download._Retry as exc:
        raise download.DownloadError(
            "The download server is temporarily unavailable."
        ) from exc

    except download.DownloadError:
        raise

    except (
        download.aiohttp.ClientError,
        asyncio.TimeoutError,
    ) as exc:
        raise download._net_error(exc) from exc

    except OSError as exc:
        raise download.DownloadError(
            "Unable to save the downloaded file."
        ) from exc

    if not os.path.isfile(dest):
        raise download.DownloadError(
            "The downloaded file was not found."
        )

    written = os.path.getsize(dest)

    if written <= 0:
        raise download.DownloadError(
            "The downloaded file is empty."
        )

    expected = safe_size(
        state.total or size
    )

    if expected and written != expected:
        raise download.DownloadError(
            "The downloaded file is incomplete."
        )

    if written != state.done:
        raise download.DownloadError(
            "Downloaded byte verification failed."
        )

    if video_expected(item):
        log.info(
            "V5 validating downloaded video..."
        )

        await legacy.validate_video(
            dest,
            download,
        )

    state.total = written
    state.done = written

    await state.report()

    log.info(
        "V5 recovery download completed | bytes=%d",
        written,
    )

    return written


# ============================================================
# Refresh helper
# ============================================================

async def refresh_item(
    item,
    resolver,
):
    """
    Resolve the original DiskWala share URL again.
    """

    if not is_diskwala(item):
        return None

    try:
        fresh = await resolver.refresh_url(
            item
        )

    except asyncio.CancelledError:
        raise

    except Exception as exc:
        log.warning(
            "V5 refresh failed | error=%s",
            type(exc).__name__,
        )

        return None

    if not isinstance(fresh, dict):
        return None

    url = fresh.get("url")

    if not valid_url(url, resolver):
        log.warning(
            "V5 refresh returned an invalid URL."
        )

        return None

    old_size = safe_size(
        item.get("size")
    )

    new_size = safe_size(
        fresh.get("size")
    )

    if (
        old_size
        and new_size
        and old_size != new_size
    ):
        log.warning(
            "V5 rejected refreshed file: size mismatch."
        )

        return None

    updated = dict(item)

    updated.update(fresh)

    updated["source"] = "diskwala"

    updated["ref"] = dict(
        item.get("ref") or {}
    )

    updated["headers"] = dict(
        fresh.get("headers") or {}
    )

    updated["url"] = url.strip()

    log.info(
        "V5 refresh completed | "
        "host=%s | url_changed=%s | "
        "headers_changed=%s",
        safe_host(updated["url"]),
        item.get("url") != updated["url"],
        (item.get("headers") or {})
        != updated["headers"],
    )

    return updated


# ============================================================
# Install HTTP Recovery V5
# ============================================================

def install_http_recovery_v5(
    download,
    resolver,
    toolkits,
):
    if getattr(
        download,
        "_http_recovery_v5",
        False,
    ):
        return

    previous_fetch = download.fetch

    previous_check_status = download._check_status

    class DiskwalaNotFound(
        download.DownloadError
    ):
        pass

    class DiskwalaHeadersTooLarge(
        download.DownloadError
    ):
        pass

    # --------------------------------------------------------
    # URL selector
    # --------------------------------------------------------

    def improved_find_url(payload):
        return find_download_url(
            payload,
            resolver,
        )

    resolver._find_url = improved_find_url

    # --------------------------------------------------------
    # Context-specific status handling
    # --------------------------------------------------------

    from contextvars import ContextVar

    recovery_active = ContextVar(
        "diskwala_v5_recovery_active",
        default=False,
    )

    def check_status(
        response,
        ranged=False,
    ):
        if recovery_active.get():
            if response.status == 404:
                raise DiskwalaNotFound(
                    "DiskWala returned HTTP 404."
                )

            if response.status == 431:
                raise DiskwalaHeadersTooLarge(
                    "DiskWala rejected request headers."
                )

        return previous_check_status(
            response,
            ranged=ranged,
        )

    download._check_status = check_status

    # --------------------------------------------------------
    # Recovery download with reduced-header support
    # --------------------------------------------------------

    async def recovery_fetch(
        item,
        dest,
        progress,
    ):
        original_headers = dict(
            item.get("headers") or {}
        )

        profiles = [
            original_headers,
        ]

        reduced = legacy.reduced_headers(
            original_headers,
            keep_cookies=True,
        )

        if reduced not in profiles:
            profiles.append(reduced)

        without_cookies = legacy.reduced_headers(
            original_headers,
            keep_cookies=False,
        )

        if without_cookies not in profiles:
            profiles.append(without_cookies)

        token = recovery_active.set(True)

        try:
            for index, headers in enumerate(
                profiles,
                start=1,
            ):
                current = dict(item)

                current["headers"] = dict(
                    headers
                )

                try:
                    log.info(
                        "V5 recovery header profile=%d | "
                        "header_bytes=%d",
                        index,
                        legacy.header_size(headers),
                    )

                    return await direct_recovery_download(
                        current,
                        dest,
                        progress,
                        download,
                        toolkits,
                    )

                except DiskwalaHeadersTooLarge:
                    toolkits.remove_file(dest)

                    log.warning(
                        "V5 HTTP 431 | reducing headers."
                    )

                    continue

            raise download.DownloadError(
                "DiskWala continues to reject request "
                "headers (HTTP 431)."
            )

        finally:
            recovery_active.reset(token)

    # --------------------------------------------------------
    # Main V5 fetch function
    # --------------------------------------------------------

    async def improved_fetch(
        item,
        dest,
        connections=8,
        progress=None,
    ):
        if not isinstance(item, dict):
            raise download.DownloadError(
                "Invalid download information."
            )

        # Preserve the normal downloader for non-DiskWala URLs.

        if not is_diskwala(item):
            return await previous_fetch(
                item,
                dest,
                connections,
                progress,
            )

        current = dict(item)

        attempted = set()

        # First attempt: existing V4 downloader.

        try:
            log.info(
                "V5 initial DiskWala download | host=%s",
                safe_host(current.get("url")),
            )

            return await previous_fetch(
                current,
                dest,
                connections,
                progress,
            )

        except asyncio.CancelledError:
            raise

        except download.LinkExpired:
            log.warning(
                "V5 initial URL expired or rejected. "
                "Starting automatic recovery."
            )

            toolkits.remove_file(dest)

        # Try the original URL once without a separate probe.

        fingerprint = request_fingerprint(
            current
        )

        attempted.add(fingerprint)

        try:
            log.info(
                "V5 trying direct GET without probe."
            )

            written = await recovery_fetch(
                current,
                dest,
                progress,
            )

            item.update(current)

            return written

        except asyncio.CancelledError:
            raise

        except (
            DiskwalaNotFound,
            download.LinkExpired,
        ) as exc:
            log.warning(
                "V5 direct recovery rejected | error=%s",
                type(exc).__name__,
            )

            toolkits.remove_file(dest)

        # Automatically refresh the original share link.

        for attempt in range(
            1,
            MAX_REFRESH_ATTEMPTS + 1,
        ):
            delay = REFRESH_DELAYS[
                min(
                    attempt - 1,
                    len(REFRESH_DELAYS) - 1,
                )
            ]

            log.info(
                "V5 refreshing DiskWala URL | "
                "attempt=%d/%d | delay=%ds",
                attempt,
                MAX_REFRESH_ATTEMPTS,
                delay,
            )

            await asyncio.sleep(delay)

            fresh = await refresh_item(
                current,
                resolver,
            )

            if not fresh:
                log.warning(
                    "V5 refresh did not return a usable URL."
                )

                continue

            fingerprint = request_fingerprint(
                fresh
            )

            if fingerprint in attempted:
                log.warning(
                    "V5 resolver returned a previously "
                    "failed URL and header combination."
                )

                current = fresh

                continue

            attempted.add(fingerprint)

            current = fresh

            toolkits.remove_file(dest)

            try:
                written = await recovery_fetch(
                    current,
                    dest,
                    progress,
                )

                # Keep refreshed metadata for Telegram upload.

                item.update(current)

                log.info(
                    "V5 download recovered successfully | "
                    "attempt=%d | bytes=%d",
                    attempt,
                    written,
                )

                return written

            except asyncio.CancelledError:
                raise

            except (
                DiskwalaNotFound,
                download.LinkExpired,
            ) as exc:
                log.warning(
                    "V5 refreshed URL rejected | "
                    "attempt=%d | error=%s",
                    attempt,
                    type(exc).__name__,
                )

                toolkits.remove_file(dest)

                continue

        toolkits.remove_file(dest)

        # Use DownloadError rather than LinkExpired here.
        # This prevents another redundant uploader refresh.

        raise download.DownloadError(
            "❌ DiskWala download failed.\n\n"
            "The download server did not provide a "
            "working file URL after automatic recovery.\n\n"
            "Possible reasons:\n"
            "• The file was removed.\n"
            "• The share link expired.\n"
            "• DiskWala returned an invalid download URL.\n"
            "• The file is temporarily unavailable.\n\n"
            "Please check the original share link "
            "in your browser and try again."
        )

    download.fetch = improved_fetch

    download._http_recovery_v5 = True

    log.info("=" * 60)

    log.info(
        "DiskwalaV1 HTTP Recovery V%s initialized",
        VERSION,
    )

    log.info(
        "Automatic URL refresh enabled."
    )

    log.info(
        "Maximum refresh attempts: %d",
        MAX_REFRESH_ATTEMPTS,
    )

    log.info(
        "Failed URL tracking enabled."
    )

    log.info(
        "Single-connection recovery enabled."
    )

    log.info(
        "Download URL prioritization enabled."
    )

    log.info(
        "Existing V4 validation preserved."
    )

    log.info("=" * 60)


# ============================================================
# Preserve original startup
# ============================================================

original_install = legacy.install_http_recovery


def install_all_recovery(
    download,
    resolver,
    toolkits,
):
    # Install existing V4 functionality first.

    original_install(
        download,
        resolver,
        toolkits,
    )

    # Add V5 recovery improvements.

    install_http_recovery_v5(
        download,
        resolver,
        toolkits,
    )


legacy.install_http_recovery = (
    install_all_recovery
)


# ============================================================
# Main entry point
# ============================================================

async def main():
    await legacy.main()


if __name__ == "__main__":

    exit_code = 0

    try:
        legacy.loop.run_until_complete(
            main()
        )

    except KeyboardInterrupt:
        pass

    except SystemExit:
        raise

    except Exception:
        logging.getLogger(
            "diskwala"
        ).exception(
            "DiskwalaV1 stopped because of an error."
        )

        exit_code = 1

    finally:
        if not legacy.loop.is_closed():
            legacy.loop.close()

    sys.exit(exit_code)
