"""
handlers/resolver.py

DiskWala resolver without an external resolver API key.

The resolver opens the public DiskWala share page in Chromium and
captures the direct file information returned by the page.

Supported by uploader.py:

    resolver.source_of(url)
    await resolver.resolve(url)
    await resolver.refresh_url(item)
"""

import asyncio
import json
import logging
import re
from urllib.parse import urlparse

from handlers import toolkits

log = logging.getLogger("resolver")

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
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
    "direct_url",
    "directUrl",
    "file_url",
    "fileUrl",
    "link",
)

NAME_KEYS = (
    "name",
    "file_name",
    "fileName",
    "filename",
    "title",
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

RESPONSE_MARKERS = (
    "temp_info",
    "file_info",
    "fileinfo",
    "download",
    "resolve",
)


class ResolveError(Exception):
    """Safe error that can be displayed to the user."""


def _host_matches(hostname):
    hostname = (hostname or "").lower().rstrip(".")

    return any(
        hostname == domain or hostname.endswith("." + domain)
        for domain in DISKWALA_DOMAINS
    )


def _walk(value, depth=0):
    """Walk nested JSON dictionaries and lists."""
    if depth > 12:
        return

    if isinstance(value, dict):
        yield value

        for child in value.values():
            yield from _walk(child, depth + 1)

    elif isinstance(value, list):
        for child in value:
            yield from _walk(child, depth + 1)


def _find_string(data, keys):
    for node in _walk(data):
        for key in keys:
            value = node.get(key)

            if isinstance(value, str) and value.strip():
                value = value.strip()

                if value.startswith(("http://", "https://")):
                    return value

    return None


def _find_any_string(data, keys):
    for node in _walk(data):
        for key in keys:
            value = node.get(key)

            if isinstance(value, str) and value.strip():
                return value.strip()

    return None


def _find_size(data):
    for node in _walk(data):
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


def _clean_name(name):
    try:
        return toolkits.clean_filename(
            name or "video.mp4",
            fallback="video.mp4",
        )
    except Exception:
        name = str(name or "video.mp4")
        name = re.sub(r"[^\w.\- ()\[\]]+", "_", name)
        return name[:180] or "video.mp4"


def _make_item(share_url, data):
    direct_url = _find_string(data, DIRECT_URL_KEYS)

    if not direct_url:
        raise ResolveError(
            "DiskWala did not return a direct download URL. "
            "The DiskWala page format may have changed."
        )

    filename = _find_any_string(data, NAME_KEYS)
    filename = _clean_name(filename)

    size = _find_size(data)

    try:
        media = toolkits.media_type(filename, "")
    except Exception:
        media = "video"

    return {
        "name": filename,
        "size": size,
        "url": direct_url,
        "headers": {
            "User-Agent": USER_AGENT,
            "Referer": share_url,
            "Accept": "*/*",
        },
        "source": "diskwala",
        "folder": "",
        "ref": {
            "share": share_url,
        },
        "content_type": "",
        "media": media or "video",
    }


class DiskwalaResolver:
    """Resolve DiskWala links without a provider API key."""

    MAX_WAIT_SECONDS = 45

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
                "Playwright is not installed. "
                "Run: pip install playwright && playwright install chromium"
            ) from exc

        captured = []

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                ],
            )

            context = await browser.new_context(
                user_agent=USER_AGENT,
                java_script_enabled=True,
                ignore_https_errors=False,
            )

            page = await context.new_page()

            async def capture_response(response):
                response_url = response.url.lower()

                # Only inspect likely resolver responses.
                if not any(
                    marker in response_url
                    for marker in RESPONSE_MARKERS
                ):
                    return

                content_type = (
                    response.headers.get("content-type", "")
                    .lower()
                )

                if "json" not in content_type:
                    return

                try:
                    payload = await response.json()

                    if isinstance(payload, (dict, list)):
                        captured.append(payload)

                        log.info(
                            "Captured DiskWala response: %s",
                            response.url,
                        )

                except Exception:
                    log.debug(
                        "Could not parse DiskWala response",
                        exc_info=True,
                    )

            page.on("response", capture_response)

            try:
                await page.goto(
                    share_url,
                    wait_until="domcontentloaded",
                    timeout=30_000,
                )

                # Give the page JavaScript enough time to resolve the file.
                deadline = asyncio.get_running_loop().time() + self.MAX_WAIT_SECONDS

                while (
                    asyncio.get_running_loop().time() < deadline
                    and not captured
                ):
                    await page.wait_for_timeout(500)

                # Sometimes the response URL does not contain a known marker.
                # Inspect the page text as a final fallback.
                if not captured:
                    body_text = await page.locator("body").inner_text(
                        timeout=5_000
                    )

                    match = re.search(
                        r"https?://[^\s\"'<>]+",
                        body_text,
                    )

                    if match:
                        captured.append(
                            {
                                "url": match.group(0),
                                "name": "diskwala_video.mp4",
                            }
                        )

            except PlaywrightTimeoutError:
                raise ResolveError(
                    "DiskWala page timed out while resolving the file."
                )

            finally:
                await context.close()
                await browser.close()

        if not captured:
            raise ResolveError(
                "No download information was returned by DiskWala. "
                "The link may be expired, removed, or DiskWala changed its page."
            )

        # Try every captured JSON response until one contains a file URL.
        for payload in reversed(captured):
            try:
                return _make_item(share_url, payload)
            except ResolveError:
                continue

        sample = json.dumps(captured[-1], default=str)[:500]

        raise ResolveError(
            "DiskWala returned data, but no usable download URL was found. "
            f"Response preview: {sample}"
        )

    async def resolve(self, share_url):
        if not self.validate_share_url(share_url):
            raise ResolveError("Invalid DiskWala share link.")

        return [await self.resolve_with_browser(share_url)]


async def _resolve_diskwala(url):
    resolver = DiskwalaResolver()
    return await resolver.resolve(url)


async def _refresh_diskwala(item):
    reference = item.get("ref") or {}
    share_url = reference.get("share")

    if not share_url:
        return None

    try:
        fresh_items = await _resolve_diskwala(share_url)

        if not fresh_items:
            return None

        fresh = fresh_items[0]
        updated = dict(item)

        updated["url"] = fresh["url"]
        updated["headers"] = fresh.get("headers", {})
        updated["size"] = fresh.get("size") or item.get("size") or 0
        updated["name"] = fresh.get("name") or item.get("name")
        updated["media"] = fresh.get("media") or item.get("media")

        return updated

    except asyncio.CancelledError:
        raise

    except Exception as exc:
        log.warning(
            "DiskWala URL refresh failed: %s",
            type(exc).__name__,
        )
        return None


def source_of(url):
    """
    Return 'diskwala' for DiskWala share links.
    Other HTTP links are handled as direct links by uploader.py.
    """
    return "diskwala" if DiskwalaResolver.validate_share_url(url) else None


async def resolve(url):
    return await _resolve_diskwala(url)


async def refresh_url(item):
    return await _refresh_diskwala(item)
