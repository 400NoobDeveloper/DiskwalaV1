"""
DiskwalaV1 - Resolver V14
Automatic metadata extraction upgrade.

Run:
    python fix_r14.py

Features:
    - Preserves existing resolver functionality
    - Adds nested download URL extraction
    - Supports additional URL field formats
    - Retains existing URL validation
    - Preserves signed URL query parameters
    - Creates a backup before modification
    - Checks Python syntax before writing
"""

import ast
import os
import shutil
import sys
import tempfile

from pathlib import Path


ROOT = Path(__file__).resolve().parent

TARGET = ROOT / "handlers" / "resolver.py"

BACKUP = ROOT / "handlers" / "resolver.py.v13.bak"

MARKER = "# DISKWALA_RESOLVER_V14_INSTALLED"


V14_HELPERS = r'''

# DISKWALA_RESOLVER_V14_INSTALLED
# ============================================================
# DiskwalaV1 - Resolver V14
# Extended metadata extraction
# ============================================================

V14_EXPLICIT_FIELDS = {
    "downloadurl",
    "downloadlink",
    "downloaduri",
    "downloadhref",
    "directdownloadurl",
    "directdownloadlink",
    "directdownloaduri",
    "directurl",
    "directlink",
    "directuri",
    "filedownloadurl",
    "filedownloadlink",
    "filedownloaduri",
    "fileurl",
    "filelink",
    "fileuri",
    "signedurl",
    "signedlink",
    "signeddownloadurl",
    "presignedurl",
    "presignedlink",
    "presigneddownloadurl",
    "originalfileurl",
    "originaldownloadurl",
    "downloadlocation",
    "downloadendpoint",
    "actualdownloadurl",
    "temporarydownloadurl",
    "tempdownloadurl",
    "securedownloadurl",
    "publicdownloadurl",
    "contentdownloadurl",
    "storageurl",
    "cdnurl",
    "mediaurl",
    "videourl",
    "audiourl",
    "streamurl",
    "sourceurl",
}

V14_DOWNLOAD_CONTAINERS = {
    "download",
    "downloads",
    "downloadinfo",
    "downloaddata",
    "downloaddetails",
    "downloadlinks",
    "downloadurls",
    "filedownload",
    "filedownloads",
    "filedownloadinfo",
    "directdownload",
    "signeddownload",
    "presigneddownload",
    "filelinks",
    "fileurls",
    "downloadoptions",
    "downloadsource",
    "downloadsources",
}

V14_FILE_CONTAINERS = {
    "file",
    "fileinfo",
    "filedata",
    "filedetails",
    "filemetadata",
    "fileinformation",
    "fileobject",
}

V14_WRAPPERS = {
    "data",
    "result",
    "response",
    "payload",
    "attributes",
    "details",
    "metadata",
}

V14_GENERIC_FIELDS = {
    "url",
    "href",
    "uri",
    "link",
    "src",
}

V14_REJECT_FIELDS = {
    "thumbnail",
    "thumbnails",
    "thumbnailurl",
    "thumb",
    "thumburl",
    "poster",
    "posterurl",
    "avatar",
    "avatarurl",
    "advertisement",
    "advertisements",
    "ads",
    "analytics",
    "tracking",
    "banner",
    "bannerurl",
    "profile",
    "profileimage",
    "logo",
    "logourl",
    "shareurl",
    "sharelink",
    "preview",
    "previewurl",
    "icon",
    "iconurl",
}

V14_MAX_DEPTH = 12

V14_MAX_NODES = 1500

V14_MAX_CANDIDATES = 40


def _v14_key(value):
    """
    Normalize field names without changing URL values.
    """

    if not isinstance(value, str):
        return ""

    return re.sub(
        r"[^a-z0-9]",
        "",
        value.casefold(),
    )


def _v14_decode(value):
    """
    Decode nested JSON objects when present.
    """

    if not isinstance(value, str):
        return value

    text = value.strip()

    if not text:
        return value

    if len(text) > MAX_METADATA_BYTES:
        return value

    if text[0] not in ('{', '[', '"'):
        return value

    try:
        return _decode_json(text)

    except (
        ValueError,
        TypeError,
        RecursionError,
    ):
        return value


def _v14_unsuccessful(node):
    """
    Do not use unsuccessful or denied responses.
    """

    if not isinstance(node, dict):
        return False

    if node.get("success") is False:
        return True

    if node.get("status") is False:
        return True

    if node.get("authorized") is False:
        return True

    if node.get("canDownload") is False:
        return True

    if node.get("downloadAllowed") is False:
        return True

    status = str(
        node.get("status") or ""
    ).strip().casefold()

    if status in {
        "error",
        "failed",
        "denied",
        "forbidden",
        "unauthorized",
    }:
        return True

    return False


def _v14_normalize_url(
    value,
    base_url=None,
    share_url=None,
):
    """
    Normalize URL structure while preserving signed queries.
    """

    if not isinstance(value, str):
        return None

    value = value.strip()

    if not value or len(value) > 32768:
        return None

    if any(
        ord(character) < 32
        or ord(character) == 127
        for character in value
    ):
        return None

    if "\\" in value:
        return None

    try:
        if value.startswith("//"):
            value = "https:" + value

        elif value.startswith("/"):
            origin = base_url or share_url

            if not origin:
                return None

            value = urljoin(origin, value)

        parsed = urlsplit(value)

        if parsed.scheme not in ("http", "https"):
            return None

        if not parsed.hostname:
            return None

        if parsed.username is not None:
            return None

        if parsed.password is not None:
            return None

        if parsed.port not in (None, 80, 443):
            return None

        if not _valid_file_url(value, share_url):
            return None

        return value

    except (
        ValueError,
        TypeError,
        AttributeError,
    ):
        return None


def _v14_has_file_metadata(node):
    """
    Identify objects containing actual file metadata.
    """

    if not isinstance(node, dict):
        return False

    name = _find_value(node, NAME_KEYS)

    has_size = any(
        key in node
        for key in SIZE_KEYS
    )

    has_type = any(
        key in node
        for key in (
            "mimeType",
            "mime_type",
            "mime",
            "contentType",
            "extension",
            "ext",
        )
    )

    return bool(name and (has_size or has_type))


def _v14_priority(field):
    """
    Prefer direct downloads over secondary media sources.
    """

    key = _v14_key(field)

    if key in {
        "downloadurl",
        "downloadlink",
        "downloaduri",
        "downloadhref",
        "directdownloadurl",
        "directdownloadlink",
        "filedownloadurl",
        "filedownloadlink",
    }:
        return 0

    if key in {
        "signedurl",
        "presignedurl",
        "signeddownloadurl",
        "presigneddownloadurl",
    }:
        return 5

    if key in {
        "directurl",
        "directlink",
        "fileurl",
        "filelink",
        "fileuri",
    }:
        return 10

    if key in {
        "originalfileurl",
        "originaldownloadurl",
        "storageurl",
        "cdnurl",
        "sourceurl",
    }:
        return 15

    if key in {
        "mediaurl",
        "videourl",
        "audiourl",
        "streamurl",
    }:
        return 30

    return 20


def _v14_extract_candidates(
    payload,
    share_url=None,
    base_url=None,
):
    """
    Extract additional candidate URLs from first-party
    metadata without removing existing URL validation.

    This extractor is used only as a fallback when
    normal V13 extraction produces no candidates.
    """

    if not isinstance(payload, (dict, list)):
        return [], set()

    if _v14_unsuccessful(payload):
        return [], set()

    recognized = set()

    candidates = {}

    visited = set()

    processed_nodes = 0

    file_nodes = [
        node
        for node in _file_nodes(payload)
        if isinstance(node, dict)
        and not _v14_unsuccessful(node)
    ]

    default_info = {}

    if len(file_nodes) == 1:
        default_info = dict(file_nodes[0])

    def register(
        raw_value,
        field,
        info,
        priority,
    ):
        if not isinstance(raw_value, str):
            return

        if not raw_value.strip():
            return

        safe_field = _v14_key(field)

        if not safe_field:
            return

        recognized.add(safe_field)

        direct_url = _v14_normalize_url(
            raw_value,
            base_url=base_url,
            share_url=share_url,
        )

        if not direct_url:
            return

        existing = candidates.get(direct_url)

        if existing:
            if existing["priority"] <= priority:
                return

        if (
            len(candidates) >= V14_MAX_CANDIDATES
            and direct_url not in candidates
        ):
            return

        normalized_info = dict(info or {})

        normalized_info["downloadUrl"] = direct_url

        candidates[direct_url] = {
            "url": direct_url,
            "info": normalized_info,
            "field": "downloadUrl",
            "priority": priority,
        }

        log.info(
            "V14 VALID DOWNLOAD FIELD | "
            "field=%s priority=%d",
            safe_field,
            priority,
        )

    def visit(
        value,
        depth=0,
        info=None,
        context="root",
    ):
        nonlocal processed_nodes

        if depth > V14_MAX_DEPTH:
            return

        if processed_nodes >= V14_MAX_NODES:
            return

        processed_nodes += 1

        value = _v14_decode(value)

        if isinstance(value, str):
            if context == "download":
                register(
                    value,
                    "downloadUrl",
                    info or default_info,
                    10,
                )
            return

        if not isinstance(value, (dict, list)):
            return

        identity = id(value)

        if identity in visited:
            return

        visited.add(identity)

        if isinstance(value, list):
            for child in value:
                visit(
                    child,
                    depth + 1,
                    info,
                    context,
                )
            return

        if _v14_unsuccessful(value):
            return

        current_info = dict(info or {})

        if context == "file":
            current_info.update(value)

        elif _v14_has_file_metadata(value):
            current_info.update(value)

        # Collect sibling file metadata before looking
        # for download URLs in the same response.
        sibling_files = []

        for raw_key, raw_child in value.items():
            key = _v14_key(raw_key)

            if key not in V14_FILE_CONTAINERS:
                continue

            child = _v14_decode(raw_child)

            if (
                isinstance(child, dict)
                and not _v14_unsuccessful(child)
            ):
                sibling_files.append(child)

        if len(sibling_files) == 1:
            current_info.update(sibling_files[0])

        if not current_info and default_info:
            current_info = dict(default_info)

        for raw_key, raw_child in value.items():
            key = _v14_key(raw_key)

            if not key:
                continue

            if key in V14_REJECT_FIELDS:
                continue

            child = _v14_decode(raw_child)

            # Explicit URL fields.
            if key in V14_EXPLICIT_FIELDS:
                if isinstance(child, str):
                    register(
                        child,
                        raw_key,
                        current_info,
                        _v14_priority(raw_key),
                    )

                elif isinstance(child, (dict, list)):
                    visit(
                        child,
                        depth + 1,
                        current_info,
                        "download",
                    )

                continue

            # Nested download objects and arrays.
            if key in V14_DOWNLOAD_CONTAINERS:
                if isinstance(child, str):
                    register(
                        child,
                        raw_key,
                        current_info,
                        8,
                    )

                elif isinstance(child, (dict, list)):
                    visit(
                        child,
                        depth + 1,
                        current_info,
                        "download",
                    )

                continue

            # Direct URLs inside file/download objects.
            if key in V14_GENERIC_FIELDS:
                if (
                    context == "download"
                    or context == "file"
                    or _v14_has_file_metadata(value)
                ):
                    if isinstance(child, str):
                        register(
                            child,
                            raw_key,
                            current_info,
                            20,
                        )

                continue

            # File information wrappers.
            if key in V14_FILE_CONTAINERS:
                if isinstance(child, (dict, list)):
                    visit(
                        child,
                        depth + 1,
                        current_info,
                        "file",
                    )

                continue

            # Standard response wrappers.
            if key in V14_WRAPPERS:
                if isinstance(child, (dict, list)):
                    visit(
                        child,
                        depth + 1,
                        current_info,
                        context,
                    )

                continue

    visit(
        payload,
        depth=0,
        info={},
        context="root",
    )

    results = sorted(
        candidates.values(),
        key=lambda item: item["priority"],
    )

    log.info(
        "V14 EXTRACTION RESULT | "
        "processed=%d fields=%d candidates=%d",
        processed_nodes,
        len(recognized),
        len(results),
    )

    return results, recognized

'''


