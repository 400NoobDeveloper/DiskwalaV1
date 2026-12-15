#!/usr/bin/env python3

"""
DiskwalaV1 - Browser Recovery V18.1

Compatible with the existing V15 + V16 + V17
Docker build architecture.

Python 3.11+

Features:
- Extended download control recognition
- Additional interactive HTML selectors
- Accessible label recognition
- File-size-aware label handling
- Protection against application download buttons
- Disabled control detection
- Parent container rejection
- Existing destination validation preservation
- Existing metadata handling preservation
- Existing download event handling preservation
- Offline matcher tests
- Automatic backup
- Atomic resolver update
- Syntax validation
"""

import ast
import os
import re
import shutil
import tempfile

from pathlib import Path
from textwrap import dedent, indent


ROOT = Path(__file__).resolve().parent

TARGET = ROOT / "handlers" / "resolver.py"

BACKUP = ROOT / "handlers" / "resolver.py.before-v18"

MARKER = "# DISKWALA_BROWSER_RECOVERY_V18"


# ============================================================
# V18 classifier
# ============================================================

NEW_CLASSIFIER = r'''
# DISKWALA_BROWSER_RECOVERY_V18

_V18_EXTRA_LABELS = frozenset({
    "download this file",
    "download the file",
    "download your file",
    "download original file",
    "download original file now",
    "download file here",
    "download file directly",
    "download file for free",
    "download this file now",
    "download the file now",
    "download your file now",
    "click to download file",
    "click to download the file",
    "click to download this file",
    "click to download your file",
    "click here to download file",
    "click here to download the file",
    "click here to download this file",
    "click here to download your file",
    "tap to download",
    "tap to download file",
    "tap to download this file",
    "tap here to download",
    "tap here to download file",
    "press to download",
    "press to download file",
    "start file download",
    "start downloading file",
    "start downloading this file",
    "start downloading the file",
    "continue to download file",
    "continue to download this file",
    "continue to download the file",
    "download with browser",
    "download with your browser",
    "download using web browser",
    "download using your browser",
    "download using the browser",
    "download through your browser",
    "download via web browser",
    "download in web browser",
    "download in your browser",
    "download from web browser",
    "download on this device",
    "download to this device",
    "download to my device",
    "download to your computer",
    "download to local device",
    "download to local storage",
    "download to device storage",
    "download directly to device",
    "save file",
    "save this file",
    "save the file",
    "save to device",
    "save to your device",
    "get file",
    "get this file",
    "get the file",
    "free file download",
    "direct file download",
    "download file via browser",
    "download file in browser",
    "download file using browser",
})


_V18_EXTRA_BLOCKED = (
    "download app",
    "download application",
    "download our app",
    "download the app",
    "download android app",
    "download ios app",
    "download apk",
    "download manager",
    "open app",
    "open in app",
    "install app",
    "install application",
    "play store",
    "google play",
    "app store",
    "get the app",
    "desktop client",
    "browser extension",
    "download software",
    "subscription",
    "premium",
    "upgrade",
    "purchase",
    "payment",
    "checkout",
    "sign in",
    "sign up",
    "login",
    "log in",
    "register",
    "authenticate",
    "advertisement",
    "sponsored",
    "watch ad",
    "watch ads",
    "claim reward",
    "delete file",
    "remove file",
    "report file",
    "download history",
    "download settings",
    "cancel download",
    "pause download",
    "stop download",
)


def _v17_classify_control(labels, filename=""):
    """
    V18.1 classifier with backwards-compatible V17 signature.

    Returns:
        accepted, reason, normalized_label
    """

    if not isinstance(labels, (list, tuple)):
        return False, "invalid_labels", ""

    raw_labels = []
    normalized = []

    for value in labels:

        if not isinstance(value, str):
            continue

        raw = _v17_normalize(value)

        if raw:
            raw_labels.append(raw)

        cleaned = _v17_clean_label(
            value,
            filename,
        )

        if cleaned and cleaned not in normalized:
            normalized.append(cleaned)

    if not normalized:
        return False, "empty", ""

    raw_combined = " ".join(raw_labels)

    combined = " ".join(normalized)

    if not re.search(
        r"\b(?:download|downloading|save|get)\b",
        combined,
    ):
        return False, "not_download", ""

    # Preserve existing V17 blocked categories.

    for category, phrases in _V17_BLOCKED_GROUPS.items():

        for phrase in phrases:

            pattern = (
                r"(?<!\w)"
                + re.escape(phrase)
                + r"(?!\w)"
            )

            if re.search(pattern, raw_combined):
                return False, category, ""

    # Additional application, subscription and
    # unrelated-control protection.

    for phrase in _V18_EXTRA_BLOCKED:

        pattern = (
            r"(?<!\w)"
            + re.escape(phrase)
            + r"(?!\w)"
        )

        if re.search(pattern, raw_combined):
            return False, "blocked_action", ""

    # Reject application-related controls even when
    # another attribute contains a valid download label.

    if re.search(
        r"\b(?:app|apk|application|installer)\b",
        raw_combined,
    ):
        return False, "application", ""

    # Reject instructions and unavailable actions.

    if re.search(
        r"\b(?:cannot|unavailable|expired|denied|restricted)\b"
        r"|\b(?:not available|not allowed|not supported)\b",
        raw_combined,
    ):
        return False, "unavailable", ""

    for text in normalized:

        if len(text) > 110:
            continue

        if text in _V17_ALLOWED_LABELS:
            return True, "v17_recognized", text

        if text in _V18_EXTRA_LABELS:
            return True, "v18_recognized", text

        if re.fullmatch(
            r"(?:free |direct |normal |standard )?"
            r"download"
            r"(?: this| your| the| original)?"
            r"(?: file| video| image| audio| document)?"
            r"(?: now| for free| directly)?",
            text,
        ):
            return True, "file_action", text

        if re.fullmatch(
            r"(?:click|tap|press)"
            r"(?: here)?"
            r" to download"
            r"(?: this| your| the)?"
            r"(?: file| video| image| audio| document)?"
            r"(?: now)?",
            text,
        ):
            return True, "interactive_action", text

        if re.fullmatch(
            r"download"
            r"(?: file)?"
            r" (?:in|via|using|through|on|with|from)"
            r" (?:your |the )?"
            r"(?:web )?browser"
            r"(?: now)?",
            text,
        ):
            return True, "browser_action", text

        if re.fullmatch(
            r"(?:get|generate|create)"
            r" (?:a |the )?"
            r"(?:direct )?"
            r"download link",
            text,
        ):
            return True, "link_action", text

        if re.fullmatch(
            r"(?:start|continue)"
            r"(?: to)?"
            r" download(?:ing)?"
            r"(?: this| your| the)?"
            r"(?: file)?",
            text,
        ):
            return True, "start_action", text

        if re.fullmatch(
            r"save"
            r"(?: this| your| the)?"
            r" file"
            r"(?: to (?:your |this )?device)?",
            text,
        ):
            return True, "save_action", text

    return False, "unknown_label", ""
'''


