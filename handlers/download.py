"""
DiskwalaV1 - Download Engine

Features:
- Automatic HTTP 400 Range fallback
- Automatic HTTP 416 fallback
- Expired Diskwala URL refresh support
- Parallel downloading
- Single connection fallback
- Interrupted download recovery
- Progress reporting
- Disk space protection
- Public address validation
- Redirect validation
- Bounded retry handling
"""

import asyncio
import errno
import inspect
import ipaddress
import logging
import mimetypes
import os
import re
import socket

from email.message import Message
from urllib.parse import unquote, urljoin, urlsplit

import aiofiles
import aiohttp

from handlers import toolkits


# ============================================================
# Logging
# ============================================================

log = logging.getLogger("download")


# ============================================================
# Configuration
# ============================================================

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

SPEED_CONNECTIONS = {
    "normal": 1,
    "fast": 8,
    "max": 16,
}

MIB = 1024 ** 2

BLOCK_SIZE = MIB

MIN_SPLIT_SIZE = 8 * MIB
MIN_SEGMENT = 4 * MIB
MAX_SEGMENT = 32 * MIB

DISK_CHECK_EVERY = 32 * MIB

MAX_CONNECTIONS = 16
MAX_RETRIES = 5
MAX_REDIRECTS = 8

CONNECT_TIMEOUT = 30
READ_TIMEOUT = 90

EXPIRED_STATUSES = {
    401,
    403,
    410,
}

RETRY_STATUSES = {
    408,
    425,
    429,
    500,
    502,
    503,
    504,
}

LIMIT_STATUSES = {
    429,
    503,
}

REDIRECT_STATUSES = {
    301,
    302,
    303,
    307,
    308,
}

SENSITIVE_HEADERS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "x-api-key",
}

HTML_TYPES = {
    "text/html",
    "application/xhtml+xml",
}


# ============================================================
# Exceptions
# ============================================================

class DownloadError(Exception):
    """A download failure that can be shown to the user."""


class LinkExpired(DownloadError):
    """A fresh download URL may be required."""


class NotAFile(DownloadError):
    """The URL returned a web page instead of a file."""


class _NoRange(Exception):
    """The server rejected or ignored a byte range."""


class _BadRequest(DownloadError):
    """A normal request was rejected with HTTP 400."""


class _Blocked(Exception):

    def __init__(self, status):
        self.status = status
        super().__init__(f"HTTP {status}")


class _Retry(Exception):

    def __init__(self, reason, delay=None, status=0):
        self.delay = delay
        self.status = status
        super().__init__(reason)


# ============================================================
# Public IP validation
# ============================================================

def _ip_is_public(host):
    try:
        value = str(host).strip().strip("[]")

        if "%" in value:
            return False

        address = ipaddress.ip_address(value)

        if isinstance(address, ipaddress.IPv6Address):
            if address.ipv4_mapped:
                address = address.ipv4_mapped

        return (
            address.is_global
            and not address.is_private
            and not address.is_loopback
            and not address.is_link_local
            and not address.is_multicast
            and not address.is_reserved
            and not address.is_unspecified
        )

    except (ValueError, TypeError):
        return False


class _PublicResolver(aiohttp.abc.AbstractResolver):

    def __init__(self):
        self.resolver = aiohttp.ThreadedResolver()

    async def resolve(
        self,
        host,
        port=0,
        family=socket.AF_INET,
    ):
        results = await self.resolver.resolve(
            host,
            port,
            family,
        )

        allowed = []

        for record in results:
            if _ip_is_public(record["host"]):
                allowed.append(record)

        if not allowed:
            raise OSError(
                errno.EACCES,
                "Private or restricted address blocked",
            )

        return allowed

    async def close(self):
        await self.resolver.close()


# ============================================================
# URL validation
# ============================================================

