# ===========================================================================
# DISKWALA RESOLVER
# ===========================================================================

import asyncio
import ipaddress
import json
import logging
import os
import random
import re
import socket
import time
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, unquote, urlparse

import aiohttp

from core import dbmain
from handlers import download, toolkits

log = logging.getLogger("resolver")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) DiskwalaBot/1.0"

# Add more Diskwala domains here if needed. Sub-domains are accepted too.
DISKWALA_DOMAINS = (
    "diskwala.com",
)

DISKWALA_NAME_KEYS = (
    "file_name",
    "fileName",
    "filename",
    "name",
    "title",
)

DISKWALA_SIZE_KEYS = (
    "file_size",
    "fileSize",
    "size",
    "size_bytes",
    "sizeBytes",
    "length",
)

_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,}$")
_FILE_ID_QUERY_KEYS = ("id", "file", "file_id", "fileId", "key")
_FILE_ID_SKIP = {
    "app", "file", "files", "f", "d", "v", "s", "share", "view",
    "download", "watch", "embed", "folder", "index.html",
}


# ===========================================================================
# ERRORS
# ===========================================================================

class ResolveError(Exception):
    """A link could not be resolved. The message is safe to show the user."""


class DiskwalaApiMissing(ResolveError):
    """The Diskwala resolver API URL or key is not configured."""


# ===========================================================================
# HELPERS
# ===========================================================================

def _host_matches(host, domains):
    host = (host or "").lower().rstrip(".")

    if not host:
        return False

    for domain in domains:
        domain = domain.lower()

        if host == domain or host.endswith("." + domain):
            return True

    return False


def _diskwala_file_id(url):
    """Return the file id from a Diskwala share link, or None."""

    try:
        parsed = urlparse(str(url))
    except ValueError:
        return None

    query = parse_qs(parsed.query)

    for key in _FILE_ID_QUERY_KEYS:
        for value in query.get(key, []):
            if _FILE_ID_RE.match(value):
                return value

    segments = [
        unquote(part)
        for part in parsed.path.split("/")
        if part
    ]

    for segment in reversed(segments):
        if segment.lower() in _FILE_ID_SKIP:
            continue

        if _FILE_ID_RE.match(segment):
            return segment

    return None


def _diskwala_api_url():
    """
    Resolver endpoint from the environment.
    Set DISKWALA_API_URL to the HTTPS endpoint shown in the
    Diskwala dashboard.
    """

    value = os.environ.get("DISKWALA_API_URL", "").strip()
    value = value.strip("\"'").strip()

    if not value:
        raise DiskwalaApiMissing(
            "Diskwala resolver URL is not configured. "
            "Set DISKWALA_API_URL."
        )

    # Accept a value typed without the scheme, e.g. api.example.com/v1
    if "://" not in value:
        value = "https://" + value

    parsed = urlparse(value)

    if parsed.scheme.lower() == "http":
        raise DiskwalaApiMissing(
            "DISKWALA_API_URL uses http://. It must start with "
            "https:// because the API key is sent with every request."
        )

    host = parsed.hostname or ""

    if parsed.scheme.lower() != "https" or "." not in host:
        raise DiskwalaApiMissing(
            "DISKWALA_API_URL is not a valid URL. Set it to the full "
            "endpoint, like https://host/path (not the API key)."
        )

    return value


async def _diskwala_api_key():
    """Diskwala API key saved from /bsetting (stored in MongoDB)."""

    value = await dbmain.get_bot_setting("diskwala_api")

    value = str(value or "").strip()

    if not value:
        raise DiskwalaApiMissing(
            "Diskwala API key is not set. "
            "Admin: use /bsetting to add it."
        )

    return value


def _is_blocked_error(exc):
    message = str(exc).lower()

    return "private" in message or "local" in message


