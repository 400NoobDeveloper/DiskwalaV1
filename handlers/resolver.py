"""
DiskwalaV1 - Resolver V11
HTTP 404 recovery and strict file URL selection.

Compatible with:
- Existing bot.py recovery hooks
- Existing download.py
- Dockerfile Speed Engine V8
- File Size Recovery V7
- Python 3.11
"""

import asyncio
import logging
import mimetypes
import os
import re

from urllib.parse import (
    parse_qs,
    unquote,
    urlparse,
    urlsplit,
)

from handlers import toolkits


log = logging.getLogger("diskwala-resolver")

VERSION = "11.0"


# ============================================================
# Configuration
# ============================================================

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


DISKWALA_DOMAINS = (
    "diskwala.com",
    "diskwala.net",
    "filecrush.com",
    "filecrush.net",
    "filesadda.com",
    "filesadda.net",
)


TEMP_INFO_MARKERS = (
    "temp_info",
    "temp-info",
    "file/temp",
    "fileinfo",
    "file_info",
)


DIRECT_URL_KEYS = (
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
    "url",
    "media_url",
    "mediaUrl",
    "stream_url",
    "streamUrl",
)


NAME_KEYS = (
    "name",
    "fileName",
    "file_name",
    "filename",
    "title",
)


EXTENSION_KEYS = (
    "extension",
    "ext",
)


SIZE_KEYS = (
    "sizeBytes",
    "size_bytes",
    "fileSizeBytes",
    "file_size_bytes",
    "sizebytes",
    "fileSize",
    "file_size",
    "size",
)


VIDEO_EXTENSIONS = (
    ".mp4",
    ".mkv",
    ".webm",
    ".avi",
    ".mov",
    ".flv",
    ".wmv",
    ".m4v",
    ".3gp",
    ".mpeg",
    ".mpg",
)


AUDIO_EXTENSIONS = (
    ".mp3",
    ".m4a",
    ".aac",
    ".wav",
    ".flac",
    ".ogg",
    ".opus",
)


IMAGE_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".bmp",
)


REJECTED_EXTENSIONS = (
    ".html",
    ".htm",
    ".css",
    ".js",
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
)


REJECTED_PATHS = (
    "/thumbnail/",
    "/thumbnails/",
    "/thumb/",
    "/avatar/",
    "/avatars/",
    "/favicon/",
    "/advertisement/",
    "/analytics/",
    "/tracking/",
    "/banner/",
)


# ============================================================
# Exceptions
# ============================================================

class ResolveError(Exception):
    """Resolver error safe to display to Telegram users."""


# ============================================================
# URL helpers
# ============================================================

def _host_matches(hostname):
    hostname = str(
        hostname or ""
    ).lower().rstrip(".")

    return any(
        hostname == domain
        or hostname.endswith("." + domain)
        for domain in DISKWALA_DOMAINS
    )


def _is_http_url(value):
    if not isinstance(value, str):
        return False

    value = value.strip()

    if not value:
        return False

    if "\\" in value:
        return False

    if any(
        ord(char) < 32 or ord(char) == 127
        for char in value
    ):
        return False

    try:
        parsed = urlsplit(value)

        if parsed.scheme not in ("http", "https"):
            return False

        if not parsed.hostname:
            return False

        if parsed.username is not None:
            return False

        if parsed.password is not None:
            return False

        if parsed.port is not None:
            if not 1 <= parsed.port <= 65535:
                return False

        return True

    except (ValueError, TypeError):
        return False


def _safe_host(url):
    try:
        return urlsplit(url).hostname or "unknown"

    except (TypeError, ValueError):
        return "unknown"


def _is_temp_info_url(url):
    try:
        path = unquote(
            urlsplit(str(url)).path
        ).lower()

        return any(
            marker in path
            for marker in TEMP_INFO_MARKERS
        )

    except (TypeError, ValueError):
        return False