def _check_url(url):
    try:
        raw = str(url)

        if not raw:
            raise DownloadError("The download URL is empty.")

        if any(ord(char) < 32 for char in raw):
            raise DownloadError("Invalid characters in URL.")

        if "\\" in raw:
            raise DownloadError("Invalid download URL.")

        parsed = urlsplit(raw)

        if parsed.scheme.lower() not in {"http", "https"}:
            raise DownloadError(
                "Only HTTP and HTTPS links are supported."
            )

        host = parsed.hostname

        if not host:
            raise DownloadError("Missing download server.")

        if (
            parsed.username is not None
            or parsed.password is not None
        ):
            raise DownloadError(
                "URLs containing login details are not allowed."
            )

        # Trigger validation of malformed port numbers.
        port = parsed.port

        if port is not None and not 1 <= port <= 65535:
            raise DownloadError("Invalid server port.")

        normalized = host.lower().rstrip(".")

        if normalized in {"localhost", "localhost.localdomain"}:
            raise DownloadError("Local addresses are blocked.")

        if normalized.endswith(".localhost"):
            raise DownloadError("Local addresses are blocked.")

        if "%" in host:
            raise DownloadError("Invalid server address.")

        try:
            ipaddress.ip_address(host)

        except ValueError:
            # A hostname will be checked by _PublicResolver.
            return

        if not _ip_is_public(host):
            raise DownloadError(
                "Private network addresses are not allowed."
            )

    except ValueError as exc:
        raise DownloadError("Invalid download URL.") from exc


def _origin(url):
    parsed = urlsplit(str(url))

    port = parsed.port

    if port is None:
        port = 443 if parsed.scheme == "https" else 80

    return (
        parsed.scheme.lower(),
        (parsed.hostname or "").lower(),
        port,
    )


def _strip_sensitive(headers):
    cleaned = {}

    for key, value in (headers or {}).items():
        if key.lower() not in SENSITIVE_HEADERS:
            cleaned[key] = value

    return cleaned


def _clean_headers(headers=None):
    result = {}

    blocked = {
        "range",
        "if-range",
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "accept-encoding",
        "proxy-authorization",
    }

    for key, value in (headers or {}).items():
        if value is None:
            continue

        key = str(key).strip()
        value = str(value).strip()

        if not key or not value:
            continue

        if key.lower() in blocked:
            continue

        if "\r" in value or "\n" in value:
            continue

        if "\r" in key or "\n" in key:
            continue

        result[key] = value

    result["Accept-Encoding"] = "identity"

    return result


# ============================================================
# HTTP session
# ============================================================

def _session(limit=16):
    limit = max(1, int(limit))

    timeout = aiohttp.ClientTimeout(
        total=None,
        connect=CONNECT_TIMEOUT,
        sock_connect=CONNECT_TIMEOUT,
        sock_read=READ_TIMEOUT,
    )

    connector = aiohttp.TCPConnector(
        resolver=_PublicResolver(),
        ttl_dns_cache=300,
        limit=limit,
        limit_per_host=limit,
        enable_cleanup_closed=True,
    )

    return aiohttp.ClientSession(
        connector=connector,
        timeout=timeout,
        trust_env=False,
        auto_decompress=False,
        cookie_jar=aiohttp.DummyCookieJar(),
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        },
    )


# ============================================================
# Safe HTTP request with redirects
# ============================================================

class _Open:

    def __init__(
        self,
        session,
        method,
        url,
        headers=None,
        max_redirects=MAX_REDIRECTS,
    ):
        self.session = session
        self.method = method
        self.url = str(url)
        self.headers = dict(headers or {})
        self.max_redirects = max_redirects
        self.response = None

    async def __aenter__(self):
        current = self.url
        request_headers = self.headers.copy()

        for attempt in range(self.max_redirects + 1):
            _check_url(current)

            response = await self.session.request(
                method=self.method,
                url=current,
                headers=request_headers,
                allow_redirects=False,
            )

            location = response.headers.get("Location")

            if (
                response.status not in REDIRECT_STATUSES
                or not location
            ):
                self.response = response
                return response

            try:
                if attempt >= self.max_redirects:
                    raise DownloadError(
                        "The download URL redirected too many times."
                    )

                next_url = urljoin(
                    str(response.url),
                    location,
                )

                _check_url(next_url)

                if _origin(current) != _origin(next_url):
                    request_headers = _strip_sensitive(
                        request_headers
                    )

                current = next_url

            finally:
                response.release()

        raise DownloadError("Unable to follow download redirects.")

    async def __aexit__(self, exc_type, exc, traceback):
        if self.response is not None:
            self.response.release()
            self.response = None

        return False


