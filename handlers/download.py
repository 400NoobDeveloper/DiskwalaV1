"""
handlers/download.py

FAST DOWNLOAD engine (pure Python, aiohttp).

Main functions:
  probe(item)                     -> dict(size, ranges, content_type)
  download(item, path, start, end, connections, progress, cancel, refresh)

"item" is a dict from handlers/resolver.py with at least:
  url, headers, name, size

"progress" is an async function progress(done, total), called at most every
5 seconds plus once at the end.
"cancel" is an asyncio.Event. When it is set, workers stop and the file is deleted.
"refresh" is an async function refresh(item) -> item with a fresh url.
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
SEGMENT_MIN = 5 * 1024 * 1024       # segmented only above about 5 MiB
MAX_RETRY = 5
SPEED_CONNECTIONS = {"normal": 1, "fast": 8, "max": 16}

TIMEOUT = aiohttp.ClientTimeout(total=None, connect=30, sock_read=60)


class DownloadError(Exception):
    pass


class Cancelled(Exception):
    pass


class LinkExpired(Exception):
    pass


def connections_for(mode):
    return SPEED_CONNECTIONS.get(mode, 8)


def _headers(item, extra=None):
    h = dict(item.get("headers") or {})
    h["Accept-Encoding"] = "identity"
    if extra:
        h.update(extra)
    return h


def _session(limit):
    connector = aiohttp.TCPConnector(limit=max(1, limit), limit_per_host=max(1, limit),
                                     force_close=False, enable_cleanup_closed=True)
