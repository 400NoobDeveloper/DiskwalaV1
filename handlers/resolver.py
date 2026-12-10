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

Diskwala links are resolved in two steps:

  1) Manual own-file map (for your own uploaded or test files).
     Set DISKWALA_OWN_FILES_JSON to a JSON object keyed by the /app/<id> value:

       {"ABC123": {"name": "my-video.mp4",
                   "size": 104857600,
                   "url": "https://your-domain.com/my-video.mp4",
                   "headers": {"Referer": "https://diskwala.com/"}}}

     A plain string value also works: {"ABC123": "https://your-domain.com/my-video.mp4"}

  2) Authorised resolver API (only if you have one).
     Set DISKWALA_DOWNLOAD_API_URL to a full https:// URL and the Diskwala API key
     from /bsetting. The API receives {"url": ..., "file_id": ...} and must return
     JSON containing a direct temporary file URL.

  Only use URLs you are allowed to download. This file does not bypass any
  access control: it needs a real URL you supply or an API that returns one.

Direct links:
  Any public http or https link that points straight to a file.
  Private and internal addresses are blocked.

Public functions:
  is_supported(text)          -> (source or None, url or None)
  source_of(url)              -> "terabox" | "diskwala" | "direct" | None
  resolve(url)                -> list of items
  refresh_url(item)           -> item with a fresh url, or None
  parse_cookie_text(text)     -> cookie header string or None
  check_terabox_cookie(text)  -> (ok, message)
  check_diskwala_key(api_key) -> (ok, message)
  diskwala_api_status()       -> (ok, message)
  diskwala_own_files_status() -> (ok, message)
"""

import asyncio
import ipaddress
import json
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
DISKWALA_OWN_FILES_ENV = "DISKWALA_OWN_FILES_JSON"
DISKWALA_ID_REGEX = r"/app/([A-Za-z0-9_-]+)"

# Example hosts from documentation. They never work, so reject them early.
DISKWALA_PLACEHOLDER_HOSTS = (
    "example.com",
    "your-api.example.com",
    "your-authorised-api.example.com",
    "api.yourdomain.com",
    "yourdomain.com",
    "your-domain.com",
    "your-own-api.com",
)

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

# Only these headers are ever forwarded to the file host.
# The Diskwala API key is never forwarded.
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
    """Terabox cookie is missing or expired."""


class DiskwalaKeyMissing(ResolveError):
    """Diskwala API key is missing."""


class DiskwalaApiMissing(ResolveError):
    """Diskwala resolver API URL is missing or invalid."""


# ===========================================================================
# Name and media helpers (use toolkits when present, fall back when not)
# ===========================================================================

_BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]+')

_VIDEO_EXT = (".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".ts",
              ".flv", ".3gp", ".mpg", ".mpeg", ".wmv")
_AUDIO_EXT = (".mp3", ".m4a", ".flac", ".wav", ".ogg", ".opus", ".aac", ".wma")
_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")


def _clean_name(name):
    helper = getattr(toolkits, "clean_filename", None)
    if callable(helper):
        try:
            return helper(name)
        except Exception:
            pass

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
    helper = getattr(toolkits, "media_type", None)
    if callable(helper):
        try:
            return helper(name, content_type)
        except TypeError:
            try:
                return helper(name)
            except Exception:
                pass
        except Exception:
            pass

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
    """Find the first link in text. Returns (source, url); source is None if not supported."""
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
        raise ResolveError(
            "Could not find the host of this link (" + parsed.hostname + ")."
        )

    addresses = {info[4][0] for info in infos}

    if not addresses:
        raise ResolveError("Could not find the host of this link.")

    for address in addresses:
        if not _ip_is_public(address):
            raise ResolveError("This link points to a private address and was blocked.")


# ===========================================================================
# Terabox
# ===========================================================================

def parse_cookie_text(text):
    """
    Accepts a plain ndus value, a cookie header, or a Netscape cookies.txt file.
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
        for pair in re.split(r"[;\n]", text):
            if "=" in pair:
                key, _, value = pair.partition("=")
                key, value = key.strip(), value.strip()

                if key and value:
                    cookies[key] = value

    if not cookies and re.fullmatch(r"[A-Za-z0-9_\-]{20,}", text):
        cookies["ndus"] = text

    if not cookies.get("ndus"):
        return None

    return "; ".join(k + "=" + v for k, v in cookies.items())


