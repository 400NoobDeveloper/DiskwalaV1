#!/usr/bin/env python3

"""
DiskwalaV1 - Browser Recovery V16

Install AFTER fix_r15.py.

Usage:
    python fix_r15.py
    python fix_r16.py

Python 3.11+
"""

import ast
import os
import shutil
import tempfile

from pathlib import Path
from textwrap import dedent, indent


ROOT = Path(__file__).resolve().parent

TARGET = ROOT / "handlers" / "resolver.py"

BACKUP = ROOT / "handlers" / "resolver.py.before-v16"

MARKER = "# DISKWALA_BROWSER_RECOVERY_V16"


INITIALIZATION = r'''
# DISKWALA_BROWSER_RECOVERY_V16

log.info("V16 BROWSER RECOVERY ACTIVE")

v16_file_info = {}

v16_scan_count = 0

v16_successful_clicks = 0

v16_failed_clicks = 0

v16_download_urls = set()

v16_last_scan = {}

v16_seen_http_errors = set()

v16_click_attempts = {}

v16_action_pages = set()


def v16_allowed_url(value):
    try:
        parsed = urlsplit(value)

        return (
            parsed.scheme == "https"
            and parsed.hostname is not None
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
            and _host_matches(parsed.hostname)
        )

    except (ValueError, TypeError, AttributeError):
        return False


def v16_store_candidate(value, source):
    """
    Add a validated download URL to the original resolver.

    Never manufacture a URL from a file identifier.
    """

    if not isinstance(value, str):
        return False

    value = value.strip()

    if not value or len(value) > 32768:
        return False

    if value in failed_urls:
        return False

    if value in v16_download_urls:
        return False

    try:
        if not _valid_file_url(value, share_url):
            log.info(
                "V16 DOWNLOAD URL REJECTED | source=%s",
                source,
            )
            return False

        if not v16_file_info:
            log.info(
                "V16 DOWNLOAD URL SKIPPED | "
                "missing file metadata"
            )
            return False

        info = dict(v16_file_info)

        info["download_url"] = value

        priority = 15

        if value == self.previous_url:
            priority += 200

        existing = candidates.get(value)

        if existing is None or existing["priority"] > priority:
            candidates[value] = {
                "priority": priority,
                "payload": {
                    "fileInfo": info,
                },
                "field": "download_url",
            }

        v16_download_urls.add(value)

        log.info(
            "V16 DOWNLOAD URL ACCEPTED | "
            "source=%s candidates=%d",
            source,
            len(candidates),
        )

        return True

    except Exception as exc:
        log.warning(
            "V16 URL PROCESSING ERROR | type=%s",
            type(exc).__name__,
        )

        return False


def v16_http_diagnostic(response):
    """
    Classify first-party HTTP failures.

    Do not log complete URLs, query strings, tokens,
    cookies, file IDs or response body values.
    """

    try:
        if response.status < 400:
            return

        if not _host_matches(_safe_host(response.url)):
            return

        path = urlsplit(response.url).path.lower()

        categories = (
            "download",
            "file",
            "share",
            "session",
            "auth",
            "account",
            "user",
            "config",
            "token",
            "payment",
            "subscription",
        )

        category = next(
            (
                item
                for item in categories
                if item in path
            ),
            "other",
        )

        key = (
            response.status,
            response.request.method,
            category,
        )

        if key in v16_seen_http_errors:
            return

        v16_seen_http_errors.add(key)

        log.warning(
            "V16 FIRST PARTY HTTP ERROR | "
            "status=%d method=%s category=%s",
            response.status,
            response.request.method,
            category,
        )

    except Exception as exc:
        log.warning(
            "V16 HTTP DIAGNOSTIC ERROR | type=%s",
            type(exc).__name__,
        )
'''


DOWNLOAD_HANDLER = r'''
def v15_download_received(download):
    nonlocal v15_download_events

    v15_download_events += 1

    try:
        value = download.url

        first_party = _host_matches(
            _safe_host(value)
        )

        log.info(
            "V15 DOWNLOAD EVENT | "
            "first_party=%s count=%d",
            first_party,
            v15_download_events,
        )

        source_page = download.page

        if id(source_page) not in v16_action_pages:
            log.info(
                "V16 DOWNLOAD EVENT SKIPPED | "
                "unrelated page"
            )
            return

        if not v15_allowed_page(source_page):
            log.info(
                "V16 DOWNLOAD EVENT SKIPPED | "
                "untrusted page"
            )
            return

        if not isinstance(value, str):
            return

        if value.startswith("blob:"):
            log.info(
                "V16 BLOB DOWNLOAD DETECTED | "
                "no reusable HTTP URL"
            )
            return

        if not value.startswith("https://"):
            return

        v16_store_candidate(
            value,
            "browser_download",
        )

    except Exception as exc:
        log.warning(
            "V16 DOWNLOAD EVENT ERROR | type=%s",
            type(exc).__name__,
        )
'''