V14_INTEGRATION = '''
                    # V14_EXTENDED_METADATA_FALLBACK

                    if is_metadata and not found:
                        extra_candidates, extra_fields = (
                            _v14_extract_candidates(
                                payload,
                                share_url=share_url,
                                base_url=url,
                            )
                        )

                        if extra_fields:
                            recognized_fields = sorted(
                                set(recognized_fields)
                                | extra_fields
                            )

                        if extra_candidates:
                            found.extend(extra_candidates)

                            log.info(
                                "V14 RECOVERY SUCCESS | "
                                "candidates=%d",
                                len(extra_candidates),
                            )

'''


def fail(message):
    print()
    print("[ERROR]", message)
    print()
    raise SystemExit(1)


def main():
    print("=" * 60)
    print("DiskwalaV1 - Resolver V14 Installer")
    print("=" * 60)

    if not TARGET.is_file():
        fail(
            "handlers/resolver.py was not found. "
            "Place fix_r14.py beside bot.py."
        )

    original = TARGET.read_text(
        encoding="utf-8"
    )

    if MARKER in original:
        if "V14_EXTENDED_METADATA_FALLBACK" not in original:
            fail(
                "Incomplete V14 installation detected. "
                "Restore your original resolver first."
            )

        print("[OK] V14 is already installed.")
        return

    required_functions = (
        "def _file_candidates(",
        "def _file_nodes(",
        "def _valid_file_url(",
        "def _find_value(",
        "def _decode_json(",
        "def _find_url(",
    )

    for function in required_functions:
        if function not in original:
            fail(
                "Incompatible resolver. Missing: "
                + function
            )

    print("[OK] Existing resolver detected.")

    helper_anchor = "def _find_url(payload):"

    if original.count(helper_anchor) != 1:
        fail(
            "Could not identify the helper insertion point."
        )

    updated = original.replace(
        helper_anchor,
        V14_HELPERS + "\n\n" + helper_anchor,
        1,
    )

    print("[OK] V14 extraction helpers added.")

    start_anchor = (
        "                    found = list(\n"
        "                        _file_candidates("
    )

    if updated.count(start_anchor) != 1:
        fail(
            "Could not identify the existing extraction block."
        )

    start_position = updated.index(start_anchor)

    end_anchor = (
        "                    if is_metadata:\n"
        "                        log.info(\n"
        '                            "V13.1 EXTRACTION RESULT | "'
    )

    end_position = updated.find(
        end_anchor,
        start_position,
    )

    if end_position == -1:
        fail(
            "Could not identify the metadata diagnostics block."
        )

    updated = (
        updated[:end_position]
        + V14_INTEGRATION
        + updated[end_position:]
    )

    print("[OK] V14 browser fallback installed.")

    updated = updated.replace(
        'VERSION = "13.0"',
        'VERSION = "14.0"',
        1,
    )

    updated = updated.replace(
        "DiskwalaV1 - Resolver V13",
        "DiskwalaV1 - Resolver V14",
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
        fail(
            f"Generated code failed syntax validation: {exc}"
        )

    print("[OK] Python syntax validation passed.")

    if not BACKUP.exists():
        shutil.copy2(
            TARGET,
            BACKUP,
        )

        print(
            "[OK] Backup created:",
            BACKUP.name,
        )

    else:
        print(
            "[OK] Existing backup preserved."
        )

    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=TARGET.parent,
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(updated)

            temporary.flush()

            os.fsync(temporary.fileno())

            temporary_path = Path(
                temporary.name
            )

        shutil.copymode(
            TARGET,
            temporary_path,
        )

        os.replace(
            temporary_path,
            TARGET,
        )

    finally:
        if (
            temporary_path is not None
            and temporary_path.exists()
        ):
            temporary_path.unlink()

    print()
    print("=" * 60)
    print("RESOLVER V14 INSTALLED SUCCESSFULLY")
    print("=" * 60)
    print()
    print("Updated: handlers/resolver.py")
    print("Backup: handlers/resolver.py.v13.bak")
    print()
    print("Next steps:")
    print("1. Review git diff -- handlers/resolver.py")
    print("2. Restart your bot.")
    print("3. Test a DiskWala link.")
    print("4. Check V14 extraction logs.")
    print()


if __name__ == "__main__":
    main()