def _tb_headers(cookie):
    return {
        "User-Agent": USER_AGENT,
        "Cookie": cookie,
        "Referer": TERABOX_HOST + "/",
    }


async def _get_cookie():
    raw = await dbmain.get_bot_setting("terabox_cookie")
    cookie = parse_cookie_text(raw) if raw else None

    if not cookie:
        raise CookieExpired(
            "Terabox cookie is not set. Ask the admin to set it from /bsetting."
        )

    return cookie


def _short_url(final_url):
    parsed = urlparse(final_url)
    qs = parse_qs(parsed.query)

    if qs.get("surl"):
        return qs["surl"][0]

    match = re.search(r"/s/1?([A-Za-z0-9_\-]+)", parsed.path)

    if match:
        return match.group(1)

    return None


async def _tb_open_share(session, url, cookie):
    try:
        async with session.get(url, headers=_tb_headers(cookie), allow_redirects=True) as resp:
            final_url = str(resp.url)
            html = await resp.text(errors="ignore")
    except aiohttp.InvalidURL:
        raise ResolveError("This Terabox link is not a valid URL.")
    except Exception as exc:
        raise ResolveError("Could not open Terabox (" + type(exc).__name__ + ").")

    surl = _short_url(final_url) or _short_url(url)

    if not surl:
        raise ResolveError("This Terabox link is not valid.")

    match = _JS_TOKEN.search(html) or _JS_TOKEN_PLAIN.search(html)

    if not match:
        raise CookieExpired("Terabox did not return a token. The cookie may be expired.")

    return surl, match.group(1)


async def _tb_list(session, cookie, surl, token, folder_path):
    entries = []

    for page in range(1, TERABOX_MAX_PAGES + 1):
        params = {
            "app_id": TERABOX_APP_ID,
            "web": "1",
            "channel": "dubox",
            "clienttype": "0",
            "jsToken": token,
            "page": str(page),
            "num": str(TERABOX_PAGE_SIZE),
            "by": "name",
            "order": "asc",
            "shorturl": surl,
        }

        if folder_path:
            params["dir"] = folder_path
        else:
            params["root"] = "1"

        async with session.get(
            TERABOX_HOST + TERABOX_LIST_PATH,
            params=params,
            headers=_tb_headers(cookie),
        ) as resp:
            try:
                data = await resp.json(content_type=None)
            except Exception:
                raise ResolveError("Terabox gave an unreadable answer. Try again later.")

        if not isinstance(data, dict):
            raise ResolveError("Terabox gave an unexpected answer. Try again later.")

        errno = data.get("errno", -1)

        if errno in (-6, 4000020, 400210):
            raise CookieExpired("Terabox cookie expired. Ask the admin to set a new one.")

        if errno != 0:
            raise ResolveError("Terabox could not open this link (code " + str(errno) + ").")

        batch = data.get("list") or []
        entries.extend(batch)

        if len(batch) < TERABOX_PAGE_SIZE:
            break

    return entries


async def _tb_walk(session, cookie, surl, token, folder_path, rel, depth, out):
    if depth > TERABOX_MAX_DEPTH:
        return

    for entry in await _tb_list(session, cookie, surl, token, folder_path):
        if not isinstance(entry, dict):
            continue

        name = entry.get("server_filename") or "file"

        if str(entry.get("isdir")) == "1":
            sub_path = entry.get("path")

            if not sub_path:
                continue

            sub_rel = (rel + "/" + name) if rel else name
            await _tb_walk(session, cookie, surl, token, sub_path, sub_rel, depth + 1, out)
            continue

        dlink = entry.get("dlink")

        if not dlink:
            continue

        out.append(
            _item(
                name=name,
                size=entry.get("size"),
                url=dlink,
                headers=_tb_headers(cookie),
                source="terabox",
                folder=rel,
                ref={
                    "share": "",
                    "fs_id": str(entry.get("fs_id")),
                    "parent": folder_path or "",
                },
            )
        )