async def _ensure_public_url(url):
    """Reject URLs that point to private or local addresses."""

    parsed = urlparse(str(url))

    if parsed.scheme.lower() not in ("http", "https"):
        raise ResolveError("The URL must use http or https.")

    host = parsed.hostname

    if not host:
        raise ResolveError("The URL has no hostname.")

    try:
        ipaddress.ip_address(host)

    except ValueError:
        pass

    else:
        if not download._ip_is_public(host):
            raise ResolveError("The URL points to a private address.")

        return

    loop = asyncio.get_running_loop()

    try:
        records = await loop.getaddrinfo(
            host,
            parsed.port or 443,
            type=socket.SOCK_STREAM,
        )

    except OSError:
        raise ResolveError("Could not look up the server address.")

    if not records:
        raise ResolveError("Could not look up the server address.")

    for record in records:
        if not download._ip_is_public(record[4][0]):
            raise ResolveError(
                "The URL points to a private address."
            )


def _walk_json(data, _depth=0):
    """Yield every dict inside a JSON structure."""

    if _depth > 12:
        return

    if isinstance(data, dict):
        yield data

        for value in data.values():
            yield from _walk_json(value, _depth + 1)

    elif isinstance(data, list):
        for value in data:
            yield from _walk_json(value, _depth + 1)


def _find_first_string(data, keys):
    for key in keys:
        for node in _walk_json(data):
            value = node.get(key)

            if isinstance(value, str) and value.strip():
                return value.strip()

    return None


def _find_first_int(data, keys):
    for key in keys:
        for node in _walk_json(data):
            value = node.get(key)

            if isinstance(value, bool):
                continue

            if isinstance(value, (int, float)) and value >= 0:
                return int(value)

            if isinstance(value, str) and value.strip().isdigit():
                return int(value.strip())

    return 0


def _find_download_headers(data):
    """Optional request headers supplied by the resolver."""

    for key in ("headers", "download_headers", "downloadHeaders"):
        for node in _walk_json(data):
            value = node.get(key)

            if isinstance(value, dict):
                return {
                    str(k): str(v)
                    for k, v in value.items()
                    if isinstance(v, (str, int))
                }

    return {}


def _clean_name(name):
    return toolkits.clean_filename(name, fallback="video.mp4")


def _filename_from_content_disposition(value):
    if not value:
        return None

    match = re.search(
        r"filename\*\s*=\s*[^']*'[^']*'([^;]+)",
        value,
        re.IGNORECASE,
    )

    if match:
        name = unquote(match.group(1).strip().strip('"'))

        if name:
            return _clean_name(name)

    match = re.search(
        r'filename\s*=\s*"?([^";]+)"?',
        value,
        re.IGNORECASE,
    )

    if match:
        name = match.group(1).strip()

        if name:
            return _clean_name(name)

    return None


def _item(
    name,
    size,
    url,
    headers,
    source,
    folder="",
    ref=None,
    content_type="",
):
    """Build the item dict used by download.py and uploader.py."""

    return {
        "name": name,
        "size": int(size or 0),
        "url": url,
        "headers": dict(headers or {}),
        "source": source,
        "folder": folder or "",
        "ref": dict(ref or {}),
        "content_type": content_type or "",
        "media": toolkits.media_type(name, content_type or ""),
    }