CLICK_HANDLER = r'''
async def v15_click_download(current_page):
    nonlocal v16_scan_count
    nonlocal v16_successful_clicks
    nonlocal v16_failed_clicks

    if current_page.is_closed():
        return False

    if not v15_allowed_page(current_page):
        return False

    if has_result():
        return False

    if not v16_file_info:
        return False

    if loop.time() >= deadline:
        return False

    if len(v15_seen_actions) >= 4:
        return False

    v16_scan_count += 1

    frames = list(current_page.frames)

    for frame in frames[:10]:

        if loop.time() >= deadline:
            return False

        if has_result():
            return False

        if frame.is_detached():
            continue

        if not v16_allowed_url(frame.url):
            continue

        try:
            controls = frame.locator(
                "button, "
                "a, "
                "[role='button'], "
                "input[type='button'], "
                "input[type='submit'], "
                "[data-testid*='download' i]"
            )

            # Obtain all relevant control information in one
            # browser evaluation instead of reading individual
            # locators with 500 ms timeouts.

            results = await controls.evaluate_all(
                r"""
                elements => {
                    const result = [];

                    for (let i = 0; i < elements.length; i++) {
                        const el = elements[i];

                        if (!el || !el.isConnected) {
                            continue;
                        }

                        const style = window.getComputedStyle(el);
                        const rect = el.getBoundingClientRect();

                        if (
                            style.display === 'none' ||
                            style.visibility === 'hidden' ||
                            style.opacity === '0' ||
                            rect.width < 2 ||
                            rect.height < 2
                        ) {
                            continue;
                        }

                        const disabled = Boolean(
                            el.disabled ||
                            el.matches(':disabled') ||
                            el.getAttribute('aria-disabled') === 'true'
                        );

                        const values = [
                            el.innerText || '',
                            el.getAttribute('aria-label') || '',
                            el.getAttribute('title') || '',
                            el.getAttribute('value') || '',
                            el.getAttribute('data-testid') || ''
                        ];

                        const labels = values.map(
                            value => value
                                .replace(/\s+/g, ' ')
                                .trim()
                                .slice(0, 180)
                        );

                        result.push({
                            index: i,
                            tag: el.tagName.toLowerCase(),
                            labels: labels,
                            href: el.getAttribute('href') || '',
                            disabled: disabled
                        });

                        if (result.length >= 200) {
                            break;
                        }
                    }

                    return result;
                }
                """
            )

        except PlaywrightError as exc:
            log.info(
                "V16 FRAME SCAN ERROR | type=%s",
                type(exc).__name__,
            )
            continue

        if not isinstance(results, list):
            continue

        matched = []

        download_like = 0
        disabled_count = 0
        rejected_count = 0

        for item in results:

            labels = item.get("labels", [])

            normalized = []

            for label in labels:
                if not isinstance(label, str):
                    continue

                text = label.casefold()

                text = re.sub(
                    r"[_\-]+",
                    " ",
                    text,
                )

                text = re.sub(
                    r"[\u2190-\u21ff\u2600-\u27bf]",
                    " ",
                    text,
                )

                text = " ".join(text.split())

                if text:
                    normalized.append(text)

            if not normalized:
                continue

            combined = " ".join(normalized)

            if "download" not in combined:
                continue

            download_like += 1

            if item.get("disabled"):
                disabled_count += 1
                continue

            # Avoid unrelated controls and paid actions.
            blocked = (
                "download app",
                "download the app",
                "download manager",
                "download apk",
                "install",
                "extension",
                "premium",
                "subscribe",
                "subscription",
                "upgrade",
                "payment",
                "purchase",
                "buy now",
                "advertisement",
                "sign in",
                "log in",
                "login",
                "register",
                "cancel",
                "delete",
                "remove",
            )

            if any(word in combined for word in blocked):
                rejected_count += 1
                continue

            accepted = False

            for text in normalized:

                # Remove common file size suffixes such as:
                # Download (125 MB)
                # Download 1.5 GB
                # Download [450 MiB]

                text = re.sub(
                    r"[\(\[]?\s*"
                    r"\d+(?:[.,]\d+)?\s*"
                    r"(?:bytes?|kb|mb|gb|tb|kib|mib|gib|tib)"
                    r"\s*[\)\]]?",
                    "",
                    text,
                    flags=re.I,
                )

                text = re.sub(
                    r"[^\w\s]",
                    " ",
                    text,
                )

                text = " ".join(text.split())

                allowed = {
                    "download",
                    "download now",
                    "download file",
                    "download this file",
                    "download original",
                    "download original file",
                    "download video",
                    "download audio",
                    "download image",
                    "download document",
                    "download button",
                    "download btn",
                    "direct download",
                    "direct download file",
                    "free download",
                    "start download",
                    "start downloading",
                    "get download link",
                    "generate download link",
                    "create download link",
                    "continue to download",
                    "download to device",
                    "download to computer",
                    "download to your device",
                }

                if text in allowed:
                    accepted = True
                    break

            if not accepted:
                rejected_count += 1
                continue

            href = item.get("href", "")

            if href:
                try:
                    destination = urljoin(
                        frame.url,
                        href,
                    )

                    if not v16_allowed_url(destination):
                        rejected_count += 1
                        continue

                except (ValueError, TypeError):
                    rejected_count += 1
                    continue

            matched.append(item)

        scan_state = (
            len(results),
            download_like,
            len(matched),
            disabled_count,
            rejected_count,
        )

        frame_identity = id(frame)

        if v16_last_scan.get(frame_identity) != scan_state:

            v16_last_scan[frame_identity] = scan_state

            log.info(
                "V16 CONTROL SCAN | "
                "visible=%d download_like=%d "
                "matched=%d disabled=%d rejected=%d",
                len(results),
                download_like,
                len(matched),
                disabled_count,
                rejected_count,
            )

        for item in matched:

            if has_result():
                return False

            remaining = deadline - loop.time()

            if remaining <= 0:
                return False

            if current_page.is_closed():
                return False

            if not v15_allowed_page(current_page):
                return False

            if not v16_allowed_url(frame.url):
                continue

            index = item["index"]

            identity = (
                id(current_page),
                frame.url,
                item["tag"],
                tuple(item.get("labels", [])),
                item.get("href", ""),
            )

            if identity in v15_seen_actions:
                continue

            attempts = v16_click_attempts.get(
                identity,
                0,
            )

            if attempts >= 2:
                continue

            handle = None

            try:
                element = controls.nth(index)

                handle = await element.element_handle(
                    timeout=max(
                        1,
                        min(
                            1000,
                            int(remaining * 1000),
                        ),
                    )
                )

                if handle is None:
                    continue

                # Confirm that the DOM has not replaced the
                # selected control with a different element.

                current = await handle.evaluate(
                    r"""
                    el => ({
                        tag: el.tagName.toLowerCase(),
                        href: el.getAttribute('href') || '',
                        labels: [
                            el.innerText || '',
                            el.getAttribute('aria-label') || '',
                            el.getAttribute('title') || '',
                            el.getAttribute('value') || '',
                            el.getAttribute('data-testid') || ''
                        ].map(
                            value => value
                                .replace(/\s+/g, ' ')
                                .trim()
                                .slice(0, 180)
                        )
                    })
                    """
                )

                if current["tag"] != item["tag"]:
                    continue

                if current["href"] != item["href"]:
                    continue

                if current["labels"] != item["labels"]:
                    continue

                if not await handle.is_visible():
                    continue

                if not await handle.is_enabled():
                    continue

                if not v15_allowed_page(current_page):
                    return False

                if not v16_allowed_url(frame.url):
                    continue

                if has_result():
                    return False

                remaining = deadline - loop.time()

                if remaining <= 0:
                    return False

                v16_click_attempts[identity] = attempts + 1

                v16_action_pages.add(id(current_page))

                log.info(
                    "V15 DOWNLOAD ACTION | "
                    "V16 attempting element=%s attempt=%d",
                    item["tag"],
                    attempts + 1,
                )

                await handle.click(
                    timeout=max(
                        1,
                        min(
                            5000,
                            int(remaining * 1000),
                        ),
                    )
                )

                v15_seen_actions.add(identity)

                v16_successful_clicks += 1

                log.info(
                    "V16 CLICK SUCCESS | "
                    "element=%s total=%d",
                    item["tag"],
                    v16_successful_clicks,
                )

                return True

            except PlaywrightError as exc:

                v16_failed_clicks += 1

                log.warning(
                    "V16 CLICK FAILED | "
                    "type=%s total=%d",
                    type(exc).__name__,
                    v16_failed_clicks,
                )

                if has_result():
                    return True

                continue

            except (TypeError, ValueError, KeyError) as exc:

                log.warning(
                    "V16 CONTROL ERROR | type=%s",
                    type(exc).__name__,
                )

                continue

            finally:
                if handle is not None:
                    try:
                        await handle.dispose()
                    except PlaywrightError:
                        pass

    return False
'''


