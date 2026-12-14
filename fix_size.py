"""
DiskwalaV1 - File Size Recovery V7

Correct inaccurate metadata extraction and route HTTP
size conflicts through the existing URL recovery system.

Run:
    python fix_size.py

Restore:
    python fix_size.py --restore
"""

import ast
import os
import shutil
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent

DOWNLOAD = ROOT / "handlers" / "download.py"
RESOLVER = ROOT / "handlers" / "resolver.py"
BOT = ROOT / "bot.py"

FILES = (DOWNLOAD, RESOLVER)

BACKUP_DIR = ROOT / ".size_fix_backup"

MARKER = "# DISKWALA_FILE_SIZE_RECOVERY_V7"


# ============================================================
# Replacement metadata parser
# ============================================================

NEW_SIZE_FUNCTION = '''
def _find_size(payload, direct_url=None):
    """
    Extract a credible exact file size in bytes.

    Priority:
        1. Metadata belonging to the selected URL.
        2. Explicit file information.
        3. Top-level file metadata.

    Zero means that the size is unknown. The downloader
    can then determine the size from the HTTP response.
    """

    def parse_bytes(value):
        if isinstance(value, bool):
            return 0

        if isinstance(value, int):
            return value if value > 0 else 0

        if isinstance(value, float):
            if value.is_integer() and 0 < value < 2**53:
                return int(value)

            return 0

        if isinstance(value, str):
            value = value.strip()

            if (
                value.isascii()
                and value.isdecimal()
                and len(value) <= 20
            ):
                result = int(value)
                return result if result > 0 else 0

        return 0

    def read_size(node):
        if not isinstance(node, dict):
            return 0

        # Explicit byte fields have the highest priority.
        groups = (
            (
                "size_bytes",
                "sizeBytes",
                "sizebytes",
                "file_size_bytes",
                "fileSizeBytes",
                "bytes",
            ),
            (
                "file_size",
                "fileSize",
                "filesize",
            ),
            (
                "size",
            ),
        )

        for group in groups:
            values = set()

            for key in group:
                number = parse_bytes(node.get(key))

                if number:
                    values.add(number)

            if len(values) == 1:
                return values.pop()

            if len(values) > 1:
                log.warning(
                    "Conflicting file size metadata: %s",
                    sorted(values),
                )
                return 0

        return 0

    if not isinstance(payload, (dict, list)):
        return 0

    url_keys = tuple(dict.fromkeys(
        tuple(DIRECT_URL_KEYS) + (
            "downloadURL",
            "direct_download_url",
            "directDownloadUrl",
        )
    ))

    nodes = [
        node for node in _walk(payload)
        if isinstance(node, dict)
    ]

    selected_url = str(direct_url or "").strip()

    # Prefer metadata attached to the selected URL.
    if selected_url:
        matched = []

        for node in nodes:
            for key in url_keys:
                value = node.get(key)

                if (
                    isinstance(value, str)
                    and value.strip() == selected_url
                ):
                    matched.append(node)
                    break

        if matched:
            sizes = {
                read_size(node)
                for node in matched
            }
            sizes.discard(0)

            if len(sizes) == 1:
                result = sizes.pop()

                log.info(
                    "URL-associated file size: %d bytes",
                    result,
                )

                return result

            if len(sizes) > 1:
                log.warning(
                    "Conflicting sizes for selected URL."
                )
                return 0

    # Consider explicit file metadata only.
    file_nodes = []

    for node in nodes:
        for key in (
            "fileInfo",
            "file_info",
            "file",
        ):
            child = node.get(key)

            if isinstance(child, dict):
                file_nodes.append(child)

    if file_nodes:
        sizes = set()

        for node in file_nodes:
            number = read_size(node)

            if number:
                sizes.add(number)

        if len(sizes) == 1:
            return sizes.pop()

        if len(sizes) > 1:
            log.warning(
                "Multiple file sizes found; "
                "waiting for HTTP information."
            )
            return 0

    # Avoid recursively selecting unrelated metadata.
    if isinstance(payload, dict):
        result = read_size(payload)

        if result:
            return result

    log.info(
        "No reliable file size found in metadata."
    )

    return 0
'''