async def _resolve_terabox(url):
    cookie = await _get_cookie()
    out = []

    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        surl, token = await _tb_open_share(session, url, cookie)
        await _tb_walk(session, cookie, surl, token, "", "", 0, out)

    for item in out:
        item["ref"]["share"] = url

    if not out:
        raise ResolveError("No downloadable files were found in this Terabox link.")

    return out


async def _refresh_terabox(item):
    ref = item.get("ref") or {}
    share = ref.get("share")

    if not share:
        return None

    try:
        cookie = await _get_cookie()

        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            surl, token = await _tb_open_share(session, share, cookie)
            entries = await _tb_list(session, cookie, surl, token, ref.get("parent") or "")
    except Exception as exc:
        log.warning("Terabox refresh failed: %s", type(exc).__name__)
        return None

    for entry in entries:
        if str(entry.get("fs_id")) == ref.get("fs_id") and entry.get("dlink"):
            fresh = dict(item)
            fresh["url"] = entry["dlink"]
            fresh["headers"] = _tb_headers(cookie)
            return fresh

    return None


async def check_terabox_cookie(cookie_text):
    """Live check. Returns (ok, message). Never logs the cookie."""
    cookie = parse_cookie_text(cookie_text)

    if not cookie:
        return False, "No ndus value found. Send the ndus value or a cookies.txt file."

    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            async with session.get(
                TERABOX_HOST + TERABOX_QUOTA_PATH,
                params={"checkexpire": "1", "checkfree": "1"},
                headers=_tb_headers(cookie),
            ) as resp:
                data = await resp.json(content_type=None)
    except Exception as exc:
        return False, "Could not reach Terabox (" + type(exc).__name__ + ")."

    if isinstance(data, dict) and data.get("errno") == 0:
        return True, "Cookie is valid."

    return False, "Cookie is invalid or expired."


# ===========================================================================
# Diskwala: manual own-file map
# ===========================================================================

def _diskwala_own_files_map():
    """Read DISKWALA_OWN_FILES_JSON. Returns a dict keyed by file id (may be empty)."""
    raw = os.getenv(DISKWALA_OWN_FILES_ENV, "").strip()

    if not raw:
        return {}

    # Allow an accidental "KEY=..." prefix and wrapping quotes
    prefix = DISKWALA_OWN_FILES_ENV + "="
    if raw.upper().startswith(prefix):
        raw = raw[len(prefix):].strip()

    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()

    try:
        data = json.loads(raw)
    except Exception as exc:
        log.warning("%s is not valid JSON (%s)", DISKWALA_OWN_FILES_ENV, type(exc).__name__)
        return {}

    if not isinstance(data, dict):
        log.warning("%s must be a JSON object", DISKWALA_OWN_FILES_ENV)
        return {}

    return data


def diskwala_own_files_status():
    """For /bsetting or startup logs. Returns (ok, message)."""
    raw = os.getenv(DISKWALA_OWN_FILES_ENV, "").strip()

    if not raw:
        return False, "No manual Diskwala files are set."

    mapping = _diskwala_own_files_map()

    if not mapping:
        return False, DISKWALA_OWN_FILES_ENV + " is set but could not be read as JSON."

    return True, str(len(mapping)) + " manual Diskwala file(s) set."


def _safe_headers(raw_headers):
    """Keep only headers we are willing to send to a file host."""
    headers = {}

    if isinstance(raw_headers, dict):
        for key, value in raw_headers.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue

            if key.lower() in DISKWALA_FORWARD_HEADERS and value.strip():
                headers[key] = value.strip()

    if not headers:
        headers = {
            "User-Agent": USER_AGENT,
            "Referer": "https://diskwala.com/",
        }

    return headers