METADATA_CAPTURE = r'''
if (
    is_metadata
    and len(nodes) == 1
    and isinstance(nodes[0], dict)
):
    v16_file_info.clear()

    v16_file_info.update(nodes[0])

    log.info(
        "V16 FILE METADATA SAVED | "
        "has_name=%s has_size=%s",
        bool(v16_file_info.get("name")),
        bool(v16_file_info.get("size")),
    )
'''


SUMMARY = r'''
log.info(
    "V16 FINAL SUMMARY | "
    "scans=%d clicks=%d failed_clicks=%d "
    "download_events=%d download_urls=%d "
    "candidates=%d attachments=%d",
    v16_scan_count,
    v16_successful_clicks,
    v16_failed_clicks,
    v15_download_events,
    len(v16_download_urls),
    len(candidates),
    len(attachments),
)
'''


def stop(message):
    raise SystemExit(
        f"[V16 ERROR] {message}"
    )


def replace_function(source, name, replacement):

    tree = ast.parse(source)

    matches = [
        node
        for node in ast.walk(tree)
        if isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
            ),
        )
        and node.name == name
    ]

    if len(matches) != 1:
        stop(
            f"Expected one function named {name}, "
            f"found {len(matches)}"
        )

    node = matches[0]

    lines = source.splitlines(keepends=True)

    replacement = indent(
        dedent(replacement).strip("\n"),
        " " * node.col_offset,
    )

    lines[node.lineno - 1:node.end_lineno] = [
        replacement + "\n"
    ]

    return "".join(lines)