# ============================================================
# Utility functions
# ============================================================

def read_source(path):
    return path.read_text(encoding="utf-8")


def check_files():
    for path in (DOWNLOAD, RESOLVER, BOT):
        if not path.is_file():
            raise RuntimeError(
                f"Required project file not found: {path}"
            )


def validate_python(source, path):
    ast.parse(source, filename=str(path))

    compile(
        source,
        str(path),
        "exec",
    )


def atomic_write(path, source):
    temporary = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".diskwala_",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary = Path(file.name)

            file.write(source)
            file.flush()
            os.fsync(file.fileno())

        shutil.copymode(path, temporary)

        os.replace(temporary, path)

    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def find_function(tree, name):
    matches = [
        node
        for node in tree.body
        if isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef),
        )
        and node.name == name
    ]

    if len(matches) != 1:
        raise RuntimeError(
            f"Expected exactly one function: {name}"
        )

    return matches[0]


def apply_edits(source, edits):
    lines = source.splitlines(keepends=True)

    for start, end, replacement in sorted(
        edits,
        key=lambda edit: edit[0],
        reverse=True,
    ):
        lines[start:end] = [
            replacement.rstrip("\n") + "\n"
        ]

    return "".join(lines)


def backup_path(path):
    return BACKUP_DIR / path.relative_to(ROOT)


def create_backups():
    for path in FILES:
        backup = backup_path(path)

        backup.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        if not backup.exists():
            shutil.copy2(path, backup)

            print(
                f"[BACKUP] {path.relative_to(ROOT)}"
            )


def restore_backups():
    backups = [
        (path, backup_path(path))
        for path in FILES
    ]

    for path, backup in backups:
        if not backup.is_file():
            raise RuntimeError(
                f"Backup missing: {backup}"
            )

    for path, backup in backups:
        original = read_source(backup)

        validate_python(original, path)
        atomic_write(path, original)

        print(
            f"[RESTORED] {path.relative_to(ROOT)}"
        )

    print("Original files restored successfully.")


# ============================================================
# Resolver patch
# ============================================================

def patch_resolver(source):
    if MARKER in source:
        print("[SKIP] Resolver already patched.")
        return source

    tree = ast.parse(source)

    size_function = find_function(
        tree,
        "_find_size",
    )

    build_function = find_function(
        tree,
        "_build_item",
    )

    edits = [
        (
            size_function.lineno - 1,
            size_function.end_lineno,
            NEW_SIZE_FUNCTION.strip(),
        )
    ]

    size_assignments = []

    for node in ast.walk(build_function):
        if not isinstance(node, ast.Assign):
            continue

        if not isinstance(node.value, ast.Call):
            continue

        function = node.value.func

        if not (
            isinstance(function, ast.Name)
            and function.id == "_find_size"
        ):
            continue

        if any(
            isinstance(target, ast.Name)
            and target.id == "size"
            for target in node.targets
        ):
            size_assignments.append(node)

    if len(size_assignments) != 1:
        raise RuntimeError(
            "Unsupported resolver: could not locate "
            "the original size extraction."
        )

    assignment = size_assignments[0]

    indent = " " * assignment.col_offset

    edits.append(
        (
            assignment.lineno - 1,
            assignment.end_lineno,
            indent + "size = _find_size(payload, direct_url)",
        )
    )

    result = apply_edits(source, edits)

    result += "\n\n" + MARKER + "\n"

    validate_python(result, RESOLVER)

    print("[OK] Metadata size extraction updated.")

    return result


# ============================================================
# Downloader patch
# ============================================================

def error_message(node):
    if not isinstance(node, ast.Raise):
        return None

    call = node.exc

    if not isinstance(call, ast.Call):
        return None

    if not isinstance(call.func, ast.Name):
        return None

    if call.func.id != "DownloadError":
        return None

    if not call.args:
        return None

    value = call.args[0]

    if isinstance(value, ast.Constant):
        if isinstance(value.value, str):
            return value.value

    return None


