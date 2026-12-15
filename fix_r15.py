"""
DiskwalaV1 - Browser Recovery V15

Compatible with the inspected V13 resolver.

Features:
- Browser context response monitoring
- Dynamic download button detection
- First-party popup support
- HTTP failure diagnostics
- Download event diagnostics
- Existing validation preserved
- Automatic backup
- Syntax validation
- Idempotent installation
"""

import ast
import os
import shutil
import tempfile

from pathlib import Path
from textwrap import dedent, indent


ROOT = Path(__file__).resolve().parent

TARGET = ROOT / "handlers" / "resolver.py"

BACKUP = ROOT / "handlers" / "resolver.py.before-v15"

MARKER = "# DISKWALA_BROWSER_RECOVERY_V15"


BROWSER_BLOCK = r'''
# DISKWALA_BROWSER_RECOVERY_V15

log.info(
    "V15 BROWSER RECOVERY ACTIVE"
)

v15_seen_actions = set()
v15_download_events = 0
v15_observed_pages = set()


def v15_allowed_page(current_page):
    try:
        parsed = urlsplit(current_page.url)

        return (
            parsed.scheme == "https"
            and parsed.port in (None, 443)
            and _host_matches(parsed.hostname)
        )

    except (ValueError, TypeError, AttributeError):
        return False


def v15_download_received(download):
    nonlocal v15_download_events

    v15_download_events += 1

    try:
        first_party = _host_matches(
            _safe_host(download.url)
        )

        log.info(
            "V15 DOWNLOAD EVENT | "
            "first_party=%s count=%d",
            first_party,
            v15_download_events,
        )

    except Exception:
        log.info(
            "V15 DOWNLOAD EVENT | count=%d",
            v15_download_events,
        )


def v15_register_page(current_page):
    page_id = id(current_page)

    if page_id in v15_observed_pages:
        return

    v15_observed_pages.add(page_id)

    current_page.on(
        "download",
        v15_download_received,
    )

    log.info(
        "V15 PAGE REGISTERED | count=%d",
        len(v15_observed_pages),
    )


def v15_request_failed(request):
    try:
        resource = request.resource_type

        if resource not in (
            "xhr",
            "fetch",
            "document",
            "media",
        ):
            return

        first_party = _host_matches(
            _safe_host(request.url)
        )

        log.warning(
            "V15 REQUEST FAILED | "
            "method=%s resource=%s first_party=%s",
            request.method,
            resource,
            first_party,
        )

    except Exception:
        pass


def v15_response_received(response):
    try:
        request = response.request

        resource = request.resource_type

        status = response.status

        first_party = _host_matches(
            _safe_host(response.url)
        )

        if status >= 400:
            log.warning(
                "V15 HTTP ERROR | "
                "status=%d method=%s resource=%s "
                "first_party=%s metadata=%s",
                status,
                request.method,
                resource,
                first_party,
                _is_temp_info_url(response.url),
            )

        elif (
            first_party
            and resource in (
                "xhr",
                "fetch",
                "document",
                "media",
            )
        ):
            mime = (
                response.headers
                .get("content-type", "")
                .split(";")[0]
                .strip()
                .lower()
            )

            if not re.fullmatch(
                r"[a-z0-9.+-]+/[a-z0-9.+-]+",
                mime,
            ):
                mime = "unknown"

            log.info(
                "V15 NETWORK RESPONSE | "
                "status=%d method=%s resource=%s "
                "mime=%s metadata=%s",
                status,
                request.method,
                resource,
                mime,
                _is_temp_info_url(response.url),
            )

    except Exception as exc:
        log.warning(
            "V15 NETWORK DIAGNOSTIC ERROR | type=%s",
            type(exc).__name__,
        )

    # Preserve original V13 response processing,
    # including URL checks and attachment handling.
    on_response(response)


async def v15_click_download(current_page):
    if current_page.is_closed():
        return False

    if not v15_allowed_page(current_page):
        return False

    selectors = (
        "button",
        "a",
        "[role='button']",
    )

    permitted_labels = {
        "download",
        "download now",
        "download file",
        "direct download",
        "start download",
        "download original",
        "download original file",
        "free download",
    }

    for selector in selectors:
        if has_result():
            return False

        if loop.time() >= deadline:
            return False

        try:
            elements = current_page.locator(selector)

            count = min(
                await elements.count(),
                30,
            )

        except PlaywrightError:
            continue

        for index in range(count):
            if has_result():
                return False

            if loop.time() >= deadline:
                return False

            try:
                element = elements.nth(index)

                if not await element.is_visible():
                    continue

                if not await element.is_enabled():
                    continue

                text = await element.inner_text(
                    timeout=500,
                )

                text = " ".join(
                    text.casefold().split()
                )

                if not text:
                    aria = await element.get_attribute(
                        "aria-label",
                        timeout=500,
                    )

                    text = " ".join(
                        (aria or "").casefold().split()
                    )

                if text not in permitted_labels:
                    continue

                href = await element.get_attribute(
                    "href",
                    timeout=500,
                )

                if href:
                    destination = urljoin(
                        current_page.url,
                        href,
                    )

                    parsed = urlsplit(destination)

                    if parsed.scheme != "https":
                        continue

                    if not _host_matches(parsed.hostname):
                        continue

                    if parsed.port not in (None, 443):
                        continue

                # Recheck the page after asynchronous
                # browser operations.
                if not v15_allowed_page(current_page):
                    return False

                identity = (
                    id(current_page),
                    current_page.url,
                    selector,
                    index,
                    text,
                    href,
                )

                if identity in v15_seen_actions:
                    continue

                # Avoid repeated actions on the same page.
                if len(v15_seen_actions) >= 4:
                    return False

                remaining = deadline - loop.time()

                if remaining <= 0:
                    return False

                log.info(
                    "V15 DOWNLOAD ACTION | "
                    "element=%s label=%s action=%d",
                    selector,
                    text,
                    len(v15_seen_actions) + 1,
                )

                v15_seen_actions.add(identity)

                await element.click(
                    timeout=max(
                        1,
                        min(2000, int(remaining * 1000)),
                    ),
                )

                return True

            except (
                PlaywrightError,
                ValueError,
                TypeError,
            ):
                continue

    return False


v15_register_page(page)

context.on(
    "page",
    v15_register_page,
)

context.on(
    "requestfailed",
    v15_request_failed,
)

context.on(
    "response",
    v15_response_received,
)

try:
    result = await page.goto(
        share_url,
        wait_until="domcontentloaded",
        timeout=30_000,
    )

    if result is not None:
        status = result.status

        log.info(
            "V15 SHARE PAGE | status=%d",
            status,
        )

        if status in (404, 410):
            raise ResolveError(
                "The DiskWala share link is unavailable. "
                "[R13-404]"
            )

        if status in (401, 403):
            raise ResolveError(
                "DiskWala denied access to this file. "
                "[R13-403]"
            )

        if status == 429:
            raise ResolveError(
                "DiskWala is rate limiting requests. "
                "Please try again later. [R13-429]"
            )

        if status >= 500:
            raise ResolveError(
                "DiskWala is temporarily unavailable. "
                "[R13-500]"
            )

    loop = asyncio.get_running_loop()

    deadline = loop.time() + wait_seconds

    initial_wait = min(
        2,
        max(0, deadline - loop.time()),
    )

    if initial_wait:
        await wait_for_result(initial_wait)

    next_action_check = loop.time()

    metadata_reported = False

    while loop.time() < deadline:
        if has_result():
            break

        if (
            metadata_statuses
            and metadata_statuses[-1]
            in (401, 403, 404, 410, 429)
        ):
            break

        if (
            stats["application_error"]
            and not pending
        ):
            break

        if (
            stats["file_nodes"] > 0
            and not stats["url_fields"]
            and not metadata_reported
        ):
            metadata_reported = True

            log.info(
                "V15 METADATA ONLY | "
                "Waiting for a separate download response"
            )

        if (
            loop.time() >= next_action_check
            and len(v15_seen_actions) < 4
        ):
            clicked = False

            for current_page in list(context.pages):
                if current_page.is_closed():
                    continue

                if not v15_allowed_page(current_page):
                    continue

                remaining = deadline - loop.time()

                if remaining <= 0:
                    break

                try:
                    async with asyncio.timeout(
                        min(3, remaining)
                    ):
                        clicked = await v15_click_download(
                            current_page
                        )

                except TimeoutError:
                    clicked = False

                except PlaywrightError:
                    clicked = False

                if clicked:
                    break

            next_action_check = (
                loop.time() + (2.5 if clicked else 1.5)
            )

        await asyncio.sleep(
            min(
                0.25,
                max(0, deadline - loop.time()),
            )
        )

    if has_result():
        await asyncio.sleep(0.75)

    log.info(
        "V15 BROWSER SUMMARY | "
        "pages=%d actions=%d download_events=%d "
        "metadata=%d candidates=%d attachments=%d "
        "http_rejected=%d",
        len(v15_observed_pages),
        len(v15_seen_actions),
        v15_download_events,
        stats["responses"],
        len(candidates),
        len(attachments),
        len(failed_urls),
    )

    context.remove_listener(
        "response",
        v15_response_received,
    )

    context.remove_listener(
        "requestfailed",
        v15_request_failed,
    )

    context.remove_listener(
        "page",
        v15_register_page,
    )

    for current_page in list(context.pages):
        try:
            current_page.remove_listener(
                "download",
                v15_download_received,
            )
        except PlaywrightError:
            pass

'''


