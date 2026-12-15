"""
DiskwalaV1 - Resolver V18 automatic patch
Target: Public V13 resolver implementation
Python: 3.11+

Usage:
    python fix_resolver_v18.py
"""

import ast
import shutil
import sys
import textwrap
from pathlib import Path


ROOT = Path(__file__).resolve().parent

TARGET = ROOT / "handlers" / "resolver.py"

BACKUP = ROOT / "handlers" / "resolver.py.v13.backup"

MARKER = "# DISKWALA_V18_CONTROL_ENGINE"


CONTROL_ENGINE = r'''
# DISKWALA_V18_CONTROL_ENGINE

_V18_INSPECT_CONTROLS = r"""
() => {
    const normalize = (value) => {
        return String(value || "")
            .toLowerCase()
            .replace(/\s+/g, " ")
            .trim();
    };

    const clean = (value) => {
        return normalize(value)
            .replace(
                /\(?\s*\d+(?:\.\d+)?\s*(?:bytes?|kb|mb|gb|tb|kib|mib|gib|tib)\s*\)?/gi,
                " "
            )
            .replace(/[^a-z0-9\s]/g, " ")
            .replace(/\s+/g, " ")
            .trim();
    };

    const blocked = /\b(app|application|apk|install|android|ios|premium|upgrade|subscribe|advertisement|sponsored|login|register|extension|software)\b/i;

    const accepted = /^(?:download|download now|download file|download this file|download the file|download original|download original file|free download|direct download|save file|get file|click here to download|click here to download file|click here to download this file|click here to download the file|click to download|click to download file|click to download this file|click to download the file)$/i;

    const selector = [
        "button",
        "a[href]",
        "[role='button']",
        "[role='link']",
        "input[type='button']",
        "input[type='submit']",
        "[onclick]",
        "[tabindex='0']",
        "[download]",
        "[aria-label]",
        "[title]",
        "div",
        "span"
    ].join(",");

    const elements = Array.from(
        document.querySelectorAll(selector)
    );

    const matches = [];

    const stats = {
        scanned: elements.length,
        visible: 0,
        download_like: 0,
        application: 0,
        disabled: 0,
        parent: 0,
        unknown: 0,
        external: 0,
        not_interactive: 0,
        accepted: 0
    };

    const diagnostics = [];

    document.querySelectorAll(
        "[data-diskwala-v18]"
    ).forEach(el => {
        el.removeAttribute("data-diskwala-v18");
    });

    for (const el of elements) {
        const tag = el.tagName.toLowerCase();

        const rawText = (
            el.innerText ||
            el.value ||
            ""
        );

        const rawAria = (
            el.getAttribute("aria-label") || ""
        );

        const rawTitle = (
            el.getAttribute("title") || ""
        );

        const text = clean(rawText);
        const aria = clean(rawAria);
        const title = clean(rawTitle);

        const labels = [
            text,
            aria,
            title
        ].filter(Boolean);

        const combined = labels.join(" ");

        if (
            !/\b(download|get file|save file)\b/i.test(combined)
        ) {
            continue;
        }

        const rect = el.getBoundingClientRect();
        const style = getComputedStyle(el);

        if (
            rect.width < 2 ||
            rect.height < 2 ||
            style.display === "none" ||
            style.visibility === "hidden" ||
            Number(style.opacity) === 0 ||
            el.closest("[hidden],[inert]")
        ) {
            continue;
        }

        stats.visible++;
        stats.download_like++;

        const role = normalize(
            el.getAttribute("role")
        );

        const hasClick =
            typeof el.onclick === "function" ||
            el.hasAttribute("onclick");

        const pointer =
            style.cursor === "pointer";

        const interactive =
            tag === "button" ||
            tag === "input" ||
            (
                tag === "a" &&
                el.hasAttribute("href")
            ) ||
            role === "button" ||
            role === "link" ||
            hasClick ||
            (
                pointer &&
                el.tabIndex === 0
            );

        const disabled =
            el.matches(":disabled") ||
            el.hasAttribute("disabled") ||
            el.getAttribute("aria-disabled") === "true" ||
            style.pointerEvents === "none" ||
            !!el.closest('[aria-disabled="true"]');

        const nestedControls =
            el.querySelectorAll(
                "button,a[href],[role='button'],input[type='submit']"
            ).length;

        const record = (reason) => {
            if (diagnostics.length >= 12) {
                return;
            }

            diagnostics.push({
                tag: tag,
                role: (
                    role === "button" ||
                    role === "link"
                ) ? role : "other",
                reason: reason,
                interactive: interactive,
                pointer: pointer,
                onclick: hasClick,
                disabled: disabled,
                nested: nestedControls,
                words: text.split(/\s+/).filter(Boolean).length,
                has_file: /\bfile\b/i.test(combined),
                has_download: /\bdownload\b/i.test(combined)
            });
        };

        if (blocked.test(combined)) {
            stats.application++;
            record("application");
            continue;
        }

        if (disabled) {
            stats.disabled++;
            record("disabled");
            continue;
        }

        if (nestedControls > 0) {
            stats.parent++;
            record("parent_container");
            continue;
        }

        if (!interactive) {
            stats.not_interactive++;
            record("not_interactive");
            continue;
        }

        if (tag === "a") {
            try {
                const target = new URL(
                    el.href,
                    location.href
                );

                if (
                    !["http:", "https:"].includes(target.protocol) ||
                    target.origin !== location.origin ||
                    target.username ||
                    target.password
                ) {
                    stats.external++;
                    record("external_destination");
                    continue;
                }
            } catch {
                stats.external++;
                record("invalid_destination");
                continue;
            }
        }

        if (
            text.length > 100 ||
            (text && !accepted.test(text))
        ) {
            stats.unknown++;
            record("unknown_visible_label");
            continue;
        }

        if (!labels.some(label => accepted.test(label))) {
            stats.unknown++;
            record("unknown_label");
            continue;
        }

        let score = 50;

        if (tag === "button") {
            score += 30;
        }

        if (role === "button") {
            score += 20;
        }

        if (el.hasAttribute("download")) {
            score += 25;
        }

        if (/\bfile\b/.test(text)) {
            score += 15;
        }

        if (hasClick) {
            score += 10;
        }

        if (pointer) {
            score += 5;
        }

        const marker =
            "v18-" + matches.length;

        el.setAttribute(
            "data-diskwala-v18",
            marker
        );

        matches.push({
            marker: marker,
            tag: tag,
            score: score
        });

        stats.accepted++;
        record("accepted");
    }

    matches.sort(
        (a, b) => b.score - a.score
    );

    return {
        stats: stats,
        matches: matches,
        diagnostics: diagnostics
    };
}
"""


async def _v18_scan_controls(page):
    if page.is_closed():
        return []

    try:
        result = await asyncio.wait_for(
            page.evaluate(
                _V18_INSPECT_CONTROLS
            ),
            timeout=5,
        )

    except asyncio.CancelledError:
        raise

    except Exception as exc:
        log.warning(
            "V18 SCAN ERROR | type=%s",
            type(exc).__name__,
        )
        return []

    stats = result.get("stats", {})

    log.info(
        "V18 CONTROL SCAN | "
        "scanned=%d visible_like=%d "
        "accepted=%d disabled=%d "
        "application=%d parent=%d "
        "unknown=%d external=%d "
        "not_interactive=%d",
        stats.get("scanned", 0),
        stats.get("visible", 0),
        stats.get("accepted", 0),
        stats.get("disabled", 0),
        stats.get("application", 0),
        stats.get("parent", 0),
        stats.get("unknown", 0),
        stats.get("external", 0),
        stats.get("not_interactive", 0),
    )

    for entry in result.get("diagnostics", []):
        log.info(
            "V18 CONTROL | "
            "tag=%s role=%s reason=%s "
            "interactive=%s pointer=%s "
            "onclick=%s disabled=%s "
            "nested=%d words=%d "
            "has_file=%s has_download=%s",
            entry.get("tag"),
            entry.get("role"),
            entry.get("reason"),
            entry.get("interactive"),
            entry.get("pointer"),
            entry.get("onclick"),
            entry.get("disabled"),
            entry.get("nested", 0),
            entry.get("words", 0),
            entry.get("has_file"),
            entry.get("has_download"),
        )

    return result.get("matches", [])


async def _v18_download_action(
    page,
    deadline,
    has_result,
    metadata_statuses,
):
    loop = asyncio.get_running_loop()

    scans = 0
    clicks = 0
    failures = 0

    log.info(
        "V18 CONTROL ENGINE START"
    )

    try:
        while loop.time() < deadline:
            if page.is_closed():
                break

            if has_result():
                return True

            if (
                metadata_statuses
                and metadata_statuses[-1]
                in (401, 403, 404, 410, 429)
            ):
                log.warning(
                    "V18 STOP | metadata_status=%s",
                    metadata_statuses[-1],
                )
                break

            scans += 1

            remaining = deadline - loop.time()

            if remaining <= 0:
                break

            try:
                matches = await asyncio.wait_for(
                    _v18_scan_controls(page),
                    timeout=remaining,
                )

            except asyncio.TimeoutError:
                break

            if has_result():
                return True

            if not matches:
                remaining = deadline - loop.time()

                if remaining > 0:
                    await asyncio.sleep(
                        min(1.0, remaining)
                    )

                continue

            match = matches[0]

            marker = match.get("marker", "")

            if not re.fullmatch(
                r"v18-\d+",
                marker,
            ):
                continue

            control = page.locator(
                f'[data-diskwala-v18="{marker}"]'
            )

            try:
                if await control.count() != 1:
                    await asyncio.sleep(0.3)
                    continue

                if not await control.is_visible():
                    await asyncio.sleep(0.3)
                    continue

                if not await control.is_enabled():
                    await asyncio.sleep(0.3)
                    continue

                if has_result():
                    return True

                remaining_ms = int(
                    (deadline - loop.time()) * 1000
                )

                if remaining_ms <= 0:
                    break

                log.info(
                    "V18 DOWNLOAD ACTION | "
                    "tag=%s score=%d",
                    match.get("tag"),
                    match.get("score", 0),
                )

                await control.click(
                    timeout=min(
                        3000,
                        remaining_ms,
                    ),
                )

                clicks += 1

                log.info(
                    "V18 DOWNLOAD CLICK SUCCESS"
                )

                # Do not repeatedly click the same control.
                # Allow existing response listeners to finish.

                while loop.time() < deadline:
                    if has_result():
                        return True

                    if page.is_closed():
                        break

                    await asyncio.sleep(0.25)

                return has_result()

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                failures += 1

                log.warning(
                    "V18 CLICK ERROR | "
                    "type=%s failures=%d",
                    type(exc).__name__,
                    failures,
                )

                if failures >= 3:
                    break

                await asyncio.sleep(0.5)

        return has_result()

    finally:
        log.info(
            "V18 ACTION SUMMARY | "
            "scans=%d clicks=%d "
            "failed_clicks=%d result=%s",
            scans,
            clicks,
            failures,
            has_result(),
        )

'''


