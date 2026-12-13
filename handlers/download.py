"""
handlers/download.py

Async streaming downloader.

Features:
- aiohttp streaming in chunks
- No full-file RAM loading
- Resume support using .part files
- HTTP redirect handling
- Retry handling
- Expired-link refresh support
- Progress callbacks
- Cancellation
- Public-host protection
"""

import asyncio
import ipaddress
import logging
import os
import re
import socket
from urllib.parse import urljoin, urlparse

import aiofiles
import aiohttp
from aiohttp.abc import AbstractResolver
from aiohttp.resolver import DefaultResolver

from handlers import toolkits

log = logging.getLogger("download")

READ_SIZE = 1024 * 1024
MAX_RETRIES = 5
RETRY_DELAY = 3
MAX_REDIRECTS = 5

TIMEOUT = aiohttp.ClientTimeout(
    total=None,
    connect=30,
    sock_read=90,
)

REDIRECT_CODES = (301, 302, 303, 307, 308)

CONTENT_RANGE_RE = re.compile(
    r"bytes\s+(\d+)-(\d+)/(\d+|\*)",
    re.IGNORECASE,
)

SPEED_CONNECTIONS = {
    "normal": 1,
    "fast": 8,
    "max": 16,
}


class DownloadError(Exception):
    """General download failure."""


class Blocked(DownloadError):
    """The URL points to a private or unsafe address."""


class Cancelled(Exception):
    """Download was cancelled."""


class LinkExpired(DownloadError):
    """Remote URL expired or access was denied."""


class Throttled(DownloadError):
    """Remote server is busy or rate-limiting."""


def connections_for(mode):
    return SPEED_CONNECTIONS.get(str(mode).lower(), 8)


def _ip_is_public(value):
    try:
        ip = ipaddress.ip_address(
            str(value).split("%", 1)[0]
        )
    except ValueError:
        return False

    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped

    return ip.is_global


class _PublicResolver(AbstractResolver):
    """Reject private, local and loopback DNS answers."""

    def __init__(self):
        self._resolver = DefaultResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        records = await self._resolver.resolve(
            host,
            port,
            family,
        )

        if not records:
            raise OSError("No DNS records found.")

        for record in records:
            if not _ip_is_public(record.get("host")):
                raise OSError(
                    "The remote host resolved to a private address."
                )

        return records

    async def close(self):
        await self._resolver.close()


def _check_url(url):
    parsed = urlparse(str(url))

    if parsed.scheme.lower() not in ("http", "https"):
        raise DownloadError(
            "The file URL must use http or https."
        )

    if not parsed.hostname:
        raise DownloadError(
            "The file URL has no hostname."
        )

    try:
        ipaddress.ip_address(parsed.hostname)
    except ValueError:
        return

    if not _ip_is_public(parsed.hostname):
        raise Blocked(
            "This link points to a private address and is not allowed."
        )


def _headers(item, extra=None):
    headers = dict(item.get("headers") or {})
    headers.setdefault(
        "User-Agent",
        "Mozilla/5.0 TelegramVideoDownloader/1.0",
    )
    headers["Accept-Encoding"] = "identity"

    if extra:
        headers.update(extra)

    return headers


def _session():
    connector = aiohttp.TCPConnector(
        limit=8,
        limit_per_host=8,
        ttl_dns_cache=300,
        enable_cleanup_closed=True,
        resolver=_PublicResolver(),
    )

    return aiohttp.ClientSession(
        connector=connector,
        timeout=TIMEOUT,
        auto_decompress=False,
    )


class _Open:
    """Follow redirects manually and validate every redirect target."""

    def __init__(self, session, method, url, headers):
        self.session = session
        self.method = method
        self.url = url
        self.headers = dict(headers)
        self.response = None

    async def __aenter__(self):
        current = self.url
        headers = dict(self.headers)

        for _ in range(MAX_REDIRECTS + 1):
            _check_url(current)

            try:
                response = await self.session.request(
                    self.method,
                    current,
                    headers=headers,
                    allow_redirects=False,
                )
            except aiohttp.ClientConnectorError as exc:
                message = str(exc).lower()

                if "private" in message or "local" in message:
                    raise Blocked(
                        "This link points to a private address "
                        "and is not allowed."
                    ) from None

                raise

            if response.status in REDIRECT_CODES:
                location = response.headers.get("Location")

                response.release()

                if not location:
                    raise DownloadError(
                        "The file server returned an empty redirect."
                    )

                new_url = urljoin(current, location)

                old_host = urlparse(current).netloc.lower()
                new_host = urlparse(new_url).netloc.lower()

                if old_host != new_host:
                    headers.pop("Authorization", None)
                    headers.pop("Cookie", None)

                current = new_url
                continue

            self.response = response
            return response

        raise DownloadError(
            "The file server redirected too many times."
        )

    async def __aexit__(self, exc_type, exc, tb):
        if self.response is not None:
            self.response.release()

        return False