# ============================================================
# Network error handling
# ============================================================

def _net_error(exc):
    original = getattr(exc, "os_error", None)

    if getattr(original, "errno", None) == errno.EACCES:
        return DownloadError(
            "The download address is restricted."
        )

    if isinstance(exc, asyncio.TimeoutError):
        return DownloadError(
            "The download server timed out. Please try again."
        )

    if isinstance(exc, aiohttp.ClientConnectorCertificateError):
        return DownloadError(
            "The download server has an invalid SSL certificate."
        )

    if isinstance(exc, aiohttp.InvalidURL):
        return DownloadError(
            "The download URL is invalid."
        )

    if isinstance(exc, aiohttp.ClientConnectorError):
        return DownloadError(
            "Could not connect to the download server."
        )

    return DownloadError(
        f"Download connection failed ({type(exc).__name__})."
    )


def _retry_after(response):
    value = response.headers.get("Retry-After", "").strip()

    if value.isdigit():
        return min(int(value), 120)

    return None


def _backoff(attempt, delay=None):
    if delay is not None:
        return max(1, delay)

    return min(2 ** attempt, 30)


def _expired_or_limited(status):
    if status in EXPIRED_STATUSES:
        return LinkExpired(
            f"The download URL was refused or expired "
            f"(HTTP {status})."
        )

    return DownloadError(
        f"The download server is temporarily limiting requests "
        f"(HTTP {status}). Please try again later."
    )


def _check_status(response, ranged=False):
    status = response.status

    if status in EXPIRED_STATUSES:
        raise _Blocked(status)

    if ranged and status in {400, 416}:
        raise _NoRange()

    if status == 400:
        raise _BadRequest(
            "The download server rejected the file URL "
            "(HTTP 400), even without a Range request."
        )

    if status == 404:
        raise DownloadError(
            "The requested file was not found (HTTP 404)."
        )

    if status == 416:
        raise DownloadError(
            "The server rejected the requested file range."
        )

    if status in RETRY_STATUSES:
        raise _Retry(
            f"HTTP {status}",
            delay=_retry_after(response),
            status=status,
        )

    if status not in {200, 206}:
        raise DownloadError(
            f"Download server returned HTTP {status}."
        )


def _check_content(response, check_html=True):
    content_type = (
        response.headers.get("Content-Type", "")
        .partition(";")[0]
        .strip()
        .lower()
    )

    if check_html and content_type in HTML_TYPES:
        raise NotAFile(
            "The download URL returned a web page instead "
            "of the requested file."
        )

    encoding = (
        response.headers.get("Content-Encoding", "")
        .strip()
        .lower()
    )

    if encoding not in {"", "identity"}:
        raise DownloadError(
            "The server returned an encoded response instead "
            "of the original file."
        )

    return content_type


def _content_length(response):
    value = response.headers.get("Content-Length", "").strip()

    if value.isdigit():
        return int(value)

    return None


def _parse_range(response):
    value = response.headers.get("Content-Range", "").strip()

    match = re.fullmatch(
        r"bytes\s+(\d+)-(\d+)/(\d+)",
        value,
        flags=re.IGNORECASE,
    )

    if not match:
        return None

    start, end, total = map(int, match.groups())

    if start > end or end >= total:
        return None

    return start, end, total


async def _wait_retry(exc, attempt):
    status = getattr(exc, "status", 0)

    if attempt > MAX_RETRIES:
        if status in LIMIT_STATUSES:
            raise _Blocked(status)

        if isinstance(exc, _Retry):
            raise DownloadError(
                "The download failed after multiple attempts."
            ) from exc

        raise _net_error(exc) from exc

    delay = _backoff(
        attempt,
        getattr(exc, "delay", None),
    )

    log.warning(
        "Download retry %d/%d: %s, waiting %s seconds",
        attempt,
        MAX_RETRIES,
        type(exc).__name__,
        delay,
    )

    await asyncio.sleep(delay)


# ============================================================
# Filename detection
# ============================================================