# ============================================================
# Browser selector
# ============================================================

NEW_SELECTOR = """controls = frame.locator(
    "button, "
    "a[href], "
    "[role='button'], "
    "[role='link'], "
    "input[type='button'], "
    "input[type='submit'], "
    "[data-testid*='download' i], "
    "[aria-label*='download' i], "
    "[title*='download' i], "
    "[download], "
    "[onclick], "
    "[tabindex='0']"
)"""


# ============================================================
# Shared browser element inspection
# ============================================================

INSPECT_ELEMENT = r"""
(el) => {
    if (!el || !el.isConnected) {
        return null;
    }

    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();

    if (
        style.display === "none" ||
        style.visibility === "hidden" ||
        Number(style.opacity) === 0 ||
        rect.width < 2 ||
        rect.height < 2 ||
        el.closest("[hidden],[inert]")
    ) {
        return null;
    }

    const tag = el.tagName.toLowerCase();

    const role = (
        el.getAttribute("role") || ""
    ).toLowerCase();

    const hasClick = (
        typeof el.onclick === "function" ||
        el.hasAttribute("onclick")
    );

    const pointer = style.cursor === "pointer";

    const interactive = (
        tag === "button" ||
        (
            tag === "input" &&
            ["submit", "button"].includes(el.type)
        ) ||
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
        )
    );

    const nested = el.querySelectorAll(
        "button,a[href],[role='button']," +
        "[role='link'],input[type='submit']"
    ).length;

    const disabled = Boolean(
        el.disabled ||
        el.matches(":disabled") ||
        el.hasAttribute("disabled") ||
        el.getAttribute("aria-disabled") === "true" ||
        el.closest('[aria-disabled="true"]') ||
        style.pointerEvents === "none"
    );

    const labelledBy = (
        el.getAttribute("aria-labelledby") || ""
    )
        .split(/\s+/)
        .filter(Boolean)
        .map(id => {
            const node = document.getElementById(id);
            return node ? node.textContent : "";
        })
        .join(" ");

    const values = [
        el.innerText || "",
        el.getAttribute("aria-label") || "",
        el.getAttribute("title") || "",
        el.getAttribute("value") || "",
        labelledBy || ""
    ];

    const labels = values.map(
        value => String(value || "")
            .replace(/\s+/g, " ")
            .trim()
            .slice(0, 180)
    );

    return {
        tag: tag,
        labels: labels,
        href: el.getAttribute("href") || "",
        disabled: disabled,
        interactive: interactive,
        nested: nested,
        pointer: pointer,
        onclick: hasClick,
        role: role
    };
}
"""