class DiskwalaResolver:
    """
    Diskwala resolver with:

    - Automatic retries
    - HTTP 503 recovery
    - HTTP 429 handling
    - Connection timeout recovery
    - Exponential backoff
    - Download URL validation
    - Public direct video fallback
    - Safe API credential handling

    Uses the existing configured resolver API contract.
    """

    MAX_RETRIES = 5

    RETRY_STATUSES = {
        408,
        429,
        500,
        502,
        503,
        504,
    }

    REQUEST_TIMEOUT = aiohttp.ClientTimeout(
        total=45,
        connect=15,
        sock_read=30,
    )

    MAX_RESPONSE_BYTES = 2 * 1024 * 1024

    def __init__(self):
        self.api_url = None
        self.api_key = None

    @staticmethod
    def retry_delay(attempt, retry_after=None):
        """
        Use Retry-After when supplied.
        Otherwise use exponential backoff.
        """

        if retry_after:
            try:
                return max(1, int(retry_after))

            except (TypeError, ValueError):
                try:
                    dt = parsedate_to_datetime(retry_after)

                    return max(
                        1,
                        int(dt.timestamp() - time.time()) + 1,
                    )

                except (TypeError, ValueError, OverflowError):
                    pass

        return min(
            3 * (2 ** attempt) + random.uniform(0, 1),
            45,
        )

    @staticmethod
    def validate_share_url(url):
        try:
            parsed = urlparse(url)

            if parsed.scheme not in ("http", "https"):
                return False

            if parsed.username or parsed.password:
                return False

            if not _host_matches(
                parsed.hostname,
                DISKWALA_DOMAINS,
            ):
                return False

            if parsed.port not in (None, 80, 443):
                return False

            return bool(_diskwala_file_id(url))

        except (ValueError, TypeError):
            return False

    async def load_config(self):
        """
        Load existing environment configuration
        and MongoDB publisher API key.
        """

        self.api_url = _diskwala_api_url()

        parsed = urlparse(self.api_url)

        if parsed.scheme != "https":
            raise DiskwalaApiMissing(
                "Diskwala resolver must use HTTPS."
            )

        if parsed.username or parsed.password:
            raise DiskwalaApiMissing(
                "Invalid resolver URL configuration."
            )

        await _ensure_public_url(self.api_url)

        self.api_key = await _diskwala_api_key()

    def request_headers(self):
        return {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + self.api_key,
            "X-API-Key": self.api_key,
        }

    async def read_json(self, response):
        """
        Read a bounded JSON response without accepting
        an unlimited response body.
        """

        body = bytearray()

        async for chunk in response.content.iter_chunked(
            64 * 1024
        ):
            body.extend(chunk)

            if len(body) > self.MAX_RESPONSE_BYTES:
                raise ResolveError(
                    "Resolver response is too large."
                )

        try:
            data = json.loads(body)

        except (
            ValueError,
            UnicodeDecodeError,
            RecursionError,
        ):
            raise ResolveError(
                "Diskwala resolver returned an invalid "
                "response instead of JSON."
            )

        if not isinstance(data, (dict, list)):
            raise ResolveError(
                "Diskwala resolver returned an "
                "unsupported response format."
            )

        return data

    async def api_request(self, share_url):
        """
        Request the existing configured resolver.

        No guessed API endpoints are used.
        """

        await self.load_config()

        file_id = _diskwala_file_id(share_url)

        payload = {
            "url": share_url,
            "file_id": file_id,
        }

        headers = self.request_headers()

        last_error = "Unknown resolver error."

        connector = aiohttp.TCPConnector(
            limit=4,
            ttl_dns_cache=60,
            resolver=download._PublicResolver(),
        )

        async with aiohttp.ClientSession(
            timeout=self.REQUEST_TIMEOUT,
            connector=connector,
        ) as session:

            for attempt in range(self.MAX_RETRIES):

                delay = self.retry_delay(attempt)

                try:
                    log.info(
                        "Diskwala resolver attempt %s/%s",
                        attempt + 1,
                        self.MAX_RETRIES,
                    )

                    async with session.post(
                        self.api_url,
                        json=payload,
                        headers=headers,
                        allow_redirects=False,
                    ) as response:

                        status = response.status

                        log.info(
                            "Diskwala resolver HTTP status: %s",
                            status,
                        )

                        if status in self.RETRY_STATUSES:

                            last_error = (
                                "Resolver temporarily unavailable "
                                f"(HTTP {status})."
                            )

                            delay = self.retry_delay(
                                attempt,
                                response.headers.get(
                                    "Retry-After"
                                ),
                            )

                        elif status in (401, 403):

                            raise ResolveError(
                                "Diskwala authentication failed. "
                                "Check the API key and download "
                                "permissions."
                            )

                        elif status == 404:

                            raise ResolveError(
                                "Video or resolver endpoint "
                                "not found (HTTP 404)."
                            )

                        elif status == 410:

                            raise ResolveError(
                                "This Diskwala link has expired."
                            )

                        elif status == 405:

                            raise ResolveError(
                                "The configured resolver does "
                                "not support POST requests."
                            )

                        elif 300 <= status < 400:

                            raise ResolveError(
                                "The resolver redirected the "
                                "authenticated request. Configure "
                                "the final HTTPS API endpoint."
                            )

                        elif status >= 400:

                            raise ResolveError(
                                f"Diskwala resolver returned "
                                f"HTTP {status}."
                            )

                        else:
                            data = await self.read_json(
                                response
                            )

                            if isinstance(data, dict):

                                if data.get("error"):

                                    raise ResolveError(
                                        "Diskwala rejected the "
                                        "download request."
                                    )

                                if data.get("success") is False:

                                    raise ResolveError(
                                        "Diskwala could not "
                                        "resolve this video."
                                    )

                            return file_id, data

                except asyncio.CancelledError:
                    raise

                except ResolveError:
                    raise

                except aiohttp.InvalidURL:

                    raise DiskwalaApiMissing(
                        "Invalid Diskwala resolver URL."
                    )

                except aiohttp.ClientSSLError:

                    raise ResolveError(
                        "Secure connection to the resolver "
                        "failed. Check its HTTPS certificate."
                    )

                except asyncio.TimeoutError:

                    last_error = (
                        "Diskwala resolver timed out."
                    )

                except aiohttp.ClientConnectorError as exc:

                    if _is_blocked_error(exc):
                        raise ResolveError(
                            "Resolver address is not public."
                        )

                    last_error = (
                        "Could not connect to the "
                        "Diskwala resolver."
                    )

                except aiohttp.ClientError as exc:

                    last_error = (
                        "Resolver network error: "
                        + type(exc).__name__
                    )

                if attempt + 1 >= self.MAX_RETRIES:
                    break

                if delay > 120:
                    raise ResolveError(
                        "The resolver requested a longer "
                        "waiting period. Please try again later."
                    )

                log.warning(
                    "%s Retrying in %.1f seconds.",
                    last_error,
                    delay,
                )

                await asyncio.sleep(delay)

        raise ResolveError(
            last_error
            + " Automatic retries exhausted."
        )

    @staticmethod
    def find_media_url(data):
        """
        Prefer explicit download fields instead
        of arbitrary links in the JSON response.
        """

        preferred_keys = (
            "download_url",
            "downloadUrl",
            "direct_url",
            "directUrl",
            "direct_link",
            "directLink",
            "file_url",
            "fileUrl",
            "dlink",
        )

        for key in preferred_keys:

            for node in _walk_json(data):

                value = node.get(key)

                if (
                    isinstance(value, str)
                    and value.strip().lower().startswith(
                        "https://"
                    )
                ):
                    return value.strip()

        return None

    async def build_item(
        self,
        share_url,
        file_id,
        data,
    ):

        media_url = self.find_media_url(data)

        if not media_url:

            raise ResolveError(
                "Diskwala did not provide a direct "
                "downloadable video URL."
            )

        if media_url.rstrip("/") == share_url.rstrip("/"):

            raise ResolveError(
                "Resolver returned the original share "
                "page instead of a video URL."
            )

        parsed_media = urlparse(media_url)

        if parsed_media.username or parsed_media.password:

            raise ResolveError(
                "Invalid video URL."
            )

        await _ensure_public_url(media_url)

        name = (
            _find_first_string(
                data,
                DISKWALA_NAME_KEYS,
            )
            or f"Diskwala_{file_id}.mp4"
        )

        name = _clean_name(name)

        size = _find_first_int(
            data,
            DISKWALA_SIZE_KEYS,
        )

        duration = _find_first_int(
            data,
            (
                "duration",
                "duration_seconds",
                "durationSeconds",
            ),
        )

        quality = _find_first_string(
            data,
            (
                "quality",
                "resolution",
                "video_quality",
            ),
        )

        headers = {
            "User-Agent": USER_AGENT,
            "Referer": "https://www.diskwala.com/",
            "Accept": "*/*",
        }

        supplied_headers = _find_download_headers(
            data
        )

        for key, value in supplied_headers.items():

            if (
                key.lower()
                in {
                    "user-agent",
                    "referer",
                    "origin",
                    "accept",
                }
                and "\r" not in value
                and "\n" not in value
            ):
                headers[key] = value

        item = _item(
            name=name,
            size=size,
            url=media_url,
            headers=headers,
            source="diskwala",
            folder="",
            ref={
                "share": share_url,
                "file_id": file_id,
            },
            content_type="video/mp4",
        )

        item["media"] = "video"
        item["duration"] = duration
        item["quality"] = quality or "Unknown"

        return item

    async def public_video_fallback(self, share_url):
        """
        If the public share URL itself redirects
        to an openly accessible video, use it.

        Does not assume any undocumented API endpoint.
        Does not send the publisher key.
        """

        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "video/*,*/*;q=0.8",
            "Range": "bytes=0-0",
            "Accept-Encoding": "identity",
        }

        file_id = _diskwala_file_id(share_url)

        try:
            async with download._session() as session:

                async with download._Open(
                    session,
                    "GET",
                    share_url,
                    headers,
                ) as response:

                    if response.status not in (
                        200,
                        206,
                    ):
                        return None

                    content_type = response.headers.get(
                        "Content-Type",
                        "",
                    ).lower()

                    if not content_type.startswith(
                        "video/"
                    ):
                        return None

                    final_url = str(response.url)

                    size = 0

                    content_range = response.headers.get(
                        "Content-Range",
                        "",
                    )

                    match = re.search(
                        r"/(\d+)$",
                        content_range,
                    )

                    if match:
                        size = int(match.group(1))

                    elif response.status == 200:

                        length = response.headers.get(
                            "Content-Length",
                            "",
                        )

                        if length.isdigit():
                            size = int(length)

                    name = (
                        _filename_from_content_disposition(
                            response.headers.get(
                                "Content-Disposition",
                                "",
                            )
                        )
                        or f"Diskwala_{file_id}.mp4"
                    )

                    item = _item(
                        name=name,
                        size=size,
                        url=final_url,
                        headers={
                            "User-Agent": USER_AGENT,
                            "Accept": "*/*",
                        },
                        source="diskwala",
                        folder="",
                        ref={
                            "share": share_url,
                            "file_id": file_id,
                        },
                        content_type=content_type,
                    )

                    item["media"] = "video"

                    log.info(
                        "Public Diskwala video available"
                    )

                    return item

        except asyncio.CancelledError:
            raise

        except Exception as exc:

            log.warning(
                "Public video check failed: %s",
                type(exc).__name__,
            )

            return None

    async def resolve(self, share_url):

        if not self.validate_share_url(share_url):

            raise ResolveError(
                "Invalid Diskwala share link."
            )

        # First check whether the public share
        # link itself supplies a video.

        public_item = await self.public_video_fallback(
            share_url
        )

        if public_item:
            return [public_item]

        # Otherwise use the configured resolver.

        file_id, data = await self.api_request(
            share_url
        )

        item = await self.build_item(
            share_url,
            file_id,
            data,
        )

        return [item]