def filename_from_headers(headers, url, content_type=""):
    filename = ""

    disposition = headers.get("Content-Disposition", "")

    if disposition:
        try:
            message = Message()
            message["Content-Disposition"] = disposition

            filename = message.get_filename() or ""

        except (ValueError, TypeError, LookupError):
            filename = ""

    if not filename:
        path = urlsplit(str(url)).path
        filename = unquote(os.path.basename(path))

    filename = str(filename).replace("\\", "/")
    filename = os.path.basename(filename)

    filename = toolkits.clean_filename(
        filename,
        "file",
    )

    if not os.path.splitext(filename)[1] and content_type:
        extension = mimetypes.guess_extension(
            content_type,
            strict=False,
        )

        if extension == ".jpe":
            extension = ".jpg"

        if extension:
            filename += extension

    return filename


# ============================================================
# Progress state
# ============================================================

class _State:

    def __init__(self, total, progress):
        self.total = int(total or 0)
        self.done = 0
        self.progress = progress
        self.last_report = 0.0
        self.lock = asyncio.Lock()

    def reset(self):
        self.done = 0
        self.last_report = 0.0

    async def add(self, count):
        self.done += count

        if self.progress is None:
            return

        now = asyncio.get_running_loop().time()

        if now - self.last_report >= 0.5:
            self.last_report = now
            await self.report()

    async def report(self):
        if self.progress is None:
            return

        async with self.lock:
            try:
                result = self.progress(
                    self.done,
                    self.total,
                )

                if inspect.isawaitable(result):
                    await result

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                log.debug(
                    "Progress reporting failed: %s",
                    type(exc).__name__,
                )


# ============================================================
# Download probe
# ============================================================

async def probe(
    session,
    url,
    headers=None,
    check_html=True,
    use_range=True,
):
    """
    Determine file information.

    If the server rejects bytes=0-0 with HTTP 400 or 416,
    automatically retry using a normal GET request.
    """

    base_headers = _clean_headers(headers)
    ranged = bool(use_range)
    attempts = 0

    while True:
        request_headers = base_headers.copy()

        if ranged:
            request_headers["Range"] = "bytes=0-0"

        try:
            async with _Open(
                session,
                "GET",
                url,
                request_headers,
            ) as response:

                log.info(
                    "Download probe: host=%s status=%d range=%s",
                    response.url.host,
                    response.status,
                    ranged,
                )

                _check_status(
                    response,
                    ranged=ranged,
                )

                content_type = _check_content(
                    response,
                    check_html=check_html,
                )

                supports_ranges = False
                size = 0

                if response.status == 206:
                    parsed = _parse_range(response)

                    if not parsed:
                        if ranged:
                            raise _NoRange()

                        raise DownloadError(
                            "Invalid partial file response."
                        )

                    start, end, total = parsed

                    if start != 0:
                        if ranged:
                            raise _NoRange()

                        raise DownloadError(
                            "The server returned an incorrect "
                            "starting file position."
                        )

                    if ranged and end != 0:
                        raise _NoRange()

                    if not ranged and end != total - 1:
                        raise DownloadError(
                            "The server returned only part "
                            "of the requested file."
                        )

                    size = total
                    supports_ranges = ranged

                else:
                    length = _content_length(response)

                    if length == 0:
                        raise DownloadError(
                            "The requested file is empty."
                        )

                    size = length or 0

                name = filename_from_headers(
                    response.headers,
                    response.url,
                    content_type,
                )

                return {
                    "url": str(response.url),
                    "size": size,
                    "ranges": supports_ranges,
                    "content_type": content_type,
                    "name": name,
                }

        except _NoRange:
            if not ranged:
                raise DownloadError(
                    "The server returned an invalid file response."
                )

            log.warning(
                "Range probe rejected. "
                "Retrying with a normal GET request."
            )

            ranged = False
            attempts = 0
            continue

        except _Blocked as exc:
            raise _expired_or_limited(exc.status) from exc

        except asyncio.CancelledError:
            raise

        except DownloadError:
            raise

        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            _Retry,
        ) as exc:
            attempts += 1

            try:
                await _wait_retry(exc, attempts)

            except _Blocked as blocked:
                raise _expired_or_limited(
                    blocked.status
                ) from blocked


