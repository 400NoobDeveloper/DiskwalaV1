"""
DiskWala Resolver V10
Improved browser waiting and media response validation.
"""

import ast
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RESOLVER = ROOT / "handlers" / "resolver.py"

MARKER = "# DISKWALA_RESOLVER_V10"

print("=" * 60)
print("INSTALLING DISKWALA RESOLVER V10")
print("=" * 60)

source = RESOLVER.read_text(encoding="utf-8")

if MARKER in source:
    print("Resolver V10 already installed.")
    raise SystemExit(0)


def replace_section(text, start_marker, end_marker, replacement):
    if text.count(start_marker) != 1:
        raise RuntimeError(
            f"Cannot locate unique section: {start_marker}"
        )

    start = text.index(start_marker)
    end = text.index(end_marker, start)

    return text[:start] + replacement + text[end:]


# ---------------------------------------------------------
# 1. Increase browser resolution timeout
# ---------------------------------------------------------

source = source.replace(
    "    WAIT_SECONDS = 8\n",
    "    WAIT_SECONDS = 30\n",
)

source = source.replace(
    "    WAIT_SECONDS = 60\n",
    "    WAIT_SECONDS = 30\n",
)

source = source.replace(
    "timeout=15_000,",
    "timeout=30_000,",
)

print("[OK] Browser timeout updated")


# ---------------------------------------------------------
# 2. Prevent unverified requests becoming download URLs
# ---------------------------------------------------------

request_handler = '''
            async def on_request(request):
                captured_requests.append(request.url)

'''

source = replace_section(
    source,
    "            async def on_request(request):",
    "            async def on_response(response):",
    request_handler,
)

print("[OK] Request validation updated")


# ---------------------------------------------------------
# 3. Improve response capture
# ---------------------------------------------------------

response_handler = '''
            async def on_response(response):
                try:
                    url = response.url
                    status = response.status

                    captured_responses.append(url)

                    content_type = (
                        response.headers
                        .get("content-type", "")
                        .split(";")[0]
                        .strip()
                        .lower()
                    )

                    is_metadata = _is_temp_info_url(url)

                    if is_metadata:
                        log.info(
                            "V10 metadata response | status=%d type=%s",
                            status,
                            content_type,
                        )

                    if not 200 <= status < 300:
                        return

                    if not _is_http_url(url):
                        return

                    # Capture successful media responses only.
                    if (
                        not is_metadata
                        and (
                            content_type.startswith("video/")
                            or content_type.startswith("audio/")
                            or (
                                content_type == "application/octet-stream"
                                and (
                                    "attachment" in response.headers.get(
                                        "content-disposition", ""
                                    ).lower()
                                    or response.request.resource_type
                                    == "media"
                                )
                            )
                        )
                    ):
                        if url not in captured_media_urls:
                            captured_media_urls.append(url)

                            log.info(
                                "V10 media response captured | type=%s",
                                content_type,
                            )

                        return

                    # Inspect metadata and JSON responses.
                    if not (
                        is_metadata
                        or "json" in content_type
                    ):
                        return

                    length = response.headers.get(
                        "content-length", ""
                    )

                    if length.isdigit() and int(length) > 4194304:
                        return

                    try:
                        payload = await response.json()
                    except Exception:
                        if is_metadata:
                            log.warning(
                                "V10 metadata was not valid JSON"
                            )
                        return

                    if not isinstance(payload, (dict, list)):
                        return

                    entry = {
                        "url": url,
                        "payload": payload,
                        "headers": dict(response.headers),
                    }

                    if is_metadata:
                        captured_temp_info.append(entry)

                        log.info(
                            "V10 metadata captured | direct_url=%s",
                            bool(_find_url(payload)),
                        )

                    else:
                        captured_payloads.append(entry)

                except asyncio.CancelledError:
                    raise

                except Exception as exc:
                    log.warning(
                        "V10 response processing failed | error=%s",
                        type(exc).__name__,
                    )

'''

source = replace_section(
    source,
    "            async def on_response(response):",
    '            page.on("request", on_request)',
    response_handler,
)

print("[OK] Response capture updated")


# ---------------------------------------------------------
# 4. Improve browser waiting
# ---------------------------------------------------------

