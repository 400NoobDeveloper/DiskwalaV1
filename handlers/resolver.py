"""
DiskWala resolver without an external resolver API key.

This resolver opens the public DiskWala page in Chromium and captures:
- JSON resolver responses
- XHR/fetch URLs
- direct media URLs
- download/stream URLs
- browser performance resource URLs

Required public functions used by uploader.py:
    source_of(url)
    resolve(url)
    refresh_url(item)
"""

import asyncio
import json
import logging
import re
from urllib.parse import urlparse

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
    "source",
)


FILENAME_KEYS = (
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
    ".ts",
    ".m3u8",
)


AUDIO_EXTENSIONS = (
    ".mp3",
    ".m4a",
    ".aac",
    ".wav",
    ".flac",
    ".ogg",
)


IMAGE_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
)


class ResolveError(Exception):
    """Resolver error safe to display to the user."""


def _host_matches(hostname):
    hostname = (hostname or "").lower().rstrip(".")

    return any(
        hostname == domain
        or hostname.endswith("." + domain)
        for domain in DISKWALA_DOMAINS
    )


def _is_valid_http_url(value):
    if not isinstance(value, str):
        return False

    value = value.strip()

    return value.startswith(("http://", "https://"))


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


def _find_url_in_payload(payload):
    """
    Search nested JSON for direct URL fields.
    """
    for node in _walk(payload):
        for key in DIRECT_URL_KEYS:
            value = node.get(key)

            if _is_valid_http_url(value):
                return value.strip()

    return None


def _find_value_in_payload(payload, keys):
    """
    Search nested JSON for a string value by key.
    """
    for node in _walk(payload):
        for key in keys:
            value = node.get(key)

            if isinstance(value, str) and value.strip():
                return value.strip()

    return None


def _find_size_in_payload(payload):
    """
    Read file size from fields such as:
    size, file_size, sizebytes, sizeBytes.
    """
    for node in _walk(payload):
        for key in SIZE_KEYS:
            value = node.get(key)

            if isinstance(value, bool):
                continue

            if isinstance(value, int):
                return max(0, value)

            if isinstance(value, float):
                return max(0, int(value))

            if isinstance(value, str):
                value = value.strip()

                if value.isdigit():
                    return int(value)

    return 0


def _safe_filename(filename):
    """
    Produce a safe Telegram filename.
    """
    filename = str(filename or "").strip()

    if not filename:
        return "diskwala_video.mp4"

    filename = re.sub(r"[\\/:*?\"<>|]+", "_", filename)
    filename = re.sub(r"\s+", " ", filename).strip()
    filename = filename[:180]

    return filename or "diskwala_video.mp4"


def _filename_from_payload(payload):
    filename = _find_value_in_payload(payload, FILENAME_KEYS)
    extension = _find_value_in_payload(payload, EXTENSION_KEYS)

    filename = _safe_filename(filename)

    if extension:
        extension = extension.strip().lstrip(".")

        if "." not in filename:
            filename = f"{filename}.{extension}"

    return filename


def _media_type(filename, content_type=""):
    """
    Return the media type expected by uploader.py.
    """
    filename_lower = filename.lower()
    content_type = (content_type or "").lower()

    if "audio/" in content_type:
        return "audio"

    if "image/" in content_type:
        return "photo"

    if "video/" in content_type:
        return "video"

    if filename_lower.endswith(VIDEO_EXTENSIONS):
        return "video"

    if filename_lower.endswith(AUDIO_EXTENSIONS):
        return "audio"

    if filename_lower.endswith(IMAGE_EXTENSIONS):
        return "photo"

    return "document"


def _looks_like_media_url(url):
    """
    Check whether a captured browser URL looks like a media/download URL.
    """
    if not _is_valid_http_url(url):
        return False

    parsed = urlparse(url)
    path = parsed.path.lower()
    full_url = url.lower()

    # Do not use the public DiskWala page itself.
    if _host_matches(parsed.hostname):
        if (
            "sharing" in path
            or "share" in path
            or path.endswith("/")
        ):
            return False

    media_markers = (
        "/download",
        "/downloads",
        "/stream",
        "/media",
        "/video",
        "/file",
        "/files",
        "download=",
        "stream=",
        "file_url=",
        "download_url=",
    )

    if any(marker in full_url for marker in media_markers):
        return True

    if path.endswith(VIDEO_EXTENSIONS):
        return True

    if path.endswith(AUDIO_EXTENSIONS):
        return True

    if path.endswith(IMAGE_EXTENSIONS):
        return True

    if path.endswith(".bin"):
        return True

    return False


