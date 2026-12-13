"""
DiskWala resolver.

This resolver does not require a DiskWala API key.

It opens the real DiskWala share page in Chromium. DiskWala's own
JavaScript creates the required Appicrypt header. The resolver then
captures the temp_info response and extracts:

    fileInfo.url
    fileInfo.name
    fileInfo.extension
    fileInfo.size
    fileInfo.type
"""

import asyncio
import json
import logging
import re
from urllib.parse import parse_qs, unquote, urlparse

from handlers import toolkits

log = logging.getLogger("diskwala-resolver")


USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 "
    "(KHTML, like Gecko) "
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
    "url",
    "download_url",
    "downloadUrl",
    "download_link",
    "downloadLink",
    "stream_url",
    "streamUrl",
    "stream_link",
    "streamLink",
    "direct_url",
    "directUrl",
    "direct_link",
    "directLink",
    "file_url",
    "fileUrl",
    "file_link",
    "fileLink",
    "media_url",
    "mediaUrl",
    "link",
    "src",
)


NAME_KEYS = (
    "name",
    "file_name",
    "fileName",
    "filename",
    "title",
)


EXTENSION_KEYS = (
    "extension",
    "ext",
)


SIZE_KEYS = (
    "size",
    "file_size",
    "fileSize",
    "size_bytes",
    "sizeBytes",
    "sizebytes",
    "length",
)


class ResolveError(Exception):
    """Safe resolver error."""


def _host_matches(hostname):
    hostname = (hostname or "").lower().rstrip(".")

    return any(
        hostname == domain
        or hostname.endswith("." + domain)
        for domain in DISKWALA_DOMAINS
    )


def _is_http_url(value):
    return (
        isinstance(value, str)
        and value.strip().startswith(("http://", "https://"))
    )


def _walk(value, depth=0):
    """
    Recursively walk dictionaries and lists.
    """
    if depth > 20:
        return

    if isinstance(value, dict):
        yield value

        for child in value.values():
            yield from _walk(child, depth + 1)

    elif isinstance(value, list):
        for child in value:
            yield from _walk(child, depth + 1)


def _find_value(payload, keys):
    for node in _walk(payload):
        for key in keys:
            value = node.get(key)

            if isinstance(value, str) and value.strip():
                return value.strip()

    return None


def _find_url(payload):
    for node in _walk(payload):
        for key in DIRECT_URL_KEYS:
            value = node.get(key)

            if _is_http_url(value):
                return value.strip()

    return None


def _find_size(payload):
    for node in _walk(payload):
        for key in SIZE_KEYS:
            value = node.get(key)

            if isinstance(value, bool):
                continue

            if isinstance(value, int):
                return max(0, value)

            if isinstance(value, float):
                return max(0, int(value))

            if isinstance(value, str) and value.strip().isdigit():
                return int(value.strip())

    return 0


def _safe_filename(filename):
    filename = str(filename or "").strip()

    if not filename:
        return "diskwala_video.mp4"

    filename = re.sub(r'[\\/:*?"<>|]+', "_", filename)
    filename = re.sub(r"\s+", " ", filename)
    filename = filename.strip()
    filename = filename[:180]

    return filename or "diskwala_video.mp4"


def _make_filename(payload):
    filename = _find_value(payload, NAME_KEYS)
    extension = _find_value(payload, EXTENSION_KEYS)

    filename = _safe_filename(filename)

    if extension:
        extension = extension.strip().lstrip(".")

        if "." not in filename:
            filename = f"{filename}.{extension}"

    return filename


def _detect_media_type(filename, content_type=""):
    filename_lower = filename.lower()
    content_type = (content_type or "").lower()

    if content_type.startswith("video/"):
        return "video"

    if content_type.startswith("audio/"):
        return "audio"

    if content_type.startswith("image/"):
        return "photo"

    if filename_lower.endswith(
        (
            ".mp4",
            ".mkv",
            ".webm",
            ".avi",
            ".mov",
            ".flv",
            ".wmv",
            ".m4v",
            ".3gp",
            ".ts",
            ".m3u8",
        )
    ):
        return "video"

    if filename_lower.endswith(
        (
            ".mp3",
            ".m4a",
            ".aac",
            ".wav",
            ".flac",
            ".ogg",
        )
    ):
        return "audio"

    if filename_lower.endswith(
        (
            ".jpg",
            ".jpeg",
            ".png",
            ".gif",
            ".webp",
        )
    ):
        return "photo"

    return "document"