def insert_before(source, marker, block):

    lines = source.splitlines(keepends=True)

    matches = [
        index
        for index, line in enumerate(lines)
        if line.strip() == marker
    ]

    if len(matches) != 1:
        stop(
            f"Cannot identify insertion point: {marker}"
        )

    index = matches[0]

    spaces = len(lines[index]) - len(
        lines[index].lstrip()
    )

    formatted = indent(
        dedent(block).strip("\n"),
        " " * spaces,
    )

    lines.insert(
        index,
        formatted + "\n\n",
    )

    return "".join(lines)


def insert_after(source, marker, block):

    lines = source.splitlines(keepends=True)

    matches = [
        index
        for index, line in enumerate(lines)
        if line.strip() == marker
    ]

    if len(matches) != 1:
        stop(
            f"Cannot identify insertion point: {marker}"
        )

    index = matches[0]

    spaces = len(lines[index]) - len(
        lines[index].lstrip()
    )

    formatted = indent(
        dedent(block).strip("\n"),
        " " * spaces,
    )

    lines.insert(
        index + 1,
        "\n" + formatted + "\n",
    )

    return "".join(lines)


def remove_outer_scan_timeout(source):

    tree = ast.parse(source)

    matches = []

    for node in ast.walk(tree):

        if not isinstance(node, ast.AsyncWith):
            continue

        contains_click = any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "v15_click_download"
            for child in ast.walk(node)
        )

        if not contains_click:
            continue

        is_timeout = any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(
                item.context_expr.func,
                ast.Attribute,
            )
            and item.context_expr.func.attr == "timeout"
            for item in node.items
        )

        if is_timeout:
            matches.append(node)

    if len(matches) != 1:
        stop(
            "Cannot identify the V15 scan timeout block."
        )

    node = matches[0]

    lines = source.splitlines(keepends=True)

    replacement = indent(
        "clicked = await v15_click_download(current_page)",
        " " * node.col_offset,
    )

    lines[node.lineno - 1:node.end_lineno] = [
        replacement + "\n"
    ]

    return "".join(lines)