browser_wait = '''
                loop = asyncio.get_running_loop()
                deadline = loop.time() + self.WAIT_SECONDS

                def metadata_ready():
                    for entry in reversed(captured_temp_info):
                        payload = entry.get("payload")

                        if _find_url(payload):
                            return True

                    return False

                async def wait_for_metadata(seconds):
                    until = min(
                        deadline,
                        loop.time() + seconds,
                    )

                    while loop.time() < until:
                        if metadata_ready():
                            return True

                        await asyncio.sleep(0.25)

                    return metadata_ready()

                ready = await wait_for_metadata(3)

                selectors = (
                    "button:has-text('Download')",
                    "a:has-text('Download')",
                    "button:has-text('Play')",
                    "button:has-text('Watch')",
                    "a:has-text('Play')",
                    "a:has-text('Watch')",
                )

                if not ready and not captured_media_urls:
                    for selector in selectors:
                        if loop.time() >= deadline:
                            break

                        if metadata_ready() or captured_media_urls:
                            break

                        try:
                            element = page.locator(selector).first

                            if not await element.is_visible():
                                continue

                            if not await element.is_enabled():
                                continue

                            await element.click(timeout=2000)
                            await wait_for_metadata(2)

                        except asyncio.CancelledError:
                            raise

                        except Exception:
                            continue

                media_seen_at = None

                while loop.time() < deadline:
                    if metadata_ready():
                        break

                    if captured_media_urls:
                        if media_seen_at is None:
                            media_seen_at = loop.time()

                        if loop.time() - media_seen_at >= 3:
                            break

                    await asyncio.sleep(0.25)

                log.info(
                    "V10 RESOLVER COMPLETE | metadata=%d json=%d media=%d",
                    len(captured_temp_info),
                    len(captured_payloads),
                    len(captured_media_urls),
                )

'''

wait_start = "                # Speed V8: return as soon as useful"

if wait_start not in source:
    wait_start = "                await page.wait_for_timeout(5_000)"

source = replace_section(
    source,
    wait_start,
    "            except PlaywrightTimeoutError as exc:",
    browser_wait,
)

print("[OK] Browser waiting logic updated")


# ---------------------------------------------------------
# 5. Improve fallback selection
# ---------------------------------------------------------

selection = '''
        # Prefer URLs from DiskWala metadata.

        for entry in reversed(captured_temp_info):
            payload = entry["payload"]
            direct_url = _find_url(payload)

            if direct_url:
                log.info("V10 metadata URL selected")

                return _build_item(
                    share_url=share_url,
                    payload=payload if isinstance(payload, dict) else {},
                    direct_url=direct_url,
                    cookies=cookies,
                )

        # Prefer successful media responses over unrelated JSON.

        if captured_media_urls:
            payload = {}

            if captured_temp_info:
                payload = captured_temp_info[-1]["payload"]

            if not isinstance(payload, dict):
                payload = {}

            for direct_url in reversed(captured_media_urls):
                if _is_temp_info_url(direct_url):
                    continue

                path = urlparse(direct_url).path.lower()

                if path.endswith((".m3u8", ".mpd")):
                    continue

                log.info("V10 successful media response selected")

                return _build_item(
                    share_url=share_url,
                    payload=payload,
                    direct_url=direct_url,
                    cookies=cookies,
                )

        # Check file-specific JSON responses.

        file_keys = {
            "fileInfo",
            "file_info",
            "downloadUrl",
            "download_url",
            "downloadLink",
            "download_link",
            "directUrl",
            "direct_url",
            "fileUrl",
            "file_url",
        }

        for entry in reversed(captured_payloads):
            host = urlparse(entry["url"]).hostname

            if not _host_matches(host):
                continue

            payload = entry["payload"]

            for node in _walk(payload):
                if not file_keys.intersection(node.keys()):
                    continue

                direct_url = _find_url(node)

                if not direct_url:
                    continue

                if _is_temp_info_url(direct_url):
                    continue

                log.info("V10 file JSON response selected")

                return _build_item(
                    share_url=share_url,
                    payload=node,
                    direct_url=direct_url,
                    cookies=cookies,
                )

        log.warning(
            "V10 RESOLVER EMPTY | metadata=%d json=%d media=%d",
            len(captured_temp_info),
            len(captured_payloads),
            len(captured_media_urls),
        )

        if captured_temp_info:
            raise ResolveError(
                "DiskWala returned file metadata but no usable "
                "download URL. Please try again later."
            )

        raise ResolveError(
            "DiskWala did not return file information. "
            "The file may be unavailable or access may be restricted."
        )

'''

source = replace_section(
    source,
    "        # 1. Best result: fileInfo.url from temp_info.",
    "    async def resolve(self, share_url):",
    selection,
)

print("[OK] Download URL fallback updated")


# ---------------------------------------------------------
# 6. Avoid logging private share URLs
# ---------------------------------------------------------

source = source.replace(
    'log.info("Opening DiskWala share page: %s", share_url)',
    'log.info("Opening DiskWala share page")',
)

source = source.rstrip() + "\n\n" + MARKER + "\n"


# ---------------------------------------------------------
# 7. Validate and install
# ---------------------------------------------------------

ast.parse(source, filename=str(RESOLVER))
compile(source, str(RESOLVER), "exec")

backup = RESOLVER.with_suffix(".py.v10.bak")
shutil.copy2(RESOLVER, backup)

temporary = RESOLVER.with_suffix(".py.tmp")
temporary.write_text(source, encoding="utf-8")

os.replace(temporary, RESOLVER)

print("=" * 60)
print("DISKWALA RESOLVER V10 INSTALLED")
print("Browser waiting: 30 seconds")
print("Media response validation: enabled")
print("Metadata waiting: enabled")
print("JSON fallback: enabled")
print("Syntax validation: passed")
print("=" * 60)
