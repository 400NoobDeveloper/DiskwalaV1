"""
Experimental DiskWala public-share resolver.

No paid resolver API, credentials, forged integrity headers, DRM bypass, or
private API token generation is used. If DiskWala does not expose a public
media URL to its own web page, resolution fails with a clear error.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

log = logging.getLogger(__name__)

_ALLOWED_HOSTS = {"diskwala.com", "www.diskwala.com"}
_SHARE_PATH = re.compile(r"^/app/([A-Za-z0-9_-]{6,128})/?$")
_BROWSER_SEMAPHORE = asyncio.Semaphore(1)


class DiskWalaError(Exception):
    """Base error whose message is safe to show to the user."""


class InvalidDiskWalaUrl(DiskWalaError):
    pass


class AppOnlyDiskWala(DiskWalaError):
    pass


class ResolverUnavailable(DiskWalaError):
    pass


@dataclass
class ResolvedMedia:
    url: str
    name: str
    size: int | None = None
    headers: dict[str, str] = field(default_factory=dict)


def normalize_share_url(value: str) -> str:
    """Validate and canonicalize an official DiskWala share URL."""
    try:
        parsed = urlsplit(value.strip())
    except Exception as exc:
        raise InvalidDiskWalaUrl(
            "That is not a valid DiskWala URL."
        ) from exc

    if parsed.scheme.lower() not in {"http", "https"}:
        raise InvalidDiskWalaUrl(
            "The DiskWala URL must use HTTP or HTTPS."
        )

    if (parsed.hostname or "").lower() not in _ALLOWED_HOSTS:
        raise InvalidDiskWalaUrl(
            "Only official diskwala.com share links are accepted."
        )

    if parsed.username or parsed.password:
        raise InvalidDiskWalaUrl(
            "URLs containing credentials are not accepted."
        )

    match = _SHARE_PATH.match(parsed.path)
    if not match:
        raise InvalidDiskWalaUrl(
            "Expected a link like https://diskwala.com/app/SHARE_ID"
        )

    return f"https://diskwala.com/app/{match.group(1)}"


def safe_filename(
    value: Any,
    fallback: str = "diskwala_video.mp4",
) -> str:
    """Remove paths, control characters, and unsafe filename characters."""
    name = (
        unquote(str(value or ""))
        .replace("\\", "/")
        .rsplit("/", 1)[-1]
    )

    name = re.sub(r"[\x00-\x1f\x7f]+", "", name)
    name = re.sub(
        r"[^\w .()\[\]-]+",
        "_",
        name,
        flags=re.UNICODE,
    )
    name = name.strip(" .") or fallback

    if len(name) > 180:
        suffix = Path(name).suffix[:12]
        name = (
            name[: 180 - len(suffix)].rstrip(" .")
            + suffix
        )

    return name


def _public_media_url(value: Any) -> str | None:
    """Accept an HTTPS URL that does not use an obvious private address."""
    if not isinstance(value, str) or len(value) > 8192:
        return None

    value = value.strip()

    try:
        parsed = urlsplit(value)
    except ValueError:
        return None

    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None

    if parsed.username or parsed.password:
        return None

    host = parsed.hostname.rstrip(".").lower()

    if host == "localhost" or host.endswith(".local"):
        return None

    try:
        address = ipaddress.ip_address(host)

        if not address.is_global:
            return None
    except ValueError:
        # Normal DNS hostname, not an IP literal.
        pass

    # Do not mistake another DiskWala application page for media.
    if (
        host in _ALLOWED_HOSTS
        and parsed.path.startswith("/app/")
    ):
        return None

    return value


def _find_file_info(payload: Any) -> dict[str, Any] | None:
    """Find fileInfo recursively in a decoded JSON response."""
    if isinstance(payload, dict):
        candidate = payload.get("fileInfo")

        if isinstance(candidate, dict):
            return candidate

        for child in payload.values():
            found = _find_file_info(child)

            if found is not None:
                return found

    elif isinstance(payload, list):
        for child in payload:
            found = _find_file_info(child)

            if found is not None:
                return found

    return None


def _positive_int(value: Any) -> int | None:
    try:
        number = int(value)
        return number if number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _build_result(
    share_url: str,
    media_url: str,
    info: dict[str, Any] | None,
) -> ResolvedMedia | None:
    media_url = _public_media_url(media_url)

    if not media_url:
        return None

    info = info or {}
    url_name = Path(
        unquote(urlsplit(media_url).path)
    ).name

    name = safe_filename(
        info.get("name")
        or url_name
        or "diskwala_video.mp4"
    )

    if not Path(name).suffix:
        url_suffix = Path(url_name).suffix

        if url_suffix and len(url_suffix) <= 10:
            name += url_suffix
        else:
            name += ".mp4"

    return ResolvedMedia(
        url=media_url,
        name=name,
        size=_positive_int(info.get("size")),
        headers={"Referer": share_url},
    )


def _manual_fallback(
    share_url: str,
) -> ResolvedMedia | None:
    """
    Optional fallback JSON, enabled by creating diskwala_links.json.

    Supported forms:
      {"SHARE_ID": "https://cdn.example/video.mp4"}

      {
        "SHARE_ID": {
          "url": "https://cdn.example/video.mp4",
          "name": "video.mp4",
          "size": 123
        }
      }
    """
    map_file = Path(
        os.getenv(
            "DISKWALA_MAP_FILE",
            "diskwala_links.json",
        )
    )

    if not map_file.is_file():
        return None

    try:
        data = json.loads(
            map_file.read_text(encoding="utf-8")
        )

        share_id = (
            urlsplit(share_url)
            .path.rstrip("/")
            .rsplit("/", 1)[-1]
        )

        entry = data.get(share_id) or data.get(share_url)

        if isinstance(entry, str):
            entry = {"url": entry}

        if (
            not isinstance(entry, dict)
            or not entry.get("url")
        ):
            return None

        return _build_result(
            share_url,
            entry["url"],
            entry,
        )

    except Exception as exc:
        log.warning(
            "Could not read DiskWala fallback map: %s",
            type(exc).__name__,
        )
        return None


async def resolve_diskwala(
    share_url: str,
    timeout: int = 75,
) -> ResolvedMedia:
    """
    Resolve automatically, then try the optional manual JSON fallback.

    The outer timeout covers semaphore waiting, Playwright startup, page
    navigation, response inspection, and normal browser cleanup.
    """
    share_url = normalize_share_url(share_url)
    timeout = max(20, min(int(timeout), 120))

    async def browser_job() -> ResolvedMedia:
        async with _BROWSER_SEMAPHORE:
            return await _resolve_with_browser(
                share_url,
                timeout,
            )

    log.info(
        "DiskWala resolution started; timeout=%s seconds",
        timeout,
    )

    try:
        result = await asyncio.wait_for(
            browser_job(),
            timeout=timeout,
        )

        log.info("DiskWala resolution succeeded")
        return result

    except asyncio.CancelledError:
        log.info("DiskWala resolution was cancelled")
        raise

    except asyncio.TimeoutError as exc:
        log.error(
            "DiskWala resolution exceeded %s seconds",
            timeout,
        )

        fallback = await asyncio.to_thread(
            _manual_fallback,
            share_url,
        )

        if fallback is not None:
            log.info(
                "Using manual DiskWala fallback after timeout"
            )
            return fallback

        raise ResolverUnavailable(
            f"DiskWala resolution timed out after {timeout} "
            "seconds. Please try again later."
        ) from exc

    except DiskWalaError as exc:
        log.warning(
            "DiskWala resolution failed: %s: %s",
            type(exc).__name__,
            exc,
        )

        fallback = await asyncio.to_thread(
            _manual_fallback,
            share_url,
        )

        if fallback is not None:
            log.info("Using manual DiskWala fallback")
            return fallback

        raise

    except Exception as exc:
        log.exception(
            "Unexpected DiskWala resolver failure"
        )

        fallback = await asyncio.to_thread(
            _manual_fallback,
            share_url,
        )

        if fallback is not None:
            log.info(
                "Using manual DiskWala fallback after "
                "browser failure"
            )
            return fallback

        raise ResolverUnavailable(
            "The DiskWala browser resolver failed. Check "
            "the Render logs for the recorded exception."
        ) from exc


async def _resolve_with_browser(
    share_url: str,
    timeout: int,
) -> ResolvedMedia:
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise ResolverUnavailable(
            "Playwright is not installed. Install the "
            "additional requirements and Chromium before "
            "using automatic DiskWala resolution."
        ) from exc

    timeout = max(20, min(int(timeout), 120))

    state: dict[str, Any] = {
        "info": None,
        "url": None,
        "http_status": None,
    }

    found = asyncio.Event()
    pending: set[asyncio.Task] = set()
    navigation_error: Exception | None = None

    log.info(
        "Starting Playwright for DiskWala resolution"
    )

    async with async_playwright() as playwright:
        try:
            log.info("Launching Chromium")

            browser = await playwright.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                ],
            )

            log.info("Chromium started successfully")

        except Exception as exc:
            log.exception("Chromium launch failed")

            raise ResolverUnavailable(
                "Chromium could not start. On Render, use "
                "the supplied Dockerfile so Chromium and "
                "its system dependencies are installed."
            ) from exc

        try:
            context = await browser.new_context(
                accept_downloads=False
            )
            page = await context.new_page()

            async def inspect_response(response) -> None:
                try:
                    response_url = response.url

                    content_type = response.headers.get(
                        "content-type",
                        "",
                    ).lower()

                    resource_type = (
                        response.request.resource_type
                    )

                    path = urlsplit(
                        response_url
                    ).path.lower()

                    if (
                        "temp_info" in response_url
                        and response.status >= 400
                    ):
                        state["http_status"] = (
                            response.status
                        )

                        log.warning(
                            "DiskWala temp_info returned "
                            "HTTP %s",
                            response.status,
                        )

                    is_known_media = path.endswith(
                        (
                            ".mp4",
                            ".m4v",
                            ".mov",
                            ".mkv",
                            ".webm",
                            ".m3u8",
                            ".mpd",
                        )
                    )

                    is_video_response = (
                        resource_type == "media"
                        and content_type.startswith("video/")
                        and "mp2t" not in content_type
                    )

                    if (
                        response.status < 400
                        and (
                            is_known_media
                            or is_video_response
                        )
                    ):
                        candidate = _public_media_url(
                            response_url
                        )

                        if (
                            candidate
                            and not state["url"]
                        ):
                            state["url"] = candidate

                            log.info(
                                "A public media response "
                                "was detected"
                            )
                            found.set()

                    should_read_json = (
                        response.status < 400
                        and "json" in content_type
                        and (
                            "temp_info" in response_url
                            or (
                                "/api/" in response_url
                                and "/file" in response_url
                            )
                        )
                    )

                    if not should_read_json:
                        return

                    payload = await response.json()
                    info = _find_file_info(payload)

                    if info is None:
                        return

                    state["info"] = info

                    # Log field names only, never values, URLs, or tokens.
                    fields = sorted(
                        str(key) for key in info.keys()
                    )

                    log.info(
                        "DiskWala file metadata received; "
                        "fields=%s",
                        fields[:30],
                    )

                    candidate = None
                    raw_url = info.get("url")

                    if (
                        isinstance(raw_url, str)
                        and raw_url.strip()
                    ):
                        # Support both absolute and relative public URLs.
                        absolute_url = urljoin(
                            share_url,
                            raw_url.strip(),
                        )

                        candidate = _public_media_url(
                            absolute_url
                        )

                    if candidate:
                        state["url"] = candidate

                        log.info(
                            "A public media URL was found "
                            "in metadata"
                        )
                        found.set()
                    else:
                        log.info(
                            "DiskWala metadata contained no "
                            "accepted public media URL"
                        )

                except asyncio.CancelledError:
                    raise

                except Exception:
                    # Responses can disappear during navigation.
                    return

            def on_response(response) -> None:
                task = asyncio.create_task(
                    inspect_response(response)
                )

                pending.add(task)
                task.add_done_callback(pending.discard)

            page.on("response", on_response)

            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout

            log.info(
                "Opening the DiskWala public share page"
            )

            try:
                await page.goto(
                    share_url,
                    wait_until="domcontentloaded",
                    timeout=min(30, timeout) * 1000,
                )

                log.info(
                    "DiskWala page navigation completed"
                )

            except Exception as exc:
                navigation_error = exc

                log.warning(
                    "DiskWala page navigation failed: %s",
                    type(exc).__name__,
                )

            async def wait_for_media(
                seconds: float,
            ) -> None:
                """Wait without exceeding the outer deadline."""
                if state["url"]:
                    return

                remaining = min(
                    seconds,
                    max(
                        0.0,
                        deadline - loop.time(),
                    ),
                )

                if remaining <= 0:
                    return

                try:
                    await asyncio.wait_for(
                        found.wait(),
                        timeout=remaining,
                    )
                except asyncio.TimeoutError:
                    pass

            # First allow ordinary page-loaded media requests to arrive.
            log.info(
                "Waiting briefly for automatic public "
                "media loading"
            )

            await wait_for_media(10)

            # Some players request media only after Play is pressed.
            if not state["url"]:
                log.info(
                    "No media detected automatically; "
                    "looking for a public playback control"
                )

                playback_started = False

                for selector in (
                    'button[aria-label*="play" i]',
                    ".vjs-big-play-button",
                    ".plyr__control--overlaid",
                    "video",
                ):
                    try:
                        control = page.locator(
                            selector
                        ).first

                        if await control.is_visible(
                            timeout=1000
                        ):
                            await control.click(
                                timeout=3000
                            )

                            playback_started = True

                            log.info(
                                "Activated a public "
                                "playback control"
                            )
                            break

                    except Exception:
                        # Try the next standard player selector.
                        continue

                if not playback_started:
                    log.info(
                        "No clickable public playback "
                        "control was found"
                    )

                # Public playback requests should appear quickly.
                await wait_for_media(20)

            if not state["url"]:
                log.warning(
                    "No public media URL was detected after "
                    "page loading and the bounded playback "
                    "attempt"
                )

            # Standard public HTML video elements are also supported.
            if not state["url"]:
                for selector in (
                    "video[src]",
                    "video source[src]",
                ):
                    try:
                        source = await page.locator(
                            selector
                        ).first.get_attribute(
                            "src",
                            timeout=1000,
                        )

                        if source:
                            candidate = _public_media_url(
                                urljoin(
                                    page.url,
                                    source,
                                )
                            )

                            if candidate:
                                state["url"] = candidate

                                log.info(
                                    "A public HTML video "
                                    "source was found"
                                )
                                break

                    except Exception:
                        pass

            # Give pending JSON handlers a short chance to finish.
            await asyncio.sleep(0.3)

            if state["url"]:
                result = _build_result(
                    share_url,
                    state["url"],
                    state["info"],
                )

                if result:
                    return result

            if state["http_status"] == 404:
                raise AppOnlyDiskWala(
                    "This DiskWala share was not found "
                    "or has expired."
                )

            if state["info"] is not None:
                name = safe_filename(
                    state["info"].get("name"),
                    "this file",
                )

                raise AppOnlyDiskWala(
                    f"DiskWala returned metadata for {name}, "
                    "but no public media URL. This share is "
                    "app-only or requires authorization. "
                    "No file was downloaded."
                )

            if navigation_error is not None:
                raise ResolverUnavailable(
                    "The DiskWala public page could not be "
                    "opened. It may be temporarily unavailable "
                    "or blocking this hosting provider."
                )

            raise AppOnlyDiskWala(
                "No public downloadable media URL was exposed "
                "by DiskWala. The share may be app-only, expired, "
                "or DiskWala may have changed its web page."
            )

        finally:
            for task in list(pending):
                task.cancel()

            try:
                if pending:
                    await asyncio.gather(
                        *pending,
                        return_exceptions=True,
                    )
            finally:
                try:
                    await asyncio.wait_for(
                        browser.close(),
                        timeout=5,
                    )

                    log.info(
                        "Chromium closed successfully"
                    )

                except asyncio.TimeoutError:
                    log.warning(
                        "Chromium did not close within "
                        "5 seconds"
                    )

                except asyncio.CancelledError:
                    raise

                except Exception as exc:
                    # Cleanup must not hide the original error.
                    log.warning(
                        "Chromium cleanup failed: %s",
                        type(exc).__name__,
                    )