# ============================================================
# Direct URL support
# ============================================================

async def probe_item(url):
    _check_url(url)

    async with _session(limit=2) as session:
        details = await probe(
            session,
            url,
            headers={},
            check_html=True,
        )

    name = details["name"]
    content_type = details["content_type"]

    return {
        "name": name,
        "size": details["size"],
        "url": url,
        "headers": {},
        "source": "direct",
        "folder": "",
        "ref": {},
        "content_type": content_type,
        "media": toolkits.media_type(
            name,
            content_type,
        ),
    }


# ============================================================
# Segment download
# ============================================================

async def _get_range(
    session,
    url,
    headers,
    fh,
    start,
    end,
    state,
):
    position = start
    attempts = 0

    while position <= end:
        request_headers = _clean_headers(headers)

        request_headers["Range"] = (
            f"bytes={position}-{end}"
        )

        try:
            async with _Open(
                session,
                "GET",
                url,
                request_headers,
            ) as response:

                _check_status(
                    response,
                    ranged=True,
                )

                if response.status != 206:
                    raise _NoRange()

                _check_content(response)

                parsed = _parse_range(response)

                if not parsed:
                    raise _NoRange()

                actual_start, actual_end, total = parsed

                if actual_start != position:
                    raise _NoRange()

                if actual_end != end:
                    raise _NoRange()

                if total != state.total:
                    raise DownloadError(
                        "The file size changed during downloading."
                    )

                await fh.seek(position)

                async for block in response.content.iter_chunked(
                    BLOCK_SIZE
                ):
                    if not block:
                        continue

                    remaining = end - position + 1

                    if len(block) > remaining:
                        raise _NoRange()

                    written = await fh.write(block)

                    if written != len(block):
                        raise DownloadError(
                            "Failed to write the complete file segment."
                        )

                    position += written

                    await state.add(written)

                if position <= end:
                    raise _Retry(
                        "The segment connection closed early."
                    )

                return

        except asyncio.CancelledError:
            raise

        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            _Retry,
        ) as exc:
            attempts += 1
            await _wait_retry(exc, attempts)


# ============================================================
# Parallel download manager
# ============================================================

async def _segmented(
    session,
    url,
    headers,
    dest,
    size,
    connections,
    state,
):
    segment_size = size // max(1, connections * 2)

    segment_size = min(
        MAX_SEGMENT,
        max(MIN_SEGMENT, segment_size),
    )

    boundaries = iter(
        range(0, size, segment_size)
    )

    async with aiofiles.open(dest, "wb") as output:
        await output.truncate(size)

    async def worker():
        async with aiofiles.open(dest, "r+b") as output:
            while True:
                offset = next(boundaries, None)

                if offset is None:
                    return

                last_byte = min(
                    offset + segment_size,
                    size,
                ) - 1

                await _get_range(
                    session,
                    url,
                    headers,
                    output,
                    offset,
                    last_byte,
                    state,
                )

    segment_count = (
        size + segment_size - 1
    ) // segment_size

    worker_count = min(
        connections,
        segment_count,
    )

    log.info(
        "Starting parallel download: "
        "connections=%d size=%d segment=%d",
        worker_count,
        size,
        segment_size,
    )

    tasks = [
        asyncio.create_task(worker())
        for _ in range(worker_count)
    ]

    try:
        await asyncio.gather(*tasks)

    finally:
        for task in tasks:
            if not task.done():
                task.cancel()

        await asyncio.gather(
            *tasks,
            return_exceptions=True,
        )

    if state.done != size:
        raise DownloadError(
            "One or more download segments are incomplete."
        )


# ============================================================
# Single connection download
# ============================================================