def _valid_file_url(url, share_url=None):
    if not _is_http_url(url):
        return False

    url = url.strip()

    try:
        parsed = urlsplit(url)

        path = unquote(parsed.path).lower()

        if not path or path == "/":
            return False

        if _is_temp_info_url(url):
            return False

        if path.endswith(REJECTED_EXTENSIONS):
            return False

        if any(
            marker in path
            for marker in REJECTED_PATHS
        ):
            return False

        if share_url:
            original = urlsplit(share_url)

            if (
                parsed.hostname == original.hostname
                and parsed.path.rstrip("/")
                == original.path.rstrip("/")
                and parsed.query == original.query
            ):
                return False

        if _host_matches(parsed.hostname):
            if re.match(
                r"^/(app|share|sharing|view|s)/",
                path,
            ):
                return False

        # Preserve the existing downloader's URL checks.
        from handlers import download

        try:
            download._check_url(url)

        except download.DownloadError:
            return False

        return True

    except (ValueError, TypeError):
        return False


def _is_direct_media_url(url, content_type=""):
    if not _valid_file_url(url):
        return False

    mime = (
        str(content_type or "")
        .split(";", 1)[0]
        .lower()
        .strip()
    )

    if mime.startswith(("video/", "audio/")):
        return True

    if mime == "application/octet-stream":
        return True

    try:
        path = urlsplit(url).path.lower()

        return path.endswith(
            VIDEO_EXTENSIONS + AUDIO_EXTENSIONS
        )

    except ValueError:
        return False


def _extract_id_from_url(share_url):
    try:
        parsed = urlparse(share_url)

        query = parse_qs(parsed.query)

        for key in (
            "surl",
            "id",
            "file",
            "file_id",
            "fileId",
            "key",
        ):
            values = query.get(key)

            if values and values[0].strip():
                return values[0].strip()

        parts = [
            unquote(part.strip())
            for part in parsed.path.split("/")
            if part.strip()
        ]

        if not parts:
            return None

        known = {
            "app",
            "share",
            "sharing",
            "link",
            "d",
            "view",
            "f",
            "s",
        }

        for index, part in enumerate(parts):
            if (
                part.lower() in known
                and index + 1 < len(parts)
            ):
                return parts[index + 1]

        return parts[-1]

    except (ValueError, TypeError):
        return None


# ============================================================
# Metadata extraction
# ============================================================

def _walk(value, depth=0):
    if depth > 20:
        return

    if isinstance(value, dict):
        yield value

        for child in value.values():
            yield from _walk(
                child,
                depth + 1,
            )

    elif isinstance(value, list):
        for child in value:
            yield from _walk(
                child,
                depth + 1,
            )


def _find_value(payload, keys):
    if not isinstance(payload, dict):
        return None

    for key in keys:
        value = payload.get(key)

        if isinstance(value, str):
            value = value.strip()

            if value:
                return value

    return None


def _file_nodes(payload):
    """
    Extract actual file metadata dictionaries.

    Do not use unrelated JSON objects or thumbnail URLs.
    """

    seen = set()

    for node in _walk(payload):
        for key in (
            "fileInfo",
            "file_info",
            "file",
        ):
            child = node.get(key)

            if not isinstance(child, dict):
                continue

            identity = id(child)

            if identity in seen:
                continue

            seen.add(identity)

            yield child

    if isinstance(payload, dict):
        has_name = any(
            payload.get(key)
            for key in NAME_KEYS
        )

        has_metadata = any(
            key in payload
            for key in (
                "size",
                "sizeBytes",
                "fileSize",
                "mimeType",
                "extension",
                "mime",
            )
        )

        if (
            has_name
            and has_metadata
            and id(payload) not in seen
        ):
            yield payload


def _file_candidates(payload, share_url=None):
    """
    Extract URLs only from recognized file metadata.
    """

    seen = set()

    for info in _file_nodes(payload):
        for key in DIRECT_URL_KEYS:
            value = info.get(key)

            if not isinstance(value, str):
                continue

            value = value.strip()

            if not value or value in seen:
                continue

            if not _valid_file_url(
                value,
                share_url,
            ):
                continue

            seen.add(value)

            yield {
                "url": value,
                "info": info,
                "field": key,
            }


def _find_url(payload):
    """
    Compatibility function used by bot.py and Dockerfile.
    """

    for candidate in _file_candidates(payload):
        return candidate["url"]

    return None


