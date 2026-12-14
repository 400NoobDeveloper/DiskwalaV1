"""
DiskwalaV1 - HTTP Recovery V4

Features:
- HTTP 431 reduced-header recovery
- Domain-specific cookie filtering
- HTTP 404 DiskWala URL refresh
- HTTP 520-524 retry support
- Range request fallback
- Download URL prioritization
- Video metadata validation
- Video frame validation
- Existing Telegram upload pipeline
- Existing MongoDB support
- Existing Premium user support
- Existing health-check server
- Graceful shutdown
"""

import asyncio
import json
import logging
import math
import os
import shutil
import signal
import sys
import time

from pathlib import Path
from urllib.parse import urlsplit


# Pyrogram requires an event loop before project imports.

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

log = logging.getLogger("bot")


# ============================================================
# Configuration
# ============================================================

HTTP_RECOVERY_VERSION = "4.0"

HTTP_RETRY_CODES = {
    520,
    521,
    522,
    523,
    524,
}

VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".webm",
    ".avi",
    ".mov",
    ".m4v",
    ".3gp",
    ".flv",
    ".wmv",
    ".mpeg",
    ".mpg",
    ".ts",
    ".m2ts",
}

VIDEO_FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,"
    "matroska,webm,avi,mpegts,mpeg,"
    "flv,asf,ogg"
)


# ============================================================
# Cookie filtering
# ============================================================

def filter_download_cookies(cookies, direct_url):
    """
    Only include cookies applicable to the download URL.

    Never send unrelated browser cookies to another domain.
    """

    try:
        parsed = urlsplit(str(direct_url))

        hostname = (
            parsed.hostname or ""
        ).lower().rstrip(".")

        request_path = parsed.path or "/"

        secure = parsed.scheme == "https"

    except (TypeError, ValueError):
        return []

    if not hostname:
        return []

    selected = []
    seen = set()

    current_time = time.time()

    for cookie in cookies or []:

        if not isinstance(cookie, dict):
            continue

        name = str(
            cookie.get("name") or ""
        ).strip()

        value = str(
            cookie.get("value") or ""
        )

        domain = str(
            cookie.get("domain") or ""
        ).lower().rstrip(".")

        cookie_path = str(
            cookie.get("path") or "/"
        )

        if not name or not value or not domain:
            continue

        if any(
            character in name or character in value
            for character in ("\r", "\n", ";")
        ):
            continue

        if cookie.get("secure") and not secure:
            continue

        if domain.startswith("."):

            base = domain.lstrip(".")

            if not (
                hostname == base
                or hostname.endswith("." + base)
            ):
                continue

        elif hostname != domain:
            continue

        if not (
            request_path == cookie_path
            or (
                request_path.startswith(cookie_path)
                and (
                    cookie_path.endswith("/")
                    or request_path[
                        len(cookie_path):
                    ].startswith("/")
                )
            )
        ):
            continue

        try:
            expires = float(
                cookie.get("expires", -1)
            )

            if expires > 0 and expires <= current_time:
                continue

        except (ValueError, TypeError):
            continue

        identity = (
            name,
            domain,
            cookie_path,
        )

        if identity in seen:
            continue

        seen.add(identity)

        selected.append(cookie)

    selected.sort(
        key=lambda cookie: len(
            cookie.get("path") or "/"
        ),
        reverse=True,
    )

    return selected


# ============================================================
# Request header helpers
# ============================================================

def header_size(headers):
    total = 0

    for key, value in (headers or {}).items():
        total += len(
            str(key).encode("utf-8")
        )

        total += len(
            str(value).encode("utf-8")
        )

        total += 4

    return total


def origin_only(url):
    try:
        parsed = urlsplit(str(url))

        if parsed.scheme not in {
            "http",
            "https",
        }:
            return ""

        if not parsed.hostname:
            return ""

        if parsed.username or parsed.password:
            return ""

        return (
            f"{parsed.scheme}://{parsed.netloc}"
        )

    except (ValueError, TypeError):
        return ""