async def _single(
    session,
    url,
    headers,
    dest,
    size,
    ranges,
    state,
):
    position = 0
    attempts = 0
    disk_checked = 0
    expected = int(size or 0)

    base_headers = _clean_headers(headers)

    async with aiofiles.open(dest, "wb") as output:

        async def restart():
            nonlocal position, disk_checked

            await output.seek(0)
            await output.truncate(0)

            position = 0
            disk_checked = 0

            state.reset()

        while True:
            if position and not ranges:
                await restart()

            resuming = bool(position and ranges)
            request_headers = base_headers.copy()

            if resuming:
                request_headers["Range"] = (
                    f"bytes={position}-"
                )

            try:
                async with _Open(
                    session,
                    "GET",
                    url,
                    request_headers,
                ) as response:

                    log.info(
                        "Single download: host=%s status=%d "
                        "resume=%s",
                        response.url.host,
                        response.status,
                        resuming,
                    )

                    _check_status(
                        response,
                        ranged=resuming,
                    )

                    _check_content(response)

                    if response.status == 206:
                        parsed = _parse_range(response)

                        if not parsed:
                            if resuming:
                                raise _NoRange()

                            raise DownloadError(
                                "The server returned invalid file data."
                            )

                        start, end, total = parsed

                        if (
                            start != position
                            or end != total - 1
                        ):
                            if resuming:
                                raise _NoRange()

                            raise DownloadError(
                                "The server returned an incomplete range."
                            )

                        if expected and total != expected:
                            raise DownloadError(
                                "The file changed during downloading."
                            )

                        if not expected:
                            if not toolkits.disk_fits(total):
                                raise DownloadError(
                                    "Not enough available disk space."
                                )

                            expected = total
                            state.total = total

                    else:
                        if resuming:
                            log.warning(
                                "Resume ignored. Restarting file."
                            )

                            ranges = False
                            await restart()

                        length = _content_length(response)

                        if length == 0:
                            raise DownloadError(
                                "The requested file is empty."
                            )

                        if (
                            expected
                            and length is not None
                            and length != expected
                        ):
                            raise DownloadError(
                                "The server returned a different "
                                "file size than expected."
                            )

                        if not expected and length:
                            if not toolkits.disk_fits(length):
                                raise DownloadError(
                                    "Not enough free disk space."
                                )

                            expected = length
                            state.total = expected

                    async for block in response.content.iter_chunked(
                        BLOCK_SIZE
                    ):
                        if not block:
                            continue

                        if (
                            expected
                            and position + len(block) > expected
                        ):
                            raise DownloadError(
                                "The server sent more bytes "
                                "than expected."
                            )

                        written = await output.write(block)

                        if written != len(block):
                            raise DownloadError(
                                "Could not save the complete file."
                            )

                        position += written

                        await state.add(written)

                        if (
                            position - disk_checked
                            >= DISK_CHECK_EVERY
                        ):
                            disk_checked = position

                            if (
                                toolkits.free_disk()
                                < toolkits.DISK_MARGIN
                            ):
                                raise DownloadError(
                                    "The server is running out "
                                    "of disk space."
                                )

                if expected and position < expected:
                    raise _Retry(
                        "The download connection ended early."
                    )

                if position == 0:
                    raise DownloadError(
                        "No file data was received."
                    )

                await output.flush()
                return

            except _NoRange:
                if not resuming:
                    raise DownloadError(
                        "The download server rejected the file."
                    )

                log.warning(
                    "Resume Range rejected. "
                    "Restarting without Range."
                )

                ranges = False

                await restart()
                continue

            except asyncio.CancelledError:
                raise

            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                _Retry,
            ) as exc:
                attempts += 1

                await _wait_retry(
                    exc,
                    attempts,
                )


# ============================================================
# Connection fallback
# ============================================================

