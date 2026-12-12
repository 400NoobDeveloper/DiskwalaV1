"""
diskwala_api.py — resolver API for DiskwalaV1's DISKWALA_DOWNLOAD_API_URL.

The bot POSTs {"url": "<share link>", "file_id": "<id>"} with
  Authorization: Bearer <key>   and/or   X-API-Key: <key>
and expects JSON containing a direct file URL, plus optional name, size and headers.

Four strategies are tried in order. The first one that produces an http(s) URL wins:
  1. direct       - the link already points at a file (path ends in an extension)
  2. json         - a configurable JSON endpoint, for when you know Diskwala's real API
  3. html         - regex extraction from the share page (og:video, JSON-LD, src=, ...)
  4. passthrough  - hand back the share link itself with a Referer, so the bot at least tries

Env vars:
  RESOLVER_API_KEY       (required) key the bot must send
  PORT                   (optional, default 8080)
  DISKWALA_JSON_ENDPOINT (optional) JSON API template, {url} and {file_id} are replaced
"""

import logging
import os
import re
import sys
from urllib.parse import unquote, urljoin, urlparse

import aiohttp
from aiohttp import web

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("resolver-api")

API_KEY = os.getenv("RESOLVER_API_KEY", "").strip()
PORT = int(os.getenv("PORT", "8080"))
JSON_ENDPOINT = os.getenv("DISKWALA_JSON_ENDPOINT", "").strip()

TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

MAX_BODY = 3 * 1024 * 1024          # never read more than 3 MiB of HTML/JSON

FILE_EXTENSIONS = (
    ".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".ts", ".flv", ".3gp",
    ".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus",
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp",
    ".pdf", ".zip", ".rar", ".7z", ".apk", ".epub",
)

URL_KEYS = ("download_url", "downloadUrl", "direct_url", "directUrl",
            "direct_link", "directLink", "file_url", "fileUrl",
            "dlink", "videoUrl", "video_url", "file_path", "filePath",
            "url", "link")
NAME_KEYS = ("name", "file_name", "filename", "server_filename", "title")
SIZE_KEYS = ("size", "file_size", "fileSize", "bytes", "length")

_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.I)

_META_PATTERNS = (
    re.compile(r'<meta[^>]+property=["\']og:video(?::(?:secure_)?url)?["\']'
               r'[^>]+content=["\']([^"\']+)["\']', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\']'
               r'[^>]+property=["\']og:video(?::(?:secure_)?url)?["\']', re.I),
    re.compile(r'"contentUrl"\s*:\s*"([^"]+)"', re.I),
    re.compile(r'"(?:download|file|video|direct)_?url"\s*:\s*"([^"]+)"', re.I),
    re.compile(r'<source[^>]+src=["\']([^"\']+)["\']', re.I),
    re.compile(r'file["\']?\s*[:=]\s*["\'](https?://[^"\']+)["\']', re.I),
)


# ---------------------------------------------------------------------------
# JSON helpers
# ---------------------------------------------------------------------------

def _walk(data):
    """Yield every dict and list inside nested JSON."""
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            yield node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)


def _pick(data, keys):
    for node in _walk(data):
        for key in keys:
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _pick_url(data):
    for node in _walk(data):
        for key in URL_KEYS:
            value = node.get(key)
            if isinstance(value, str):
                value = value.strip()
                if value.lower().startswith(("http://", "https://")):
                    return value
    return None


def _pick_size(data):
    for node in _walk(data):
        for key in SIZE_KEYS:
            try:
                number = int(node.get(key))
            except (TypeError, ValueError):
                continue
            if number > 0:
                return number
    return 0


def _result(url, name, size, referer):
    """Shape the bot expects. Only these header names are forwarded by the bot."""
    return {
        "name": name or "diskwala_file.mp4",
        "size": size,
        "download_url": url,
        "headers": {"User-Agent": UA, "Referer": referer},
    }


# ---------------------------------------------------------------------------
# Network helpers
# ---------------------------------------------------------------------------

async def _probe_size(session, url, referer):
    """Best-effort size via HEAD, then a 1-byte ranged GET. Returns 0 if unknown."""
    headers = {"User-Agent": UA, "Referer": referer}
    try:
        async with session.head(url, headers=headers, allow_redirects=True) as resp:
            length = resp.headers.get("Content-Length", "")
            if length.isdigit() and int(length) > 0:
                return int(length)
    except Exception as exc:
        log.debug("HEAD failed for %s: %s", url, type(exc).__name__)

    try:
        async with session.get(url, headers={**headers, "Range": "bytes=0-0"},
                               allow_redirects=True) as resp:
            match = _CONTENT_RANGE.search(resp.headers.get("Content-Range", ""))
            if match and match.group(3) != "*":
                return int(match.group(3))
            length = resp.headers.get("Content-Length", "")
            if length.isdigit() and int(length) > 0:
                return int(length)
    except Exception as exc:
        log.debug("Ranged GET failed for %s: %s", url, type(exc).__name__)

    return 0


