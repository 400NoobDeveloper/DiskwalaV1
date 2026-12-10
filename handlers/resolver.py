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
  Diskwala downloads need an authorised resolver API. Set:
    DISKWALA_DOWNLOAD_API_URL=https://your-api.example.com/diskwala/resolve
  and set the Diskwala API key from /bsetting.

  The authorised API must return JSON containing a direct temporary file URL, for example:
    {
      "name": "video.mp4",
      "size": 524288000,
      "download_url": "https://cdn.example.com/temp/video.mp4",
      "headers": {
        "Referer": "https://diskwala.com/",
        "User-Agent": "Mozilla/5.0"
      }
    }

Direct links:
  Any public http or https link that points straight to a file.
  Private and internal addresses are blocked.

Public functions:
  is_supported(text) -> (source or None, url or None)
  resolve(url)       -> list of items
  refresh_url(item)  -> item with a fresh url, or None
  check_terabox_cookie(cookie_text) -> (True or False, message)
  check_diskwala_key(api_key) -> (True or False, message)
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
)

DISKWALA_DOMAINS = (
    "diskwala.com",
)

# ===========================================================================
# DISKWALA CONSTANTS
# ===========================================================================

DISKWALA_ID_REGEX = r"/app/([A-Za-z0-9_-]+)"
DISKWALA_DOWNLOAD_API_URL = os.getenv("DISKWALA_DOWNLOAD_API_URL", "").strip()

DISKWALA_DOWNLOAD_URL_KEYS = (
    "download_url",
    "downloadUrl",
    "direct_url",
    "directUrl",
    "direct_link",
    "directLink",
    "file_url",
    "fileUrl",
    "dlink",
    "url",
    "link",
)

DISKWALA_NAME_KEYS = (
    "name",
    "file_name",
    "filename",
    "server_filename",
    "serverFilename",
    "title",
)

DISKWALA_SIZE_KEYS = (
    "size",
    "file_size",
    "fileSize",
    "bytes",
    "length",
)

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

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

_JS_TOKEN = re.compile(r'fn%28%22([0-9A-Fa-f]+)%22%29')
_JS_TOKEN_PLAIN = re.compile(r'fn\("([0-9A-Fa-f]+)"\)')
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+", re.I)

TIMEOUT = aiohttp.ClientTimeout(total=60, connect=20)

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
    """Diskwala authorised resolver API URL is missing."""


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
    parsed = urlparse(url)

    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None

    if _host_matches(parsed.hostname, TERABOX_DOMAINS):
        return "terabox"

    if _host_matches(parsed.hostname, DISKWALA_DOMAINS):
        return "diskwala"

    return "direct"


def is_supported(text):
    """Find the first link in text. Returns (source, url); source None if not supported."""
    match = _URL_IN_TEXT.search(text or "")

    if not match:
        return None, None

    url = match.group(0).rstrip(").,]")
    return source_of(url), url