def patch_download(source):
    if MARKER in source:
        print("[SKIP] Downloader already patched.")
        return source

    tree = ast.parse(source)

    single = find_function(tree, "_single")
    fetch = find_function(tree, "fetch")

    edits = []

    single_matches = 0
    parallel_matches = 0

    single_messages = {
        "The downloaded file size does not match "
        "the expected size.",

        "The server returned a different "
        "file size than expected.",
    }

    parallel_messages = {
        "The resolved file size does not "
        "match the download server.",
    }

    # --------------------------------------------------------
    # Single connection HTTP size recovery
    # --------------------------------------------------------

    for node in ast.walk(single):
        message = error_message(node)

        if message not in single_messages:
            continue

        indent = " " * node.col_offset

        replacement = (
            f'{indent}log.warning(\n'
            f'{indent}    "SIZE CONFLICT | '
            f'expected=%d received=%d '
            f'host=%s status=%d",\n'
            f'{indent}    expected,\n'
            f'{indent}    length,\n'
            f'{indent}    response.url.host,\n'
            f'{indent}    response.status,\n'
            f'{indent})\n'
            f'{indent}raise LinkExpired(\n'
            f'{indent}    "The download server returned "\n'
            f'{indent}    "a conflicting file size. "\n'
            f'{indent}    "A fresh download URL is required. "\n'
            f'{indent}    f"Expected {{expected}} bytes; "\n'
            f'{indent}    f"received {{length}} bytes."\n'
            f'{indent})'
        )

        edits.append(
            (
                node.lineno - 1,
                node.end_lineno,
                replacement,
            )
        )

        single_matches += 1

    # --------------------------------------------------------
    # Parallel download HTTP size recovery
    # --------------------------------------------------------

    for node in ast.walk(fetch):
        message = error_message(node)

        if message not in parallel_messages:
            continue

        indent = " " * node.col_offset

        replacement = (
            f'{indent}log.warning(\n'
            f'{indent}    "PROBE SIZE CONFLICT | '
            f'metadata=%d http=%d",\n'
            f'{indent}    metadata_size,\n'
            f'{indent}    size,\n'
            f'{indent})\n'
            f'{indent}if is_diskwala:\n'
            f'{indent}    raise LinkExpired(\n'
            f'{indent}        "DiskWala file metadata "\n'
            f'{indent}        "does not match the server. "\n'
            f'{indent}        "A fresh URL is required."\n'
            f'{indent}    )\n'
            f'{indent}raise DownloadError(\n'
            f'{indent}    "The resolved file size "\n'
            f'{indent}    "does not match the server."\n'
            f'{indent})'
        )

        edits.append(
            (
                node.lineno - 1,
                node.end_lineno,
                replacement,
            )
        )

        parallel_matches += 1

    if single_matches != 1:
        raise RuntimeError(
            "Unsupported download.py version: "
            "expected one single-download size check, "
            f"found {single_matches}."
        )

    if parallel_matches > 1:
        raise RuntimeError(
            "Multiple parallel size checks found."
        )

    result = apply_edits(source, edits)

    result += "\n\n" + MARKER + "\n"

    validate_python(result, DOWNLOAD)

    print(
        "[OK] Single connection size recovery installed."
    )

    if parallel_matches:
        print(
            "[OK] Parallel size recovery installed."
        )
    else:
        print(
            "[INFO] No separate parallel metadata "
            "conflict check found."
        )

    return result


# ============================================================
# Local resolver regression tests
# ============================================================