def _find_size(payload, direct_url=None):
    """
    Extract positive integer byte sizes.

    Ignore duration, generic length and formatted strings.
    """

    if not isinstance(payload, (dict, list)):
        return 0

    nodes = list(_walk(payload))

    preferred = []

    for node in nodes:
        for key in (
            "fileInfo",
            "file_info",
            "file",
        ):
            child = node.get(key)

            if isinstance(child, dict):
                preferred.append(child)

    if isinstance(payload, dict):
        preferred.append(payload)

    if direct_url:
        matching = []

        for node in preferred:
            if any(
                node.get(key) == direct_url
                for key in DIRECT_URL_KEYS
            ):
                matching.append(node)

        if matching:
            preferred = matching

    for node in preferred:
        for key in (
            "sizeBytes",
            "size_bytes",
            "fileSizeBytes",
            "file_size_bytes",
            "sizebytes",
            "fileSize",
            "file_size",
            "size",
        ):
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
                    result = int(value)

                    if result > 0:
                        return result

    return 0


# ============================================================
# Filename protection
# ============================================================

def _safe_filename(filename):
    filename = str(
        filename or ""
    ).strip()

    filename = re.sub(
        r'[\x00-\x1f\x7f\\/:*?"<>|]+',
        "_",
        filename,
    )

    filename = re.sub(
        r"\s+",
        " ",
        filename,
    )

    filename = filename.strip(" .")

    if not filename:
        return "diskwala_file"

    base, extension = os.path.splitext(filename)

    if len(extension) > 15:
        extension = ""

    base = base[:160].strip(" .")

    return (base or "diskwala_file") + extension


def _make_filename(payload):
    name = _find_value(
        payload,
        NAME_KEYS,
    )

    extension = _find_value(
        payload,
        EXTENSION_KEYS,
    )

    filename = _safe_filename(name)

    if extension:
        extension = extension.lstrip(".").lower()

        if re.fullmatch(
            r"[a-z0-9]{1,12}",
            extension,
        ):
            if not os.path.splitext(filename)[1]:
                filename += "." + extension

    return _safe_filename(filename)


def _detect_media_type(filename, content_type=""):
    filename = str(filename or "").lower()

    mime = str(
        content_type or ""
    ).lower()

    if mime.startswith("video/"):
        return "video"

    if mime.startswith("audio/"):
        return "audio"

    if mime.startswith("image/"):
        return "photo"

    if filename.endswith(VIDEO_EXTENSIONS):
        return "video"

    if filename.endswith(AUDIO_EXTENSIONS):
        return "audio"

    if filename.endswith(IMAGE_EXTENSIONS):
        return "photo"

    return "document"


def _get_content_type(info, filename):
    for key in (
        "mimeType",
        "mime_type",
        "mime",
        "contentType",
        "type",
    ):
        value = info.get(key)

        if not isinstance(value, str):
            continue

        value = value.split(";", 1)[0].strip().lower()

        if "/" not in value:
            continue

        if value in (
            "application/json",
            "text/html",
            "application/xhtml+xml",
        ):
            continue

        return value

    guessed, _ = mimetypes.guess_type(filename)

    return guessed or "application/octet-stream"


# ============================================================
# Build download item
# ============================================================

def _build_item(
    share_url,
    payload,
    direct_url,
    response_headers=None,
    cookies=None,
):
    if not _valid_file_url(
        direct_url,
        share_url,
    ):
        raise ResolveError(
            "DiskWala returned an invalid download URL."
        )

    if not isinstance(payload, dict):
        payload = {}

    file_info = payload.get("fileInfo")

    if not isinstance(file_info, dict):
        file_info = payload

    filename = _make_filename(file_info)

    if filename == "diskwala_file":
        try:
            basename = unquote(
                urlsplit(direct_url).path
            ).rsplit("/", 1)[-1]

            if basename and "." in basename:
                filename = _safe_filename(basename)

        except ValueError:
            pass

    size = _find_size(payload, direct_url)

    content_type = _get_content_type(
        file_info,
        filename,
    )

    response_headers = response_headers or {}

    response_mime = str(
        response_headers.get("content-type") or ""
    ).split(";", 1)[0].strip().lower()

    if response_mime.startswith(
        ("video/", "audio/", "image/")
    ):
        content_type = response_mime

    parsed = urlsplit(share_url)

    origin = (
        f"{parsed.scheme}://{parsed.netloc}"
    )

    headers = {
        "User-Agent": USER_AGENT,
        "Referer": share_url,
        "Origin": origin,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }

    cookie_parts = []

    for cookie in cookies or []:
        if not isinstance(cookie, dict):
            continue

        name = cookie.get("name")
        value = cookie.get("value")

        if not name or not value:
            continue

        if any(
            char in str(name) + str(value)
            for char in ("\r", "\n")
        ):
            continue

        cookie_parts.append(
            f"{name}={value}"
        )

    if cookie_parts:
        headers["Cookie"] = "; ".join(cookie_parts)

    try:
        media = toolkits.media_type(
            filename,
            content_type,
        )

    except Exception:
        media = None

    if not media:
        media = _detect_media_type(
            filename,
            content_type,
        )

    log.info(
        "V11 ITEM READY | host=%s size=%d media=%s",
        _safe_host(direct_url),
        size,
        media,
    )

    return {
        "name": filename,
        "size": size,
        "url": direct_url,
        "headers": headers,
        "source": "diskwala",
        "folder": "",
        "ref": {
            "share": share_url,
        },
        "content_type": content_type,
        "media": media,
    }


