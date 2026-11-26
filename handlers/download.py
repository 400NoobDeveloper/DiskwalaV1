"""
handlers/download.py

FAST DOWNLOAD engine (pure Python, aiohttp). No system packages needed.

Main functions:
  probe(item)
      -> {"size": int, "ranges": bool, "content_type": str}
  download(item, path, start, end, connections, ranges, progress, cancel, refresh)
      Downloads bytes start..end (inclusive) of the remote file into path.
      Returns the item (its url may have been refreshed).
  cut_part(src, dst, start, end)
      Copies a byte range of a local file into a new file. Used when the
      server has no Range support and the whole file was downloaded first.

"item" is a dict from handlers/resolver.py with at least: url, headers, name, size.
"progress" is an async function progress(done, total), called at most every
5 seconds and once at the end.
"cancel" is an asyncio.Event. When set, workers stop and the file is deleted.
"refresh" is an async function refresh(item) -> item with a fresh url, or None.
"""

import asyncio
import logging
import os
import re

import aiofiles
import aiohttp

from handlers import toolkits

log = logging.getLogger("download")

CHUNK_SIZE = 8 * 1024 * 1024        # 8 MiB per queued chunk
READ_SIZE = 1024 * 1024             # read the network in 1 MiB pieces
SEGMENT_MIN = 5 * 1024 * 1024       # segmented download only above about 5 MiB
MAX_RETRY = 5
RETRY_BASE_DELAY = 2                # seconds, grows with each attempt
COPY_SIZE = 4 * 1024 * 1024         # local copy buffer for cut_part
SPEED_CONNECTIONS = {"normal": 1, "fast": 8, "max": 16}

TIMEOUT = aiohttp.ClientTimeout(total=None, connect=30, sock_read=60)

_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.I)


class DownloadError(Exception):
    pass


class Cancelled(Exception):
    pass


class LinkExpired(Exception):
    pass


class Throttled(Exception):
    pass


class _Retry(Exception):
    """Internal: the url was refreshed, try the same chunk again."""


def connections_for(mode):
    return SPEED_CONNECTIONS.get(mode, 8)


def _headers(item, extra=None):
    h = dict(item.get("headers") or {})
    h["Accept-Encoding"] = "identity"
    if extra:
        h.update(extra)
    return h


def _session(limit):
    limit = max(1, int(limit))
    connector = aiohttp.TCPConnector(
        limit=limit + 2,
        limit_per_host=limit + 2,
        force_close=False,
        enable_cleanup_closed=True,
        ttl_dns_cache=300,
    )
    return aiohttp.ClientSession(connector=connector, timeout=TIMEOUT, auto_decompress=False)


def _check_status(status):
    if status in (401, 403, 410):
        raise LinkExpired("Link expired or access denied (HTTP " + str(status) + ").")
    if status in (429, 503):
        raise Throttled("Server is busy (HTTP " + str(status) + ").")
    if status >= 400:
        raise DownloadError("File server error (HTTP " + str(status) + ").")


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------

async def probe(item):
    """Read size and Range support. HEAD first, then GET with Range bytes=0-0."""
    result = {"size": int(item.get("size") or 0), "ranges": False, "content_type": ""}
    async with _session(1) as session:
        try:
            async with session.head(item["url"], headers=_headers(item), allow_redirects=True) as resp:
                if resp.status < 400:
                    length = resp.headers.get("Content-Length", "")
                    if length.isdigit() and int(length) > 0:
                        result["size"] = int(length)
                    result["content_type"] = resp.headers.get("Content-Type", "")
        except (aiohttp.ClientError, asyncio.TimeoutError):
            pass

        # Range support is only trusted after a real 206 answer.
        try:
            async with session.get(
                item["url"], headers=_headers(item, {"Range": "bytes=0-0"}), allow_redirects=True
            ) as resp:
                _check_status(resp.status)
                if resp.status == 206:
                    match = _CONTENT_RANGE.search(resp.headers.get("Content-Range", ""))
                    if match and match.group(3) != "*":
                        result["size"] = int(match.group(3))
                    result["ranges"] = True
                else:
                    length = resp.headers.get("Content-Length", "")
                    if length.isdigit() and int(length) > 0:
                        result["size"] = int(length)
                if not result["content_type"]:
                    result["content_type"] = resp.headers.get("Content-Type", "")
        except (LinkExpired, Throttled):
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if not result["size"]:
                raise DownloadError("Could not reach the file server: " + type(exc).__name__)
    return result


