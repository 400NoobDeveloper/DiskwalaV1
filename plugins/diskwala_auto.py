"""Automatic public DiskWala link handler."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from pyrogram import Client, StopPropagation, filters
from pyrogram.types import Message

from diskwala_resolver import (
    DiskWalaError,
    ResolvedMedia,
    normalize_share_url,
    resolve_diskwala,
    safe_filename,
)

log = logging.getLogger(__name__)

LINK_RE = re.compile(
    r"https?://(?:www\.)?diskwala\.com/app/"
    r"[A-Za-z0-9_-]{6,128}(?:[/?#][^\s]*)?",
    re.IGNORECASE,
)

MAX_BYTES = (
    max(1, int(os.getenv("DISKWALA_MAX_MB", "1900")))
    * 1024
    * 1024
)

RESOLVE_TIMEOUT = int(
    os.getenv("DISKWALA_RESOLVE_TIMEOUT", "75")
)

DOWNLOAD_TIMEOUT = int(
    os.getenv("DISKWALA_DOWNLOAD_TIMEOUT", "3600")
)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 "
    "(KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

VIDEO_EXTENSIONS = {
    ".mp4",
    ".m4v",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
}

_ACTIVE: set[tuple[int, int]] = set()


class DownloadError(Exception):
    pass


def _human_size(value: int) -> str:
    amount = float(value)

    for unit in ("B", "KiB", "MiB", "GiB"):
        if amount < 1024 or unit == "GiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024

    return f"{value} B"


async def _edit(
    message: Message | None,
    text: str,
) -> None:
    if message is None:
        return

    try:
        await message.edit_text(text[:3500])
    except Exception:
        pass


async def _show_error(
    original: Message,
    status: Message | None,
    text: str,
) -> None:
    if status is not None:
        await _edit(status, text)
        return

    try:
        await original.reply_text(text[:3500])
    except Exception:
        pass


def _request_headers(
    media: ResolvedMedia,
) -> dict[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        **media.headers,
    }

    return {
        str(key): str(value)
        .replace("\r", "")
        .replace("\n", "")
        for key, value in headers.items()
    }


async def _fetch_http(
    media: ResolvedMedia,
    folder: Path,
    status: Message,
) -> Path:
    timeout = aiohttp.ClientTimeout(
        total=None,
        connect=30,
        sock_connect=30,
        sock_read=90,
    )

    name = safe_filename(media.name)
    destination = folder / name
    partial = folder / f"{name}.part"
    downloaded = 0

    try:
        async with aiohttp.ClientSession(
            timeout=timeout
        ) as session:
            async with session.get(
                media.url,
                headers=_request_headers(media),
                allow_redirects=True,
            ) as response:
                if response.status in {401, 403}:
                    raise DownloadError(
                        "The media URL requires authorization. "
                        "This share cannot be downloaded anonymously."
                    )

                if response.status in {404, 410}:
                    raise DownloadError(
                        "The media file was not found or was deleted."
                    )

                if response.status != 200:
                    raise DownloadError(
                        "The media server returned HTTP "
                        f"{response.status}."
                    )

                content_type = response.headers.get(
                    "Content-Type",
                    "",
                ).lower()

                if (
                    "text/html" in content_type
                    or "application/json" in content_type
                ):
                    raise DownloadError(
                        "DiskWala returned a web page instead of "
                        "the video file."
                    )

                expected = (
                    response.content_length or media.size
                )

                if expected and expected > MAX_BYTES:
                    raise DownloadError(
                        f"The file is {_human_size(expected)}, "
                        "exceeding the configured "
                        f"{_human_size(MAX_BYTES)} limit."
                    )

                if not destination.suffix:
                    extension = {
                        "video/mp4": ".mp4",
                        "video/webm": ".webm",
                        "video/quicktime": ".mov",
                    }.get(
                        content_type.split(";", 1)[0],
                        ".mp4",
                    )

                    destination = destination.with_suffix(
                        extension
                    )
                    partial = folder / (
                        f"{destination.name}.part"
                    )

                last_update = 0.0

                with partial.open("wb") as output:
                    async for chunk in (
                        response.content.iter_chunked(
                            1024 * 1024
                        )
                    ):
                        if not chunk:
                            continue

                        output.write(chunk)
                        downloaded += len(chunk)

                        if downloaded > MAX_BYTES:
                            raise DownloadError(
                                "The download exceeded the "
                                "configured file-size limit."
                            )

                        now = time.monotonic()

                        if now - last_update >= 5:
                            last_update = now

                            total = (
                                f" / {_human_size(expected)}"
                                if expected
                                else ""
                            )

                            await _edit(
                                status,
                                "Downloading: "
                                f"{_human_size(downloaded)}"
                                f"{total}",
                            )

        if downloaded <= 0 or not partial.is_file():
            raise DownloadError(
                "The downloaded file was empty."
            )

        os.replace(partial, destination)
        return destination

    except aiohttp.ClientError as exc:
        partial.unlink(missing_ok=True)

        raise DownloadError(
            "The connection to the DiskWala media server failed."
        ) from exc

    except BaseException:
        partial.unlink(missing_ok=True)
        raise


async def _fetch_hls(
    media: ResolvedMedia,
    folder: Path,
) -> Path:
    """Download a public, non-DRM HLS/DASH stream."""
    if not shutil.which("ffmpeg"):
        raise DownloadError(
            "ffmpeg is required for this public stream format."
        )

    output_name = (
        Path(safe_filename(media.name)).stem + ".mp4"
    )
    destination = folder / safe_filename(output_name)
    partial = folder / (
        f"{destination.stem}.part.mp4"
    )

    headers = _request_headers(media)
    header_text = "".join(
        f"{key}: {value}\r\n"
        for key, value in headers.items()
    )

    command = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-headers",
        header_text,
        "-i",
        media.url,
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(partial),
    ]

    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        _, stderr = await process.communicate()

    except BaseException:
        if process.returncode is None:
            process.kill()

        await process.wait()
        partial.unlink(missing_ok=True)
        raise

    if process.returncode != 0 or not partial.is_file():
        partial.unlink(missing_ok=True)

        error_text = stderr.decode(
            "utf-8",
            errors="replace",
        ).strip()

        if error_text:
            log.warning(
                "ffmpeg stream download failed: %s",
                error_text[-1500:],
            )

        raise DownloadError(
            "ffmpeg could not download this stream. It may be "
            "encrypted, protected, or use an unsupported format."
        )

    if partial.stat().st_size > MAX_BYTES:
        partial.unlink(missing_ok=True)

        raise DownloadError(
            "The downloaded stream exceeded the file-size limit."
        )

    os.replace(partial, destination)
    return destination


async def _fetch(
    media: ResolvedMedia,
    folder: Path,
    status: Message,
) -> Path:
    suffix = Path(
        urlsplit(media.url).path
    ).suffix.lower()

    if suffix in {".m3u8", ".mpd"}:
        await _edit(
            status,
            "Downloading the public stream with ffmpeg…",
        )
        return await _fetch_hls(media, folder)

    return await _fetch_http(
        media,
        folder,
        status,
    )


async def _video_metadata(
    path: Path,
) -> dict[str, int]:
    if not shutil.which("ffprobe"):
        return {}

    command = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height:format=duration",
        "-of",
        "json",
        str(path),
    ]

    process = None

    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

        stdout, _ = await asyncio.wait_for(
            process.communicate(),
            timeout=20,
        )

        data = json.loads(
            stdout.decode(
                "utf-8",
                errors="replace",
            )
        )

        streams = data.get("streams") or [{}]
        stream = streams[0]

        result = {}

        duration = int(
            float(
                data.get("format", {}).get(
                    "duration",
                    0,
                )
            )
        )

        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)

        if duration > 0:
            result["duration"] = duration

        if width > 0 and height > 0:
            result.update(
                width=width,
                height=height,
            )

        return result

    except asyncio.CancelledError:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        raise

    except Exception as exc:
        if process is not None and process.returncode is None:
            try:
                process.kill()
                await process.wait()
            except Exception:
                pass

        log.warning(
            "Could not read video metadata: %s",
            type(exc).__name__,
        )
        return {}


async def _send_file(
    message: Message,
    path: Path,
) -> None:
    caption = path.name[:900]

    if path.suffix.lower() in VIDEO_EXTENSIONS:
        metadata = await _video_metadata(path)

        await message.reply_video(
            video=str(path),
            caption=caption,
            supports_streaming=True,
            **metadata,
        )
    else:
        await message.reply_document(
            document=str(path),
            caption=caption,
        )


@Client.on_message(
    filters.text & filters.regex(LINK_RE),
    group=-100,
)
async def handle_diskwala(
    client: Client,
    message: Message,
) -> None:
    match = LINK_RE.search(message.text or "")

    if not match:
        return

    user_id = (
        message.from_user.id
        if message.from_user
        else 0
    )

    active_key = (
        message.chat.id,
        user_id,
    )

    if active_key in _ACTIVE:
        await message.reply_text(
            "You already have a DiskWala job running. "
            "Please wait for it to finish."
        )
        raise StopPropagation

    _ACTIVE.add(active_key)
    status: Message | None = None

    try:
        share_url = normalize_share_url(
            match.group(0)
        )

        log.info("DiskWala job accepted")

        status = await message.reply_text(
            "Resolving the public DiskWala share…\n"
            f"This can take up to about {RESOLVE_TIMEOUT} seconds."
        )

        media = await resolve_diskwala(
            share_url,
            timeout=RESOLVE_TIMEOUT,
        )

        if media.size and media.size > MAX_BYTES:
            raise DownloadError(
                f"The file is {_human_size(media.size)}, "
                "exceeding the configured "
                f"{_human_size(MAX_BYTES)} limit."
            )

        log.info(
            "DiskWala resolver returned media: %s",
            media.name,
        )

        await _edit(
            status,
            f"Resolved: {media.name}\n"
            "Starting download…",
        )

        temp_parent = (
            os.getenv("DISKWALA_TEMP_DIR") or None
        )

        with tempfile.TemporaryDirectory(
            prefix="diskwala_",
            dir=temp_parent,
        ) as temporary_directory:
            path = await asyncio.wait_for(
                _fetch(
                    media,
                    Path(temporary_directory),
                    status,
                ),
                timeout=DOWNLOAD_TIMEOUT,
            )

            actual_size = path.stat().st_size

            if actual_size > MAX_BYTES:
                raise DownloadError(
                    "The file exceeds the configured upload limit."
                )

            log.info(
                "DiskWala media downloaded: %s bytes",
                actual_size,
            )

            await _edit(
                status,
                f"Downloaded {_human_size(actual_size)}.\n"
                "Uploading the actual video to Telegram…",
            )

            await _send_file(message, path)

        if status is not None:
            try:
                await status.delete()
            except Exception:
                pass

        log.info("DiskWala job completed successfully")

    except (DiskWalaError, DownloadError) as exc:
        log.warning(
            "DiskWala job failed: %s: %s",
            type(exc).__name__,
            exc,
        )

        await _show_error(
            message,
            status,
            "DiskWala could not be processed.\n\n"
            f"{exc}",
        )

    except asyncio.TimeoutError:
        log.error(
            "DiskWala download or processing timed out"
        )

        await _show_error(
            message,
            status,
            "The DiskWala operation timed out. "
            "Temporary files were cleaned up.",
        )

    except asyncio.CancelledError:
        log.info("DiskWala job was cancelled")
        raise

    except Exception as exc:
        log.exception(
            "DiskWala job failed: %s",
            type(exc).__name__,
        )

        await _show_error(
            message,
            status,
            "DiskWala processing failed during download or "
            "Telegram upload. Check the Render logs for the "
            "exception details.",
        )

    finally:
        # Always release the user's job lock, including timeout/cancellation.
        _ACTIVE.discard(active_key)

    # Prevent an older DiskWala plugin from processing the link again.
    raise StopPropagation
