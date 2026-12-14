# ============================================================
# DISKWALA RESOLVER V12
# Browser metadata and download URL recovery
# ============================================================

import asyncio
import logging
import os
import re

from urllib.parse import (
    unquote,
    urljoin,
    urlsplit,
)

from handlers import download as _dw_download


_v12_log = logging.getLogger("diskwala-resolver-v12")

V12_VERSION = "12.0"


# ============================================================
# URL and metadata fields
# ============================================================

_V12_DOWNLOAD_KEYS = (
    "downloadUrl",
    "downloadURL",
    "download_url",
    "downloadLink",
    "download_link",
    "directDownloadUrl",
    "direct_download_url",
    "directUrl",
    "direct_url",
    "directLink",
    "direct_link",
    "fileUrl",
    "file_url",
    "fileLink",
    "file_link",
    "mediaUrl",
    "media_url",
    "streamUrl",
    "stream_url",
    "streamLink",
    "stream_link",
)

_V12_GENERIC_KEYS = (
    "url",
    "link",
    "src",
)

_V12_FILE_KEYS = (
    "fileInfo",
    "file_info",
    "file",
    "fileData",
    "file_data",
    "fileDetails",
    "file_details",
)

_V12_NAME_KEYS = (
    "name",
    "fileName",
    "filename",
    "file_name",
    "originalName",
    "original_name",
    "title",
)

_V12_SIZE_KEYS = (
    "sizeBytes",
    "size_bytes",
    "fileSizeBytes",
    "file_size_bytes",
    "fileSize",
    "file_size",
    "size",
)

_V12_MEDIA_EXTENSIONS = (
    ".mp4",
    ".mkv",
    ".avi",
    ".mov",
    ".webm",
    ".m4v",
    ".flv",
    ".wmv",
    ".3gp",
    ".mpeg",
    ".mpg",
    ".mp3",
    ".m4a",
    ".aac",
    ".wav",
    ".ogg",
    ".flac",
    ".opus",
)

_V12_REJECT_EXTENSIONS = (
    ".html",
    ".htm",
    ".js",
    ".css",
    ".json",
    ".xml",
    ".woff",
    ".woff2",
    ".ttf",
    ".ico",
    ".svg",
    ".m3u8",
    ".mpd",
    ".m4s",
    ".ts",
)

_V12_REJECT_PATHS = (
    "/thumbnail/",
    "/thumbnails/",
    "/thumb/",
    "/avatar/",
    "/avatars/",
    "/poster/",
    "/favicon/",
    "/analytics/",
    "/tracking/",
    "/advertisement/",
    "/banner/",
    "/assets/",
    "/static/",
)


# ============================================================
# Safe helpers
# ============================================================

def _v12_host(url):
    try:
        return urlsplit(
            str(url)
        ).hostname or "unknown"

    except (ValueError, TypeError):
        return "unknown"


def _v12_get_string(node, keys):
    if not isinstance(node, dict):
        return ""

    for key in keys:
        value = node.get(key)

        if isinstance(value, str):
            value = value.strip()

            if value:
                return value

    return ""


def _v12_size(node):
    if not isinstance(node, dict):
        return 0

    for key in _V12_SIZE_KEYS:
        value = node.get(key)

        if isinstance(value, bool):
            continue

        if isinstance(value, int):
            if value > 0:
                return value

        elif isinstance(value, str):
            value = value.strip()

            if (
                value.isascii()
                and value.isdigit()
                and len(value) <= 20
            ):
                size = int(value)

                if size > 0:
                    return size

    return 0


def _v12_normalize_url(value, base_url):
    if not isinstance(value, str):
        return None

    value = value.strip()

    if not value:
        return None

    if len(value) > 16384:
        return None

    if any(
        character in value
        for character in (
            "\r",
            "\n",
            "\x00",
            "\\",
        )
    ):
        return None

    try:
        if value.startswith("//"):
            value = "https:" + value

        elif value.startswith("/"):
            value = urljoin(base_url, value)

        parsed = urlsplit(value)

        if parsed.scheme not in ("http", "https"):
            return None

        if not parsed.hostname:
            return None

        if parsed.username is not None:
            return None

        if parsed.password is not None:
            return None

        if parsed.port not in (None, 80, 443):
            return None

        _dw_download._check_url(value)

        return value

    except (
        ValueError,
        TypeError,
        _dw_download.DownloadError,
    ):
        return None