async def _resolve_diskwala_own_file(url):
    """
    Resolve a Diskwala link from the manual map.
    Returns a list of items, or None when this file id is not in the map.
    """
    file_id = _diskwala_file_id(url)

    if not file_id:
        raise ResolveError("This is not a valid Diskwala link.")

    mapping = _diskwala_own_files_map()

    if not mapping:
        return None

    record = mapping.get(file_id)

    # Allow keying by the whole share link too
    if record is None:
        record = mapping.get(url)

    if record is None:
        return None

    if isinstance(record, str):
        record = {"url": record}

    if not isinstance(record, dict):
        raise ResolveError("The manual Diskwala entry for this file is not valid.")

    download_url = str(record.get("url") or record.get("download_url") or "").strip()

    if not download_url.lower().startswith(("http://", "https://")):
        raise ResolveError(
            "The manual Diskwala entry for this file has no valid https:// URL."
        )

    await _ensure_public_url(download_url)

    name = str(record.get("name") or "").strip() or ("diskwala_" + file_id + ".mp4")

    try:
        size = int(record.get("size") or 0)
    except (TypeError, ValueError):
        size = 0

    log.info("Diskwala: using manual file entry for id=%s", file_id)

    return [
        _item(
            name=name,
            size=size,
            url=download_url,
            headers=_safe_headers(record.get("headers")),
            source="diskwala",
            folder="",
            ref={"share": url, "file_id": file_id, "manual": True},
        )
    ]


# ===========================================================================
# Diskwala: API URL validation
# ===========================================================================

def _clean_env_value(value, env_name):
    """Remove spaces, wrapping quotes and an accidental 'KEY=' prefix."""
    value = (value or "").strip()

    prefix = env_name + "="
    if value.upper().startswith(prefix):
        value = value[len(prefix):].strip()

    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()

    return value


def _diskwala_api_url():
    """Read and validate DISKWALA_DOWNLOAD_API_URL. Raises DiskwalaApiMissing."""
    value = _clean_env_value(os.getenv(DISKWALA_API_ENV, ""), DISKWALA_API_ENV)

    if not value:
        raise DiskwalaApiMissing(
            "This Diskwala file is not in the manual list, and no Diskwala resolver "
            "API is set. Add the file to " + DISKWALA_OWN_FILES_ENV + ", or set "
            + DISKWALA_API_ENV + " to an authorised API URL."
        )

    if "://" not in value:
        value = "https://" + value

    if any(ch.isspace() for ch in value):
        raise DiskwalaApiMissing(DISKWALA_API_ENV + " contains spaces. Use one plain URL.")

    try:
        parsed = urlparse(value)
    except Exception:
        raise DiskwalaApiMissing(DISKWALA_API_ENV + " is not a valid URL.")

    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise DiskwalaApiMissing(
            DISKWALA_API_ENV + " is invalid. Use a full URL starting with https://"
        )

    host = parsed.hostname.lower()

    if any(host == h or host.endswith("." + h) for h in DISKWALA_PLACEHOLDER_HOSTS):
        raise DiskwalaApiMissing(
            DISKWALA_API_ENV + " still points at the example host (" + host + "). "
            "Replace it with a real API URL, or use " + DISKWALA_OWN_FILES_ENV + "."
        )

    return value


def diskwala_api_status():
    """For /bsetting or startup logs. Returns (ok, message). Shows no secrets."""
    try:
        url = _diskwala_api_url()
    except DiskwalaApiMissing as exc:
        return False, str(exc)

    return True, "Diskwala API URL is set (" + (urlparse(url).hostname or "") + ")."


# ===========================================================================
# Diskwala: resolver
# ===========================================================================

def _diskwala_file_id(url):
    parsed = urlparse(url)

    match = re.search(DISKWALA_ID_REGEX, parsed.path)

    if match:
        return match.group(1)

    query = parse_qs(parsed.query)

    for key in ("id", "fid", "file_id"):
        if query.get(key):
            return query[key][0]

    return None


async def _diskwala_api_key():
    key = await dbmain.get_bot_setting("diskwala_api")

    if not key or not str(key).strip():
        raise DiskwalaKeyMissing(
            "Diskwala downloads are not enabled. Ask the admin to set the "
            "Diskwala API key from /bsetting."
        )

    return str(key).strip()


def _walk_json(data):
    stack = [data]

    while stack:
        node = stack.pop()

        if isinstance(node, dict):
            yield node
            stack.extend(node.values())

        elif isinstance(node, list):
            stack.extend(node)