# ---------------------------------------------------------------------------
# Shared state
# ---------------------------------------------------------------------------

class _State:
    def __init__(self, item, total, cancel, refresh, progress, connections):
        self.item = item
        self.total = total
        self.done = 0
        self.cancel = cancel or asyncio.Event()
        self.refresh = refresh
        self.progress = progress
        self.allowed = max(1, connections)
        self.lock = asyncio.Lock()
        self.url_gen = 0
        self.failed = []

    async def renew(self, seen_gen):
        """Refresh the url once, even if many workers ask at the same time."""
        async with self.lock:
            if self.url_gen != seen_gen:
                return True
            if self.refresh is None:
                return False
            try:
                fresh = await self.refresh(self.item)
            except Exception as exc:
                log.warning("Refresh failed: %s", type(exc).__name__)
                return False
            if not fresh or not fresh.get("url"):
                return False
            self.item = fresh
            self.url_gen += 1
            return True

    def lower_connections(self):
        if self.allowed > 1:
            self.allowed = max(1, self.allowed // 2)
            log.info("Server is busy, connections lowered to %s", self.allowed)


async def _progress_loop(state):
    if state.progress is None:
        return
    try:
        while True:
            await asyncio.sleep(toolkits.PROGRESS_INTERVAL)
            try:
                await state.progress(state.done, state.total)
            except Exception:
                pass
    except asyncio.CancelledError:
        pass


# ---------------------------------------------------------------------------
# One ranged chunk
# ---------------------------------------------------------------------------

async def _fetch_chunk(session, state, fh, c_start, c_end, offset):
    """Download remote bytes c_start..c_end into fh at offset."""
    gen = state.url_gen
    want = c_end - c_start + 1
    headers = _headers(state.item, {"Range": "bytes={}-{}".format(c_start, c_end)})
    written = 0
    try:
        async with session.get(state.item["url"], headers=headers, allow_redirects=True) as resp:
            _check_status(resp.status)
            if resp.status != 206:
                raise DownloadError("Server ignored the byte range (HTTP " + str(resp.status) + ").")
            await fh.seek(offset)
            async for piece in resp.content.iter_chunked(READ_SIZE):
                if state.cancel.is_set():
                    raise Cancelled()
                need = want - written
                if len(piece) > need:
                    piece = piece[:need]
                await fh.write(piece)
                written += len(piece)
                state.done += len(piece)
                if written >= want:
                    break
    except LinkExpired:
        state.done -= written
        if not await state.renew(gen):
            raise
        raise _Retry()
    except BaseException:
        state.done -= written
        raise
    if written != want:
        state.done -= written
        raise DownloadError("Chunk is incomplete.")


async def _chunk_with_retry(session, state, fh, chunk):
    c_start, c_end, offset = chunk
    attempt = 0
    while True:
        if state.cancel.is_set():
            raise Cancelled()
        try:
            await _fetch_chunk(session, state, fh, c_start, c_end, offset)
            return True
        except Cancelled:
            raise
        except _Retry:
            continue
        except Throttled:
            state.lower_connections()
            attempt += 1
        except LinkExpired:
            raise
        except (DownloadError, aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            log.info("Chunk %s retry %s: %s", c_start, attempt + 1, type(exc).__name__)
            attempt += 1
        if attempt >= MAX_RETRY:
            return False
        await asyncio.sleep(RETRY_BASE_DELAY * attempt)


# ---------------------------------------------------------------------------
# Segmented download (server supports Range)
# ---------------------------------------------------------------------------

async def _worker(index, session, state, queue, path):
    async with aiofiles.open(path, "r+b") as fh:
        while not state.cancel.is_set():
            if index >= state.allowed:
                return
            try:
                chunk = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            ok = await _chunk_with_retry(session, state, fh, chunk)
            if not ok:
                state.failed.append(chunk)


async def _segmented(state, path, start, end, connections):
    length = end - start + 1
    queue = asyncio.Queue()
    pos = start
    while pos <= end:
        c_end = min(pos + CHUNK_SIZE - 1, end)
        queue.put_nowait((pos, c_end, pos - start))
        pos = c_end + 1

    async with _session(connections) as session:
        workers = [
            asyncio.create_task(_worker(i, session, state, queue, path))
            for i in range(connections)
        ]
        try:
            results = await asyncio.gather(*workers, return_exceptions=True)
        except asyncio.CancelledError:
            for task in workers:
                task.cancel()
            raise
        for res in results:
            if isinstance(res, (Cancelled, LinkExpired)):
                raise res
            if isinstance(res, BaseException):
                raise DownloadError("Download worker failed: " + type(res).__name__)

        # Chunks left in the queue when connections were lowered.
        while not queue.empty():
            state.failed.append(queue.get_nowait())

        # One more slow pass for bad chunks.
        if state.failed:
            bad = list(state.failed)
            state.failed = []
            async with aiofiles.open(path, "r+b") as fh:
                for chunk in bad:
                    if not await _chunk_with_retry(session, state, fh, chunk):
                        raise DownloadError("Some parts of the file could not be downloaded.")

    if os.path.getsize(path) != length:
        raise DownloadError("Downloaded size does not match.")


# ---------------------------------------------------------------------------
# Single stream download
# ---------------------------------------------------------------------------

async def _single(state, path, start, end, ranges):
    length = end - start + 1
    attempt = 0
    while True:
        if state.cancel.is_set():
            raise Cancelled()
        gen = state.url_gen
        state.done = 0
        extra = {"Range": "bytes={}-{}".format(start, end)} if ranges else None
        try:
            async with _session(1) as session:
                async with session.get(
                    state.item["url"], headers=_headers(state.item, extra), allow_redirects=True
                ) as resp:
                    _check_status(resp.status)
                    if ranges and resp.status != 206:
                        raise DownloadError("Server ignored the byte range.")
                    async with aiofiles.open(path, "wb") as fh:
                        async for piece in resp.content.iter_chunked(READ_SIZE):
                            if state.cancel.is_set():
                                raise Cancelled()
                            need = length - state.done
                            if len(piece) > need:
                                piece = piece[:need]
                            await fh.write(piece)
                            state.done += len(piece)
                            if state.done >= length:
                                break
            if os.path.getsize(path) == length:
                return
            raise DownloadError("Downloaded size does not match.")
        except Cancelled:
            raise
        except LinkExpired:
            if not await state.renew(gen):
                raise
            continue
        except (Throttled, DownloadError, aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            attempt += 1
            log.info("Stream retry %s: %s", attempt, type(exc).__name__)
            if attempt >= MAX_RETRY:
                raise DownloadError("Download failed after " + str(MAX_RETRY) + " tries.")
            await asyncio.sleep(RETRY_BASE_DELAY * attempt)


# ---------------------------------------------------------------------------
# Public entry
# ---------------------------------------------------------------------------

async def download(item, path, start, end, connections=8, ranges=False,
                   progress=None, cancel=None, refresh=None):
    """
    Download remote bytes start..end (inclusive) into path.
    Without Range support only the whole file can be fetched (start must be 0).
    """
    if end < start:
        raise DownloadError("Nothing to download.")
    length = end - start + 1
    if not ranges and start != 0:
        raise DownloadError("Server does not support byte ranges.")
    if not toolkits.disk_fits(length):
        raise DownloadError(
            "Not enough free disk space. Need " + toolkits.human_size(length)
            + ", free " + toolkits.human_size(toolkits.free_disk()) + "."
        )

    connections = max(1, int(connections))
    state = _State(item, length, cancel, refresh, progress, connections)
    ticker = asyncio.create_task(_progress_loop(state))
    ok = False
    try:
        if ranges and connections > 1 and length > SEGMENT_MIN:
            with open(path, "wb") as fh:
                fh.truncate(length)
            await _segmented(state, path, start, end, connections)
        else:
            await _single(state, path, start, end, ranges)
        ok = True
        if progress is not None:
            try:
                await progress(length, length)
            except Exception:
                pass
        return state.item
    except Cancelled:
        raise
    except LinkExpired:
        raise
    finally:
        ticker.cancel()
        if not ok:
            toolkits.remove_file(path)


async def cut_part(src, dst, start, end, cancel=None):
    """Copy local bytes start..end of src into dst."""
    remaining = end - start + 1
    ok = False
    try:
        async with aiofiles.open(src, "rb") as fin, aiofiles.open(dst, "wb") as fout:
            await fin.seek(start)
            while remaining > 0:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                data = await fin.read(min(COPY_SIZE, remaining))
                if not data:
                    break
                await fout.write(data)
                remaining -= len(data)
        if remaining != 0:
            raise DownloadError("Could not cut the file part.")
        ok = True
        return dst
    finally:
        if not ok:
            toolkits.remove_file(dst)