def _v12_valid_url(url, share_url):
    if not url:
        return False

    try:
        parsed = urlsplit(url)
        original = urlsplit(share_url)

        path = unquote(
            parsed.path
        ).lower()

        if not path or path == "/":
            return False

        if (
            parsed.hostname == original.hostname
            and parsed.path.rstrip("/")
            == original.path.rstrip("/")
            and parsed.query == original.query
        ):
            return False

        if _is_temp_info_url(url):
            return False

        if path.endswith(_V12_REJECT_EXTENSIONS):
            return False

        if any(
            marker in path
            for marker in _V12_REJECT_PATHS
        ):
            return False

        return True

    except (ValueError, TypeError):
        return False


def _v12_metadata_endpoint(url):
    try:
        path = urlsplit(url).path.lower()

        markers = (
            "temp_info",
            "temp-info",
            "file/temp",
            "fileinfo",
            "file_info",
            "file-info",
            "/file/details",
            "/file/metadata",
            "/share/info",
        )

        return any(
            marker in path
            for marker in markers
        )

    except (TypeError, ValueError):
        return False


def _v12_file_nodes(payload):
    seen = set()

    for node in _walk(payload):
        for key in _V12_FILE_KEYS:
            info = node.get(key)

            if not isinstance(info, dict):
                continue

            identity = id(info)

            if identity in seen:
                continue

            seen.add(identity)

            yield info

    for node in _walk(payload):
        if id(node) in seen:
            continue

        name = _v12_get_string(
            node,
            _V12_NAME_KEYS,
        )

        has_metadata = (
            _v12_size(node) > 0
            or bool(node.get("mimeType"))
            or bool(node.get("mime_type"))
            or bool(node.get("extension"))
        )

        if name and has_metadata:
            seen.add(id(node))

            yield node


def _v12_candidates(
    payload,
    response_url,
    share_url,
):
    """
    Extract explicit download fields and file metadata URLs.
    Never accept unrelated generic API URLs.
    """

    found = set()

    file_nodes = list(
        _v12_file_nodes(payload)
    )

    default_info = (
        file_nodes[0]
        if len(file_nodes) == 1
        else {}
    )

    # Explicit download fields within file records.

    for info in file_nodes:
        for index, key in enumerate(
            _V12_DOWNLOAD_KEYS
        ):
            url = _v12_normalize_url(
                info.get(key),
                response_url,
            )

            if not _v12_valid_url(
                url,
                share_url,
            ):
                continue

            if url in found:
                continue

            found.add(url)

            yield {
                "url": url,
                "info": info,
                "priority": index,
                "field": key,
            }

    # Explicit fields outside fileInfo.
    # Some services return fileInfo separately from downloadUrl.

    if len(file_nodes) <= 1:
        for node in _walk(payload):
            for index, key in enumerate(
                _V12_DOWNLOAD_KEYS
            ):
                url = _v12_normalize_url(
                    node.get(key),
                    response_url,
                )

                if not _v12_valid_url(
                    url,
                    share_url,
                ):
                    continue

                if url in found:
                    continue

                found.add(url)

                yield {
                    "url": url,
                    "info": default_info or node,
                    "priority": 25 + index,
                    "field": key,
                }

    # Generic URLs are accepted only inside file records.

    for info in file_nodes:
        for index, key in enumerate(
            _V12_GENERIC_KEYS
        ):
            url = _v12_normalize_url(
                info.get(key),
                response_url,
            )

            if not _v12_valid_url(
                url,
                share_url,
            ):
                continue

            if url in found:
                continue

            found.add(url)

            yield {
                "url": url,
                "info": info,
                "priority": 60 + index,
                "field": key,
            }


