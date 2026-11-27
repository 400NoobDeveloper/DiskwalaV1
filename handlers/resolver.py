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
  source   - "terabox" or "direct"
  ref      - data needed by refresh_url() to get a fresh url

Diskwala links: Diskwala keeps the download inside its own app, so the bot does not
download them. It shows the file details (type, size, uploader) and asks the user to
open the link in the Diskwala app.

Direct links: any public http or https link that points straight to a file.
Private and internal addresses are blocked.

Public functions:
  is_supported(text) -> (source or None, url or None)
  resolve(url)       -> list of items
  refresh_url(item)  -> item with a fresh url, or None
  check_terabox_cookie(cookie_text) -> (True or False, message)
"""

import asyncio
import ipaddress
import logging
import re
import socket
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import aiohttp

from core import dbmain
from handlers import toolkits

log = logging.getLogger("resolver")

# ===========================================================================
# DOMAIN LISTS (one line per domain)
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
# Public page data that the Diskwala share page itself loads without a login.
# Unofficial and may change. Only file details come from it, never a download link.
# ===========================================================================

DISKWALA_INFO_URL = "https://udapi.diskwala.com/api/v1/file/temp_info"
DISKWALA_ID_REGEX = r"/app/([A-Za-z0-9]+)"

# ===========================================================================
# DIRECT LINK CONSTANTS
# ===========================================================================

DIRECT_MAX_REDIRECTS = 5

# ===========================================================================
# TERABOX CONSTANTS (unofficial web endpoints, may change)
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


# ===========================================================================
# Link detection
# ===========================================================================

def _host_matches(host, domains):
    host = (host or "").lower().split(":")[0]
    for d in domains:
        if host == d or host.endswith("." + d):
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
    return {
        "name": name,
        "size": int(size or 0),
        "url": url,
        "headers": headers,
        "media": toolkits.media_type(name, content_type),
        "folder": folder,
        "source": source,
        "ref": ref,
    }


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

    # Netscape format: domain, flag, path, secure, expiry, name, value (tab separated)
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
            TERABOX_HOST + TERABOX_LIST_PATH, params=params, headers=_tb_headers(cookie)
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
            await _tb_walk(session, cookie, surl, token, entry.get("path"), sub_rel, depth + 1, out)
            continue
        dlink = entry.get("dlink")
        if not dlink:
            continue
        out.append(_item(
            name=name,
            size=entry.get("size"),
            url=dlink,
            headers=_tb_headers(cookie),
            source="terabox",
            folder=rel,
            ref={"share": entry.get("_share"), "fs_id": str(entry.get("fs_id")),
                 "parent": folder_path or ""},
        ))


async def _resolve_terabox(url):
    cookie = await _get_cookie()
    out = []
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        surl, token = await _tb_open_share(session, url, cookie)
        await _tb_walk(session, cookie, surl, token, "", "", 0, out)
    for it in out:
        it["ref"]["share"] = url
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
# Diskwala (details only, the download stays inside the Diskwala app)
# ===========================================================================

async def _resolve_diskwala(url):
    match = re.search(DISKWALA_ID_REGEX, unquote(urlparse(url).path))
    if not match:
        raise ResolveError(
            "This Diskwala link is not supported. Send a file link that looks like diskwala.com/app/..."
        )
    file_id = match.group(1)

    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        async with session.post(
            DISKWALA_INFO_URL, json={"id": file_id}, headers={"User-Agent": USER_AGENT}
        ) as resp:
            if resp.status == 404:
                raise ResolveError("This Diskwala file was not found. It may have been deleted.")
            if resp.status >= 400:
                raise ResolveError("Diskwala could not open this link (HTTP " + str(resp.status) + "). Try later.")
            try:
                data = await resp.json(content_type=None)
            except Exception:
                raise ResolveError("Diskwala gave an unreadable answer. Try later.")

    data = data if isinstance(data, dict) else {}
    info = data.get("fileInfo") or {}
    uploader = data.get("uploader") or {}

    lines = [
        "Diskwala files can only be downloaded inside the Diskwala app, so I cannot download this file for you.",
        "",
    ]
    if info.get("type"):
        lines.append("Type: " + str(info["type"]))
    try:
        size = int(info.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size:
        lines.append("Size: " + toolkits.human_size(size))
    if uploader.get("name"):
        lines.append("Uploaded by: " + str(uploader["name"]))
    lines.append("")
    lines.append("Open this link in the Diskwala app and tap Download:")
    lines.append(url)
    raise ResolveError("\n".join(lines))


# ===========================================================================
# Direct links
# ===========================================================================

def _ip_is_public(ip_text):
    try:
        ip = ipaddress.ip_address(ip_text.split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


async def _check_public_host(url):
    """Block private, loopback, link-local and other internal addresses."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ResolveError("This link is not valid.")
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ResolveError("I could not find this website.")
    if not infos:
        raise ResolveError("I could not find this website.")
    for info in infos:
        if not _ip_is_public(info[4][0]):
            raise ResolveError("This link points to a private address and is not allowed.")