def stop(message):
    print()
    print("[V15 ERROR]", message)
    print()
    raise SystemExit(1)


def install():
    print("=" * 60)
    print("DISKWALA BROWSER RECOVERY V15 INSTALLER")
    print("=" * 60)

    if not TARGET.is_file():
        stop("handlers/resolver.py not found")

    original = TARGET.read_text(
        encoding="utf-8"
    )

    if MARKER in original:
        if "V15 BROWSER RECOVERY ACTIVE" not in original:
            stop("Incomplete V15 installation detected")

        compile(
            original,
            str(TARGET),
            "exec",
        )

        print("[OK] V15 already installed")
        return

    required = (
        "class DiskwalaResolver:",
        "async def resolve_with_browser(",
        "async def process_response(",
        "def on_response(",
        "def has_result(",
        "async def wait_for_result(",
        "def _host_matches(",
        "def _safe_host(",
        "def _is_temp_info_url(",
        "V13 RESOLVER START",
        "V13 METADATA ANALYSIS",
    )

    for text in required:
        if text not in original:
            stop(
                "Incompatible resolver. Missing: "
                + text
            )

    print("[OK] Compatible resolver detected")

    start_marker = (
        '            page.on("response", on_response)'
    )

    end_marker = (
        "                # Wait for in-flight "
        "metadata parsing tasks."
    )

    if original.count(start_marker) != 1:
        stop(
            "Original browser listener not found "
            "or appears more than once"
        )

    if original.count(end_marker) != 1:
        stop(
            "Original browser completion block not found"
        )

    start = original.index(start_marker)

    end = original.index(
        end_marker,
        start,
    )

    replacement = indent(
        dedent(BROWSER_BLOCK).strip("\n"),
        " " * 12,
    )

    updated = (
        original[:start]
        + replacement
        + "\n\n"
        + original[end:]
    )

    print("[OK] Browser workflow replaced")

    print("[OK] Context response monitoring added")

    print("[OK] Download action monitoring added")

    print("[OK] HTTP diagnostics added")

    # Report shape for other first-party JSON responses
    # without printing URLs, identifiers or field values.
    json_anchor = (
        "                    nodes = list("
        "_file_nodes(payload))"
    )

    if updated.count(json_anchor) != 1:
        stop(
            "Could not identify JSON processing location"
        )

    extra_diagnostics = '''
                    if (
                        first_party
                        and not is_metadata
                        and isinstance(payload, dict)
                    ):
                        v15_known_fields = {
                            "data",
                            "result",
                            "file",
                            "fileInfo",
                            "download",
                            "downloadUrl",
                            "download_url",
                            "downloadLink",
                            "url",
                            "link",
                            "href",
                            "signedUrl",
                            "signed_url",
                            "presignedUrl",
                            "success",
                            "status",
                            "error",
                            "message",
                            "access",
                            "canDownload",
                            "downloadAllowed",
                        }

                        v15_keys = sorted(
                            key
                            for key in payload
                            if key in v15_known_fields
                        )

                        log.info(
                            "V15 OTHER JSON | "
                            "fields=%s total=%d",
                            ",".join(v15_keys) or "other",
                            len(payload),
                        )

'''

    updated = updated.replace(
        json_anchor,
        extra_diagnostics
        + json_anchor,
        1,
    )

    try:
        ast.parse(
            updated,
            filename=str(TARGET),
        )

        compile(
            updated,
            str(TARGET),
            "exec",
        )

    except SyntaxError as exc:
        stop(
            "Python syntax validation failed: "
            + str(exc)
        )

    print("[OK] Python syntax verified")

    if not BACKUP.exists():
        shutil.copy2(
            TARGET,
            BACKUP,
        )

        print("[OK] Backup created")

    temporary = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=TARGET.parent,
            delete=False,
            suffix=".tmp",
        ) as output:
            output.write(updated)

            output.flush()

            os.fsync(output.fileno())

            temporary = Path(output.name)

        shutil.copymode(
            TARGET,
            temporary,
        )

        os.replace(
            temporary,
            TARGET,
        )

    finally:
        if temporary and temporary.exists():
            temporary.unlink()

    print("=" * 60)
    print("DISKWALA BROWSER RECOVERY V15 INSTALLED")
    print("=" * 60)


if __name__ == "__main__":
    install()