def _check_status(status):
    if status in (401, 403, 410):
        raise LinkExpired(
            "The download link expired or access was denied."
        )

    if status in (408, 429, 500, 502, 503, 504):
        raise Throttled(
            "The file server is temporarily unavailable."
        )

    if status >= 400:
        raise DownloadError(
            "The file server returned HTTP "
            + str(status)
            + "."
        )


async def probe(item):
    """
    Inspect the remote file.

    Returns:
        {
            "size": int,
            "ranges": bool,
            "content_type": str
        }
    """

    result = {
        "size": int(item.get("size") or 0),
        "ranges": False,
        "content_type": "",
    }

    async with _session() as session:
        # HEAD request.
        try:
            async with _Open(
                session,
                "HEAD",
                item["url"],
                _headers(item),
            ) as response:
                if response.status < 400:
                    length = response.headers.get(
                        "Content-Length",
                        "",
                    )

                    if length.isdigit():
                        result["size"] = max(
                            result["size"],
                            int(length),
                        )

                    result["content_type"] = response.headers.get(
                        "Content-Type",
                        "",
                    )
        except (
            DownloadError,
            aiohttp.ClientError,
            asyncio.TimeoutError,
        ):
            pass

        # Range request.
        try:
            async with _Open(
                session,
                "GET",
                item["url"],
                _headers(
                    item,
                    {"Range": "bytes=0-0"},
                ),
            ) as response:
                _check_status(response.status)

                if response.status == 206:
                    result["ranges"] = True

                    content_range = response.headers.get(
                        "Content-Range",
                        "",
                    )

                    match = CONTENT_RANGE_RE.search(
                        content_range
                    )

                    if match and match.group(3) != "*":
                        result["size"] = int(match.group(3))

                else:
                    length = response.headers.get(
                        "Content-Length",
                        "",
                    )

                    if length.isdigit():
                        result["size"] = max(
                            result["size"],
                            int(length),
                        )

                if not result["content_type"]:
                    result["content_type"] = response.headers.get(
                        "Content-Type",
                        ""
                    )

        except (Blocked, LinkExpired, Throttled):
            raise

        except (
            DownloadError,
            aiohttp.ClientError,
            asyncio.TimeoutError,
        ):
            if not result["size"]:
                raise DownloadError(
                    "Could not determine the remote file size."
                )

    if result["size"] <= 0:
        raise DownloadError(
            "The server did not provide a valid file size."
        )

    return result


async def _refresh_item(item, refresh):
    if refresh is None:
        return None

    try:
        fresh = await refresh(item)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning(
            "Download URL refresh failed: %s",
            type(exc).__name__,
        )
        return None

    if not fresh or not fresh.get("url"):
        return None

    return fresh


