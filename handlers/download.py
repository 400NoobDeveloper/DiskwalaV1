import asyncio
import mimetypes
import re
import shutil
import time
import uuid

from pathlib import Path
from urllib.parse import urlparse, unquote

import aiofiles
import aiohttp

from config import (
    DOWNLOAD_DIR,
    CHUNK_SIZE,
    MAX_RETRIES,
    MAX_FILE_SIZE,
    MIN_FREE_SPACE,
    PROGRESS_INTERVAL
)


# ==========================================
# CUSTOM EXCEPTIONS
# ==========================================

class DownloadError(Exception):
    pass


# ==========================================
# FORMAT FILE SIZE
# ==========================================

def format_size(size):
    size = float(size)

    for unit in (
        "B",
        "KB",
        "MB",
        "GB",
        "TB"
    ):
        if size < 1024:
            return f"{size:.2f} {unit}"

        size /= 1024

    return f"{size:.2f} PB"


# ==========================================
# FORMAT TIME
# ==========================================

def format_time(seconds):
    seconds = max(0, int(seconds))

    hours, remainder = divmod(
        seconds,
        3600
    )

    minutes, seconds = divmod(
        remainder,
        60
    )

    return (
        f"{hours:02d}:"
        f"{minutes:02d}:"
        f"{seconds:02d}"
    )


# ==========================================
# URL VALIDATION
# ==========================================

def validate_url(url):
    try:
        parsed = urlparse(url)

        return (
            parsed.scheme in ("http", "https")
            and bool(parsed.hostname)
            and not parsed.username
            and not parsed.password
        )

    except ValueError:
        return False


# ==========================================
# SAFE FILENAME
# ==========================================

def sanitize_filename(filename):
    filename = unquote(filename)

    filename = filename.replace("\\", "/")

    filename = Path(filename).name

    filename = re.sub(
        r'[<>:"/\\|?*\x00-\x1f]',
        "_",
        filename
    )

    filename = filename.strip(" .")

    if not filename:
        filename = "download"

    extension = Path(filename).suffix[:20]

    stem = Path(filename).stem[:100]

    stem = (
        stem.encode("utf-8")[:150]
        .decode("utf-8", errors="ignore")
    )

    return f"{stem}{extension}"


# ==========================================
# DETECT FILENAME
# ==========================================

def get_filename(response):
    filename = None

    disposition = response.content_disposition

    if disposition and disposition.filename:
        filename = disposition.filename

    if not filename:
        filename = Path(response.url.path).name

    if not filename:
        filename = "download"

    filename = sanitize_filename(filename)

    if not Path(filename).suffix:
        extension = mimetypes.guess_extension(
            response.content_type
        )

        if extension:
            filename += extension
        else:
            filename += ".bin"

    return filename


# ==========================================
# DISK SPACE CHECK
# ==========================================

def check_disk_space(required=0):
    free_space = shutil.disk_usage(
        DOWNLOAD_DIR
    ).free

    if free_space < required + MIN_FREE_SPACE:
        raise DownloadError(
            "Insufficient disk space."
        )


# ==========================================
# DOWNLOAD PROGRESS
# ==========================================

def display_progress(
    filename,
    downloaded,
    total,
    started
):
    elapsed = max(
        time.monotonic() - started,
        0.001
    )

    speed = downloaded / elapsed

    if total:
        percentage = downloaded / total * 100

        remaining = max(
            total - downloaded,
            0
        )

        eta = remaining / speed if speed else 0

        message = (
            f"[DOWNLOAD] {filename}\n"
            f"Progress: {percentage:.2f}% | "
            f"{format_size(downloaded)} / "
            f"{format_size(total)}\n"
            f"Speed: {format_size(speed)}/s | "
            f"ETA: {format_time(eta)}"
        )

    else:
        message = (
            f"[DOWNLOAD] {filename} | "
            f"{format_size(downloaded)} | "
            f"{format_size(speed)}/s"
        )

    print(message, flush=True)


# ==========================================
# SINGLE DOWNLOAD ATTEMPT
# ==========================================

async def download_once(session, url):
    temporary_path = None

    try:
        async with session.get(
            url,
            allow_redirects=True,
            max_redirects=5
        ) as response:

            if response.status in (
                400, 401, 403, 404, 410
            ):
                raise DownloadError(
                    f"Download unavailable: "
                    f"HTTP {response.status}"
                )

            response.raise_for_status()

            content_type = response.content_type

            if content_type in (
                "text/html",
                "application/xhtml+xml"
            ):
                raise DownloadError(
                    "Received a webpage instead "
                    "of a direct downloadable file."
                )

            filename = get_filename(response)

            unique_id = uuid.uuid4().hex[:12]

            filepath = DOWNLOAD_DIR / (
                f"{unique_id}_{filename}"
            )

            temporary_path = filepath.with_name(
                filepath.name + ".part"
            )

            total = response.content_length or 0

            if total > MAX_FILE_SIZE:
                raise DownloadError(
                    "File exceeds configured "
                    "maximum file size."
                )

            check_disk_space(total)

            downloaded = 0

            started = time.monotonic()

            last_update = started

            print(
                f"Starting download: {filename}",
                flush=True
            )

            async with aiofiles.open(
                temporary_path,
                "wb"
            ) as file:

                async for chunk in (
                    response.content.iter_chunked(
                        CHUNK_SIZE
                    )
                ):
                    if not chunk:
                        continue

                    new_size = (
                        downloaded + len(chunk)
                    )

                    if new_size > MAX_FILE_SIZE:
                        raise DownloadError(
                            "Maximum file size exceeded."
                        )

                    await file.write(chunk)

                    downloaded = new_size

                    now = time.monotonic()

                    if (
                        now - last_update
                        >= PROGRESS_INTERVAL
                    ):
                        check_disk_space()

                        display_progress(
                            filename,
                            downloaded,
                            total,
                            started
                        )

                        last_update = now

            if downloaded == 0:
                raise DownloadError(
                    "Downloaded file is empty."
                )

            if total and downloaded != total:
                raise aiohttp.ClientPayloadError(
                    "Incomplete download."
                )

            temporary_path.replace(filepath)

            elapsed = max(
                time.monotonic() - started,
                0.001
            )

            print(
                f"[COMPLETED] {filename}\n"
                f"Size: {format_size(downloaded)}\n"
                f"Average speed: "
                f"{format_size(downloaded / elapsed)}/s",
                flush=True
            )

            return {
                "filepath": filepath,
                "filename": filename,
                "size": downloaded,
                "mime_type": content_type
            }

    finally:
        if (
            temporary_path is not None
            and temporary_path.exists()
        ):
            temporary_path.unlink(
                missing_ok=True
            )


# ==========================================
# DOWNLOAD WITH AUTOMATIC RETRIES
# ==========================================

async def download_file(session, url):
    url = url.strip()

    if not validate_url(url):
        raise DownloadError(
            "Invalid HTTP or HTTPS URL."
        )

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return await download_once(
                session,
                url
            )

        except DownloadError:
            raise

        except (
            aiohttp.ClientError,
            asyncio.TimeoutError
        ) as error:

            if attempt >= MAX_RETRIES:
                raise DownloadError(
                    f"Download failed after "
                    f"{MAX_RETRIES} attempts: "
                    f"{type(error).__name__}"
                ) from error

            delay = min(
                2 ** attempt,
                30
            )

            print(
                f"Retrying download in "
                f"{delay} seconds "
                f"({attempt}/{MAX_RETRIES})",
                flush=True
            )

            await asyncio.sleep(delay)

        except OSError as error:
            raise DownloadError(
                f"Storage error: {error}"
            ) from error