# ============================================================
# Browser resolver
# ============================================================

class DiskwalaResolver:

    # This assignment is required by the existing Dockerfile.
    WAIT_SECONDS = 60

    def __init__(self, previous_url=None):
        self.previous_url = previous_url

    @staticmethod
    def validate_share_url(url):
        if not _is_http_url(url):
            return False

        try:
            parsed = urlsplit(url.strip())

            if not _host_matches(parsed.hostname):
                return False

            if parsed.port not in (None, 80, 443):
                return False

            return True

        except (TypeError, ValueError):
            return False

    async def resolve_with_browser(self, share_url):
        try:
            from playwright.async_api import (
                async_playwright,
                Error as PlaywrightError,
                TimeoutError as PlaywrightTimeoutError,
            )

        except ImportError as exc:
            raise ResolveError(
                "Chromium browser support is not installed."
            ) from exc

        captured_temp_info = []
        captured_media_urls = []
        captured_payloads = []

        observed_files = {}
        failed_urls = set()

        metadata_statuses = []

        log.info(
            "V11 RESOLVER START | host=%s refresh=%s",
            _safe_host(share_url),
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

            async def on_response(response):
                try:
                    url = response.url
                    status = response.status

                    resource_type = (
                        response.request.resource_type
                    )

                    headers = response.headers

                    mime = (
                        headers.get("content-type", "")
                        .split(";", 1)[0]
                        .strip()
                        .lower()
                    )

                    disposition = (
                        headers.get(
                            "content-disposition",
                            "",
                        )
                        .strip()
                        .lower()
                    )

                    is_metadata = (
                        _is_temp_info_url(url)
                        and _host_matches(
                            _safe_host(url)
                        )
                    )

                    if is_metadata:
                        metadata_statuses.append(status)

                        log.info(
                            "V11 METADATA RESPONSE | status=%d",
                            status,
                        )

                    # Never accept failed HTTP responses.
                    if status in (
                        400,
                        401,
                        403,
                        404,
                        410,
                    ):
                        failed_urls.add(url)

                        if resource_type == "media":
                            log.warning(
                                "V11 MEDIA REJECTED | "
                                "status=%d host=%s",
                                status,
                                _safe_host(url),
                            )

                        return

                    if not 200 <= status < 300:
                        return

                    if response.request.method != "GET":
                        if not is_metadata:
                            return

                    # Capture authenticated file metadata.
                    if (
                        is_metadata
                        or (
                            "json" in mime
                            and resource_type in (
                                "xhr",
                                "fetch",
                            )
                            and _host_matches(
                                _safe_host(url)
                            )
                        )
                    ):
                        length = headers.get(
                            "content-length",
                            "",
                        )

                        if (
                            length.isdigit()
                            and int(length) > 2_000_000
                        ):
                            return

                        try:
                            payload = await response.json()

                        except Exception:
                            return

                        if not isinstance(
                            payload,
                            (dict, list),
                        ):
                            return

                        if isinstance(payload, dict):
                            if payload.get("success") is False:
                                return

                            if payload.get("status") is False:
                                return

                        candidates = list(
                            _file_candidates(
                                payload,
                                share_url,
                            )
                        )

                        if not candidates:
                            return

                        # Unrelated JSON must contain an
                        # actual fileInfo object.
                        if not is_metadata:
                            has_file_info = any(
                                isinstance(
                                    node.get("fileInfo"),
                                    dict,
                                )
                                or isinstance(
                                    node.get("file_info"),
                                    dict,
                                )
                                for node in _walk(payload)
                            )

                            if not has_file_info:
                                return

                        for candidate in candidates:
                            info = candidate["info"]

                            normalized = {
                                "fileInfo": info,
                            }

                            entry = {
                                "payload": normalized,
                                "candidate": candidate,
                                "metadata": is_metadata,
                            }

                            captured_temp_info.append(entry)

                        log.info(
                            "V11 FILE METADATA FOUND | "
                            "candidates=%d",
                            len(candidates),
                        )

                        return

                    # Only accept successful file responses.
                    if status not in (200, 206):
                        return

                    if not _valid_file_url(
                        url,
                        share_url,
                    ):
                        return

                    if mime in (
                        "text/html",
                        "application/json",
                        "application/xhtml+xml",
                        "text/plain",
                    ):
                        return

                    is_attachment = (
                        disposition.startswith("attachment")
                    )

                    is_media = (
                        resource_type == "media"
                        and mime.startswith(
                            ("video/", "audio/")
                        )
                    )

                    if not (
                        is_attachment
                        or is_media
                    ):
                        return

                    if headers.get("content-length") == "0":
                        return

                    path = urlsplit(url).path.lower()

                    if path.endswith(
                        (".ts", ".m4s", ".m3u8", ".mpd")
                    ):
                        return

                    observed_files[url] = {
                        "headers": dict(headers),
                        "status": status,
                        "attachment": is_attachment,
                    }

                    if url not in captured_media_urls:
                        captured_media_urls.append(url)

                    log.info(
                        "V11 FILE RESPONSE | "
                        "status=%d host=%s mime=%s",
                        status,
                        _safe_host(url),
                        mime,
                    )

                except asyncio.CancelledError:
                    raise

                except Exception as exc:
                    log.debug(
                        "V11 RESPONSE SKIPPED | error=%s",
                        type(exc).__name__,
                    )

            page.on("response", on_response)

            try:
                result = await page.goto(
                    share_url,
                    wait_until="domcontentloaded",
                    timeout=45_000,
                )

                if result is not None:
                    if result.status in (404, 410):
                        raise ResolveError(
                            "The original DiskWala share link "
                            "is unavailable or has been deleted."
                        )

                    if result.status in (401, 403):
                        raise ResolveError(
                            "DiskWala denied access to this "
                            "share link. Check its permissions."
                        )

                    if result.status == 429:
                        raise ResolveError(
                            "DiskWala is temporarily rate limiting "
                            "requests. Please try again later."
                        )

                    if result.status >= 500:
                        raise ResolveError(
                            "DiskWala is temporarily unavailable. "
                            "Please try again later."
                        )

                # Existing Dockerfile replaces this wait block.
                await page.wait_for_timeout(5_000)

                if not captured_temp_info:
                    selectors = (
                        "button:has-text('Download')",
                        "a:has-text('Download')",
                        "button:has-text('Watch')",
                        "button:has-text('Play')",
                    )

                    for selector in selectors:
                        if captured_temp_info:
                            break

                        try:
                            element = page.locator(
                                selector
                            ).first

                            if not await element.is_visible():
                                continue

                            await element.click(
                                timeout=1500,
                            )

                            await page.wait_for_timeout(1000)

                        except PlaywrightError:
                            continue

                deadline = (
                    asyncio.get_running_loop().time()
                    + min(self.WAIT_SECONDS, 8)
                )

                while (
                    asyncio.get_running_loop().time()
                    < deadline
                    and not captured_temp_info
                ):
                    await asyncio.sleep(0.2)

                # Check browser performance resources.
                # Do not use unverified performance resource URLs.

                await asyncio.sleep(0.35)

                # --------------------------------------------
                # Collect strict file candidates.
                # --------------------------------------------

                options = []
                seen_urls = set()

                for entry in reversed(captured_temp_info):
                    candidate = entry["candidate"]

                    url = candidate["url"]

                    if url in seen_urls:
                        continue

                    if url in failed_urls:
                        if url not in observed_files:
                            continue

                    seen_urls.add(url)

                    field = candidate["field"]

                    priority = DIRECT_URL_KEYS.index(field)

                    if not entry["metadata"]:
                        priority += 30

                    if url in observed_files:
                        priority -= 100

                    if (
                        self.previous_url
                        and url == self.previous_url
                    ):
                        priority += 200

                    options.append(
                        {
                            "priority": priority,
                            "url": url,
                            "payload": entry["payload"],
                            "field": field,
                        }
                    )

                options.sort(
                    key=lambda option: option["priority"]
                )

                # --------------------------------------------
                # Select file metadata URL.
                # --------------------------------------------

                if options:
                    selected = options[0]

                    direct_url = selected["url"]

                    payload = selected["payload"]

                    response_headers = (
                        observed_files
                        .get(direct_url, {})
                        .get("headers", {})
                    )

                    cookies = await context.cookies(
                        [direct_url]
                    )

                    log.info(
                        "V11 URL SELECTED | "
                        "host=%s field=%s "
                        "observed=%s changed=%s",
                        _safe_host(direct_url),
                        selected["field"],
                        direct_url in observed_files,
                        direct_url != self.previous_url,
                    )

                    return _build_item(
                        share_url=share_url,
                        payload=payload,
                        direct_url=direct_url,
                        response_headers=response_headers,
                        cookies=cookies,
                    )

                # --------------------------------------------
                # Fallback: verified browser attachment.
                # --------------------------------------------

                for url in reversed(captured_media_urls):
                    observed = observed_files.get(url)

                    if not observed:
                        continue

                    if url in failed_urls:
                        continue

                    # Do not return arbitrary media previews.
                    if not observed.get("attachment"):
                        continue

                    if not _host_matches(
                        _safe_host(url)
                    ):
                        continue

                    headers = observed["headers"]

                    filename = unquote(
                        urlsplit(url).path
                    ).rsplit("/", 1)[-1]

                    payload = {
                        "fileInfo": {
                            "name": _safe_filename(filename),
                            "url": url,
                            "mimeType": headers.get(
                                "content-type",
                                "",
                            ),
                        }
                    }

                    length = headers.get(
                        "content-length",
                        "",
                    )

                    if (
                        observed["status"] == 200
                        and length.isdigit()
                    ):
                        payload["fileInfo"]["size"] = int(
                            length
                        )

                    cookies = await context.cookies([url])

                    log.info(
                        "V11 ATTACHMENT FALLBACK | host=%s",
                        _safe_host(url),
                    )

                    return _build_item(
                        share_url=share_url,
                        payload=payload,
                        direct_url=url,
                        response_headers=headers,
                        cookies=cookies,
                    )

                # --------------------------------------------
                # Safe error reporting.
                # --------------------------------------------

                log.warning(
                    "V11 NO USABLE FILE | "
                    "metadata=%d media=%d rejected=%d",
                    len(captured_temp_info),
                    len(captured_media_urls),
                    len(failed_urls),
                )

                if metadata_statuses:
                    last_status = metadata_statuses[-1]

                    if last_status in (404, 410):
                        raise ResolveError(
                            "DiskWala could not find this file. "
                            "Please check the original share link."
                        )

                    if last_status in (401, 403):
                        raise ResolveError(
                            "This DiskWala file is private "
                            "or access was denied."
                        )

                    if last_status == 429:
                        raise ResolveError(
                            "DiskWala is temporarily busy. "
                            "Please try again later."
                        )

                raise ResolveError(
                    "DiskWala did not return a usable "
                    "file download URL. Check that the "
                    "original link still works."
                )

            except PlaywrightTimeoutError as exc:
                raise ResolveError(
                    "DiskWala took too long to respond. "
                    "Please try again."
                ) from exc

            except PlaywrightError as exc:
                log.warning(
                    "V11 BROWSER ERROR | type=%s",
                    type(exc).__name__,
                )

                raise ResolveError(
                    "The browser could not open the "
                    "DiskWala share page."
                ) from exc

            finally:
                page.remove_listener(
                    "response",
                    on_response,
                )

                try:
                    await context.close()

                finally:
                    await browser.close()

    async def resolve(self, share_url):
        if not self.validate_share_url(share_url):
            raise ResolveError(
                "Invalid DiskWala share URL."
            )

        share_url = share_url.strip()

        item = await self.resolve_with_browser(
            share_url
        )

        if not isinstance(item, dict):
            raise ResolveError(
                "DiskWala returned invalid file information."
            )

        if not item.get("url"):
            raise ResolveError(
                "DiskWala returned an empty download URL."
            )

        return [item]


# ============================================================
# Public resolver functions
# ============================================================

def source_of(url):
    if DiskwalaResolver.validate_share_url(url):
        return "diskwala"

    return None


async def resolve(url):
    timeout = max(
        10,
        min(
            90,
            int(os.getenv("DW_RESOLVE_TIMEOUT", "30")),
        ),
    )

    engine = DiskwalaResolver()

    try:
        async with asyncio.timeout(timeout):
            return await engine.resolve(url)

    except asyncio.CancelledError:
        raise

    except TimeoutError as exc:
        raise ResolveError(
            "DiskWala link resolution timed out. "
            "Please try again."
        ) from exc


# ============================================================
# HTTP 404 and expired URL recovery
# ============================================================

async def refresh_url(item):
    """
    Resolve the original share URL again.

    Prefer a different valid download URL when one
    is returned for the same file.
    """

    if not isinstance(item, dict):
        return None

    reference = item.get("ref") or {}

    if not isinstance(reference, dict):
        return None

    share_url = reference.get("share")

    if not share_url:
        log.warning(
            "V11 REFRESH FAILED | missing share URL"
        )

        return None

    if not DiskwalaResolver.validate_share_url(
        share_url
    ):
        log.warning(
            "V11 REFRESH FAILED | invalid share URL"
        )

        return None

    previous_url = item.get("url")

    log.info(
        "V11 REFRESH START | previous_host=%s",
        _safe_host(previous_url),
    )

    try:
        timeout = max(
            10,
            min(
                90,
                int(
                    os.getenv(
                        "DW_RESOLVE_TIMEOUT",
                        "30",
                    )
                ),
            ),
        )

        engine = DiskwalaResolver(
            previous_url=previous_url
        )

        async with asyncio.timeout(timeout):
            items = await engine.resolve(
                share_url
            )

        if not items:
            return None

        fresh = items[0]

        if not isinstance(fresh, dict):
            return None

        new_url = fresh.get("url")

        if not _valid_file_url(
            new_url,
            share_url,
        ):
            log.warning(
                "V11 REFRESH FAILED | invalid file URL"
            )

            return None

        try:
            old_size = int(
                item.get("size") or 0
            )

            new_size = int(
                fresh.get("size") or 0
            )

        except (ValueError, TypeError):
            return None

        if (
            old_size > 0
            and new_size > 0
            and old_size != new_size
        ):
            log.warning(
                "V11 REFRESH REJECTED | "
                "old_size=%d new_size=%d",
                old_size,
                new_size,
            )

            return None

        old_name = item.get("name")
        new_name = fresh.get("name")

        if (
            old_name
            and new_name
            and old_name != "diskwala_file"
            and new_name != "diskwala_file"
            and _safe_filename(old_name).casefold()
            != _safe_filename(new_name).casefold()
        ):
            log.warning(
                "V11 REFRESH REJECTED | filename mismatch"
            )

            return None

        updated = dict(item)

        updated["url"] = new_url

        updated["headers"] = dict(
            fresh.get("headers") or {}
        )

        updated["size"] = new_size or old_size

        updated["name"] = (
            old_name
            or new_name
            or "diskwala_file"
        )

        updated["media"] = (
            fresh.get("media")
            or item.get("media")
            or "document"
        )

        updated["content_type"] = (
            fresh.get("content_type")
            or item.get("content_type")
            or "application/octet-stream"
        )

        updated["source"] = "diskwala"

        updated["ref"] = dict(reference)

        changed_url = (
            previous_url != new_url
        )

        changed_headers = (
            (item.get("headers") or {})
            != updated["headers"]
        )

        log.info(
            "V11 REFRESH SUCCESS | "
            "host=%s changed_url=%s "
            "changed_headers=%s",
            _safe_host(new_url),
            changed_url,
            changed_headers,
        )

        if not changed_url and not changed_headers:
            log.warning(
                "V11 REFRESH | server returned "
                "the same URL and headers"
            )

        return updated

    except asyncio.CancelledError:
        raise

    except TimeoutError:
        log.warning(
            "V11 REFRESH FAILED | timeout"
        )

        return None

    except ResolveError:
        log.warning(
            "V11 REFRESH FAILED | file unavailable"
        )

        return None

    except Exception as exc:
        log.warning(
            "V11 REFRESH FAILED | error=%s",
            type(exc).__name__,
        )

        return None