SCAN_JS = (
    "elements => {\n"
    "    const inspect = " + INSPECT_ELEMENT + ";\n"
    "    const result = [];\n"
    "    for (let i = 0; i < elements.length; i++) {\n"
    "        const item = inspect(elements[i]);\n"
    "        if (!item) continue;\n"
    "        item.index = i;\n"
    "        result.push(item);\n"
    "        if (result.length >= 500) break;\n"
    "    }\n"
    "    return result;\n"
    "}"
)


# ============================================================
# V18 matching logic
# ============================================================

NEW_MATCHER = r'''
matched = []

download_like = 0
disabled_count = 0
rejected_count = 0

filename = str(
    v16_file_info.get("name")
    or v16_file_info.get("fileName")
    or ""
)

for item in results:

    if not isinstance(item, dict):
        continue

    labels = item.get("labels", [])

    if not isinstance(labels, list):
        continue

    combined = " ".join(
        _v17_normalize(label)
        for label in labels
        if isinstance(label, str)
    )

    if not re.search(
        r"\b(?:download|downloading)\b"
        r"|\b(?:save|get) (?:this |the )?file\b"
        r"|\bsave to (?:your )?device\b",
        combined,
    ):
        continue

    download_like += 1

    tag = item.get("tag", "unknown")

    if tag not in {
        "button",
        "a",
        "input",
        "div",
        "span",
    }:
        tag = "other"

    summary = _v17_safe_label_summary(labels)

    if item.get("disabled"):

        disabled_count += 1

        log.info(
            "V18 CONTROL | tag=%s "
            "status=disabled labels=%s",
            tag,
            summary,
        )

        continue

    if not item.get("interactive"):

        rejected_count += 1

        log.info(
            "V18 CONTROL | tag=%s "
            "status=rejected reason=not_interactive "
            "pointer=%s onclick=%s labels=%s",
            tag,
            item.get("pointer"),
            item.get("onclick"),
            summary,
        )

        continue

    if item.get("nested", 0) > 0:

        rejected_count += 1

        log.info(
            "V18 CONTROL | tag=%s "
            "status=rejected reason=parent_container "
            "nested=%d labels=%s",
            tag,
            item.get("nested", 0),
            summary,
        )

        continue

    accepted, reason, recognized = (
        _v17_classify_control(
            labels,
            filename,
        )
    )

    if not accepted:

        rejected_count += 1

        log.info(
            "V18 CONTROL | tag=%s "
            "status=rejected reason=%s "
            "interactive=%s pointer=%s "
            "onclick=%s words=%d labels=%s",
            tag,
            reason,
            item.get("interactive"),
            item.get("pointer"),
            item.get("onclick"),
            len(combined.split()),
            summary,
        )

        continue

    href = item.get("href", "")

    if not isinstance(href, str):

        rejected_count += 1

        continue

    if href:

        try:

            destination = urljoin(
                frame.url,
                href,
            )

            if not v16_allowed_url(destination):

                rejected_count += 1

                log.info(
                    "V18 CONTROL | tag=%s "
                    "status=rejected "
                    "reason=destination_not_allowed",
                    tag,
                )

                continue

        except (
            ValueError,
            TypeError,
            AttributeError,
        ):

            rejected_count += 1

            continue

    log.info(
        "V18 CONTROL | tag=%s "
        "status=accepted reason=%s labels=%s",
        tag,
        reason,
        summary,
    )

    matched.append(item)

if len(matched) > 1:

    log.warning(
        "V18 AMBIGUOUS CONTROLS | count=%d",
        len(matched),
    )

    rejected_count += len(matched)

    matched.clear()

log.info(
    "V18 MATCH SUMMARY | "
    "download_like=%d accepted=%d "
    "disabled=%d rejected=%d",
    download_like,
    len(matched),
    disabled_count,
    rejected_count,
)
'''