def _name_from_headers(headers, final_url):
    disposition = headers.get("content-disposition", "")
    match = re.search(r"filename\*\s*=\s*[A-Za-z0-9-]+''([^;]+)", disposition)
    if match:
        return unquote(match.group(1).strip().strip('"'))
    match = re.search(r'filename\s*=\s*"?([^";]+)"?', disposition)
    if match:
        return match.group(1).strip()
    last = unquote(urlparse(final_url).path.rsplit("/", 1)[-1])
    return last or "file"


async def _probe_direct(session, url):
    """Follow redirects by hand so every hop is checked. Returns (final_url, status, headers)."""
    current = url
    for _ in range(DIRECT_MAX_REDIRECTS + 1):
        await _check_public_host(current)
        request_headers = {
            "User-Agent": USER_AGENT,
            "Range": "bytes=0-0",
            "Accept-Encoding": "identity",
        }
        async with session.get(current, headers=request_headers, allow_redirects=False) as resp:
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                if not location:
                    raise ResolveError("This link redirects to nowhere.")
                current = urljoin(current, location)
                continue
            if resp.status in (401, 403):
                raise ResolveError("This site did not allow the download (HTTP " + str(resp.status)
                                   + "). The link may need a login.")
            if resp.status == 404:
                raise ResolveError("File not found at this link.")
            if resp.status >= 400:
                raise ResolveError("This site gave an error (HTTP " + str(resp.status) + ").")
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return current, resp.status, headers
    raise ResolveError("This link redirects too many times.")


async def _resolve_direct(url):
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        final_url, status, headers = await _probe_direct(session, url)

    ctype = headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype in ("text/html", "application/xhtml+xml"):
        raise ResolveError("This looks like a web page, not a file. Send a direct link to the file itself.")

    size = 0
    match = re.search(r"/(\d+)\s*$", headers.get("content-range", ""))
    if match:
        size = int(match.group(1))
    elif status == 200:
        try:
            size = int(headers.get("content-length") or 0)
        except ValueError:
            size = 0

    name = _name_from_headers(headers, final_url)
    return [_item(
        name=name,
        size=size,
        url=final_url,
        headers={"User-Agent": USER_AGENT},
        source="direct",
        folder="",
        ref={},
        content_type=ctype,
    )]


# ===========================================================================
# Public entry points
# ===========================================================================

async def resolve(url):
    source = source_of(url)
    if source is None:
        raise ResolveError("This link is not supported. Send a Terabox link or a direct file link.")
    try:
        if source == "terabox":
            items = await _resolve_terabox(url)
        elif source == "diskwala":
            items = await _resolve_diskwala(url)
        else:
            items = await _resolve_direct(url)
    except ResolveError:
        raise
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise ResolveError("Could not reach the server (" + type(exc).__name__ + "). Try again later.")
    if not items:
        raise ResolveError("No files found in this link.")
    return items


async def refresh_url(item):
    """Get a fresh direct url for an item. Returns new item or None."""
    try:
        if item.get("source") == "terabox":
            return await _refresh_terabox(item)
    except CookieExpired:
        raise
    except Exception as exc:
        log.warning("Refresh failed: %s", type(exc).__name__)
    return None