REPLACEMENT = """
ready = await wait_for_result(
    min(
        3,
        max(0, deadline - loop.time()),
    )
)

if not ready:
    ready = await _v18_download_action(
        page=page,
        deadline=deadline,
        has_result=has_result,
        metadata_statuses=metadata_statuses,
    )

"""


def abort(message):
    print()
    print("=" * 60)
    print("PATCH STOPPED")
    print("=" * 60)
    print(message)
    print()
    print("Original resolver was not overwritten.")
    sys.exit(1)


def get_function_names(source):
    tree = ast.parse(source)

    return {
        node.name
        for node in tree.body
        if isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef),
        )
    }


def main():
    print("=" * 60)
    print("DiskwalaV1 Resolver V18 Automatic Patch")
    print("=" * 60)

    if not TARGET.exists():
        abort(
            "handlers/resolver.py was not found. "
            "Run this script from the repository root."
        )

    original = TARGET.read_text(
        encoding="utf-8"
    )

    if MARKER in original:
        print("V18 control engine is already installed.")
        return

    try:
        ast.parse(original)

    except SyntaxError as exc:
        abort(
            f"Existing resolver has a syntax error: {exc}"
        )

    incompatible_markers = (
        "V17 CONTROL",
        "V17 MATCH SUMMARY",
        "V16 CONTROL SCAN",
        "V16 FINAL SUMMARY",
    )

    if any(
        marker in original
        for marker in incompatible_markers
    ):
        abort(
            "Detected a newer V16/V17 resolver. "
            "This patch targets the public V13 source only. "
            "Do not downgrade your deployed resolver."
        )

    required_markers = (
        "async def wait_for_result(seconds):",
        "def has_result():",
        'page.on("response", on_response)',
        "ready = await wait_for_result(3)",
        "metadata_statuses",
        "selectors = (",
        "while loop.time() < deadline:",
    )

    missing = [
        marker
        for marker in required_markers
        if marker not in original
    ]

    if missing:
        abort(
            "Resolver source is incompatible. "
            "Missing required patch markers:\n"
            + "\n".join(missing)
        )

    start_marker = (
        "                ready = await wait_for_result(3)"
    )

    end_marker = (
        "                while loop.time() < deadline:"
    )

    start = original.find(start_marker)

    if start < 0:
        abort("Could not find the action block start.")

    end = original.find(
        end_marker,
        start + len(start_marker),
    )

    if end < 0:
        abort("Could not find the action block end.")

    old_block = original[start:end]

    expected_actions = (
        "selectors = (",
        "await element.click(",
        "for selector in selectors:",
    )

    if not all(
        action in old_block
        for action in expected_actions
    ):
        abort(
            "The existing action block differs from "
            "the expected V13 implementation."
        )

    new_block = textwrap.indent(
        textwrap.dedent(REPLACEMENT).lstrip("\n"),
        " " * 16,
    )

    updated = (
        original[:start]
        + new_block
        + "\n"
        + original[end:]
    )

    updated += "\n\n"
    updated += CONTROL_ENGINE
    updated += "\n"

    try:
        ast.parse(updated)

        compile(
            updated,
            str(TARGET),
            "exec",
        )

    except SyntaxError as exc:
        abort(
            f"Generated resolver failed syntax validation: {exc}"
        )

    original_functions = get_function_names(
        original
    )

    updated_functions = get_function_names(
        updated
    )

    lost_functions = (
        original_functions - updated_functions
    )

    if lost_functions:
        abort(
            "Patch would remove existing functions: "
            + ", ".join(sorted(lost_functions))
        )

    if BACKUP.exists():
        abort(
            f"Backup already exists: {BACKUP}. "
            "Inspect it before applying another patch."
        )

    shutil.copy2(
        TARGET,
        BACKUP,
    )

    temporary = TARGET.with_name(
        "resolver.py.v18.tmp"
    )

    try:
        temporary.write_text(
            updated,
            encoding="utf-8",
        )

        written = temporary.read_text(
            encoding="utf-8"
        )

        compile(
            written,
            str(TARGET),
            "exec",
        )

        temporary.replace(TARGET)

    except Exception:
        temporary.unlink(
            missing_ok=True
        )
        raise

    print()
    print("V18 patch installed successfully.")
    print()
    print(f"Updated file: {TARGET}")
    print(f"Backup file:  {BACKUP}")
    print()
    print(
        "Original functions preserved:",
        len(original_functions),
    )
    print(
        "Updated function count:",
        len(updated_functions),
    )
    print()
    print("Python syntax validation passed.")
    print("Runtime testing is still required.")
    print("=" * 60)


if __name__ == "__main__":
    main()
