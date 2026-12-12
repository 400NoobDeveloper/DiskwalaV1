"""
handlers/resolver.py

Turns a Terabox link, a Diskwala link or a direct file link into a list of file items.

Item format (dict):
  name     - clean file name
  size     - size in bytes (0 if unknown)
  url      - direct download url
  headers  - headers the downloader must send
  media    - "video", "audio", "image" or "document"
  folder   - relative folder path inside a shared folder ("" for root)
  source   - "terabox", "diskwala" or "direct"
  ref      - data needed by refresh_url() to get a fresh url

Diskwala links:
  Need an authorised resolver API. Set the environment variable
    DISKWALA_DOWNLOAD_API_URL  ->  https://your-api.example.com/diskwala/resolve
  (value only, no quotes, no "KEY=" prefix) and set the Diskwala API key from /bsetting.

  The API receives:  {"url": "<share link>", "file_id": "<id>"}
  and must return JSON with a direct temporary file URL, for example:
    {
      "name": "video.mp4",
      "size": 524288000,
      "download_url": "https://cdn.example.com/temp/video.mp4",
      "headers": {"Referer": "https://diskwala.com/"}
    }

  Transient failures (HTTP 502, 503, 504) are retried, because a cold-starting
  Render service answers 503 while its container boots.

Direct links:
  Any public http or https link that points straight to a file.
  Private and internal addresses are blocked.

Public functions:
  is_supported(text)               -> (source or None, url or None)
  source_of(url)                   -> "terabox" | "diskwala" | "direct" | None
  resolve(url)                     -> list of items
  refresh_url(item)                -> item with a fresh url, or None
  parse_cookie_text(text)          -> cookie header string or None
  check_terabox_cookie(text)       -> (ok, message)
  check_diskwala_key(api_key)      -> (ok, message)
  diskwala_api_status()            -> (ok, message)
"""

import asyncio
import ipaddress
import logging
import os
import re
import socket
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import aiohttp

from core import dbmain
from handlers import toolkits

log = logging.getLogger("resolver")

# ===========================================================================
# DOMAIN LISTS
# ===========================================================================

TERABOX_DOMAINS = (
    "terabox.com",
    "teraboxapp.com",
    "1024terabox.com",
    "1024tera.com",
    "terabox.app",
    "nephobox.com",
    "teraboxlink.com",
    "terasharelink.com",
    "freeterabox.com",
    "4funbox.com",
    "mirrobox.com",
    "momerybox.com",
    "tibibox.com",
)

DISKWALA_DOMAINS = (
    "diskwala.com",
)

# ===========================================================================
# GENERAL CONSTANTS
# ===========================================================================

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

TIMEOUT = aiohttp.ClientTimeout(total=60, connect=20)

_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+", re.I)

# ===========================================================================
# DISKWALA CONSTANTS
# ===========================================================================

DISKWALA_API_ENV = "DISKWALA_DOWNLOAD_API_URL"
DISKWALA_ID_REGEX = r"/app/([A-Za-z0-9_-]+)"

# Placeholder values from examples. They never work, so we reject them early.
DISKWALA_PLACEHOLDER_HOSTS = (
    "example.com",
    "your-api.example.com",
    "your-authorised-api.example.com",
    "api.yourdomain.com",
    "yourdomain.com",
)

# Statuses that mean "the API is there but not ready", so they are worth retrying.
RETRYABLE_STATUS = (502, 503, 504)
API_RETRY_ATTEMPTS = 3
API_RETRY_DELAY = 4          # seconds, grows with each attempt

DISKWALA_DOWNLOAD_URL_KEYS = (
    "download_url", "downloadUrl", "direct_url", "directUrl",
    "direct_link", "directLink", "file_url", "fileUrl",
    "dlink", "url", "link",
)

DISKWALA_NAME_KEYS = (
    "name", "file_name", "filename", "server_filename", "serverFilename", "title",
)

DISKWALA_SIZE_KEYS = (
    "size", "file_size", "fileSize", "bytes", "length",
)

# Only these headers from the API reply are forwarded to the file host.
# The Diskwala API key itself is never forwarded.
DISKWALA_FORWARD_HEADERS = {"user-agent", "referer", "origin", "cookie", "accept"}

# ===========================================================================
# DIRECT LINK CONSTANTS
# ===========================================================================

DIRECT_MAX_REDIRECTS = 5

# ===========================================================================
# TERABOX CONSTANTS
# ===========================================================================

TERABOX_HOST = "https://www.terabox.com"
TERABOX_LIST_PATH = "/share/list"
TERABOX_QUOTA_PATH = "/api/quota"
TERABOX_APP_ID = "250528"
TERABOX_PAGE_SIZE = 100
TERABOX_MAX_PAGES = 50
TERABOX_MAX_DEPTH = 10