def run_resolver_tests(source):
    tree = ast.parse(source)

    required = {
        "_walk",
        "_find_size",
    }

    functions = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in required
    ]

    if len(functions) != len(required):
        raise RuntimeError(
            "Cannot locate resolver test functions."
        )

    import logging

    namespace = {
        "log": logging.getLogger("size-test"),
        "DIRECT_URL_KEYS": (
            "url",
            "download_url",
            "downloadUrl",
            "direct_url",
            "file_url",
        ),
    }

    module = ast.Module(
        body=functions,
        type_ignores=[],
    )

    exec(
        compile(
            module,
            "<resolver-tests>",
            "exec",
        ),
        namespace,
    )

    find_size = namespace["_find_size"]

    url = "https://example.invalid/file.mp4"

    tests = [
        (
            {"size": 123456},
            123456,
            "Integer byte size",
        ),
        (
            {"size": "987654321"},
            987654321,
            "String byte size",
        ),
        (
            {"length": 120},
            0,
            "Ignore generic length",
        ),
        (
            {"size": 12.75},
            0,
            "Ignore fractional size",
        ),
        (
            {"size": "125 MB"},
            0,
            "Ignore formatted size",
        ),
        (
            {"size": True},
            0,
            "Ignore boolean size",
        ),
        (
            {"size": -500},
            0,
            "Ignore negative size",
        ),
        (
            {
                "size": 50,
                "sizeBytes": 52428800,
            },
            52428800,
            "Explicit byte field priority",
        ),
        (
            {
                "length": 120,
                "fileInfo": {
                    "size": 8000000,
                },
            },
            8000000,
            "Nested file metadata",
        ),
        (
            {
                "thumbnail": {
                    "size": 4550,
                },
                "fileInfo": {
                    "url": url,
                    "size": 50000000,
                },
            },
            50000000,
            "Ignore thumbnail size",
        ),
        (
            {
                "thumbnail": {
                    "size": 4550,
                },
            },
            0,
            "Ignore unrelated nested size",
        ),
        (
            {
                "files": [
                    {
                        "url": "https://example.invalid/a",
                        "size": 100,
                    },
                    {
                        "url": url,
                        "size": 200,
                    },
                ],
            },
            200,
            "Select matching URL size",
        ),
        (
            {},
            0,
            "Unknown metadata size",
        ),
    ]

    print()
    print("Running local metadata tests...")

    for payload, expected, description in tests:
        actual = find_size(payload, url)

        if actual != expected:
            raise RuntimeError(
                f"TEST FAILED: {description}: "
                f"expected={expected}, actual={actual}"
            )

        print(f"[PASS] {description}")

    print(
        f"All {len(tests)} metadata tests passed."
    )


# ============================================================
# Installation
# ============================================================

def main():
    print("=" * 65)
    print("DiskwalaV1 - File Size Recovery V7")
    print("=" * 65)

    check_files()

    if "--restore" in sys.argv:
        restore_backups()
        return

    original_download = read_source(DOWNLOAD)
    original_resolver = read_source(RESOLVER)

    if (
        MARKER in original_download
        and MARKER in original_resolver
    ):
        print("File size recovery already installed.")

        run_resolver_tests(original_resolver)

        return

    # Prepare all changes before modifying files.
    patched_download = patch_download(
        original_download
    )

    patched_resolver = patch_resolver(
        original_resolver
    )

    validate_python(
        patched_download,
        DOWNLOAD,
    )

    validate_python(
        patched_resolver,
        RESOLVER,
    )

    run_resolver_tests(patched_resolver)

    create_backups()

    try:
        atomic_write(
            DOWNLOAD,
            patched_download,
        )

        atomic_write(
            RESOLVER,
            patched_resolver,
        )

    except BaseException:
        print(
            "Installation failed. Rolling back..."
        )

        atomic_write(
            DOWNLOAD,
            original_download,
        )

        atomic_write(
            RESOLVER,
            original_resolver,
        )

        raise

    print()
    print("=" * 65)
    print("FILE SIZE RECOVERY INSTALLED")
    print("=" * 65)
    print("Modified: handlers/download.py")
    print("Modified: handlers/resolver.py")
    print("Backup: .size_fix_backup/")
    print("Original video validation preserved.")
    print("Existing download integrity checks preserved.")
    print("Restart your bot to activate the changes.")
    print("=" * 65)


if __name__ == "__main__":
    try:
        main()

    except Exception as exc:
        print()
        print("=" * 65)
        print("PATCH INSTALLATION FAILED")
        print("=" * 65)
        print(f"{type(exc).__name__}: {exc}")
        sys.exit(1)