def _find_download_url(data):
    for node in _walk_json(data):
        for key in DISKWALA_DOWNLOAD_URL_KEYS:
            value = node.get(key)

            if isinstance(value, str) and value.strip().lower().startswith(("http://", "https://")):
                return value.strip()

    return None


def _find_first_string(data, keys):
    for node in _walk_json(data):
        for key in keys:
            value = node.get(key)

            if isinstance(value, str) and value.strip():
                return value.strip()

    return None


def _find_first_int(data, keys):
    for node in _walk_json(data):
        for key in keys:
            value = node.get(key)

            try:
                value = int(value)
            except (TypeError, ValueError):
                continue

            if value > 0:
                return value

    return 0


def _find_download_headers(data):
    for node in _walk_json(data):
        for key in ("headers", "download_headers", "downloadHeaders"):
            value = node.get(key)

            if isinstance(value, dict):
                headers = _safe_headers(value)

                if headers:
                    return headers

    return {}


async def _call_diskwala_download_api(share_url):
    api_url = _diskwala_api_url()
    file_id = _diskwala_file_id(share_url)

    if not file_id:
        raise ResolveError("This is not a valid Diskwala link.")

    api_key = await _diskwala_api_key()

    payload = {"url": share_url, "file_id": file_id}

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": "Bearer " + api_key,
        "X-API-Key": api_key,
    }

    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            async with session.post(
                api_url, json=payload, headers=headers, allow_redirects=True
            ) as resp:
                if resp.status in (401, 403):
                    raise ResolveError(
                        "The Diskwala API rejected the key. Ask the admin to update it "
                        "from /bsetting."
                    )

                if resp.status == 404:
                    raise ResolveError(
                        "The Diskwala API returned 404. The file was removed, or the "
                        "API path is wrong."
                    )

                if resp.status == 405:
                    raise ResolveError(
                        "The Diskwala API does not accept POST at this URL. Check the path."
                    )

                if resp.status >= 400:
                    raise ResolveError("The Diskwala API failed with HTTP " + str(resp.status) + ".")

                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    raise ResolveError(
                        "The Diskwala API did not return JSON. Check that "
                        + DISKWALA_API_ENV + " points to the API, not a web page."
                    )

    except ResolveError:
        raise

    except aiohttp.InvalidURL:
        raise DiskwalaApiMissing(
            DISKWALA_API_ENV + " is not a valid URL. Use a full https:// URL."
        )

    except aiohttp.ClientConnectorError:
        raise ResolveError(
            "Could not connect to the Diskwala API host. Check the URL and that the "
            "API is online. For your own test files use " + DISKWALA_OWN_FILES_ENV + "."
        )

    except asyncio.TimeoutError:
        raise ResolveError("The Diskwala API took too long to answer. Try again later.")

    except Exception as exc:
        raise ResolveError(
            "Could not reach the Diskwala API (" + type(exc).__name__ + "). Try again later."
        )

    if isinstance(data, dict) and data.get("error"):
        raise ResolveError("Diskwala API error: " + str(data.get("error"))[:200])

    return file_id, data


async def _resolve_diskwala(url):
    # 1) Manual own-file map first
    manual = await _resolve_diskwala_own_file(url)

    if manual:
        return manual

    # 2) Authorised resolver API
    file_id, data = await _call_diskwala_download_api(url)

    download_url = _find_download_url(data)

    if not download_url:
        raise ResolveError(
            "The Diskwala API did not return a downloadable file URL. If this is your "
            "own test video, add it to " + DISKWALA_OWN_FILES_ENV + "."
        )

    await _ensure_public_url(download_url)

    name = _find_first_string(data, DISKWALA_NAME_KEYS) or ("diskwala_" + file_id + ".mp4")
    size = _find_first_int(data, DISKWALA_SIZE_KEYS)
    headers = _find_download_headers(data) or _safe_headers(None)

    return [
        _item(
            name=name,
            size=size,
            url=download_url,
            headers=headers,
            source="diskwala",
            folder="",
            ref={"share": url, "file_id": file_id},
        )
    ]


