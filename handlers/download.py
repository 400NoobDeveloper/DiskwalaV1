"""
handlers/download.py

Fast segmented download engine and the safe HTTP helpers that
handlers/resolver.py uses.

Used by resolver.py:
  _ip_is_public(host)        True only for public internet addresses
  _PublicResolver()          aiohttp resolver that refuses private addresses
  _session()                 aiohttp session that uses that resolver
  _Open(session, method, url, headers)
                             request that follows redirects by hand and
                             checks every hop, so a redirect cannot lead
                             to a private address

Used by handlers/uploader.py:
  probe_item(url)            build a file item for a plain direct link
  fetch(item, dest, connections, progress)
                             download one item to a file

How fetch() works:
  1. A 1 byte ranged request learns the size and whether the server
     supports ranges.
  2. Range supported and file >= 8 MiB: the file is cut into segments and
     N connections pull segments from a queue (Normal 1, Fast 8, Max 16).
     If the server blocks or limits connections, it retries with fewer.
  3. Otherwise one connection streams the file and resumes after a drop.
  4. 401, 403 and 410 raise LinkExpired so the uploader can ask the
     resolver for a fresh link and try once more.

Progress: progress(done, total) is called often. It may be a normal
function or an async function. Cancel by cancelling the asyncio task.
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
from urllib.parse import unquote, urljoin, urlparse

import aiofiles
import aiohttp

from handlers import toolkits

log = logging.getLogger("download")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) DiskwalaBot/1.0"

# Speed mode (from /usettings) -> number of connections
SPEED_CONNECTIONS = {"normal": 1, "fast": 8, "max": 16}

MIB = 1024 * 1024
BLOCK_SIZE = 1 * MIB              # read size from the network
MIN_SPLIT_SIZE = 8 * MIB          # smaller files use one connection
MIN_SEGMENT = 4 * MIB
MAX_SEGMENT = 32 * MIB
DISK_CHECK_EVERY = 64 * MIB       # free-space check when the size is unknown

MAX_RETRIES = 5
MAX_REDIRECTS = 8
CONNECT_TIMEOUT = 20
READ_TIMEOUT = 60

EXPIRED_STATUSES = (401, 403, 410)
RETRY_STATUSES = (408, 429, 500, 502, 503, 504)
LIMIT_STATUSES = (429, 503)
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
SENSITIVE_HEADERS = ("authorization", "cookie", "proxy-authorization")


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class DownloadError(Exception):
    """The message is safe to show to the user."""


class LinkExpired(DownloadError):
    """The server refused the link (401, 403, 410). A fresh link may work."""


class NotAFile(DownloadError):
    """The link opens a web page, not a file."""


class _Blocked(Exception):
    """The server refused or limited the connections."""

    def __init__(self, status):
        Exception.__init__(self, "HTTP " + str(status))
        self.status = status


class _Retry(Exception):
    """A temporary problem. The request is tried again."""

    def __init__(self, reason, delay=None, status=0):
        Exception.__init__(self, reason)
        self.delay = delay
        self.status = status


class _NoRange(Exception):
    """The server ignores Range requests."""


# ---------------------------------------------------------------------------
# Address safety (SSRF protection)
# ---------------------------------------------------------------------------

def _ip_is_public(host):
    """True only for public internet addresses."""
    try:
        ip = ipaddress.ip_address(str(host).strip("[]").split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not ip.is_multicast


class _PublicResolver(aiohttp.abc.AbstractResolver):
    """DNS resolver that only returns public addresses."""

    def __init__(self):
        self._inner = aiohttp.ThreadedResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        records = await self._inner.resolve(host, port, family)
        safe = [item for item in records if _ip_is_public(item["host"])]
        if not safe:
            raise OSError(errno.EACCES, "Blocked: private address")
        return safe

    async def close(self):
        await self._inner.close()


def _check_url(url):
    parsed = urlparse(str(url))
    if parsed.scheme.lower() not in ("http", "https"):
        raise DownloadError("The link must start with http:// or https://.")
    host = parsed.hostname
    if not host:
        raise DownloadError("The link has no server name.")
    if parsed.username or parsed.password:
        raise DownloadError("Links with a username or password are not allowed.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return
    if not _ip_is_public(host):
        raise DownloadError("The link points to a private address.")


def _strip_sensitive(headers):
    return {k: v for k, v in headers.items() if k.lower() not in SENSITIVE_HEADERS}


# ---------------------------------------------------------------------------
# HTTP session and request
# ---------------------------------------------------------------------------

def _session(limit=16):
    connector = aiohttp.TCPConnector(
        limit=limit,
        limit_per_host=limit,
        ttl_dns_cache=300,
        resolver=_PublicResolver(),
    )
    timeout = aiohttp.ClientTimeout(
        total=None,
        connect=CONNECT_TIMEOUT,
        sock_connect=CONNECT_TIMEOUT,
        sock_read=READ_TIMEOUT,
    )
    return aiohttp.ClientSession(
        connector=connector,
        timeout=timeout,
        auto_decompress=False,
        cookie_jar=aiohttp.DummyCookieJar(),
        headers={"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity"},
    )


class _Open:
    """
    async with _Open(session, "GET", url, headers) as response: ...

    Redirects are followed by hand (up to MAX_REDIRECTS). Every hop is
    checked. Authorization and Cookie headers are dropped when a redirect
    goes to another host. response.url is the final address.
    """

    def __init__(self, session, method, url, headers=None, max_redirects=MAX_REDIRECTS):
        self.session = session
        self.method = method
        self.url = str(url)
        self.headers = dict(headers or {})
        self.max_redirects = max_redirects
        self.response = None

    async def __aenter__(self):
        url = self.url
        headers = self.headers
        origin = urlparse(url).hostname
        for _ in range(self.max_redirects + 1):
            _check_url(url)
            response = await self.session.request(
                self.method, url, headers=headers, allow_redirects=False
            )
            location = response.headers.get("Location")
            if response.status in REDIRECT_STATUSES and location:
                response.release()
                url = urljoin(str(response.url), location)
                if urlparse(url).hostname != origin:
                    headers = _strip_sensitive(headers)
                continue
            self.response = response
            return response
        raise DownloadError("The link redirects too many times.")

    async def __aexit__(self, exc_type, exc, tb):
        if self.response is not None:
            self.response.release()
            self.response = None
        return False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _net_error(exc):
    cause = getattr(exc, "os_error", None) or exc.__cause__
    if "private" in (str(exc) + " " + str(cause or "")).lower():
        return DownloadError("The link points to a private address.")
    return DownloadError("Could not download from the server (" + type(exc).__name__ + ").")


def _expired_or_limited(status):
    if status in EXPIRED_STATUSES:
        return LinkExpired(
            "The server refused the download (HTTP " + str(status) + "). The link may have expired."
        )
    return DownloadError(
        "The server is limiting downloads (HTTP " + str(status) + "). Please try again later."
    )


def _retry_after(response):
    value = response.headers.get("Retry-After", "")
    if value.isdigit():
        return min(int(value), 60)
    return None


def _backoff(attempt, delay=None):
    if delay:
        return delay
    return min(2 ** attempt, 20)


def _check_status(response):
    status = response.status
    if status in (200, 206):
        return
    if status in EXPIRED_STATUSES:
        raise _Blocked(status)
    if status in RETRY_STATUSES:
        raise _Retry("HTTP " + str(status), _retry_after(response), status)
    raise DownloadError("The server returned an error (HTTP " + str(status) + ").")


def filename_from_headers(headers, url, content_type=""):
    disposition = headers.get("Content-Disposition", "")
    name = ""
    match = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", disposition, re.I)
    if match:
        name = unquote(match.group(1).strip().strip('"'))
    if not name:
        match = re.search(r'filename\s*=\s*"([^"]+)"', disposition, re.I)
        if not match:
            match = re.search(r"filename\s*=\s*([^;]+)", disposition, re.I)
        if match:
            name = match.group(1).strip().strip('"')
    if not name:
        name = unquote(os.path.basename(urlparse(str(url)).path))
    name = toolkits.clean_filename(name, "file")
    if not os.path.splitext(name)[1] and content_type:
        ext = mimetypes.guess_extension(content_type) or ""
        name += {".jpe": ".jpg"}.get(ext, ext)
    return name


class _State:
    """Shared byte counter and progress reporting."""

    def __init__(self, total, progress):
        self.total = int(total or 0)
        self.done = 0
        self.progress = progress

    def reset(self):
        self.done = 0

    async def add(self, count):
        self.done += count
        await self.report()

    async def report(self):
        if self.progress is None:
            return
        try:
            result = self.progress(self.done, self.total)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            log.debug("Progress callback failed: %s", type(exc).__name__)


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------

async def probe(session, url, headers=None, check_html=True):
    """
    One ranged request that learns the size, range support, content type,
    file name and final address.
    """
    request_headers = dict(headers or {})
    request_headers["Range"] = "bytes=0-0"
    try:
        async with _Open(session, "GET", url, request_headers) as response:
            status = response.status
            if status in EXPIRED_STATUSES:
                raise LinkExpired(
                    "The server refused the download link (HTTP " + str(status)
                    + "). The link may have expired."
                )
            if status == 416:
                raise DownloadError("The file is empty.")
            if status >= 400:
                raise DownloadError("The server returned an error (HTTP " + str(status) + ").")

            ctype = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if check_html and ctype in ("text/html", "application/xhtml+xml"):
                raise NotAFile("This link opens a web page, not a file. Send a direct file link.")

            size = 0
            ranges = False
            if status == 206:
                match = re.search(r"/(\d+)\s*$", response.headers.get("Content-Range", ""))
                if match:
                    size = int(match.group(1))
                    ranges = size > 0
            else:
                length = response.headers.get("Content-Length", "")
                if length.isdigit():
                    size = int(length)

            return {
                "url": str(response.url),
                "size": size,
                "ranges": ranges,
                "content_type": ctype,
                "name": filename_from_headers(response.headers, response.url, ctype),
            }
    except DownloadError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        raise _net_error(exc)


async def probe_item(url):
    """Build a file item (same keys as resolver._item) for a direct link."""
    async with _session(2) as session:
        info = await probe(session, url, {}, check_html=True)
    return {
        "name": info["name"],
        "size": info["size"],
        "url": url,
        "headers": {},
        "source": "direct",
        "folder": "",
        "ref": {},
        "content_type": info["content_type"],
        "media": toolkits.media_type(info["name"], info["content_type"]),
    }


# ---------------------------------------------------------------------------
# Segmented download
# ---------------------------------------------------------------------------

async def _get_range(session, url, headers, fh, start, end, state):
    """Download bytes start..end (inclusive) into fh. Resumes after a drop."""
    pos = start
    attempt = 0
    while pos <= end:
        before = pos
        try:
            request_headers = dict(headers)
            request_headers["Range"] = "bytes=%d-%d" % (pos, end)
            async with _Open(session, "GET", url, request_headers) as response:
                _check_status(response)
                if response.status != 206:
                    raise _NoRange()
                match = re.match(r"bytes\s+(\d+)-(\d+)/", response.headers.get("Content-Range", ""))
                if not match or int(match.group(1)) != pos:
                    raise _NoRange()
                await fh.seek(pos)
                async for block in response.content.iter_chunked(BLOCK_SIZE):
                    room = end - pos + 1
                    if len(block) > room:
                        block = block[:room]
                    await fh.write(block)
                    pos += len(block)
                    await state.add(len(block))
                    if pos > end:
                        break
            if pos <= end:
                raise _Retry("connection closed early")
        except (aiohttp.ClientError, asyncio.TimeoutError, _Retry) as exc:
            if pos > before:
                attempt = 0
            attempt += 1
            if attempt > MAX_RETRIES:
                status = getattr(exc, "status", 0)
                if status in LIMIT_STATUSES:
                    raise _Blocked(status)
                raise DownloadError("The connection to the server failed again and again.")
            await asyncio.sleep(_backoff(attempt, getattr(exc, "delay", None)))


async def _segmented(session, url, headers, dest, size, connections, state):
    chunk = max(MIN_SEGMENT, min(MAX_SEGMENT, size // (connections * 2)))
    queue = asyncio.Queue()
    for start in range(0, size, chunk):
        queue.put_nowait((start, min(start + chunk, size) - 1))

    def allocate():
        with open(dest, "wb") as handle:
            handle.truncate(size)

    await asyncio.to_thread(allocate)

    async def worker():
        async with aiofiles.open(dest, "r+b") as fh:
            while True:
                try:
                    start, end = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                await _get_range(session, url, headers, fh, start, end, state)

    workers = [asyncio.ensure_future(worker()) for _ in range(min(connections, queue.qsize()))]
    try:
        await asyncio.gather(*workers)
    except BaseException:
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        raise


# ---------------------------------------------------------------------------
# Single connection download
# ---------------------------------------------------------------------------

async def _single(session, url, headers, dest, size, ranges, state):
    pos = 0
    attempt = 0
    checked = 0
    async with aiofiles.open(dest, "wb") as fh:
        while True:
            before = pos
            try:
                request_headers = dict(headers)
                if pos and ranges:
                    request_headers["Range"] = "bytes=%d-" % pos
                async with _Open(session, "GET", url, request_headers) as response:
                    _check_status(response)
                    if pos and response.status != 206:
                        # The server cannot resume. Start again from zero.
                        await fh.seek(0)
                        await fh.truncate(0)
                        pos = 0
                        state.reset()
                    if not state.total:
                        length = response.headers.get("Content-Length", "")
                        if length.isdigit() and response.status == 200:
                            state.total = int(length)
                    async for block in response.content.iter_chunked(BLOCK_SIZE):
                        await fh.write(block)
                        pos += len(block)
                        await state.add(len(block))
                        if size and pos > size:
                            raise DownloadError("The server sent more data than expected.")
                        if not size and pos - checked >= DISK_CHECK_EVERY:
                            checked = pos
                            if toolkits.free_disk() < toolkits.DISK_MARGIN:
                                raise DownloadError("The server disk is full.")
                if size and pos < size:
                    raise _Retry("connection closed early")
                return
            except (aiohttp.ClientError, asyncio.TimeoutError, _Retry) as exc:
                if pos > before:
                    attempt = 0
                attempt += 1
                if attempt > MAX_RETRIES:
                    status = getattr(exc, "status", 0)
                    if status in LIMIT_STATUSES:
                        raise _Blocked(status)
                    raise DownloadError("The connection to the server failed again and again.")
                await asyncio.sleep(_backoff(attempt, getattr(exc, "delay", None)))


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def _levels(connections):
    levels = [connections]
    while levels[-1] > 4:
        levels.append(levels[-1] // 2)
    if levels[-1] > 1:
        levels.append(1)
    return levels


async def fetch(item, dest, connections=8, progress=None):
    """
    Download item["url"] to dest. Returns the number of bytes written.

    Raises LinkExpired (a fresh link may help), NotAFile, or DownloadError.
    The caller removes dest when this fails. asyncio.CancelledError passes through.
    """
    url = item["url"]
    headers = dict(item.get("headers") or {})
    check_html = item.get("source") == "direct"
    connections = max(1, int(connections or 1))
    size = 0
    state = _State(0, progress)

    try:
        async with _session(limit=connections + 2) as session:
            info = await probe(session, url, headers, check_html)
            size = info["size"] or int(item.get("size") or 0)
            state.total = size

            work_url = info["url"]
            if urlparse(work_url).hostname != urlparse(url).hostname:
                headers = _strip_sensitive(headers)

            if size and not toolkits.disk_fits(size):
                raise DownloadError("The server does not have enough free space for this file right now.")

            levels = _levels(connections) if (info["ranges"] and size >= MIN_SPLIT_SIZE) else [1]
            index = 0
            while True:
                conns = levels[index]
                try:
                    if conns > 1:
                        await _segmented(session, work_url, headers, dest, size, conns, state)
                    else:
                        await _single(session, work_url, headers, dest, size, info["ranges"], state)
                    break
                except _Blocked as exc:
                    if index >= len(levels) - 1:
                        raise _expired_or_limited(exc.status)
                    log.info("Server limited %d connections (%s). Trying fewer.", conns, exc)
                    index += 1
                    state.reset()
                except _NoRange:
                    if conns == 1:
                        raise DownloadError("The server does not support this download.")
                    log.info("Server ignores Range requests. Using one connection.")
                    levels = [1]
                    index = 0
                    state.reset()
    except (DownloadError, asyncio.CancelledError):
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise _net_error(exc)
    except OSError as exc:
        if getattr(exc, "errno", None) == errno.ENOSPC:
            raise DownloadError("The server disk is full.")
        raise DownloadError("Could not write the file (" + type(exc).__name__ + ").")

    written = os.path.getsize(dest)
    if written == 0:
        raise DownloadError("The file is empty.")
    if size and written != size:
        raise DownloadError(
            "The download is incomplete (" + toolkits.human_size(written)
            + " of " + toolkits.human_size(size) + "). Please try again."
        )
    state.total = written
    state.done = written
    await state.report()
    return written