def reduced_headers(headers, keep_cookies=True):
    """
    Reduce optional browser request headers.

    Never truncate a cookie or modify a signed URL.
    """

    result = {
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }

    for key, value in (headers or {}).items():

        if value is None:
            continue

        key = str(key).strip()
        value = str(value).strip()

        if not key or not value:
            continue

        if (
            "\r" in key
            or "\n" in key
            or "\r" in value
            or "\n" in value
        ):
            continue

        lower = key.lower()

        if lower == "user-agent":
            if len(value) <= 512:
                result["User-Agent"] = value

        elif lower == "cookie":
            if keep_cookies:
                result["Cookie"] = value

        elif lower == "referer":
            origin = origin_only(value)

            if origin:
                result["Referer"] = origin + "/"

        elif lower == "origin":
            origin = origin_only(value)

            if origin:
                result["Origin"] = origin

        elif lower == "authorization":
            result["Authorization"] = value

        elif lower == "x-api-key":
            result["X-API-Key"] = value

    return result


# ============================================================
# Download URL selection
# ============================================================

def valid_download_url(value, resolver):
    if not isinstance(value, str):
        return False

    value = value.strip()

    try:
        parsed = urlsplit(value)

        if parsed.scheme not in {
            "https",
            "http",
        }:
            return False

        if not parsed.hostname:
            return False

        if parsed.username or parsed.password:
            return False

        path = parsed.path.lower()

        rejected_extensions = (
            ".jpg",
            ".jpeg",
            ".png",
            ".gif",
            ".webp",
            ".svg",
            ".ico",
            ".css",
            ".js",
            ".html",
            ".htm",
            ".json",
            ".m3u8",
            ".mpd",
        )

        if path.endswith(rejected_extensions):
            return False

        if resolver._is_temp_info_url(value):
            return False

        rejected_paths = (
            "/thumbnail/",
            "/thumbnails/",
            "/poster/",
            "/advertisement/",
            "/analytics/",
        )

        if any(
            part in path
            for part in rejected_paths
        ):
            return False

        return True

    except (ValueError, TypeError):
        return False