def _clean_url(value):
    """
    Clean URLs extracted from plain text.
    """
    if not isinstance(value, str):
        return None

    value = value.strip()
    value = value.rstrip("),]}>'\"")

    if not _is_valid_http_url(value):
        return None

    return value


def _extract_urls_from_text(text):
    if not isinstance(text, str):
        return []

    matches = re.findall(
        r"https?://[^\s\"'<>]+",
        text,
        flags=re.IGNORECASE,
    )

    result = []

    for match in matches:
        cleaned = _clean_url(match)

        if cleaned and cleaned not in result:
            result.append(cleaned)

    return result


def _make_item(
    share_url,
    direct_url,
    payload=None,
    cookies=None,
    response_headers=None,
):
    payload = payload or {}
    response_headers = response_headers or {}

    filename = _filename_from_payload(payload)

    size = _find_size_in_payload(payload)

    content_type = (
        response_headers.get("content-type")
        or _find_value_in_payload(
            payload,
            (
                "type",
                "mime",
                "mime_type",
                "mimeType",
                "content_type",
                "contentType",
            ),
        )
        or ""
    )

    media = _media_type(filename, content_type)

    headers = {
        "User-Agent": USER_AGENT,
        "Referer": share_url,
        "Accept": "*/*",
    }

    origin = f"{urlparse(share_url).scheme}://{urlparse(share_url).netloc}"

    if origin:
        headers["Origin"] = origin

    if cookies:
        cookie_header = "; ".join(
            f"{cookie['name']}={cookie['value']}"
            for cookie in cookies
            if cookie.get("name") and cookie.get("value")
        )

        if cookie_header:
            headers["Cookie"] = cookie_header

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


