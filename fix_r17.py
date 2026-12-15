#!/usr/bin/env python3

"""
DiskwalaV1 - Browser Recovery V17

Install after V15 and V16.

Improvements:
- Flexible download button recognition
- Unicode normalization
- Filename-aware matching
- Individual rejection diagnostics
- Safe diagnostic output
- Existing destination validation
- Existing download recovery preservation
- Automatic syntax validation
- Idempotent installation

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

BACKUP = ROOT / "handlers" / "resolver.py.before-v17"

MARKER = "# DISKWALA_BROWSER_RECOVERY_V17"


# ============================================================
# V17 label matching helpers
# ============================================================

HELPERS = r'''
# DISKWALA_BROWSER_RECOVERY_V17

import unicodedata


def _v17_normalize(value):
    """Normalize browser control labels."""

    if not isinstance(value, str):
        return ""

    value = unicodedata.normalize(
        "NFKC",
        value,
    )

    value = value.casefold()

    value = re.sub(
        r"[\u200b-\u200f\u2060\ufeff]",
        "",
        value,
    )

    value = re.sub(
        r"[_\-]+",
        " ",
        value,
    )

    value = re.sub(
        r"[^\w\s]",
        " ",
        value,
    )

    return " ".join(value.split())


def _v17_clean_label(value, filename=""):
    """Remove filename and file-size decorations."""

    if not isinstance(value, str):
        return ""

    value = unicodedata.normalize(
        "NFKC",
        value,
    ).casefold()

    if isinstance(filename, str) and filename.strip():

        filename = unicodedata.normalize(
            "NFKC",
            filename.strip(),
        ).casefold()

        if len(filename) >= 3:
            value = value.replace(
                filename,
                " ",
            )

    value = re.sub(
        r"(?<!\w)"
        r"\d+(?:[.,]\d+)?\s*"
        r"(?:bytes?|kb|mb|gb|tb|kib|mib|gib|tib)"
        r"(?!\w)",
        " ",
        value,
        flags=re.I,
    )

    return _v17_normalize(value)


_V17_ALLOWED_LABELS = frozenset({
    "download",
    "download now",
    "download file",
    "download file now",
    "download this file",
    "download your file",
    "download the file",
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
    "download directly",
    "free download",
    "free download now",
    "download for free",
    "download free",
    "download free now",
    "download file for free",
    "start download",
    "start download now",
    "start downloading",
    "start file download",
    "get download link",
    "get direct download link",
    "generate download link",
    "generate direct download link",
    "create download link",
    "continue to download",
    "continue download",
    "download to device",
    "download to computer",
    "download to your device",
    "download on browser",
    "download in browser",
    "download via browser",
    "download through browser",
    "download from browser",
    "download using browser",
    "browser download",
    "web download",
    "download via web",
    "download on web",
    "normal download",
    "standard download",
    "download original quality",
    "click to download",
    "click here to download",
    "click here to download file",
    "download this video",
    "download this image",
    "download this document",
    "download to local storage",
    "save and download",
    "file download",
    "download link",
    "download slowly",
    "slow download",
    "download anyway",
})


_V17_BLOCKED_GROUPS = {
    "application": (
        "download app",
        "download the app",
        "download our app",
        "download application",
        "download apk",
        "download manager",
        "open in app",
        "get the app",
        "install",
        "play store",
        "app store",
        "google play",
        "extension",
        "android app",
        "ios app",
        "desktop app",
    ),

    "subscription": (
        "premium",
        "subscribe",
        "subscription",
        "upgrade",
        "purchase",
        "payment",
        "buy now",
        "paid download",
        "checkout",
    ),

    "authentication": (
        "sign in",
        "sign up",
        "log in",
        "login",
        "register",
        "create account",
        "authenticate",
    ),

    "advertisement": (
        "advertisement",
        "sponsored",
        "watch ad",
        "watch ads",
        "claim reward",
    ),

    "unrelated": (
        "cancel",
        "delete",
        "remove",
        "report",
        "logout",
        "log out",
        "download history",
        "download settings",
        "download statistics",
    ),
}


def _v17_safe_label_summary(values):
    """
    Return only recognized diagnostic words.

    No URLs, filenames, IDs, query strings or arbitrary
    browser text are exposed in application logs.
    """

    vocabulary = {
        "download",
        "downloads",
        "downloading",
        "file",
        "free",
        "now",
        "direct",
        "original",
        "browser",
        "web",
        "video",
        "audio",
        "image",
        "document",
        "app",
        "application",
        "android",
        "ios",
        "apk",
        "install",
        "premium",
        "fast",
        "slow",
        "standard",
        "normal",
        "button",
        "link",
        "generate",
        "create",
        "start",
        "continue",
        "click",
        "here",
        "device",
        "computer",
        "login",
        "sign",
        "register",
        "open",
        "manager",
        "store",
        "play",
        "subscribe",
        "advertisement",
        "with",
        "without",
        "using",
        "via",
        "in",
        "on",
        "to",
        "for",
        "your",
        "this",
        "the",
        "get",
        "save",
    }

    result = []

    for value in values:

        text = _v17_normalize(value)

        tokens = []

        for token in text.split()[:16]:

            if token in vocabulary:
                tokens.append(token)

            elif token.isdigit():
                tokens.append("<number>")

            else:
                tokens.append("<other>")

        if tokens:
            summarized = " ".join(tokens)

            if summarized not in result:
                result.append(summarized)

    return " | ".join(result[:4])[:240] or "unknown"


def _v17_classify_control(labels, filename=""):
    """
    Return:
        accepted, reason, normalized_label
    """

    normalized = []

    for label in labels:

        if not isinstance(label, str):
            continue

        text = _v17_clean_label(
            label,
            filename,
        )

        if text:
            normalized.append(text)

    if not normalized:
        return False, "empty", ""

    combined = " ".join(normalized)

    if "download" not in combined:
        return False, "not_download", ""

    for category, phrases in _V17_BLOCKED_GROUPS.items():

        for phrase in phrases:

            pattern = (
                r"(?<!\w)"
                + re.escape(phrase)
                + r"(?!\w)"
            )

            if re.search(pattern, combined):
                return False, category, ""

    for text in normalized:

        if text in _V17_ALLOWED_LABELS:
            return True, "recognized", text

        # Additional narrowly defined browser-download forms.

        if re.fullmatch(
            r"(?:free |direct |normal |standard )?"
            r"download"
            r"(?: this| your| the)?"
            r"(?: file| video| image| audio| document)?"
            r"(?: now| for free)?",
            text,
        ):
            return True, "file_action", text

        if re.fullmatch(
            r"download"
            r"(?: file)?"
            r" (?:in|via|using|through|on)"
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

    return False, "unknown_label", ""
'''


# ============================================================
# V17 replacement for V16 selection logic
# ============================================================

MATCHER = r'''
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

    if "download" not in combined:
        continue

    download_like += 1

    tag = item.get("tag", "unknown")

    if tag not in {
        "a",
        "button",
        "input",
        "div",
        "span",
    }:
        tag = "other"

    summary = _v17_safe_label_summary(
        labels
    )

    if item.get("disabled"):

        disabled_count += 1

        log.info(
            "V17 CONTROL | "
            "tag=%s status=disabled labels=%s",
            tag,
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
            "V17 CONTROL | "
            "tag=%s status=rejected "
            "reason=%s labels=%s",
            tag,
            reason,
            summary,
        )

        continue

    href = item.get("href", "")

    if not isinstance(href, str):

        rejected_count += 1

        log.info(
            "V17 CONTROL | "
            "tag=%s status=rejected "
            "reason=invalid_href",
            tag,
        )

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
                    "V17 CONTROL | "
                    "tag=%s status=rejected "
                    "reason=destination_not_allowed "
                    "labels=%s",
                    tag,
                    summary,
                )

                continue

        except (
            ValueError,
            TypeError,
            AttributeError,
        ):

            rejected_count += 1

            log.info(
                "V17 CONTROL | "
                "tag=%s status=rejected "
                "reason=invalid_destination",
                tag,
            )

            continue

    log.info(
        "V17 CONTROL | "
        "tag=%s status=accepted "
        "reason=%s labels=%s",
        tag,
        reason,
        summary,
    )

    matched.append(item)

log.info(
    "V17 MATCH SUMMARY | "
    "download_like=%d accepted=%d "
    "disabled=%d rejected=%d",
    download_like,
    len(matched),
    disabled_count,
    rejected_count,
)
'''


# ============================================================
# Installer
# ============================================================

def fail(message):
    raise SystemExit(
        f"[V17 ERROR] {message}"
    )


def get_function(source, name):

    tree = ast.parse(source)

    found = [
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

    if len(found) != 1:
        fail(
            f"Expected exactly one {name} function. "
            f"Found {len(found)}."
        )

    return found[0]


def verify_source(source):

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

    except SyntaxError as exc:

        fail(
            f"Syntax verification failed: {exc}"
        )

    return tree


def insert_helpers(source):

    tree = ast.parse(source)

    matches = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name == "DiskwalaResolver"
    ]

    if len(matches) != 1:
        fail(
            "Cannot identify DiskwalaResolver class."
        )

    node = matches[0]

    lines = source.splitlines(
        keepends=True
    )

    lines.insert(
        node.lineno - 1,
        dedent(HELPERS).strip("\n") + "\n\n",
    )

    return "".join(lines)


def replace_matcher(source):

    function = get_function(
        source,
        "v15_click_download",
    )

    lines = source.splitlines(
        keepends=True
    )

    start_matches = []
    end_matches = []

    for index in range(
        function.lineno - 1,
        function.end_lineno,
    ):

        text = lines[index].strip()

        if text == "matched = []":
            start_matches.append(index)

        if text == "scan_state = (":
            end_matches.append(index)

    if len(start_matches) != 1:
        fail(
            "Cannot identify V16 matcher start."
        )

    if len(end_matches) != 1:
        fail(
            "Cannot identify V16 matcher end."
        )

    start = start_matches[0]
    end = end_matches[0]

    if end <= start:

        fail(
            "Invalid matcher boundaries."
        )

    spaces = (
        len(lines[start])
        - len(lines[start].lstrip())
    )

    replacement = indent(
        dedent(MATCHER).strip("\n"),
        " " * spaces,
    )

    lines[start:end] = [
        replacement + "\n\n"
    ]

    return "".join(lines)


def insert_startup_log(source):

    marker = (
        'log.info("V16 BROWSER RECOVERY ACTIVE")'
    )

    if source.count(marker) != 1:
        fail(
            "Cannot identify V16 startup log."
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
                + 'log.info("V17 BROWSER RECOVERY ACTIVE")'
                + "\n",
            )

            return "".join(lines)

    fail(
        "V16 startup insertion failed."
    )


def run_helper_tests():

    import re

    namespace = {
        "re": re,
    }

    exec(
        compile(
            dedent(HELPERS),
            "<v17-helper-tests>",
            "exec",
        ),
        namespace,
    )

    classify = namespace[
        "_v17_classify_control"
    ]

    valid_cases = [
        ["Download"],
        ["Download Now"],
        ["Download (125 MB)"],
        ["Download 1.5 GB"],
        ["Download File"],
        ["Download for Free"],
        ["Download via Browser"],
        ["Download in Browser"],
        ["Download Using Browser"],
        ["Download on Web"],
        ["Download File Now"],
        ["Continue to Download"],
        ["Direct Download"],
        ["Get Download Link"],
        ["Download to Your Device"],
        ["Start Download"],
        ["Free Download Now"],
        ["Download example.mp4"],
        ["⬇ Download"],
        ["DOWNLOAD_FILE"],
    ]

    invalid_cases = [
        ["Download App"],
        ["Download APK"],
        ["Install App"],
        ["Download Manager"],
        ["Premium Download"],
        ["Subscribe to Download"],
        ["Login to Download"],
        ["Sign In to Download"],
        ["Download Extension"],
        ["Download Advertisement"],
        ["Delete File"],
        ["Download History"],
        ["Download Settings"],
        ["Unknown Download Offer"],
        ["Download", "Install App"],
    ]

    for labels in valid_cases:

        accepted, reason, _ = classify(
            labels,
            "example.mp4",
        )

        if not accepted:

            fail(
                f"Valid label test failed: "
                f"{labels}, reason={reason}"
            )

    for labels in invalid_cases:

        accepted, reason, _ = classify(
            labels,
            "example.mp4",
        )

        if accepted:

            fail(
                f"Unsafe label accepted: "
                f"{labels}, reason={reason}"
            )

    print(
        f"[OK] {len(valid_cases)} valid label tests"
    )

    print(
        f"[OK] {len(invalid_cases)} rejection tests"
    )


def install():

    print("=" * 60)
    print("DISKWALAV1 BROWSER RECOVERY V17")
    print("=" * 60)

    if not TARGET.is_file():
        fail(
            "handlers/resolver.py was not found."
        )

    source = TARGET.read_text(
        encoding="utf-8"
    )

    if MARKER in source:

        verify_source(source)

        run_helper_tests()

        print("[OK] V17 already installed")

        return

    required = (
        "# DISKWALA_BROWSER_RECOVERY_V15",
        "# DISKWALA_BROWSER_RECOVERY_V16",
        "V16 BROWSER RECOVERY ACTIVE",
        "v15_click_download",
        "v16_file_info",
        "v16_allowed_url",
        "v16_store_candidate",
        "V16 CONTROL SCAN",
        "v16_successful_clicks",
        "v16_failed_clicks",
    )

    for marker in required:

        if marker not in source:

            fail(
                f"Missing V16 requirement: {marker}"
            )

    print("[OK] V15 and V16 verified")

    verify_source(source)

    print("[OK] Original syntax verified")

    run_helper_tests()

    updated = insert_helpers(source)

    print("[OK] V17 helper functions installed")

    updated = replace_matcher(updated)

    print("[OK] Flexible button matcher installed")

    updated = insert_startup_log(updated)

    print("[OK] V17 startup logging installed")

    verify_source(updated)

    print("[OK] Updated syntax verified")

    required_markers = (
        MARKER,
        "V17 BROWSER RECOVERY ACTIVE",
        "V17 CONTROL",
        "V17 MATCH SUMMARY",
        "_v17_normalize",
        "_v17_clean_label",
        "_v17_classify_control",
        "_v17_safe_label_summary",
        "V16 CLICK SUCCESS",
        "V16 DOWNLOAD URL ACCEPTED",
    )

    for marker in required_markers:

        if marker not in updated:

            fail(
                f"Updated resolver missing: {marker}"
            )

    if updated.count(MARKER) != 1:
        fail(
            "Duplicate V17 installation detected."
        )

    if not BACKUP.exists():

        shutil.copy2(
            TARGET,
            BACKUP,
        )

        print("[OK] Original resolver backup created")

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
    print("DISKWALAV1 V17 INSTALLED SUCCESSFULLY")
    print("=" * 60)

    print("[OK] Flexible download matching enabled")
    print("[OK] Unicode normalization enabled")
    print("[OK] Filename-aware matching enabled")
    print("[OK] Individual rejection reasons enabled")
    print("[OK] Safe control diagnostics enabled")
    print("[OK] Original destination checks preserved")
    print("[OK] Download recovery preserved")
    print("[OK] Resolver syntax verified")


if __name__ == "__main__":
    install()