def _item(name, size, url, headers, source, folder, ref, content_type=""):
    name = toolkits.clean_filename(name)

    try:
        size = int(size or 0)
    except (TypeError, ValueError):
        size = 0

    return {
        "name": name,
        "size": max(size, 0),
        "url": url,
        "headers": headers or {"User-Agent": USER_AGENT},
        "media": toolkits.media_type(name, content_type),
        "folder": folder or "",
        "source": source,
        "ref": ref or {},
    }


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
            parsed.hostname,
            None,
            proto=socket.IPPROTO_TCP,
        )
    except Exception:
        raise ResolveError("Could not check this link host.")

    addresses = {info[4][0] for info in infos}

    if not addresses:
        raise ResolveError("Could not check this link host.")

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
      b) text like "ndus=VALUE" or a full cookie header "a=b; ndus=VALUE"
      c) cookies.txt in Netscape format

    Returns a cookie header string with ndus and other terabox cookies, or None.
    """
    text = (text or "").strip()

    if not text:
        return None

    cookies = {}

    # Netscape format: domain, flag, path, secure, expiry, name, value
    for line in text.splitlines():
        line = line.strip()

        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue

        parts = line.split("\t")

        if len(parts) >= 7:
            domain = parts[0].replace("#HttpOnly_", "").lstrip(".").lower()

            if _host_matches(domain, TERABOX_DOMAINS):
                cookies[parts[5].strip()] = parts[6].strip()

    # Header or key=value form
    if not cookies and "=" in text:
        for pair in re.split(r"[;\n]", text):
            if "=" in pair:
                key, _, value = pair.partition("=")
                key, value = key.strip(), value.strip()

                if key and value:
                    cookies[key] = value

    # Plain ndus value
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
    cookie = await dbmain.get_bot_setting("terabox_cookie")

    if not cookie:
        raise CookieExpired("Terabox cookie is not set.")

    return cookie


def _short_url(final_url):
    """Get the share id (surl) from a share link."""
    parsed = urlparse(final_url)
    qs = parse_qs(parsed.query)

    if qs.get("surl"):
        return qs["surl"][0]

    match = re.search(r"/s/1?([A-Za-z0-9_\-]+)", parsed.path)

    if match:
        return match.group(1)

    return None


async def _tb_open_share(session, url, cookie):
    """Load the share page. Returns (surl, js_token)."""
    async with session.get(url, headers=_tb_headers(cookie), allow_redirects=True) as resp:
        final_url = str(resp.url)
        html = await resp.text(errors="ignore")

    surl = _short_url(final_url) or _short_url(url)

    if not surl:
        raise ResolveError("This Terabox link is not valid.")

    match = _JS_TOKEN.search(html) or _JS_TOKEN_PLAIN.search(html)

    if not match:
        raise CookieExpired("Terabox page did not return a token. Cookie may be expired.")

    return surl, match.group(1)


async def _tb_list(session, cookie, surl, token, folder_path):
    """List one folder level of a share. Returns raw entries."""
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

        errno = data.get("errno", -1)

        if errno in (-6, 4000020, 400210):
            raise CookieExpired("Terabox cookie expired.")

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
        name = entry.get("server_filename") or "file"

        if str(entry.get("isdir")) == "1":
            sub_rel = (rel + "/" + name) if rel else name
            await _tb_walk(
                session,
                cookie,
                surl,
                token,
                entry.get("path"),
                sub_rel,
                depth + 1,
                out,
            )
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
                    "share": entry.get("_share"),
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

    cookie = await _get_cookie()

    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        surl, token = await _tb_open_share(session, share, cookie)

        for entry in await _tb_list(session, cookie, surl, token, ref.get("parent") or ""):
            if str(entry.get("fs_id")) == ref.get("fs_id") and entry.get("dlink"):
                fresh = dict(item)
                fresh["url"] = entry["dlink"]
                fresh["headers"] = _tb_headers(cookie)
                return fresh

    return None


async def check_terabox_cookie(cookie_text):
    """Light validation. Returns (ok, message). Never logs the cookie."""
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
        return False, "Could not reach Terabox to check the cookie (" + type(exc).__name__ + ")."

    if data.get("errno") == 0:
        return True, "Cookie is valid."

    return False, "Cookie is invalid or expired."


# ===========================================================================
# Diskwala authorised download resolver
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

    if not key:
        raise DiskwalaKeyMissing(
            "Diskwala downloads are not enabled. Ask the admin to set the Diskwala API key from /bsetting."
        )

    return key.strip()


def _walk_json(data):
    stack = [data]

    while stack:
        node = stack.pop()

        if isinstance(node, dict):
            yield node
            stack.extend(node.values())

        elif isinstance(node, list):
            stack.extend(node)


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
    """
    Read optional headers returned by your authorised Diskwala resolver API.

    Only these headers are forwarded to the final download URL.
    This avoids leaking the Diskwala API key to random CDN URLs.
    """
    allowed = {
        "user-agent",
        "referer",
        "origin",
        "cookie",
        "accept",
    }

    for node in _walk_json(data):
        for key in ("headers", "download_headers", "downloadHeaders"):
            value = node.get(key)

            if not isinstance(value, dict):
                continue

            headers = {}

            for header_name, header_value in value.items():
                if not isinstance(header_name, str):
                    continue

                if header_name.lower() not in allowed:
                    continue

                if isinstance(header_value, str) and header_value.strip():
                    headers[header_name] = header_value.strip()

            if headers:
                return headers

    return {}


async def _call_diskwala_download_api(share_url):
    if not DISKWALA_DOWNLOAD_API_URL:
        raise DiskwalaApiMissing(
            "Diskwala download API URL is not configured. "
            "Set DISKWALA_DOWNLOAD_API_URL in your hosting environment."
        )

    file_id = _diskwala_file_id(share_url)

    if not file_id:
        raise ResolveError("This is not a valid Diskwala link.")

    api_key = await _diskwala_api_key()

    payload = {
        "url": share_url,
        "file_id": file_id,
    }

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": "Bearer " + api_key,
        "X-API-Key": api_key,
    }

    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        try:
            async with session.post(
                DISKWALA_DOWNLOAD_API_URL,
                json=payload,
                headers=headers,
                allow_redirects=True,
            ) as resp:
                if resp.status in (401, 403):
                    raise ResolveError(
                        "Diskwala API rejected the key. Ask the admin to update it from /bsetting."
                    )

                if resp.status == 404:
                    raise ResolveError("This Diskwala file was not found or was removed.")

                if resp.status >= 400:
                    raise ResolveError("Diskwala API failed with HTTP " + str(resp.status) + ".")

                data = await resp.json(content_type=None)

        except ResolveError:
            raise

        except Exception as exc:
            raise ResolveError(
                "Could not reach Diskwala API (" + type(exc).__name__ + "). Try again later."
            )

    return file_id, data


async def _resolve_diskwala(url):
    file_id, data = await _call_diskwala_download_api(url)

    download_url = _find_first_string(data, DISKWALA_DOWNLOAD_URL_KEYS)

    if not download_url or not download_url.startswith(("http://", "https://")):
        raise ResolveError("Diskwala API did not return a downloadable file URL.")

    await _ensure_public_url(download_url)

    name = _find_first_string(data, DISKWALA_NAME_KEYS) or ("diskwala_" + file_id + ".mp4")
    size = _find_first_int(data, DISKWALA_SIZE_KEYS)
    headers = _find_download_headers(data)

    if not headers:
        headers = {
            "User-Agent": USER_AGENT,
            "Referer": "https://diskwala.com/",
        }

    return [
        _item(
            name=name,
            size=size,
            url=download_url,
            headers=headers,
            source="diskwala",
            folder="",
            ref={
                "share": url,
                "file_id": file_id,
            },
        )
    ]


async def _refresh_diskwala(item):
    ref = item.get("ref") or {}
    share = ref.get("share")

    if not share:
        return None

    try:
        fresh_items = await _resolve_diskwala(share)
    except Exception:
        return None

    if not fresh_items:
        return None

    fresh = dict(item)
    fresh["url"] = fresh_items[0]["url"]
    fresh["headers"] = fresh_items[0].get("headers") or fresh.get("headers") or {}
    fresh["size"] = fresh_items[0].get("size") or fresh.get("size") or 0

    return fresh


async def check_diskwala_key(api_key):
    """
    Shape check only. Real validation happens when _resolve_diskwala calls your
    authorised DISKWALA_DOWNLOAD_API_URL.
    """
    api_key = (api_key or "").strip()

    if len(api_key) < 8:
        return False, "This Diskwala API key is too short."

    if " " in api_key:
        return False, "The Diskwala API key must not contain spaces."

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

    if not name:
        return "file"

    return name


async def _follow_direct(url):
    """
    Follow redirects manually so every hop is checked for private/internal IPs.
    Returns (final_url, headers, size, content_type, name).
    """
    current = url
    headers = {"User-Agent": USER_AGENT}

    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        for _ in range(DIRECT_MAX_REDIRECTS + 1):
            await _ensure_public_url(current)

            async with session.get(
                current,
                headers=headers,
                allow_redirects=False,
            ) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location")

                    if not location:
                        raise ResolveError("This link redirects without a target.")

                    current = urljoin(current, location)
                    continue

                if resp.status >= 400:
                    raise ResolveError("This link returned HTTP " + str(resp.status) + ".")

                content_type = resp.headers.get("Content-Type", "")
                size_text = resp.headers.get("Content-Length") or "0"

                try:
                    size = int(size_text)
                except (TypeError, ValueError):
                    size = 0

                name = (
                    _filename_from_content_disposition(resp.headers.get("Content-Disposition"))
                    or _filename_from_url(str(resp.url))
                )

                return str(resp.url), headers, size, content_type, name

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
            ref={
                "url": final_url,
            },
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