async def _refresh_diskwala(item):
    ref = item.get("ref") or {}
    share = ref.get("share")

    if not share:
        return None

    try:
        fresh_items = await _resolve_diskwala(share)
    except Exception as exc:
        log.warning("Diskwala refresh failed: %s", type(exc).__name__)
        return None

    if not fresh_items:
        return None

    fresh = dict(item)
    fresh["url"] = fresh_items[0]["url"]
    fresh["headers"] = fresh_items[0].get("headers") or fresh.get("headers") or {}
    fresh["size"] = fresh_items[0].get("size") or fresh.get("size") or 0

    return fresh


async def check_diskwala_key(api_key):
    """Shape check only. Returns (ok, message)."""
    api_key = (api_key or "").strip()

    if len(api_key) < 8:
        return False, "This Diskwala API key is too short."

    if " " in api_key:
        return False, "The Diskwala API key must not contain spaces."

    ok, note = diskwala_api_status()

    if not ok:
        return True, "Diskwala API key saved. Note: " + note

    return True, "Diskwala API key saved."


# ===========================================================================
# Direct links
# ===========================================================================

def _filename_from_content_disposition(value):
    if not value:
        return None

    match = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", value, re.I)

    if match:
        return unquote(match.group(1).strip().strip('"'))

    match = re.search(r'filename\s*=\s*"?([^";]+)"?', value, re.I)

    if match:
        return match.group(1).strip()

    return None


def _filename_from_url(url):
    path = urlparse(url).path
    name = unquote(path.rsplit("/", 1)[-1] or "")
    return name or "file"


async def _follow_direct(url):
    """Follow redirects by hand so every hop is checked for private addresses."""
    current = url
    headers = {"User-Agent": USER_AGENT}

    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            for _ in range(DIRECT_MAX_REDIRECTS + 1):
                await _ensure_public_url(current)

                async with session.get(current, headers=headers, allow_redirects=False) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        location = resp.headers.get("Location")

                        if not location:
                            raise ResolveError("This link redirects without a target.")

                        current = urljoin(current, location)
                        continue

                    if resp.status >= 400:
                        raise ResolveError("This link returned HTTP " + str(resp.status) + ".")

                    content_type = resp.headers.get("Content-Type", "")

                    try:
                        size = int(resp.headers.get("Content-Length") or 0)
                    except (TypeError, ValueError):
                        size = 0

                    name = (
                        _filename_from_content_disposition(resp.headers.get("Content-Disposition"))
                        or _filename_from_url(str(resp.url))
                    )

                    return str(resp.url), headers, size, content_type, name

    except ResolveError:
        raise
    except aiohttp.InvalidURL:
        raise ResolveError("This link is not a valid URL.")
    except asyncio.TimeoutError:
        raise ResolveError("This link took too long to answer.")
    except Exception as exc:
        raise ResolveError("Could not open this link (" + type(exc).__name__ + ").")

    raise ResolveError("This link redirects too many times.")


async def _resolve_direct(url):
    final_url, headers, size, content_type, name = await _follow_direct(url)

    return [
        _item(
            name=name,
            size=size,
            url=final_url,
            headers=headers,
            source="direct",
            folder="",
            ref={"url": final_url},
            content_type=content_type,
        )
    ]


async def _refresh_direct(item):
    ref = item.get("ref") or {}
    url = ref.get("url") or item.get("url")

    if not url:
        return None

    try:
        items = await _resolve_direct(url)
    except Exception:
        return None

    if not items:
        return None

    fresh = dict(item)
    fresh["url"] = items[0]["url"]
    fresh["headers"] = items[0].get("headers") or fresh.get("headers") or {}
    fresh["size"] = items[0].get("size") or fresh.get("size") or 0

    return fresh


# ===========================================================================
# Public dispatch
# ===========================================================================

async def resolve(url):
    source = source_of(url)

    if source == "terabox":
        return await _resolve_terabox(url)

    if source == "diskwala":
        return await _resolve_diskwala(url)

    if source == "direct":
        return await _resolve_direct(url)

    raise ResolveError("This link is not supported.")


async def refresh_url(item):
    source = item.get("source")

    if source == "terabox":
        return await _refresh_terabox(item)

    if source == "diskwala":
        return await _refresh_diskwala(item)

    if source == "direct":
        return await _refresh_direct(item)

    return None
