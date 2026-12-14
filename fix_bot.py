"""
DiskwalaV1 - HTTP Recovery V11
Automatic bot.py replacement generator.

Run once:
    python fix_bot.py

The original bot.py is backed up before replacement.
"""

import ast
import os
import shutil
import tempfile

from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent

BOT_FILE = ROOT / "bot.py"

VERSION_MARKER = "DISKWALA_HTTP_RECOVERY_V11 = True"


def info(message):
    print(f"[INFO] {message}")


def success(message):
    print(f"[OK] {message}")


def abort(message):
    raise SystemExit(f"[ERROR] {message}")


def validate_python(source):
    try:
        ast.parse(source)

        compile(
            source,
            str(BOT_FILE),
            "exec",
        )

    except SyntaxError as exc:
        abort(
            f"Syntax validation failed at line "
            f"{exc.lineno}: {exc.msg}"
        )


def replace_once(source, old, new, description):
    count = source.count(old)

    if count != 1:
        abort(
            f"{description}: expected exactly one "
            f"matching block, found {count}. "
            "Your bot.py may be a different version. "
            "The original file has not been changed."
        )

    source = source.replace(old, new, 1)

    success(description)

    return source


def replace_section(
    source,
    start_marker,
    end_marker,
    replacement,
    description,
):
    if source.count(start_marker) != 1:
        abort(
            f"{description}: start marker missing "
            "or duplicated."
        )

    start = source.index(start_marker)

    end = source.find(
        end_marker,
        start + len(start_marker),
    )

    if end < 0:
        abort(
            f"{description}: end marker missing."
        )

    source = (
        source[:start]
        + replacement
        + source[end:]
    )

    success(description)

    return source