# ============================================================
# Installer utilities
# ============================================================

def fail(message):

    raise SystemExit(
        f"[V18 ERROR] {message}"
    )


def parse_source(source):

    try:

        tree = ast.parse(
            source,
            filename=str(TARGET),
        )

        compile(
            source,
            str(TARGET),
            "exec",
        )

        return tree

    except SyntaxError as exc:

        fail(
            f"Resolver syntax validation failed: {exc}"
        )


def get_function(source, name):

    tree = parse_source(source)

    functions = [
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

    if len(functions) != 1:

        fail(
            f"Expected one function named {name}; "
            f"found {len(functions)}."
        )

    return functions[0]


def replace_node(source, node, replacement):

    lines = source.splitlines(
        keepends=True
    )

    padding = " " * node.col_offset

    updated = indent(
        dedent(replacement).strip("\n"),
        padding,
    )

    lines[
        node.lineno - 1:
        node.end_lineno
    ] = [
        updated + "\n"
    ]

    return "".join(lines)


def get_assignment(source, name):

    function = get_function(
        source,
        "v15_click_download",
    )

    found = []

    for node in ast.walk(function):

        if not isinstance(node, ast.Assign):
            continue

        for target in node.targets:

            if (
                isinstance(target, ast.Name)
                and target.id == name
            ):

                found.append(node)

    if len(found) != 1:

        fail(
            f"Expected one assignment to {name}; "
            f"found {len(found)}."
        )

    return found[0]


# ============================================================
# Replace classifier
# ============================================================

def install_classifier(source):

    node = get_function(
        source,
        "_v17_classify_control",
    )

    return replace_node(
        source,
        node,
        NEW_CLASSIFIER,
    )


# ============================================================
# Replace browser selectors
# ============================================================

def install_selector(source):

    node = get_assignment(
        source,
        "controls",
    )

    old = ast.get_source_segment(
        source,
        node,
    )

    if "frame.locator" not in old:

        fail(
            "Unexpected control selector implementation."
        )

    return replace_node(
        source,
        node,
        NEW_SELECTOR,
    )


# ============================================================
# Replace initial browser inspection
# ============================================================

def install_scan(source):

    node = get_assignment(
        source,
        "results",
    )

    old = ast.get_source_segment(
        source,
        node,
    )

    if "controls.evaluate_all" not in old:

        fail(
            "Unexpected browser scan implementation."
        )

    replacement = (
        "results = await controls.evaluate_all(\n"
        f"    {SCAN_JS!r}\n"
        ")"
    )

    return replace_node(
        source,
        node,
        replacement,
    )


# ============================================================
# Replace pre-click control verification
# ============================================================

def install_recheck(source):

    node = get_assignment(
        source,
        "current",
    )

    old = ast.get_source_segment(
        source,
        node,
    )

    if "handle.evaluate" not in old:

        fail(
            "Unexpected pre-click verification implementation."
        )

    replacement = (
        "current = await handle.evaluate(\n"
        f"    {INSPECT_ELEMENT!r}\n"
        ")\n"
        "\n"
        "if not current:\n"
        "    continue\n"
        "\n"
        "if current.get('disabled'):\n"
        "    continue\n"
        "\n"
        "if not current.get('interactive'):\n"
        "    continue\n"
        "\n"
        "if current.get('nested', 0) > 0:\n"
        "    continue"
    )

    return replace_node(
        source,
        node,
        replacement,
    )


# ============================================================
# Replace matcher block
# ============================================================

def install_matcher(source):

    function = get_function(
        source,
        "v15_click_download",
    )

    lines = source.splitlines(
        keepends=True
    )

    starts = []
    ends = []

    for index in range(
        function.lineno - 1,
        function.end_lineno,
    ):

        stripped = lines[index].strip()

        if stripped == "matched = []":

            starts.append(index)

        if stripped == "scan_state = (":

            ends.append(index)

    if len(starts) != 1:

        fail(
            "Cannot identify V17 matcher start."
        )

    if len(ends) != 1:

        fail(
            "Cannot identify V17 matcher end."
        )

    start = starts[0]
    end = ends[0]

    if end <= start:

        fail(
            "Invalid V17 matcher boundaries."
        )

    spaces = (
        len(lines[start])
        - len(lines[start].lstrip())
    )

    replacement = indent(
        dedent(NEW_MATCHER).strip("\n"),
        " " * spaces,
    )

    lines[start:end] = [
        replacement + "\n\n"
    ]

    return "".join(lines)


# ============================================================
# Add startup log
# ============================================================

def install_startup_log(source):

    marker = (
        'log.info("V17 BROWSER RECOVERY ACTIVE")'
    )

    lines = source.splitlines(
        keepends=True
    )

    for index, line in enumerate(lines):

        if line.strip() == marker:

            spaces = (
                len(line)
                - len(line.lstrip())
            )

            lines.insert(
                index + 1,
                " " * spaces
                + 'log.info("V18.1 BROWSER RECOVERY ACTIVE")'
                + "\n",
            )

            return "".join(lines)

    fail(
        "Could not find V17 startup log."
    )


# ============================================================
# Offline matcher tests
# ============================================================

def run_tests(source):

    import unicodedata

    tree = parse_source(source)

    required_functions = {
        "_v17_normalize",
        "_v17_clean_label",
        "_v17_classify_control",
    }

    required_constants = {
        "_V17_ALLOWED_LABELS",
        "_V17_BLOCKED_GROUPS",
        "_V18_EXTRA_LABELS",
        "_V18_EXTRA_BLOCKED",
    }

    selected = []

    for node in tree.body:

        if isinstance(node, ast.FunctionDef):

            if node.name in required_functions:

                selected.append(node)

        elif isinstance(node, ast.Assign):

            if any(
                isinstance(target, ast.Name)
                and target.id in required_constants
                for target in node.targets
            ):

                selected.append(node)

    module = ast.Module(
        body=selected,
        type_ignores=[],
    )

    ast.fix_missing_locations(module)

    namespace = {
        "re": re,
        "unicodedata": unicodedata,
    }

    exec(
        compile(
            module,
            "<v18-matcher-tests>",
            "exec",
        ),
        namespace,
    )

    classify = namespace[
        "_v17_classify_control"
    ]

    valid = [
        ["Download"],
        ["Download Now"],
        ["Download File"],
        ["Download (125 MB)"],
        ["Download 1.5 GB"],
        ["Download This File"],
        ["Download Your File"],
        ["Download Original File"],
        ["Download in Browser"],
        ["Download via Browser"],
        ["Download Using Browser"],
        ["Click Here To Download This File"],
        ["Click Here To Download The File"],
        ["Tap Here To Download File"],
        ["Tap To Download This File"],
        ["Download File Directly"],
        ["Save File"],
        ["Save This File"],
        ["Get File"],
        ["Start Download"],
        ["Direct Download"],
        ["Continue to Download"],
        ["Download example.mp4"],
        ["⬇ Download"],
        ["DOWNLOAD_FILE"],
    ]

    invalid = [
        ["Download App"],
        ["Download APK"],
        ["Install App"],
        ["Download Manager"],
        ["Download Our App"],
        ["Download The App"],
        ["Download Android App"],
        ["Premium Download"],
        ["Login to Download"],
        ["Sign In to Download"],
        ["Subscribe to Download"],
        ["Download Extension"],
        ["Delete File"],
        ["Cancel Download"],
        ["Download Settings"],
        ["Download History"],
        ["Unknown Download Offer"],
        ["Download", "Install App"],
        ["Download is unavailable"],
        ["You cannot download this file"],
    ]

    for labels in valid:

        accepted, reason, _ = classify(
            labels,
            "example.mp4",
        )

        if not accepted:

            fail(
                f"Valid matcher test failed: "
                f"{labels!r}, reason={reason}"
            )

    for labels in invalid:

        accepted, reason, _ = classify(
            labels,
            "example.mp4",
        )

        if accepted:

            fail(
                f"Invalid matcher test accepted: "
                f"{labels!r}, reason={reason}"
            )

    print(
        f"[OK] {len(valid)} positive matcher tests"
    )

    print(
        f"[OK] {len(invalid)} negative matcher tests"
    )


# ============================================================
# Final resolver verification
# ============================================================

def verify(source):

    parse_source(source)

    required_markers = (
        "# DISKWALA_BROWSER_RECOVERY_V15",
        "# DISKWALA_BROWSER_RECOVERY_V16",
        "# DISKWALA_BROWSER_RECOVERY_V17",
        "# DISKWALA_BROWSER_RECOVERY_V18",
        "V18.1 BROWSER RECOVERY ACTIVE",
        "V18 MATCH SUMMARY",
        "V18 CONTROL",
        "v16_file_info.update",
        "v16_store_candidate",
        "v15_download_received",
        "v16_allowed_url",
        "v15_allowed_page",
    )

    for marker in required_markers:

        if marker not in source:

            fail(
                f"Missing resolver marker: {marker}"
            )

    if source.count(MARKER) != 1:

        fail(
            "Invalid V18 installation count."
        )

    click_handler = get_function(
        source,
        "v15_click_download",
    )

    click_source = ast.get_source_segment(
        source,
        click_handler,
    )

    required_click_checks = (
        "_v17_classify_control",
        "controls.evaluate_all",
        "handle.evaluate",
        "handle.click",
        "v16_allowed_url",
        "v15_allowed_page",
        "has_result()",
        "V18 MATCH SUMMARY",
    )

    for check in required_click_checks:

        if check not in click_source:

            fail(
                f"Missing browser recovery check: {check}"
            )

    run_tests(source)

    print("[OK] Resolver syntax verified")
    print("[OK] V15 recovery preserved")
    print("[OK] V16 metadata handling preserved")
    print("[OK] V17 compatibility preserved")
    print("[OK] V18 matcher installed")
    print("[OK] Download event handling preserved")


# ============================================================
# Atomic resolver update
# ============================================================

def write_resolver(source):

    if not BACKUP.exists():

        shutil.copy2(
            TARGET,
            BACKUP,
        )

    temporary_path = None

    try:

        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=TARGET.parent,
            prefix="resolver-v18-",
            suffix=".tmp",
            delete=False,
        ) as temporary:

            temporary_path = Path(
                temporary.name
            )

            temporary.write(source)

            temporary.flush()

            os.fsync(
                temporary.fileno()
            )

        written = temporary_path.read_text(
            encoding="utf-8"
        )

        parse_source(written)

        shutil.copymode(
            TARGET,
            temporary_path,
        )

        os.replace(
            temporary_path,
            TARGET,
        )

    finally:

        if temporary_path is not None:

            temporary_path.unlink(
                missing_ok=True
            )