def _extract_id_from_url(share_url):
    """
    Extract a DiskWala file ID when possible.

    Supports formats such as:
        /app/<id>
        /sharing/link?surl=<id>
        /share/<id>
        /d/<id>
        /view/<id>
        /f/<id>
        /s/<id>
    """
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
            return unquote(values[0].strip())

    parts = [
        unquote(part.strip())
        for part in parsed.path.split("/")
        if part.strip()
    ]

    if not parts:
        return None

    known_path_names = {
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
        if part.lower() in known_path_names and index + 1 < len(parts):
            return parts[index + 1]

    # Fallback: use the last path component.
    return parts[-1]


def _is_temp_info_url(url):
    url_lower = url.lower()

    return any(
        marker in url_lower
        for marker in TEMP_INFO_MARKERS
    )


def _is_direct_media_url(url, content_type=""):
    if not _is_http_url(url):
        return False

    url_lower = url.lower()
    content_type = (content_type or "").lower()

    if content_type.startswith(("video/", "audio/")):
        return True

    if any(
        extension in url_lower
        for extension in (
            ".mp4",
            ".mkv",
            ".webm",
            ".avi",
            ".mov",
            ".m4v",
            ".mp3",
            ".m4a",
            ".m3u8",
        )
    ):
        return True

    return any(
        marker in url_lower
        for marker in (
            "/download",
            "/stream",
            "/media",
            "/video",
            "/file",
        )
    )


def _extract_url_from_text(text):
    if not isinstance(text, str):
        return None

    matches = re.findall(
        r"https?://[^\s\"'<>]+",
        text,
        flags=re.IGNORECASE,
    )

    for value in matches:
        value = value.rstrip("),]}>'\"")

        if _is_http_url(value):
            return value

    return None


def _build_item(
    share_url,
    payload,
    direct_url,
    response_headers=None,
    cookies=None,
):
    response_headers = response_headers or {}
    cookies = cookies or []

    file_info = payload

    if isinstance(payload, dict):
        file_info = payload.get("fileInfo") or payload

    if not isinstance(file_info, dict):
        file_info = payload

    filename = _make_filename(file_info)
    size = _find_size(file_info)

    content_type = (
        response_headers.get("content-type")
        or file_info.get("type")
        or file_info.get("mime")
        or file_info.get("mimeType")
        or ""
    )

    headers = {
        "User-Agent": USER_AGENT,
        "Referer": share_url,
        "Accept": "*/*",
    }

    parsed = urlparse(share_url)

    if parsed.scheme and parsed.netloc:
        headers["Origin"] = (
            f"{parsed.scheme}://{parsed.netloc}"
        )

    cookie_header = "; ".join(
        f"{cookie.get('name')}={cookie.get('value')}"
        for cookie in cookies
        if cookie.get("name") and cookie.get("value")
    )

    if cookie_header:
        headers["Cookie"] = cookie_header

    try:
        media = toolkits.media_type(filename, content_type)
    except Exception:
        media = _detect_media_type(filename, content_type)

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
        "media": media or _detect_media_type(
            filename,
            content_type,
        ),
    }