def main():
    print("=" * 62)
    print("DISKWALA HTTP RECOVERY V11")
    print("Automatic bot.py replacement")
    print("=" * 62)

    if not BOT_FILE.is_file():
        abort(
            "bot.py was not found. Place fix_bot.py "
            "in the repository root."
        )

    original = BOT_FILE.read_text(
        encoding="utf-8"
    )

    if VERSION_MARKER in original:
        success("Recovery V11 is already installed.")
        return

    validate_python(original)

    required_markers = (
        "def install_http_recovery(",
        "def request_fingerprint(",
        "async def refresh_diskwala_item(",
        "async def improved_fetch(",
        "def improved_check_status(",
        "async def fetch_with_profiles(",
        "async def direct_download(",
        "def v10_error_code(",
        "def v10_error_message(",
        "async def main(",
    )

    for marker in required_markers:
        if marker not in original:
            abort(
                f"Unsupported bot.py version. "
                f"Missing: {marker}"
            )

    success("Compatible bot.py detected.")

    source = original

    # ======================================================
    # 1. Version information
    # ======================================================

    source = replace_once(
        source,
        'VERSION = "6.0"',
        '''VERSION = "11.0"

DISKWALA_HTTP_RECOVERY_V11 = True''',
        "Updated version to V11",
    )

    # ======================================================
    # 2. Improve HTTP 404 diagnostics
    # ======================================================

    source = replace_section(
        source,
        "        if status == 404:",
        "        if status == 520 and ranged:",
        '''        if status == 404:
            response_url = getattr(
                response,
                "url",
                "",
            )

            response_headers = getattr(
                response,
                "headers",
                {},
            ) or {}

            content_type = str(
                response_headers.get(
                    "Content-Type",
                    "unknown",
                )
            ).split(";")[0][:80]

            log.warning(
                "V11 HTTP 404 | "
                "host=%s ranged=%s "
                "content_type=%s",
                safe_host(response_url),
                ranged,
                content_type,
            )

            if ranged:
                log.warning(
                    "V11 RANGE REQUEST REJECTED | "
                    "switching to normal GET"
                )

                raise download._NoRange()

            raise FileNotFoundHTTP(
                "The requested download file "
                "was not found (HTTP 404)."
            )

''',
        "Improved HTTP 404 diagnostics",
    )

    # ======================================================
    # 3. Increase bounded recovery attempts
    # ======================================================

    source = replace_once(
        source,
        '''        refresh_limit = v10_setting(
            "DW_RECOVERY_ATTEMPTS",
            1,
            1,
            2,
        )''',
        '''        refresh_limit = v10_setting(
            "DW_RECOVERY_ATTEMPTS",
            3,
            1,
            5,
        )''',
        "Configured bounded URL refresh attempts",
    )

    # ======================================================
    # 4. Increase resolver timeout
    # ======================================================

    source = replace_once(
        source,
        '''        refresh_timeout = v10_setting(
            "DW_RECOVERY_TIMEOUT",
            25,
            10,
            60,
        )''',
        '''        refresh_timeout = v10_setting(
            "DW_RECOVERY_TIMEOUT",
            45,
            10,
            90,
        )''',
        "Updated resolver timeout",
    )

    # ======================================================
    # 5. Track failed direct download requests
    # ======================================================

    source = replace_once(
        source,
        '''        history = []

        original_size = safe_size(''',
        '''        history = []

        # Local to this download job.
        # Never share failure history between users.
        failed_direct_requests = set()

        original_size = safe_size(''',
        "Added per-download failed request tracking",
    )

    # ======================================================
    # 6. Remember HTTP 404 direct failures
    # ======================================================

    source = replace_once(
        source,
        '''                code = v10_error_code(exc)

                history.append(code)''',
        '''                code = v10_error_code(exc)

                if direct and code == "HTTP_404":
                    fingerprint = request_fingerprint(
                        candidate
                    )

                    failed_direct_requests.add(
                        fingerprint
                    )

                    log.warning(
                        "V11 FAILED REQUEST SAVED | "
                        "stage=%s host=%s "
                        "failed_count=%d",
                        stage,
                        safe_host(candidate.get("url")),
                        len(failed_direct_requests),
                    )

                history.append(code)''',
        "Added HTTP 404 failure tracking",
    )

    # ======================================================
    # 7. Enable HTTP 404 single download fallback
    # ======================================================

    source = replace_once(
        source,
        '''        if last_code not in {
            "SIZE_MISMATCH",
            "HTTP_404",
            "HTTP_400",
            "HTML_RESPONSE",
        }:''',
        '''        if last_code not in {
            "SIZE_MISMATCH",
            "HTTP_400",
            "HTML_RESPONSE",
        }:
            if last_code == "HTTP_404":
                log.warning(
                    "V11 HTTP 404 RECOVERY | "
                    "attempting direct single GET"
                )
''',
        "Enabled single GET fallback for HTTP 404",
    )

    # ======================================================
    # 8. Improve refresh delays
    # ======================================================

    source = replace_once(
        source,
        '''            await asyncio.sleep(
                min(attempt_number, 2)
            )''',
        '''            delay = REFRESH_DELAYS[
                min(
                    attempt_number - 1,
                    len(REFRESH_DELAYS) - 1,
                )
            ]

            log.info(
                "V11 REFRESH DELAY | "
                "attempt=%d delay=%ds",
                attempt_number,
                delay,
            )

            await asyncio.sleep(delay)''',
        "Added incremental refresh delays",
    )

    # ======================================================
    # 9. Prevent repeated failed HTTP 404 requests
    # ======================================================

    source = replace_section(
        source,
        '''            same_request = (
                previous_fingerprint''',
        '''            current = fresh''',
        '''            same_request = (
                previous_fingerprint
                == fresh_fingerprint
            )

            if (
                fresh_fingerprint
                in failed_direct_requests
            ):
                log.warning(
                    "V11 DUPLICATE HTTP 404 REQUEST "
                    "SKIPPED | attempt=%d/%d "
                    "host=%s",
                    attempt_number,
                    refresh_limit,
                    safe_host(fresh_url),
                )

                # Ask the resolver again within the
                # configured refresh budget instead of
                # downloading the same failed request.
                continue

            if same_request:
                if same_request_retried:
                    log.warning(
                        "V11 DUPLICATE REQUEST "
                        "SKIPPED | attempt=%d",
                        attempt_number,
                    )

                    continue

                same_request_retried = True

                log.info(
                    "V11 UNCHANGED REQUEST | "
                    "allowing one bounded retry"
                )

            else:
                log.info(
                    "V11 FRESH REQUEST RECEIVED | "
                    "host=%s",
                    safe_host(fresh_url),
                )

''',
        "Implemented duplicate failed request prevention",
    )

    # ======================================================
    # 10. Preserve the initial error if refresh unavailable
    # ======================================================

    source = replace_once(
        source,
        '''            fail("MISSING_SHARE")''',
        '''            if history and history[-1] == "HTTP_404":
                fail("HTTP_404")

            fail("MISSING_SHARE")''',
        "Preserved HTTP 404 error reporting",
    )

    # ======================================================
    # 11. Recovery startup and diagnostic messages
    # ======================================================

    source = source.replace(
        "V10 ",
        "V11 ",
    )

    source = source.replace(
        "RECOVERY V10",
        "RECOVERY V11",
    )

    source = source.replace(
        "HTTP Recovery V6",
        "HTTP Recovery V11",
    )

    source = source.replace(
        "Recovery V10",
        "Recovery V11",
    )

    source = source.replace(
        "Bounded duplicate URL retry enabled",
        "Failed HTTP 404 request tracking enabled",
    )

    # Keep internal function names compatible.
    # The existing v10_* helper functions remain valid.

    success("Updated recovery diagnostic messages")

    # ======================================================
    # 12. Verify generated source
    # ======================================================

    validate_python(source)

    checks = (
        VERSION_MARKER,
        "failed_direct_requests = set()",
        "V11 HTTP 404 RECOVERY",
        "V11 FRESH REQUEST RECEIVED",
        "V11 FAILED REQUEST SAVED",
        "V11 REFRESH DELAY",
        "async def improved_fetch(",
        "async def main(",
        "async def shutdown(",
        "download.fetch = improved_fetch",
    )

    for marker in checks:
        if marker not in source:
            abort(
                f"Generated code verification failed: "
                f"{marker}"
            )

    success("Generated Python syntax is valid.")

    # ======================================================
    # 13. Backup original bot.py
    # ======================================================

    timestamp = datetime.now(
        timezone.utc
    ).strftime("%Y%m%d_%H%M%S_%f")

    backup = ROOT / (
        f"bot_backup_{timestamp}.py.bak"
    )

    shutil.copy2(
        BOT_FILE,
        backup,
    )

    success(
        f"Original file backed up: {backup.name}"
    )

    # ======================================================
    # 14. Write replacement atomically
    # ======================================================

    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=ROOT,
            prefix=".bot_recovery_",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(source)

            temporary.flush()

            os.fsync(
                temporary.fileno()
            )

            temporary_path = Path(
                temporary.name
            )

        generated = temporary_path.read_text(
            encoding="utf-8"
        )

        validate_python(generated)

        shutil.copymode(
            BOT_FILE,
            temporary_path,
        )

        os.replace(
            temporary_path,
            BOT_FILE,
        )

    finally:
        if (
            temporary_path is not None
            and temporary_path.exists()
        ):
            temporary_path.unlink()

    print()
    print("=" * 62)
    print("DISKWALA RECOVERY V11 INSTALLED")
    print("=" * 62)
    print()
    print(f"Updated file: {BOT_FILE}")
    print(f"Backup file: {backup.name}")
    print()
    print(
        f"Original lines: "
        f"{len(original.splitlines())}"
    )
    print(
        f"Updated lines: "
        f"{len(source.splitlines())}"
    )
    print()
    print("Python syntax validation passed.")
    print("Runtime download testing is still required.")
    print()
    print("Next command:")
    print("python -m py_compile bot.py")
    print()


if __name__ == "__main__":
    main()