# ===========================================================================
# BACKWARD COMPATIBILITY
# ===========================================================================

async def _call_diskwala_download_api(share_url):

    resolver_instance = DiskwalaResolver()

    return await resolver_instance.api_request(
        share_url
    )


async def _resolve_diskwala(url):

    resolver_instance = DiskwalaResolver()

    return await resolver_instance.resolve(url)


async def _refresh_diskwala(item):

    ref = item.get("ref") or {}

    share_url = ref.get("share")

    if not share_url:
        return None

    try:
        fresh_items = await _resolve_diskwala(
            share_url
        )

        if not fresh_items:
            return None

        updated = dict(item)

        fresh = fresh_items[0]

        updated["url"] = fresh["url"]

        updated["headers"] = fresh.get(
            "headers",
            {},
        )

        updated["size"] = (
            fresh.get("size")
            or item.get("size")
            or 0
        )

        return updated

    except asyncio.CancelledError:
        raise

    except Exception as exc:

        log.warning(
            "Diskwala URL refresh failed: %s",
            type(exc).__name__,
        )

        return None


# ===========================================================================
# PUBLIC API (used by uploader.py)
# ===========================================================================

def source_of(url):
    """Return "diskwala" if the URL is a supported share link, else None."""

    if DiskwalaResolver.validate_share_url(url):
        return "diskwala"

    return None


async def resolve(url):
    return await _resolve_diskwala(url)


async def refresh_url(item):
    return await _refresh_diskwala(item)