_JS_TOKEN = re.compile(r'fn%28%22([0-9A-Fa-f]+)%22%29')
_JS_TOKEN_PLAIN = re.compile(r'fn\("([0-9A-Fa-f]+)"\)')

# ===========================================================================
# Errors
# ===========================================================================

class ResolveError(Exception):
    """Message is safe to show to the user."""


class CookieExpired(ResolveError):
    """Terabox cookie is missing or expired. Admin must set a new one."""


class DiskwalaKeyMissing(ResolveError):
    """Diskwala API key is missing."""


class DiskwalaApiMissing(ResolveError):
    """Diskwala resolver API URL is missing or invalid."""


class _RetryableStatus(Exception):
    """Internal: the API returned a transient status, retry after a pause."""

    def __init__(self, status):
        super().__init__("HTTP " + str(status))
        self.status = status


# ===========================================================================
# Small helpers
# ===========================================================================

_BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]+')

_VIDEO_EXT = (".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".ts",
              ".flv", ".3gp", ".mpg", ".mpeg", ".wmv")
_AUDIO_EXT = (".mp3", ".m4a", ".flac", ".wav", ".ogg", ".opus", ".aac", ".wma")
_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")


def _clean_name(name):
    name = unquote(str(name or "")).strip()
    name = _BAD_NAME_CHARS.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "file"
    if len(name) > 180:
        head, dot, tail = name.rpartition(".")
        if dot and head and len(tail) <= 10:
            name = head[: 180 - len(tail) - 1] + "." + tail
        else:
            name = name[:180]
    return name


def _media_type(name, content_type=""):
    lower = (name or "").lower()
    ctype = (content_type or "").lower()
    if lower.endswith(_VIDEO_EXT) or ctype.startswith("video/"):
        return "video"
    if lower.endswith(_AUDIO_EXT) or ctype.startswith("audio/"):
        return "audio"
    if lower.endswith(_IMAGE_EXT) or ctype.startswith("image/"):
        return "image"
    return "document"


def _item(name, size, url, headers, source, folder, ref, content_type=""):
    name = _clean_name(name)

    try:
        size = int(size or 0)
    except (TypeError, ValueError):
        size = 0

    return {
        "name": name,
        "size": max(size, 0),
        "url": url,
        "headers": dict(headers or {"User-Agent": USER_AGENT}),
        "media": _media_type(name, content_type),
        "folder": folder or "",
        "source": source,
        "ref": dict(ref or {}),
    }


# ===========================================================================
# Link detection
# ===========================================================================

def _host_matches(host, domains):
    host = (host or "").lower().split(":")[0]
    for domain in domains:
        if host == domain or host.endswith("." + domain):
            return True
    return False


def source_of(url):
    try:
        parsed = urlparse(url)
    except Exception:
        return None

    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None

    if _host_matches(parsed.hostname, TERABOX_DOMAINS):
        return "terabox"

    if _host_matches(parsed.hostname, DISKWALA_DOMAINS):
        return "diskwala"

    return "direct"


def is_supported(text):
    """Find the first link in text. Returns (source, url); source is None if no link."""
    match = _URL_IN_TEXT.search(text or "")

    if not match:
        return None, None

    url = match.group(0).rstrip(").,]")
    return source_of(url), url


# ===========================================================================
# Public host safety check
# ===========================================================================

def _ip_is_public(ip_text):
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return False

    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def _ensure_public_url(url):
    parsed = urlparse(url)

    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ResolveError("This link is not a valid http or https URL.")

    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parsed.hostname, None, proto=socket.IPPROTO_TCP
        )
    except Exception:
        raise ResolveError("Could not look up the host of this link.")

    addresses = {info[4][0] for info in infos}

    if not addresses:
        raise ResolveError("Could not look up the host of this link.")

    for address in addresses:
        if not _ip_is_public(address):
            raise ResolveError("This link points to a private address and was blocked.")


# ===========================================================================
# Terabox
# ===========================================================================

def parse_cookie_text(text):
    """
    Accepts:
      a) plain ndus value
      b) "ndus=VALUE" or a full cookie header "a=b; ndus=VALUE"
      c) cookies.txt in Netscape format

    Returns a cookie header string containing ndus, or None.
    """
    text = (text or "").strip()

    if not text:
        return None

    cookies = {}

    for line in text.splitlines():
        line = line.strip()

        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue

        parts = line.split("\t")

        if len(parts) >= 7:
            domain = parts[0].replace("#HttpOnly_", "").lstrip(".").lower()

            if _host_matches(domain, TERABOX_DOMAINS):
                cookies[parts[5].strip()] = parts[6].strip()

    if not cookies and "=" in text:
        for pair in re