class DiskwalaResolver:
    """
    Resolve DiskWala links using the public web application.

    No DiskWala API key is used.
    """

    WAIT_SECONDS = 60

    @staticmethod
    def validate_share_url(url):
        try:
            parsed = urlparse(str(url))

            if parsed.scheme not in ("http", "https"):
                return False

            if parsed.username or parsed.password:
                return False

            return _host_matches(parsed.hostname)

        except Exception:
            return False

    async def resolve_with_browser(self, share_url):
        try:
            from playwright.async_api import (
                TimeoutError as PlaywrightTimeoutError,
                async_playwright,
            )
        except ImportError as exc:
            raise ResolveError(
                "Playwright is not installed.\n\n"
                "Run:\n"
                "pip install -r requirements.txt\n"
                "python -m playwright install chromium"
            ) from exc

        captured_temp_info = []
        captured_payloads = []
        captured_media_urls = []
        captured_requests = []
        captured_responses = []

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-setuid-sandbox",
                ],
            )

            context = await browser.new_context(
                user_agent=USER_AGENT,
                java_script_enabled=True,
                ignore_https_errors=False,
                viewport={
                    "width": 1366,
                    "height": 768,
                },
            )

            page = await context.new_page()

            async def on_request(request):
                request_url = request.url

                captured_requests.append(request_url)

                if (
                    request.resource_type in {
                        "media",
                        "xhr",
                        "fetch",
                    }
                    and _is_direct_media_url(request_url)
                ):
                    if request_url not in captured_media_urls:
                        captured_media_urls.append(request_url)

            async def on_response(response):
                response_url = response.url

                captured_responses.append(response_url)

                content_type = (
                    response.headers.get("content-type", "")
                    .lower()
                )

                resource_type = response.request.resource_type

                # Capture real media responses.
                if (
                    resource_type == "media"
                    or content_type.startswith("video/")
                    or content_type.startswith("audio/")
                    or content_type == "application/octet-stream"
                ):
                    if response_url not in captured_media_urls:
                        captured_media_urls.append(response_url)

                # The important DiskWala response is normally temp_info.
                if _is_temp_info_url(response_url):
                    try:
                        payload = await response.json()

                        captured_temp_info.append(
                            {
                                "url": response_url,
                                "payload": payload,
                                "headers": dict(response.headers),
                            }
                        )

                        log.info(
                            "Captured DiskWala temp_info response: %s",
                            response_url,
                        )

                    except Exception:
                        log.exception(
                            "DiskWala temp_info response was not JSON"
                        )

                # Inspect all JSON/XHR/fetch responses as fallback.
                if (
                    "json" in content_type
                    or resource_type in {"xhr", "fetch"}
                ):
                    try:
                        payload = await response.json()

                        captured_payloads.append(
                            {
                                "url": response_url,
                                "payload": payload,
                                "headers": dict(response.headers),
                            }
                        )

                    except Exception:
                        pass

                # Plain text fallback.
                if (
                    resource_type in {"xhr", "fetch"}
                    and not captured_media_urls
                ):
                    try:
                        text = await response.text()
                        media_url = _extract_url_from_text(text)

                        if media_url:
                            captured_media_urls.append(media_url)

                    except Exception:
                        pass

            page.on("request", on_request)
            page.on("response", on_response)

            try:
                log.info("Opening DiskWala share page: %s", share_url)

                await page.goto(
                    share_url,
                    wait_until="domcontentloaded",
                    timeout=45_000,
                )

                # Let DiskWala JavaScript generate Appicrypt and call
                # the temp_info endpoint.
                await page.wait_for_timeout(5_000)

                # Some pages require an interaction to start resolution.
                clickable_selectors = (
                    "button:has-text('Download')",
                    "button:has-text('Watch')",
                    "button:has-text('Play')",
                    "button:has-text('Open')",
                    "a:has-text('Download')",
                    "a:has-text('Watch')",
                    "a:has-text('Play')",
                    "[id*='download']",
                    "[class*='download']",
                )

                for selector in clickable_selectors:
                    try:
                        element = page.locator(selector)

                        if await element.count() > 0:
                            await element.first.click(
                                timeout=3_000,
                                force=True,
                            )

                            await page.wait_for_timeout(2_000)

                    except Exception:
                        continue

                deadline = (
                    asyncio.get_running_loop().time()
                    + self.WAIT_SECONDS
                )

                while (
                    asyncio.get_running_loop().time() < deadline
                    and not captured_temp_info
                    and not captured_media_urls
                ):
                    await page.wait_for_timeout(500)

                # Check browser performance resources.
                try:
                    resources = await page.evaluate(
                        """
                        () => performance
                            .getEntriesByType("resource")
                            .map(entry => entry.name)
                        """
                    )

                    for resource_url in resources:
                        if _is_direct_media_url(resource_url):
                            if resource_url not in captured_media_urls:
                                captured_media_urls.append(
                                    resource_url
                                )

                except Exception:
                    pass

            except PlaywrightTimeoutError as exc:
                raise ResolveError(
                    "DiskWala page timed out while resolving the file."
                ) from exc

            finally:
                cookies = await context.cookies()

                await context.close()
                await browser.close()

        # 1. Best result: fileInfo.url from temp_info.
        for entry in reversed(captured_temp_info):
            payload = entry["payload"]

            direct_url = _find_url(payload)

            if direct_url:
                return _build_item(
                    share_url=share_url,
                    payload=payload,
                    direct_url=direct_url,
                    response_headers=entry.get("headers"),
                    cookies=cookies,
                )

        # 2. Fallback: any JSON response containing a usable URL.
        for entry in reversed(captured_payloads):
            payload = entry["payload"]

            direct_url = _find_url(payload)

            if direct_url:
                return _build_item(
                    share_url=share_url,
                    payload=payload,
                    direct_url=direct_url,
                    response_headers=entry.get("headers"),
                    cookies=cookies,
                )

        # 3. Fallback: direct media request captured by Chromium.
        if captured_media_urls:
            payload = {}

            for entry in reversed(captured_temp_info):
                payload = entry["payload"]
                break

            if not payload and captured_payloads:
                payload = captured_payloads[-1]["payload"]

            return _build_item(
                share_url=share_url,
                payload=payload,
                direct_url=captured_media_urls[0],
                cookies=cookies,
            )

        # 4. Return a useful diagnostic error.
        preview = "{}"

        if captured_temp_info:
            preview = json.dumps(
                captured_temp_info[-1]["payload"],
                ensure_ascii=False,
                default=str,
            )[:2_000]

        elif captured_payloads:
            preview = json.dumps(
                captured_payloads[-1]["payload"],
                ensure_ascii=False,
                default=str,
            )[:2_000]

        endpoint_list = []

        for endpoint in captured_responses + captured_requests:
            if endpoint not in endpoint_list:
                endpoint_list.append(endpoint)

        endpoint_preview = "\n".join(endpoint_list[-40:])

        raise ResolveError(
            "DiskWala did not return a usable download URL.\n\n"
            "The first response may contain only fileInfo metadata.\n\n"
            f"Response preview:\n{preview}\n\n"
            f"Captured endpoints:\n{endpoint_preview}"
        )

    async def resolve(self, share_url):
        if not self.validate_share_url(share_url):
            raise ResolveError("Invalid DiskWala share URL.")

        item = await self.resolve_with_browser(share_url)

        return [item]


def source_of(url):
    """
    Return diskwala for DiskWala URLs.
    """
    if DiskwalaResolver.validate_share_url(url):
        return "diskwala"

    return None


async def resolve(url):
    resolver = DiskwalaResolver()

    return await resolver.resolve(url)


async def refresh_url(item):
    """
    Re-resolve the original DiskWala share URL if the direct URL expires.
    """
    reference = item.get("ref") or {}
    share_url = reference.get("share")

    if not share_url:
        return None

    try:
        items = await resolve(share_url)

        if not items:
            return None

        fresh = items[0]
        updated = dict(item)

        updated["url"] = fresh.get("url")
        updated["headers"] = fresh.get("headers", {})
        updated["name"] = fresh.get("name") or item.get("name")
        updated["size"] = fresh.get("size") or item.get("size") or 0
        updated["media"] = fresh.get("media") or item.get("media")
        updated["content_type"] = (
            fresh.get("content_type")
            or item.get("content_type")
            or ""
        )

        return updated

    except asyncio.CancelledError:
        raise

    except Exception:
        log.exception("DiskWala URL refresh failed")
        return None