# ============================================================
# Main installer
# ============================================================

def main():

    print("=" * 65)
    print("DISKWALA BROWSER RECOVERY V18.1")
    print("=" * 65)

    if not TARGET.is_file():

        fail(
            f"Resolver not found: {TARGET}"
        )

    source = TARGET.read_text(
        encoding="utf-8"
    )

    parse_source(source)

    if MARKER in source:

        print(
            "[INFO] V18 already installed."
        )

        verify(source)

        return

    required_versions = (
        "# DISKWALA_BROWSER_RECOVERY_V15",
        "# DISKWALA_BROWSER_RECOVERY_V16",
        "# DISKWALA_BROWSER_RECOVERY_V17",
    )

    for version in required_versions:

        if version not in source:

            fail(
                f"Missing dependency: {version}. "
                "Install V15, V16 and V17 first."
            )

    print("[1/7] Installing V18 classifier")

    source = install_classifier(source)

    print("[2/7] Installing browser selectors")

    source = install_selector(source)

    print("[3/7] Installing browser inspection")

    source = install_scan(source)

    print("[4/7] Installing pre-click verification")

    source = install_recheck(source)

    print("[5/7] Installing V18 matcher")

    source = install_matcher(source)

    print("[6/7] Installing startup log")

    source = install_startup_log(source)

    print("[7/7] Verifying patched resolver")

    verify(source)

    write_resolver(source)

    print("=" * 65)
    print("[SUCCESS] V18.1 PATCH INSTALLED")
    print(f"[INFO] Resolver: {TARGET}")
    print(f"[INFO] Backup: {BACKUP}")
    print("[INFO] Live download testing still required.")
    print("=" * 65)


if __name__ == "__main__":

    main()