def insert_summary(source):

    tree = ast.parse(source)

    matches = []

    for node in ast.walk(tree):

        if not isinstance(node, ast.Expr):
            continue

        call = node.value

        if not isinstance(call, ast.Call):
            continue

        if not call.args:
            continue

        first = call.args[0]

        if (
            isinstance(first, ast.Constant)
            and isinstance(first.value, str)
            and "V15 BROWSER SUMMARY" in first.value
        ):
            matches.append(node)

    if len(matches) != 1:
        stop(
            "Cannot identify V15 browser summary."
        )

    node = matches[0]

    lines = source.splitlines(keepends=True)

    formatted = indent(
        dedent(SUMMARY).strip("\n"),
        " " * node.col_offset,
    )

    lines.insert(
        node.lineno - 1,
        formatted + "\n\n",
    )

    return "".join(lines)


def install():

    print("=" * 60)
    print("DISKWALA BROWSER RECOVERY V16 INSTALLER")
    print("=" * 60)

    if not TARGET.is_file():
        stop("handlers/resolver.py not found")

    original = TARGET.read_text(
        encoding="utf-8"
    )

    if MARKER in original:

        compile(
            original,
            str(TARGET),
            "exec",
        )

        print("[OK] V16 already installed")
        return

    required = (
        "# DISKWALA_BROWSER_RECOVERY_V15",
        "V15 BROWSER RECOVERY ACTIVE",
        "v15_allowed_page",
        "v15_click_download",
        "v15_download_received",
        "v15_response_received",
        "v15_seen_actions",
        "V15 BROWSER SUMMARY",
        "_valid_file_url",
        "process_response",
        "failed_urls",
        "candidates",
        "attachments",
    )

    for value in required:
        if value not in original:
            stop(
                "V15 compatibility check failed. "
                f"Missing: {value}"
            )

    print("[OK] V15 compatibility verified")

    updated = original

    updated = insert_before(
        updated,
        "v15_seen_actions = set()",
        INITIALIZATION,
    )

    print("[OK] V16 initialization installed")

    updated = insert_after(
        updated,
        "nodes = list(_file_nodes(payload))",
        METADATA_CAPTURE,
    )

    print("[OK] File metadata preservation installed")

    updated = replace_function(
        updated,
        "v15_download_received",
        DOWNLOAD_HANDLER,
    )

    print("[OK] Download event recovery installed")

    updated = replace_function(
        updated,
        "v15_click_download",
        CLICK_HANDLER,
    )

    print("[OK] Dynamic browser control detection installed")

    updated = remove_outer_scan_timeout(
        updated
    )

    print("[OK] Competing scan timeout removed")

    updated = insert_before(
        updated,
        "on_response(response)",
        "v16_http_diagnostic(response)",
    )

    print("[OK] HTTP error diagnostics installed")

    updated = insert_summary(updated)

    print("[OK] V16 browser summary installed")

    expected_markers = (
        MARKER,
        "V16 BROWSER RECOVERY ACTIVE",
        "V16 FILE METADATA SAVED",
        "V16 CONTROL SCAN",
        "V16 CLICK SUCCESS",
        "V16 CLICK FAILED",
        "V16 DOWNLOAD URL ACCEPTED",
        "V16 FIRST PARTY HTTP ERROR",
        "V16 FINAL SUMMARY",
        "V15 DOWNLOAD ACTION",
        "V15 DOWNLOAD EVENT",
    )

    for value in expected_markers:
        if value not in updated:
            stop(
                f"Verification failed: {value}"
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
            f"Python syntax validation failed: {exc}"
        )

    print("[OK] Updated resolver syntax verified")

    if not BACKUP.exists():

        shutil.copy2(
            TARGET,
            BACKUP,
        )

        print("[OK] Original V15 resolver backed up")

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
    print("DISKWALA BROWSER RECOVERY V16 INSTALLED")
    print("=" * 60)

    print("[OK] Browser recovery updated")
    print("[OK] Metadata preservation enabled")
    print("[OK] Download event recovery enabled")
    print("[OK] Dynamic button detection enabled")
    print("[OK] HTTP diagnostics enabled")
    print("[OK] Original URL validation preserved")
    print("[OK] Resolver compilation successful")


if __name__ == "__main__":
    install()