def find_best_download_url(payload, resolver):
    """
    Prefer explicit download fields and fileInfo.url.

    Do not select arbitrary unrelated JSON URLs.
    """

    nodes = list(
        resolver._walk(payload)
    )

    download_keys = (
        "download_url",
        "downloadUrl",
        "download_link",
        "downloadLink",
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

    # First priority: actual file metadata.

    for node in file_nodes:

        for key in download_keys + ("url",):
            value = node.get(key)

            if valid_download_url(
                value,
                resolver,
            ):
                return value.strip()

    # Second priority: explicit download fields.

    for node in nodes:

        for key in download_keys:
            value = node.get(key)

            if valid_download_url(
                value,
                resolver,
            ):
                return value.strip()

    # Third priority: direct media files.

    for node in nodes:

        for key in (
            "url",
            "link",
            "src",
        ):
            value = node.get(key)

            if not valid_download_url(
                value,
                resolver,
            ):
                continue

            path = urlsplit(
                value.strip()
            ).path.lower()

            if path.endswith(
                tuple(VIDEO_EXTENSIONS)
                + (
                    ".mp3",
                    ".m4a",
                    ".aac",
                    ".ogg",
                    ".wav",
                    ".zip",
                    ".rar",
                    ".7z",
                    ".pdf",
                )
            ):
                return value.strip()

            if "/download/" in path:
                return value.strip()

            if (
                node.get("name")
                or node.get("filename")
                or node.get("fileName")
            ) and (
                node.get("size")
                or node.get("fileSize")
                or node.get("mimeType")
            ):
                return value.strip()

    # Fourth priority: explicit streaming file URLs.

    for node in nodes:

        for key in (
            "stream_url",
            "streamUrl",
            "stream_link",
            "streamLink",
        ):
            value = node.get(key)

            if valid_download_url(
                value,
                resolver,
            ):
                return value.strip()

    return None


# ============================================================
# Video validation
# ============================================================

async def run_media_command(arguments, timeout):
    process = None

    try:
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, stderr = await asyncio.wait_for(
            process.communicate(),
            timeout=timeout,
        )

        return process.returncode, stdout

    finally:
        if process is not None:
            if process.returncode is None:

                try:
                    process.kill()
                except ProcessLookupError:
                    pass

                await process.wait()


async def validate_video(path, download):
    if not os.path.isfile(path):
        raise download.DownloadError(
            "Downloaded video was not found."
        )

    size = os.path.getsize(path)

    if size <= 0:
        raise download.DownloadError(
            "Downloaded video is empty."
        )

    with open(path, "rb") as file:
        sample = file.read(8192)

    normalized = sample.lstrip(
        b"\xef\xbb\xbf \t\r\n"
    ).lower()

    if normalized.startswith(
        (
            b"<!doctype html",
            b"<html",
            b"<head",
            b"<body",
            b"<?xml",
            b"<error",
            b"{",
            b"[",
            b"#extm3u",
        )
    ):
        raise download.DownloadError(
            "The server returned a web page, metadata "
            "or playlist instead of a video."
        )

    if not shutil.which("ffprobe"):
        raise download.DownloadError(
            "FFprobe is not installed."
        )

    if not shutil.which("ffmpeg"):
        raise download.DownloadError(
            "FFmpeg is not installed."
        )

    absolute_path = os.path.abspath(path)

    try:

        probe_command = [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            VIDEO_FORMATS,
            "-select_streams",
            "V:0",
            "-show_entries",
            (
                "stream=width,height,duration,codec_name:"
                "format=duration"
            ),
            "-of",
            "json",
            "-i",
            absolute_path,
        ]

        code, output = await run_media_command(
            probe_command,
            90,
        )

        if code != 0:
            raise download.DownloadError(
                "Downloaded video is invalid or unsupported."
            )

        data = json.loads(
            output.decode(
                "utf-8",
                errors="replace",
            )
        )

        streams = data.get("streams") or []

        if not streams:
            raise download.DownloadError(
                "Downloaded file has no video stream."
            )

        stream = streams[0]

        width = int(
            stream.get("width") or 0
        )

        height = int(
            stream.get("height") or 0
        )

        duration = 0.0

        for value in (
            stream.get("duration"),
            (data.get("format") or {}).get(
                "duration"
            ),
        ):
            try:
                number = float(value)

                if (
                    math.isfinite(number)
                    and number > 0
                ):
                    duration = number
                    break

            except (
                TypeError,
                ValueError,
                OverflowError,
            ):
                continue

        if width <= 0 or height <= 0:
            raise download.DownloadError(
                "Invalid video resolution."
            )

        if duration <= 0:
            raise download.DownloadError(
                "Video duration is zero or unavailable."
            )

        decode_command = [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            VIDEO_FORMATS,
            "-threads",
            "2",
            "-i",
            absolute_path,
            "-map",
            "0:V:0",
            "-frames:v",
            "1",
            "-an",
            "-sn",
            "-vf",
            "scale=64:64",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]

        code, frame = await run_media_command(
            decode_command,
            120,
        )

        if code != 0 or len(frame) < 12288:
            raise download.DownloadError(
                "The downloaded video cannot be decoded."
            )

        log.info(
            "VIDEO VALIDATION PASSED | "
            "size=%d | duration=%.2f | "
            "resolution=%dx%d | codec=%s",
            size,
            duration,
            width,
            height,
            stream.get("codec_name", "unknown"),
        )

    except asyncio.CancelledError:
        raise

    except asyncio.TimeoutError as exc:
        raise download.DownloadError(
            "Video validation timed out."
        ) from exc

    except (
        ValueError,
        TypeError,
        OSError,
    ) as exc:
        raise download.DownloadError(
            "Unable to validate downloaded video."
        ) from exc


# ============================================================
# Install HTTP recovery
# ============================================================

def install_http_recovery(
    download,
    resolver,
    toolkits,
):
    if getattr(
        download,
        "_http_recovery_v4",
        False,
    ):
        return

    class HeadersTooLarge(
        download.DownloadError
    ):
        pass

    class FileNotFoundHTTP(
        download.DownloadError
    ):
        pass

    original_check_status = download._check_status

    original_fetch = download.fetch

    original_build_item = resolver._build_item

    # Preserve existing retry codes.

    download.RETRY_STATUSES.update(
        HTTP_RETRY_CODES
    )

    # --------------------------------------------------------
    # Improved status handling
    # --------------------------------------------------------

    def improved_check_status(
        response,
        ranged=False,
    ):
        status = response.status

        if status == 431:
            log.warning(
                "HTTP 431 detected | ranged=%s",
                ranged,
            )

            raise HeadersTooLarge(
                "Download server rejected oversized "
                "request headers (HTTP 431)."
            )

        if status == 404:
            log.warning(
                "HTTP 404 detected | ranged=%s",
                ranged,
            )

            if ranged:
                raise download._NoRange()

            raise FileNotFoundHTTP(
                "The requested file was not found "
                "(HTTP 404)."
            )

        if status == 520 and ranged:
            log.warning(
                "HTTP 520 Range request rejected. "
                "Switching to normal GET."
            )

            raise download._NoRange()

        if status in HTTP_RETRY_CODES:
            log.warning(
                "Upstream server returned HTTP %d.",
                status,
            )

        return original_check_status(
            response,
            ranged=ranged,
        )

    download._check_status = improved_check_status

    # --------------------------------------------------------
    # Improved URL selection
    # --------------------------------------------------------

    def improved_find_url(payload):
        return find_best_download_url(
            payload,
            resolver,
        )

    resolver._find_url = improved_find_url

    # --------------------------------------------------------
    # Improved browser cookie handling
    # --------------------------------------------------------

    def improved_build_item(
        share_url,
        payload,
        direct_url,
        response_headers=None,
        cookies=None,
    ):
        filtered = filter_download_cookies(
            cookies,
            direct_url,
        )

        if not isinstance(payload, dict):
            payload = {}

        item = original_build_item(
            share_url=share_url,
            payload=payload,
            direct_url=direct_url,
            response_headers={},
            cookies=filtered,
        )

        headers = dict(
            item.get("headers") or {}
        )

        share_origin = origin_only(
            share_url
        )

        download_origin = origin_only(
            direct_url
        )

        if share_origin:
            headers["Origin"] = share_origin

            # Do not send private share tokens to
            # unrelated download origins.

            if (
                share_origin != download_origin
                or len(str(share_url)) > 1024
            ):
                headers["Referer"] = (
                    share_origin + "/"
                )

        item["headers"] = headers

        log.info(
            "Cookie filtering | browser=%d | "
            "applicable=%d | header_bytes=%d",
            len(cookies or []),
            len(filtered),
            header_size(headers),
        )

        return item

    resolver._build_item = improved_build_item

    # --------------------------------------------------------
    # HTTP 431 and 404 download recovery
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

        current = dict(item)

        source = str(
            current.get("source") or "direct"
        ).lower()

        original_headers = dict(
            current.get("headers") or {}
        )

        reference = current.get("ref") or {}

        can_refresh = (
            source == "diskwala"
            and isinstance(reference, dict)
            and bool(reference.get("share"))
        )

        profiles = [
            (
                "normal",
                original_headers,
                connections,
            ),
        ]

        if source == "diskwala":

            smaller = reduced_headers(
                original_headers,
                keep_cookies=True,
            )

            if smaller != original_headers:
                profiles.append(
                    (
                        "reduced",
                        smaller,
                        1,
                    )
                )

            without_cookies = reduced_headers(
                original_headers,
                keep_cookies=False,
            )

            if without_cookies != profiles[-1][1]:
                profiles.append(
                    (
                        "without-cookies",
                        without_cookies,
                        1,
                    )
                )

            minimal = {
                "Accept": "*/*",
                "Accept-Encoding": "identity",
            }

            # Retain authentication if explicitly supplied.

            for key, value in original_headers.items():
                if key.lower() in {
                    "authorization",
                    "x-api-key",
                }:
                    minimal[key] = value

            if minimal != profiles[-1][1]:
                profiles.append(
                    (
                        "minimal",
                        minimal,
                        1,
                    )
                )

        last_431 = None

        for index, profile in enumerate(profiles):

            profile_name, headers, count = profile

            current["headers"] = dict(headers)

            log.info(
                "Download profile=%s | "
                "connections=%s | header_bytes=%s",
                profile_name,
                count,
                header_size(headers),
            )

            try:
                if index > 0:
                    toolkits.remove_file(dest)

                    await asyncio.sleep(1)

                written = await original_fetch(
                    current,
                    dest,
                    count,
                    progress,
                )

                if not os.path.isfile(dest):
                    raise download.DownloadError(
                        "Downloaded file was not found."
                    )

                actual_size = os.path.getsize(dest)

                if actual_size <= 0:
                    raise download.DownloadError(
                        "Downloaded file is empty."
                    )

                if actual_size != written:
                    raise download.DownloadError(
                        "Downloaded file size verification "
                        "failed."
                    )

                name = str(
                    current.get("name") or ""
                )

                extension = Path(name).suffix.lower()

                media = str(
                    current.get("media") or ""
                ).lower()

                content_type = str(
                    current.get("content_type") or ""
                ).lower()

                video_expected = (
                    media == "video"
                    or extension in VIDEO_EXTENSIONS
                    or content_type.startswith("video/")
                )

                if video_expected:

                    log.info(
                        "Validating downloaded video..."
                    )

                    await validate_video(
                        dest,
                        download,
                    )

                log.info(
                    "Download completed | "
                    "profile=%s | bytes=%d",
                    profile_name,
                    written,
                )

                return written

            except asyncio.CancelledError:
                raise

            except HeadersTooLarge as exc:

                last_431 = exc

                log.warning(
                    "HTTP 431 | profile=%s | "
                    "trying smaller headers",
                    profile_name,
                )

                toolkits.remove_file(dest)

                continue

            except FileNotFoundHTTP as exc:

                toolkits.remove_file(dest)

                if can_refresh:

                    log.warning(
                        "HTTP 404 on DiskWala URL. "
                        "Requesting a fresh download URL."
                    )

                    # Existing uploader catches LinkExpired
                    # and refreshes the original share link once.

                    raise download.LinkExpired(
                        "The DiskWala download URL returned "
                        "HTTP 404. A fresh link is required."
                    ) from exc

                raise download.DownloadError(
                    "The requested file was not found "
                    "(HTTP 404). Please check the link."
                ) from exc

            except download.LinkExpired:
                raise

        if last_431 is not None:
            raise download.DownloadError(
                "The download server still rejected the "
                "request headers (HTTP 431), even after "
                "reducing them. Please send a fresh "
                "DiskWala share link."
            ) from last_431

        raise download.DownloadError(
            "Unable to download the requested file."
        )

    download.fetch = improved_fetch

    # --------------------------------------------------------
    # Safe URL refresh
    # --------------------------------------------------------

    original_refresh = resolver.refresh_url

    async def improved_refresh(item):

        log.info(
            "Resolving original DiskWala share link again..."
        )

        fresh = await original_refresh(item)

        if not fresh or not fresh.get("url"):

            log.warning(
                "DiskWala URL refresh failed."
            )

            return None

        old_url = item.get("url")
        new_url = fresh.get("url")

        old_headers = item.get("headers") or {}
        new_headers = fresh.get("headers") or {}

        old_size = int(
            item.get("size") or 0
        )

        new_size = int(
            fresh.get("size") or 0
        )

        if (
            old_size > 0
            and new_size > 0
            and old_size != new_size
        ):
            log.warning(
                "Refreshed URL returned a different "
                "file size. Refusing mismatched file."
            )

            return None

        log.info(
            "DiskWala refresh completed | "
            "url_changed=%s | headers_changed=%s",
            old_url != new_url,
            old_headers != new_headers,
        )

        return fresh

    resolver.refresh_url = improved_refresh

    download._http_recovery_v4 = True

    log.info(
        "=" * 55
    )

    log.info(
        "DiskwalaV1 HTTP Recovery V%s initialized",
        HTTP_RECOVERY_VERSION,
    )

    log.info("HTTP 431 reduced-header recovery enabled.")
    log.info("HTTP 404 URL refresh enabled.")
    log.info("HTTP 520-524 retry support enabled.")
    log.info("Domain-specific cookie filtering enabled.")
    log.info("Download URL prioritization enabled.")
    log.info("Video validation enabled.")

    log.info(
        "=" * 55
    )


# ============================================================
# Startup
# ============================================================

async def main():

    from core import config

    logging.basicConfig(
        level=getattr(
            logging,
            config.LOG_LEVEL,
            logging.INFO,
        ),
        format=(
            "%(asctime)s %(levelname)s "
            "%(name)s: %(message)s"
        ),
    )

    logging.getLogger(
        "pyrogram"
    ).setLevel(logging.WARNING)

    logging.getLogger(
        "asyncio"
    ).setLevel(logging.WARNING)

    from core import client as core_client
    from core import dbmain

    from handlers import (
        callback,
        toolkits,
        uploader,
        download,
        resolver,
    )

    # Install recovery before accepting jobs.

    install_http_recovery(
        download,
        resolver,
        toolkits,
    )

    stop = asyncio.Event()

    def request_stop(*_):
        stop.set()

    for sig in (
        signal.SIGINT,
        signal.SIGTERM,
    ):
        try:
            loop.add_signal_handler(
                sig,
                request_stop,
            )

        except NotImplementedError:
            signal.signal(
                sig,
                lambda *_: loop.call_soon_threadsafe(
                    stop.set
                ),
            )

    started = {
        "web": False,
        "db": False,
        "bot": False,
    }

    try:
        # Start health-check server.

        await toolkits.start_web(
            config.PORT
        )

        started["web"] = True

        log.info(
            "Health-check server started."
        )

        # Clean old temporary downloads.

        toolkits.clean_temp_dir()

        # Connect MongoDB.

        await dbmain.connect()

        started["db"] = True

        log.info(
            "MongoDB connected."
        )

        # Register Telegram handlers.

        callback.register(
            core_client.bot
        )

        uploader.register(
            core_client.bot
        )

        # Start Telegram bot.

        await core_client.bot.start()

        started["bot"] = True

        me = await core_client.bot.get_me()

        log.info(
            "Bot started as @%s",
            me.username,
        )

        # Start optional Premium account.

        try:
            if await core_client.start_user():

                log.info(
                    "User client started (Premium: %s)",
                    core_client.state.get(
                        "premium"
                    ),
                )

        except Exception as exc:

            log.warning(
                "User client did not start: %s",
                type(exc).__name__,
            )

        log.info(
            "DiskwalaV1 is ready to receive links."
        )

        await stop.wait()

        log.info(
            "Stopping bot..."
        )

    finally:

        await shutdown(
            started,
            core_client,
            dbmain,
            toolkits,
            uploader,
        )


# ============================================================
# Graceful shutdown
# ============================================================

async def shutdown(
    started,
    core_client,
    dbmain,
    toolkits,
    uploader,
):

    async def step(label, coroutine):

        try:
            await coroutine

        except Exception as exc:

            log.warning(
                "Shutdown step '%s' failed: %s",
                label,
                type(exc).__name__,
            )

    await step(
        "jobs",
        uploader.cancel_all(),
    )

    await step(
        "user client",
        core_client.stop_user(),
    )

    if started["bot"]:

        await step(
            "bot",
            core_client.bot.stop(),
        )

    if started["db"]:

        try:
            dbmain.close()

        except Exception as exc:

            log.warning(
                "Database shutdown failed: %s",
                type(exc).__name__,
            )

    if started["web"]:

        await step(
            "web server",
            toolkits.stop_web(),
        )

    try:
        toolkits.clean_temp_dir()

    except Exception as exc:

        log.warning(
            "Temporary cleanup failed: %s",
            type(exc).__name__,
        )

    log.info(
        "Bot stopped successfully."
    )


# ============================================================
# Entry point
# ============================================================

if __name__ == "__main__":

    exit_code = 0

    try:
        loop.run_until_complete(
            main()
        )

    except KeyboardInterrupt:
        pass

    except SystemExit:
        raise

    except Exception:

        logging.getLogger(
            "bot"
        ).exception(
            "The bot stopped because of an error."
        )

        exit_code = 1

    finally:
        loop.close()

    sys.exit(exit_code)
