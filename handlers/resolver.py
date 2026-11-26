"""
handlers/resolver.py

Turns a Terabox or Diskwala link into a list of file items.

Item format (dict):
  name     - clean file name
  size     - size in bytes (0 if unknown)
  url      - direct download url
  headers  - headers the downloader must send
  media    - "video", "audio", "image" or "document"
  folder   - relative folder path inside a shared folder ("" for root)
  source   - "terabox" or "diskwala"
  ref      - data needed by refresh_url() to get a fresh url

Public functions:
  is_supported(text) -> (source or None, url or None)
  resolve(url)       -> list of items
  refresh_url(item)  -> item with a fresh url, or None
  check_terabox_cookie(cookie_text) -> (True or False, message)
"""

import logging
import re
from urllib.parse import parse_qs, quote, unquote, urlparse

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
# DISKWALA API CONSTANTS  -  FILL THESE WITH THE REAL VALUES
# Nothing here is guessed. While DISKWALA_BASE_URL is None, Diskwala links
# get a clear "not set up yet" message.
# ===========================================================================

DISKWALA_BASE_URL = None            # example form only: "https://api.example.com"
DISKWALA_FILE_ENDPOINT = None       # path for a single file, with {id}
DISKWALA_FOLDER_ENDPOINT = None     # path for a folder listing, with {id}
DISKWALA_AUTH_HEADER = None         # header name that carries the API key
DISKWALA_AUTH_PREFIX = ""           # text before the key, for example "Bearer "
DISKWALA_ID_REGEX = None            # regex with one group that pulls the id from a link

# Response field names
DISKWALA_FIELD_LIST = None          # field holding the list of children in a folder
DISKWALA_FIELD_NAME = None          # file name
DISKWALA_FIELD_SIZE = None          # size in bytes
DISKWALA_FIELD_URL = None           # direct download url
DISKWALA_FIELD_ID = None            # file or folder id
DISKWALA_FIELD_IS_FOLDER = None     # true when the entry is a folder
DISKWALA_FIELD_DATA = None          # wrapper object around the payload, or None

# Extra headers the Diskwala direct url needs (Referer, etc.), if any
DISKWALA_DOWNLOAD_HEADERS = {}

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
    host = urlparse(url).netloc
    if _host_matches(host, TERABOX_DOMAINS):
        return "terabox"
    if _host_matches(host, DISKWALA_DOMAINS):
        return "diskwala"
    return None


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
# Diskwala (uses only the constants above)
# ===========================================================================

def _dw_ready():
    needed = (DISKWALA_BASE_URL, DISKWALA_FILE_ENDPOINT, DISKWALA_AUTH_HEADER,
              DISKWALA_ID_REGEX, DISKWALA_FIELD_NAME, DISKWALA_FIELD_URL)
    return all(needed)


def _dw_unwrap(data):
    if DISKWALA_FIELD_DATA and isinstance(data, dict):
        return data.get(DISKWALA_FIELD_DATA, data)
    return data


async def _dw_get(session, endpoint, file_id, api_key):
    headers = {DISKWALA_AUTH_HEADER: DISKWALA_AUTH_PREFIX + api_key}
    url = DISKWALA_BASE_URL + endpoint.format(id=quote(file_id, safe=""))
    async with session.get(url, headers=headers) as resp:
        if resp.status in (401, 403):
            raise ResolveError("Diskwala API key is not valid. Please tell the bot admin.")
        if resp.status >= 400:
            raise ResolveError("Diskwala could not open this link (HTTP " + str(resp.status) + ").")
        try:
            return _dw_unwrap(await resp.json(content_type=None))
        except Exception:
            raise ResolveError("Diskwala gave an unreadable answer.")


def _dw_entry_item(entry, rel, file_id):
    return _item(
        name=entry.get(DISKWALA_FIELD_NAME) or "file",
        size=entry.get(DISKWALA_FIELD_SIZE) if DISKWALA_FIELD_SIZE else 0,
        url=entry.get(DISKWALA_FIELD_URL),
        headers=dict(DISKWALA_DOWNLOAD_HEADERS),
        source="diskwala",
        folder=rel,
        ref={"id": file_id},
    )


async def _dw_walk(session, api_key, folder_id, rel, depth, out):
    if depth > TERABOX_MAX_DEPTH or not DISKWALA_FOLDER_ENDPOINT:
        return
    data = await _dw_get(session, DISKWALA_FOLDER_ENDPOINT, folder_id, api_key)
    children = data.get(DISKWALA_FIELD_LIST) if DISKWALA_FIELD_LIST else None
    for entry in children or []:
        entry_id = str(entry.get(DISKWALA_FIELD_ID, ""))
        name = entry.get(DISKWALA_FIELD_NAME) or "folder"
        if DISKWALA_FIELD_IS_FOLDER and entry.get(DISKWALA_FIELD_IS_FOLDER):
            sub_rel = (rel + "/" + name) if rel else name
            await _dw_walk(session, api_key, entry_id, sub_rel, depth + 1, out)
        elif entry.get(DISKWALA_FIELD_URL):
            out.append(_dw_entry_item(entry, rel, entry_id))


async def _resolve_diskwala(url):
    if not _dw_ready():
        raise ResolveError("Diskwala support is not set up yet. Please try later.")
    api_key = await dbmain.get_bot_setting("diskwala_api")
    if not api_key:
        raise ResolveError("Diskwala is not set up by the admin yet. Please try later.")
    match = re.search(DISKWALA_ID_REGEX, unquote(url))
    if not match:
        raise ResolveError("This Diskwala link is not valid.")
    file_id = match.group(1)

    out = []
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        data = await _dw_get(session, DISKWALA_FILE_ENDPOINT, file_id, api_key)
        is_folder = bool(DISKWALA_FIELD_IS_FOLDER and data.get(DISKWALA_FIELD_IS_FOLDER))
        if is_folder:
            await _dw_walk(session, api_key, file_id, "", 0, out)
        elif data.get(DISKWALA_FIELD_URL):
            out.append(_dw_entry_item(data, "", file_id))
    return out


async def _refresh_diskwala(item):
    if not _dw_ready():
        return None
    api_key = await dbmain.get_bot_setting("diskwala_api")
    file_id = (item.get("ref") or {}).get("id")
    if not api_key or not file_id:
        return None
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        data = await _dw_get(session, DISKWALA_FILE_ENDPOINT, file_id, api_key)
    new_url = data.get(DISKWALA_FIELD_URL)
    if not new_url:
        return None
    fresh = dict(item)
    fresh["url"] = new_url
    return fresh


# ===========================================================================
# Public entry points
# ===========================================================================

async def resolve(url):
    source = source_of(url)
    if source is None:
        raise ResolveError("This link is not supported. Send a Terabox or Diskwala link.")
    try:
        if source == "terabox":
            items = await _resolve_terabox(url)
        else:
            items = await _resolve_diskwala(url)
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
        if item.get("source") == "diskwala":
            return await _refresh_diskwala(item)
    except CookieExpired:
        raise
    except Exception as exc:
        log.warning("Refresh failed: %s", type(exc).__name__)
    return None