def _levels(connections):
    current = max(
        1,
        min(int(connections), MAX_CONNECTIONS),
    )

    result = []

    while current > 1:
        result.append(current)

        if current <= 4:
            break

        current = max(1, current // 2)

    result.append(1)

    return result


# ============================================================
# Main download function
# ============================================================

async def fetch(
    item,
    dest,
    connections=8,
    progress=None,
):
    """
    Download an item to the destination path.

    Returns:
        Number of bytes successfully downloaded.

    Raises:
        DownloadError
        LinkExpired
        NotAFile
        asyncio.CancelledError
    """

    if not isinstance(item, dict):
        raise DownloadError(
            "Invalid download information."
        )

    url = item.get("url")

    if not url:
        raise DownloadError(
            "The download URL is missing."
        )

    _check_url(url)

    source = str(
        item.get("source") or "direct"
    ).lower()

    headers = _clean_headers(
        item.get("headers") or {}
    )

    try:
        connections = max(
            1,
            min(
                int(connections or 1),
                MAX_CONNECTIONS,
            ),
        )

    except (ValueError, TypeError):
        connections = 1

    state = _State(0, progress)

    try:
        async with _session(
            limit=connections + 2
        ) as session:

            log.info(
                "Starting download: source=%s connections=%d",
                source,
                connections,
            )

            info = await probe(
                session,
                url,
                headers=headers,
                check_html=True,
            )

            size = int(info.get("size") or 0)

            if not size:
                try:
                    size = max(
                        0,
                        int(item.get("size") or 0),
                    )

                except (ValueError, TypeError):
                    size = 0

            supports_ranges = bool(
                info.get("ranges")
            )

            state.total = size

            if size and not toolkits.disk_fits(size):
                raise DownloadError(
                    "The server does not have enough "
                    "free space for this file."
                )

            log.info(
                "File information: size=%d ranges=%s",
                size,
                supports_ranges,
            )

            # Use the original URL so each redirect is checked
            # and sensitive headers are handled consistently.
            work_url = url

            if (
                supports_ranges
                and connections > 1
                and size >= MIN_SPLIT_SIZE
            ):
                levels = _levels(connections)

            else:
                levels = [1]

            for count in levels:
                if count > 1 and not supports_ranges:
                    continue

                state.reset()

                try:
                    if count > 1:
                        await _segmented(
                            session,
                            work_url,
                            headers,
                            dest,
                            size,
                            count,
                            state,
                        )

                    else:
                        await _single(
                            session,
                            work_url,
                            headers,
                            dest,
                            size,
                            supports_ranges,
                            state,
                        )

                    break

                except _NoRange:
                    if count == 1:
                        raise DownloadError(
                            "The server refused the download."
                        )

                    log.warning(
                        "Parallel Range download rejected. "
                        "Switching to normal GET."
                    )

                    supports_ranges = False
                    state.reset()
                    continue

                except _Blocked as exc:
                    if count == 1:
                        raise _expired_or_limited(
                            exc.status
                        ) from exc

                    log.warning(
                        "HTTP %d with %d connections. "
                        "Trying fewer connections.",
                        exc.status,
                        count,
                    )

                    state.reset()
                    continue

            else:
                raise DownloadError(
                    "All available download methods failed."
                )

        written = os.path.getsize(dest)

        if written <= 0:
            raise DownloadError(
                "The downloaded file is empty."
            )

        expected = state.total or size

        if expected and written != expected:
            raise DownloadError(
                "Incomplete download: "
                f"{toolkits.human_size(written)} of "
                f"{toolkits.human_size(expected)}."
            )

        if written != state.done:
            raise DownloadError(
                "The downloaded byte count does not match "
                "the saved file."
            )

        state.done = written
        state.total = written

        await state.report()

        log.info(
            "Download completed successfully: %d bytes",
            written,
        )

        return written

    except asyncio.CancelledError:
        log.info("Download cancelled.")
        raise

    except _BadRequest as exc:
        log.warning(
            "Normal download request returned HTTP 400. "
            "Source=%s",
            source,
        )

        if (
            source == "diskwala"
            and (item.get("ref") or {}).get("share")
        ):
            raise LinkExpired(
                "Diskwala rejected the generated download "
                "URL (HTTP 400). A fresh link is required."
            ) from exc

        raise DownloadError(str(exc)) from exc

    except _Blocked as exc:
        raise _expired_or_limited(
            exc.status
        ) from exc

    except _Retry as exc:
        raise DownloadError(
            "The download server is temporarily unavailable."
        ) from exc

    except DownloadError:
        raise

    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
    ) as exc:
        raise _net_error(exc) from exc

    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise DownloadError(
                "The server disk is full."
            ) from exc

        if exc.errno == errno.EACCES:
            raise DownloadError(
                "The download destination or address "
                "is not accessible."
            ) from exc

        raise DownloadError(
            f"File operation failed ({type(exc).__name__})."
        ) from exc