async def _fetch(session, url, referer):
    """Return (final_url, body_text) or (None, None)."""
    try:
        async with session.get(url,
                               headers={"User-Agent": UA, "Referer": referer},
                               allow_redirects=True) as resp:
            body = (await resp.text(errors="ignore"))[:MAX_BODY]
            return str(resp.url), body
    except Exception as exc:
        log.warning("Fetch failed for %s: %s", url, type(exc).__name__)
        return None, None


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

async def _strategy_direct(share_url, session):
    """The link already points at a file."""
    path = urlparse(share_url).path.lower()
    if not path.endswith(FILE_EXTENSIONS):
        return None
    name = unquote(path.rsplit("/", 1)[-1]) or "diskwala_file.mp4"
    size = await _probe_size(session, share_url, share_url)
    return _result(share_url, name, size, share_url)


async def _strategy_json(share_url, file_id, session):
    """A configurable JSON endpoint. Set DISKWALA_JSON_ENDPOINT once you know it."""
    if not JSON_ENDPOINT:
        return None

    endpoint = JSON_ENDPOINT.replace("{url}", share_url).replace("{file_id}", file_id)

    try:
        async with session.get(endpoint,
                               headers={"User-Agent": UA,
                                        "Accept": "application/json"}) as resp:
            data = await resp.json(content_type=None)
    except Exception as exc:
        log.warning("JSON strategy failed: %s", type(exc).__name__)
        return None

    url = _pick_url(data)
    if not url:
        return None

    name = _pick(data, NAME_KEYS)
    size = _pick_size(data) or await _probe_size(session, url, share_url)
    return _result(url, name, size, share_url)


async def _strategy_html(share_url, session):
    """Regex extraction from the share page HTML."""
    final_url, body = await _fetch(session, share_url, share_url)
    if not body:
        return None

    candidates = []
    for pattern in _META_PATTERNS:
        candidates.extend(match.group(1) for match in pattern.finditer(body))

    # Any http(s) URL in the page that looks like a file.
    for match in re.finditer(r'https?://[^\s"\'<>]+', body):
        candidate = match.group(0).rstrip("\\\",')")
        if urlparse(candidate).path.lower().endswith(FILE_EXTENSIONS):
            candidates.append(candidate)

    seen = set()
    for candidate in candidates:
        url = urljoin(final_url or share_url, candidate)
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            continue
        if url in seen:
            continue
        seen.add(url)

        size = await _probe_size(session, url, share_url)
        name = unquote(parsed.path.rsplit("/", 1)[-1]) or "diskwala_file.mp4"
        log.info("HTML strategy matched %s", url)
        return _result(url, name, size, share_url)

    return None


async def _strategy_passthrough(share_url, file_id):
    """Last resort: hand back the share link so the bot can still try it."""
    name = "diskwala_" + file_id + ".mp4" if file_id else None
    return _result(share_url, name, 0, share_url)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

async def resolve(request):
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Body must be JSON"}, status=400)

    if not isinstance(payload, dict):
        return web.json_response({"error": "Body must be a JSON object"}, status=400)

    share_url = str(payload.get("url") or "").strip()
    file_id = str(payload.get("file_id") or "").strip()

    parsed = urlparse(share_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return web.json_response({"error": "Not a valid http or https link"}, status=400)

    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        strategies = (
            ("direct", _strategy_direct(share_url, session)),
            ("json", _strategy_json(share_url, file_id, session)),
            ("html", _strategy_html(share_url, session)),
        )
        for name, coroutine in strategies:
            result = await coroutine
            if result and result.get("download_url"):
                log.info("Resolved %s via %s -> %s",
                         share_url, name, result["download_url"])
                return web.json_response(result)

        # Passthrough needs no network call.
        result = await _strategy_passthrough(share_url, file_id)
        log.info("Resolved %s via passthrough -> %s",
                 share_url, result["download_url"])
        return web.json_response(result)


async def health(request):
    return web.json_response({
        "status": "ok",
        "json_endpoint": bool(JSON_ENDPOINT),
    })


@web.middleware
async def auth_middleware(request, handler):
    if request.path in ("/", "/health"):
        return await handler(request)
    if not API_KEY:
        return web.json_response({"error": "Server has no RESOLVER_API_KEY set"},
                                 status=500)

    header = request.headers.get("X-API-Key", "").strip()
    if header and header == API_KEY:
        return await handler(request)

    auth = request.headers.get("Authorization", "").strip()
    if auth.lower().startswith("bearer ") and auth[7:].strip() == API_KEY:
        return await handler(request)

    return web.json_response({"error": "Unauthorized"}, status=401)


def build_app():
    app = web.Application(middlewares=[auth_middleware])
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_post("/diskwala/resolve", resolve)
    return app


def main():
    if not API_KEY:
        print("RESOLVER_API_KEY is not set. Generate one, for example:\n"
              "  python3 -c \"import secrets; print(secrets.token_urlsafe(32))\"",
              flush=True)
        sys.exit(1)

    log.info("Resolver API starting on port %s", PORT)
    log.info("JSON endpoint: %s", JSON_ENDPOINT or "not set")
    web.run_app(build_app(), host="0.0.0.0", port=PORT, print=None)


if __name__ == "__main__":
    main()