def _v12_payload(info, direct_url):
    info = dict(info or {})

    name = _v12_get_string(
        info,
        _V12_NAME_KEYS,
    )

    if not name:
        try:
            basename = unquote(
                urlsplit(direct_url).path
            ).rsplit("/", 1)[-1]

            if (
                basename
                and "." in basename
                and len(basename) <= 200
            ):
                name = basename

        except ValueError:
            pass

    if not name:
        name = "diskwala_file"

    name = re.sub(
        r'[\x00-\x1f\x7f\\/:*?"<>|]+',
        "_",
        name,
    )

    name = name.strip(" .")[:180]

    info["name"] = name or "diskwala_file"

    info["url"] = direct_url

    size = _v12_size(info)

    if size > 0:
        info["size"] = size
        info["sizeBytes"] = size

    return {
        "fileInfo": info,
    }


# ============================================================
# Browser resolver implementation
# ============================================================

_V12BaseResolver = DiskwalaResolver


class DiskwalaResolver(_V12BaseResolver):

    def __init__(self, previous_url=None):
        self.previous_url = previous_url

    async def resolve_with_browser(self, share_url):
        try:
            from playwright.async_api import (
                async_playwright,
                Error as BrowserError,
                TimeoutError as BrowserTimeout,
            )

        except ImportError as exc:
            raise ResolveError(
                "Browser support is not installed."
            ) from exc

        candidates = {}

        observed = {}

        rejected = set()

        pending = set()

        metadata_records = []

        metadata_statuses = []

        counters = {
            "responses": 0,
            "json": 0,
            "metadata": 0,
            "media": 0,
            "invalid": 0,
            "parse_errors": 0,
        }

        _v12_log.info(
            "V12 RESOLVER START | host=%s refresh=%s",
            _v12_host(share_url),
            bool(self.previous_url),
        )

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
                    user_agent=USER_AGENT,
                    java_script_enabled=True,
                    ignore_https_errors=False,
                    accept_downloads=False,
                    viewport={
                        "width": 1366,
                        "height": 768,
                    },
                )

                page = await context.new_page()

                async def process_response(response):
                    try:
                        counters["responses"] += 1

                        url = response.url
                        status = response.status

                        request = response.request

                        resource_type = request.resource_type

                        headers = response.headers

                        mime = (
                            headers.get(
                                "content-type",
                                "",
                            )
                            .split(";", 1)[0]
                            .lower()
                            .strip()
                        )

                        disposition = (
                            headers.get(
                                "content-disposition",
                                "",
                            )
                            .lower()
                            .strip()
                        )

                        metadata_endpoint = (
                            _v12_metadata_endpoint(url)
                        )

                        trusted_origin = _host_matches(
                            _v12_host(url)
                        )

                        if metadata_endpoint and trusted_origin:
                            metadata_statuses.append(status)

                            _v12_log.info(
                                "V12 METADATA HTTP | status=%d",
                                status,
                            )

                        if status in (
                            400,
                            401,
                            403,
                            404,
                            410,
                        ):
                            rejected.add(url)

                            if resource_type == "media":
                                _v12_log.warning(
                                    "V12 FILE REJECTED | "
                                    "host=%s status=%d",
                                    _v12_host(url),
                                    status,
                                )

                            return

                        if not 200 <= status < 300:
                            return

                        # ------------------------------------
                        # JSON metadata detection
                        # ------------------------------------

                        is_json = (
                            "json" in mime
                            or (
                                metadata_endpoint
                                and mime in (
                                    "text/plain",
                                    "application/octet-stream",
                                    "",
                                )
                            )
                        )

                        if (
                            trusted_origin
                            and is_json
                            and resource_type in (
                                "xhr",
                                "fetch",
                                "document",
                            )
                        ):
                            length = headers.get(
                                "content-length",
                                "",
                            )

                            if (
                                length.isdigit()
                                and int(length) > 2000000
                            ):
                                return

                            try:
                                payload = await asyncio.wait_for(
                                    response.json(),
                                    timeout=5,
                                )

                            except Exception:
                                counters["parse_errors"] += 1
                                return

                            if not isinstance(
                                payload,
                                (dict, list),
                            ):
                                return

                            counters["json"] += 1

                            if isinstance(payload, dict):
                                if payload.get("success") is False:
                                    return

                                if payload.get("status") is False:
                                    return

                            file_nodes = list(
                                _v12_file_nodes(payload)
                            )

                            if not metadata_endpoint:
                                if not file_nodes:
                                    return

                            if file_nodes:
                                counters["metadata"] += 1

                                for info in file_nodes:
                                    metadata_records.append(
                                        info
                                    )

                                _v12_log.info(
                                    "V12 FILE METADATA | "
                                    "records=%d",
                                    len(file_nodes),
                                )

                            for candidate in _v12_candidates(
                                payload,
                                url,
                                share_url,
                            ):
                                direct = candidate["url"]

                                previous = candidates.get(direct)

                                if previous:
                                    if (
                                        previous["priority"]
                                        <= candidate["priority"]
                                    ):
                                        continue

                                candidates[direct] = candidate

                                _v12_log.info(
                                    "V12 CANDIDATE | "
                                    "host=%s field=%s",
                                    _v12_host(direct),
                                    candidate["field"],
                                )

                            return

                        # ------------------------------------
                        # Actual browser file responses
                        # ------------------------------------

                        if request.method != "GET":
                            return

                        if status not in (200, 206):
                            return

                        if headers.get(
                            "content-length"
                        ) == "0":
                            return

                        if mime in (
                            "text/html",
                            "text/plain",
                            "application/json",
                            "application/xhtml+xml",
                        ):
                            return

                        direct = _v12_normalize_url(
                            url,
                            share_url,
                        )

                        if not _v12_valid_url(
                            direct,
                            share_url,
                        ):
                            return

                        path = urlsplit(
                            direct
                        ).path.lower()

                        attachment = (
                            disposition.startswith(
                                "attachment"
                            )
                        )

                        media = (
                            mime.startswith(
                                ("video/", "audio/")
                            )
                            and (
                                resource_type == "media"
                                or path.endswith(
                                    _V12_MEDIA_EXTENSIONS
                                )
                            )
                        )

                        binary = (
                            mime == "application/octet-stream"
                            and (
                                attachment
                                or path.endswith(
                                    _V12_MEDIA_EXTENSIONS
                                )
                            )
                        )

                        if not (
                            attachment
                            or media
                            or binary
                        ):
                            return

                        counters["media"] += 1

                        observed[direct] = {
                            "status": status,
                            "headers": dict(headers),
                            "attachment": attachment,
                            "mime": mime,
                        }

                        _v12_log.info(
                            "V12 FILE RESPONSE | "
                            "host=%s status=%d mime=%s",
                            _v12_host(direct),
                            status,
                            mime,
                        )

                    except asyncio.CancelledError:
                        raise

                    except Exception as exc:
                        counters["invalid"] += 1

                        _v12_log.warning(
                            "V12 RESPONSE ERROR | type=%s",
                            type(exc).__name__,
                        )

                def on_response(response):
                    task = asyncio.create_task(
                        process_response(response)
                    )

                    pending.add(task)

                    task.add_done_callback(
                        pending.discard
                    )

                context.on(
                    "response",
                    on_response,
                )

                try:
                    result = await page.goto(
                        share_url,
                        wait_until="domcontentloaded",
                        timeout=20000,
                    )

                    if result is not None:
                        status = result.status

                        _v12_log.info(
                            "V12 SHARE PAGE | status=%d",
                            status,
                        )

                        if status in (404, 410):
                            raise ResolveError(
                                "The original DiskWala share "
                                "page is unavailable "
                                f"(HTTP {status})."
                            )

                        if status in (401, 403):
                            raise ResolveError(
                                "DiskWala denied access to "
                                "this share page. Please "
                                "check the file permissions."
                            )

                        if status == 429:
                            raise ResolveError(
                                "DiskWala is rate limiting "
                                "requests. Please try later."
                            )

                        if status >= 500:
                            raise ResolveError(
                                "DiskWala is temporarily "
                                f"unavailable (HTTP {status})."
                            )

                    if not _host_matches(
                        _v12_host(page.url)
                    ):
                        raise ResolveError(
                            "The share link redirected "
                            "outside the supported service."
                        )

                    loop = asyncio.get_running_loop()

                    started = loop.time()

                    deadline = started + 18

                    clicked = False

                    first_candidate = None

                    # Wait for the website to finish preparing
                    # its own file metadata.

                    while loop.time() < deadline:
                        elapsed = (
                            loop.time() - started
                        )

                        usable = [
                            url
                            for url in candidates
                            if url not in rejected
                        ]

                        if usable:
                            if first_candidate is None:
                                first_candidate = loop.time()

                            if any(
                                url in observed
                                for url in usable
                            ):
                                break

                            if (
                                loop.time()
                                - first_candidate >= 1.5
                            ):
                                break

                        if (
                            not clicked
                            and elapsed >= 3
                            and not usable
                        ):
                            clicked = True

                            selectors = (
                                "button:has-text('Download')",
                                "a:has-text('Download')",
                            )

                            for selector in selectors:
                                try:
                                    element = page.locator(
                                        selector
                                    ).first

                                    if not await element.is_visible():
                                        continue

                                    href = await element.get_attribute(
                                        "href",
                                        timeout=1000,
                                    )

                                    if href:
                                        target = urljoin(
                                            page.url,
                                            href,
                                        )

                                        if not _host_matches(
                                            _v12_host(target)
                                        ):
                                            continue

                                    await element.click(
                                        timeout=2000,
                                    )

                                    _v12_log.info(
                                        "V12 DOWNLOAD BUTTON CLICKED"
                                    )

                                    break

                                except BrowserError:
                                    continue

                        await asyncio.sleep(0.25)

                    # Allow outstanding JSON parsing tasks to
                    # finish before selecting a download URL.

                    if pending:
                        await asyncio.wait(
                            tuple(pending),
                            timeout=2,
                        )

                    _v12_log.info(
                        "V12 SUMMARY | responses=%d "
                        "json=%d metadata=%d "
                        "candidates=%d media=%d "
                        "rejected=%d parse_errors=%d "
                        "handler_errors=%d",
                        counters["responses"],
                        counters["json"],
                        counters["metadata"],
                        len(candidates),
                        counters["media"],
                        len(rejected),
                        counters["parse_errors"],
                        counters["invalid"],
                    )

                    # ----------------------------------------
                    # Select metadata-backed download URLs
                    # ----------------------------------------

                    options = []

                    for direct, entry in candidates.items():
                        if direct in rejected:
                            continue

                        priority = entry["priority"]

                        if direct in observed:
                            priority -= 100

                        if (
                            self.previous_url
                            and direct == self.previous_url
                        ):
                            priority += 200

                        options.append(
                            (
                                priority,
                                direct,
                                entry,
                            )
                        )

                    options.sort(
                        key=lambda item: item[0]
                    )

                    for _, direct, entry in options:
                        info = entry.get("info") or {}

                        if not _v12_get_string(
                            info,
                            _V12_NAME_KEYS,
                        ):
                            if len(metadata_records) == 1:
                                info = metadata_records[0]

                        payload = _v12_payload(
                            info,
                            direct,
                        )

                        cookies = await context.cookies(
                            [direct]
                        )

                        response_headers = (
                            observed
                            .get(direct, {})
                            .get("headers", {})
                        )

                        try:
                            item = _build_item(
                                share_url=share_url,
                                payload=payload,
                                direct_url=direct,
                                response_headers=response_headers,
                                cookies=cookies,
                            )

                        except ResolveError:
                            _v12_log.warning(
                                "V12 ITEM REJECTED | "
                                "host=%s",
                                _v12_host(direct),
                            )

                            continue

                        if not isinstance(item, dict):
                            continue

                        if not item.get("url"):
                            continue

                        _v12_log.info(
                            "V12 RESOLVE SUCCESS | "
                            "host=%s field=%s "
                            "observed=%s size=%s",
                            _v12_host(direct),
                            entry["field"],
                            direct in observed,
                            item.get("size", 0),
                        )

                        return item

                    # ----------------------------------------
                    # Verified browser attachment fallback
                    # ----------------------------------------

                    for direct, record in reversed(
                        list(observed.items())
                    ):
                        if direct in rejected:
                            continue

                        if not record["attachment"]:
                            continue

                        if not _host_matches(
                            _v12_host(direct)
                        ):
                            continue

                        info = {}

                        if len(metadata_records) == 1:
                            info = dict(
                                metadata_records[0]
                            )

                        headers = record["headers"]

                        length = headers.get(
                            "content-length",
                            "",
                        )

                        if (
                            record["status"] == 200
                            and length.isdigit()
                        ):
                            info["size"] = int(length)

                        info["mimeType"] = record["mime"]

                        payload = _v12_payload(
                            info,
                            direct,
                        )

                        cookies = await context.cookies(
                            [direct]
                        )

                        try:
                            item = _build_item(
                                share_url=share_url,
                                payload=payload,
                                direct_url=direct,
                                response_headers=headers,
                                cookies=cookies,
                            )

                        except ResolveError:
                            continue

                        if isinstance(item, dict):
                            if item.get("url"):
                                _v12_log.info(
                                    "V12 ATTACHMENT SUCCESS | "
                                    "host=%s",
                                    _v12_host(direct),
                                )

                                return item

                    # ----------------------------------------
                    # Detailed safe error reporting
                    # ----------------------------------------

                    if metadata_statuses:
                        status = metadata_statuses[-1]

                        if status in (401, 403):
                            raise ResolveError(
                                "DiskWala denied access to "
                                "the file information. "
                                "Error code: DW_ACCESS_DENIED"
                            )

                        if status in (404, 410):
                            raise ResolveError(
                                "DiskWala could not find "
                                "the file information. "
                                "Error code: DW_FILE_MISSING"
                            )

                        if status == 429:
                            raise ResolveError(
                                "DiskWala is temporarily "
                                "rate limiting requests. "
                                "Error code: DW_RATE_LIMIT"
                            )

                    if candidates and all(
                        url in rejected
                        for url in candidates
                    ):
                        raise ResolveError(
                            "The download server rejected "
                            "all available file URLs. "
                            "Error code: DW_REJECTED_URLS"
                        )

                    if counters["metadata"] > 0:
                        raise ResolveError(
                            "File information was received, "
                            "but no supported download URL "
                            "was found. "
                            "Error code: DW_METADATA_ONLY"
                        )

                    if counters["parse_errors"] > 0:
                        raise ResolveError(
                            "DiskWala returned unreadable "
                            "file information. "
                            "Error code: DW_INVALID_RESPONSE"
                        )

                    if counters["json"] > 0:
                        raise ResolveError(
                            "DiskWala responded without "
                            "recognizable file metadata. "
                            "Error code: DW_NO_FILE_INFO"
                        )

                    raise ResolveError(
                        "DiskWala did not provide file "
                        "information before the browser "
                        "finished waiting. "
                        "Error code: DW_NO_METADATA"
                    )

                except BrowserTimeout as exc:
                    raise ResolveError(
                        "DiskWala page loading timed out. "
                        "Error code: DW_PAGE_TIMEOUT"
                    ) from exc

                except BrowserError as exc:
                    _v12_log.warning(
                        "V12 BROWSER FAILURE | type=%s",
                        type(exc).__name__,
                    )

                    raise ResolveError(
                        "The browser could not load "
                        "the DiskWala share page. "
                        "Error code: DW_BROWSER_ERROR"
                    ) from exc

                finally:
                    context.remove_listener(
                        "response",
                        on_response,
                    )

                    tasks = tuple(pending)

                    for task in tasks:
                        task.cancel()

                    if tasks:
                        await asyncio.gather(
                            *tasks,
                            return_exceptions=True,
                        )

                    await context.close()

            finally:
                await browser.close()


# ============================================================
# V12 Installation confirmation
# ============================================================

_v12_log.info(
    "DISKWALA RESOLVER V12 INSTALLED"
)

# ============================================================
# END OF DISKWALA RESOLVER V12
# ============================================================