class DiskwalaResolver:
    """
    Resolve DiskWala links through the public website.

    No external DiskWala API key is required.
    """

    MAX_WAIT_SECONDS = 60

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

        captured_payloads = []
        captured_urls = []
        captured_response_urls = []
        captured_request_urls = []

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

            async def save_candidate_url(url):
                url = _clean_url(url)

                if not url:
                    return

                if url in captured_urls:
                    return

                if _looks_like_media_url(url):
                    captured_urls.append(url)

                    log.info(
                        "Possible direct media URL captured: %s",
                        url,
                    )

            async def extract_payload_urls(payload):
                """
                Recursively inspect every JSON value.
                """
                for node in _walk(payload):
                    for key in DIRECT_URL_KEYS:
                        value = node.get(key)

                        if _is_valid_http_url(value):
                            await save_candidate_url(value)

            async def capture_request(request):
                request_url = request.url

                if request_url not in captured_request_urls:
                    captured_request_urls.append(request_url)

                resource_type = request.resource_type

                if resource_type in {
                    "media",
                    "xhr",
                    "fetch",
                }:
                    await save_candidate_url(request_url)

            async def capture_response(response):
                response_url = response.url

                if response_url not in captured_response_urls:
                    captured_response_urls.append(response_url)

                content_type = (
                    response.headers.get("content-type", "")
                    .lower()
                )

                resource_type = response.request.resource_type

                # Direct media response.
                if (
                    resource_type == "media"
                    or "video/" in content_type
                    or "audio/" in content_type
                    or "application/octet-stream" in content_type
                ):
                    await save_candidate_url(response_url)

                # JSON/XHR/fetch response.
                if (
                    "json" in content_type
                    or resource_type in {"xhr", "fetch"}
                ):
                    try:
                        payload = await response.json()

                        captured_payloads.append(
                            {
                                "response_url": response_url,
                                "payload": payload,
                                "headers": dict(response.headers),
                            }
                        )

                        await extract_payload_urls(payload)

                    except Exception:
                        pass

                # Plain text fallback.
                if (
                    not captured_urls
                    and resource_type in {"xhr", "fetch"}
                ):
                    try:
                        text = await response.text()

                        for value in _extract_urls_from_text(text):
                            await save_candidate_url(value)

                    except Exception:
                        pass

            page.on("request", capture_request)
            page.on("response", capture_response)

            try:
                log.info("Opening DiskWala URL: %s", share_url)

                await page.goto(
                    share_url,
                    wait_until="domcontentloaded",
                    timeout=45_000,
                )

                # Allow the initial page JavaScript to execute.
                await page.wait_for_timeout(4_000)

                # Some DiskWala pages trigger the real request only after
                # clicking a button.
                selectors = (
                    "button:has-text('Download')",
                    "button:has-text('download')",
                    "button:has-text('Watch')",
                    "button:has-text('watch')",
                    "button:has-text('Play')",
                    "button:has-text('play')",
                    "button:has-text('Open')",
                    "button:has-text('open')",
                    "a:has-text('Download')",
                    "a:has-text('download')",
                    "a:has-text('Watch')",
                    "a:has-text('watch')",
                    "a:has-text('Play')",
                    "a:has-text('play')",
                    "[class*='download']",
                    "[id*='download']",
                )

                for selector in selectors:
                    try:
                        locator = page.locator(selector)
                        count = await locator.count()

                        if count:
                            await locator.first.click(
                                timeout=3_000,
                                force=True,
                            )

                            await page.wait_for_timeout(2_000)

                    except Exception:
                        continue

                # Important:
                # The first response can contain only fileInfo metadata.
                # Continue waiting for the later download response.
                deadline = (
                    asyncio.get_running_loop().time()
                    + self.MAX_WAIT_SECONDS
                )

                while (
                    asyncio.get_running_loop().time() < deadline
                    and not captured_urls
                ):
                    await page.wait_for_timeout(500)

                # Check resources loaded by the browser.
                if not captured_urls:
                    try:
                        resource_urls = await page.evaluate(
                            """
                            () => performance
                                .getEntriesByType("resource")
                                .map(entry => entry.name)
                            """
                        )

                        for resource_url in resource_urls:
                            await save_candidate_url(resource_url)

                    except Exception:
                        pass

                # Search page HTML and visible page text.
                if not captured_urls:
                    try:
                        page_html = await page.content()

                        for value in _extract_urls_from_text(page_html):
                            await save_candidate_url(value)

                    except Exception:
                        pass

                if not captured_urls:
                    try:
                        body_text = await page.locator(
                            "body"
                        ).inner_text(timeout=5_000)

                        for value in _extract_urls_from_text(body_text):
                            await save_candidate_url(value)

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

        if not captured_urls:
            response_preview = "{}"

            if captured_payloads:
                try:
                    response_preview = json.dumps(
                        captured_payloads[-1]["payload"],
                        ensure_ascii=False,
                        default=str,
                    )[:1_500]
                except Exception:
                    response_preview = str(
                        captured_payloads[-1]
                    )[:1_500]

            endpoints = []

            for endpoint in (
                captured_response_urls
                + captured_request_urls
            ):
                if endpoint not in endpoints:
                    endpoints.append(endpoint)

            endpoint_preview = "\n".join(endpoints[-30:])

            raise ResolveError(
                "DiskWala returned metadata, but no direct download URL "
                "was captured.\n\n"
                "Last response:\n"
                f"{response_preview}\n\n"
                "Captured endpoints:\n"
                f"{endpoint_preview}"
            )

        # Prefer URLs that look like actual media/download URLs.
        direct_url = captured_urls[0]

        for candidate in captured_urls:
            lower = candidate.lower()

            if any(
                marker in lower
                for marker in (
                    "/download",
                    "/downloads",
                    "/stream",
                    "/media",
                    "/video",
                    "/file",
                    ".mp4",
                    ".mkv",
                    ".webm",
                    ".m3u8",
                )
            ):
                direct_url = candidate
                break

        # Prefer the latest payload because the first payload is commonly
        # only the fileInfo metadata object.
        selected_payload = {}
        selected_headers = {}

        for entry in reversed(captured_payloads):
            payload = entry["payload"]

            if _find_url_in_payload(payload):
                selected_payload = payload
                selected_headers = entry.get("headers") or {}
                break

        if not selected_payload and captured_payloads:
            selected_payload = captured_payloads[-1]["payload"]
            selected_headers = captured_payloads[-1].get("headers") or {}

        return _make_item(
            share_url=share_url,
            direct_url=direct_url,
            payload=selected_payload,
            cookies=cookies,
            response_headers=selected_headers,
        )

    async def resolve(self, share_url):
        if not self.validate_share_url(share_url):
            raise ResolveError("Invalid DiskWala share link.")

        item = await self.resolve_with_browser(share_url)

        return [item]


def source_of(url):
    """
    Return 'diskwala' for DiskWala links.
    """
    if DiskwalaResolver.validate_share_url(url):
        return "diskwala"

    return None


async def resolve(url):
    resolver = DiskwalaResolver()

    return await resolver.resolve(url)


async def refresh_url(item):
    """
    Re-resolve an expired direct URL using the original share URL.
    """
    reference = item.get("ref") or {}
    share_url = reference.get("share")

    if not share_url:
        return None

    try:
        fresh_items = await resolve(share_url)

        if not fresh_items:
            return None

        fresh = fresh_items[0]
        updated = dict(item)

        updated["url"] = fresh.get("url")
        updated["headers"] = fresh.get("headers", {})
        updated["size"] = fresh.get("size") or item.get("size") or 0
        updated["name"] = fresh.get("name") or item.get("name")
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
        log.exception("Could not refresh DiskWala URL")

        return None