async def _stream_download(
    item,
    path,
    total,
    ranges,
    progress,
    cancel,
    refresh,
):
    """
    Download with resume support.

    The partial file is kept during retries.
    """

    partial = path + ".part"
    attempts = 0
    refreshes = 0

    while attempts < MAX_RETRIES:
        if cancel.is_set():
            raise Cancelled()

        downloaded = (
            os.path.getsize(partial)
            if os.path.isfile(partial)
            else 0
        )

        if downloaded > total:
            toolkits.remove_file(partial)
            downloaded = 0

        if downloaded == total:
            os.replace(partial, path)

            if progress:
                await progress(total, total)

            return item

        request_headers = _headers(item)

        if ranges and downloaded > 0:
            request_headers["Range"] = (
                "bytes="
                + str(downloaded)
                + "-"
            )

        try:
            async with _session() as session:
                async with _Open(
                    session,
                    "GET",
                    item["url"],
                    request_headers,
                ) as response:
                    _check_status(response.status)

                    # If resume was requested but the server ignored it,
                    # restart safely from zero.
                    if downloaded > 0:
                        if response.status == 206:
                            mode = "ab"
                        else:
                            mode = "wb"
                            downloaded = 0
                            toolkits.remove_file(partial)
                    else:
                        mode = "wb"

                    content_type = response.headers.get(
                        "Content-Type",
                        "",
                    ).lower()

                    if (
                        content_type.startswith("text/html")
                        and total > 1024
                    ):
                        raise DownloadError(
                            "The server returned a web page "
                            "instead of a video file."
                        )

                    async with aiofiles.open(
                        partial,
                        mode,
                    ) as output:
                        async for chunk in response.content.iter_chunked(
                            READ_SIZE
                        ):
                            if cancel.is_set():
                                raise Cancelled()

                            if not chunk:
                                continue

                            remaining = total - downloaded

                            if remaining <= 0:
                                break

                            if len(chunk) > remaining:
                                chunk = chunk[:remaining]

                            await output.write(chunk)

                            downloaded += len(chunk)

                            if progress:
                                await progress(
                                    downloaded,
                                    total,
                                )

                            if downloaded >= total:
                                break

            actual = os.path.getsize(partial)

            if actual != total:
                raise DownloadError(
                    "Downloaded file size does not match. "
                    "Expected "
                    + str(total)
                    + " bytes, received "
                    + str(actual)
                    + " bytes."
                )

            os.replace(partial, path)
            return item

        except asyncio.CancelledError:
            raise

        except LinkExpired:
            if refreshes >= 3:
                raise LinkExpired(
                    "The download link expired and could not "
                    "be refreshed."
                )

            fresh = await _refresh_item(
                item,
                refresh,
            )

            if not fresh:
                raise LinkExpired(
                    "The download link expired and could not "
                    "be refreshed."
                )

            item = fresh
            refreshes += 1
            continue

        except Blocked:
            raise

        except (
            Throttled,
            aiohttp.ClientError,
            asyncio.TimeoutError,
            OSError,
            DownloadError,
        ) as exc:
            attempts += 1

            log.warning(
                "Download attempt %s/%s failed: %s",
                attempts,
                MAX_RETRIES,
                type(exc).__name__,
            )

            if attempts >= MAX_RETRIES:
                raise DownloadError(
                    "Download failed after "
                    + str(MAX_RETRIES)
                    + " attempts."
                )

            await asyncio.sleep(
                RETRY_DELAY * attempts
            )

    raise DownloadError(
        "Download failed after all retry attempts."
    )


async def download(
    item,
    path,
    start=0,
    end=None,
    connections=1,
    ranges=False,
    progress=None,
    cancel=None,
    refresh=None,
):
    """
    Download a file to path.

    The arguments start, end and connections are preserved
    for compatibility with the existing uploader.
    """

    del connections

    cancel = cancel or asyncio.Event()

    if end is None:
        info = await probe(item)
        end = int(info["size"]) - 1
        ranges = bool(info["ranges"])

    if start != 0:
        raise DownloadError(
            "Downloads must start at byte zero."
        )

    total = int(end) - int(start) + 1

    if total <= 0:
        raise DownloadError(
            "The remote file has an invalid size."
        )

    if not toolkits.disk_fits(total):
        raise DownloadError(
            "Not enough free disk space. Required: "
            + toolkits.human_size(total)
            + ", available: "
            + toolkits.human_size(toolkits.free_disk())
        )

    try:
        result = await _stream_download(
            item=item,
            path=path,
            total=total,
            ranges=bool(ranges),
            progress=progress,
            cancel=cancel,
            refresh=refresh,
        )

        if progress:
            await progress(total, total)

        return result

    except asyncio.CancelledError:
        toolkits.remove_file(path)
        toolkits.remove_file(path + ".part")
        raise

    except Exception:
        toolkits.remove_file(path)
        raise


async def cut_part(
    source,
    destination,
    start,
    end,
    cancel=None,
):
    """
    Copy a local byte range into a new file.

    This does not load the complete file into RAM.
    """

    cancel = cancel or asyncio.Event()

    if end < start:
        raise DownloadError(
            "Invalid part range."
        )

    remaining = end - start + 1
    copied = 0

    try:
        async with aiofiles.open(
            source,
            "rb",
        ) as input_file:
            await input_file.seek(start)

            async with aiofiles.open(
                destination,
                "wb",
            ) as output_file:
                while remaining > 0:
                    if cancel.is_set():
                        raise Cancelled()

                    chunk = await input_file.read(
                        min(4 * 1024 * 1024, remaining)
                    )

                    if not chunk:
                        break

                    await output_file.write(chunk)

                    copied += len(chunk)
                    remaining -= len(chunk)

        if copied != end - start + 1:
            raise DownloadError(
                "Could not create the complete file part."
            )

        return destination

    except asyncio.CancelledError:
        toolkits.remove_file(destination)
        raise

    except Exception:
        toolkits.remove_file(destination)
        raise
