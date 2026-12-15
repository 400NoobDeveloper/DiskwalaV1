#!/usr/bin/env python3

"""
DiskwalaV1 - Resolver V14 automatic patch.

Improves R13-05 metadata extraction.

Features:
- Recursive download URL discovery
- Nested dictionaries and lists
- JSON-encoded download metadata
- Case-insensitive URL field matching
- Signed URL preservation
- Relative URL normalization
- Separate file metadata and URL fields
- Existing security validation
- Automatic backup
- Syntax verification
- Repeat-run protection

Usage:
    python fix_resolver_v14.py
"""

import ast
import os
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parent

TARGET = ROOT / "handlers" / "resolver.py"

BACKUP = ROOT / "handlers" / "resolver.py.v13.bak"

MARKER = "# DISKWALA_RESOLVER_V14_INSTALLED"


V14_CODE = r'''
# DISKWALA_RESOLVER_V14_INSTALLED
# ============================================================
# Diskwala Resolver V14
# Extended metadata extraction
# ============================================================

_V14_MAX_DEPTH = 12
_V14_MAX_NODES = 3000
_V14_MAX_RESULTS = 50
_V14_MAX_URL_LENGTH = 32768


def _v14_key(value):
    """Normalize metadata field names."""

    if not isinstance(value, str):
        return ""

    return re.sub(
        r"[^a-z0-9]",
        "",
        value.lower(),
    )


_V14_EXPLICIT_FIELDS = {
    "downloadurl",
    "downloadlink",
    "downloaduri",
    "downloadhref",
    "downloadpath",
    "directdownloadurl",
    "directdownloadlink",
    "directdownloaduri",
    "directurl",
    "directlink",
    "fileurl",
    "filelink",
    "fileuri",
    "filedownloadurl",
    "filedownloadlink",
    "filedownloaduri",
    "signedurl",
    "signeddownloadurl",
    "presignedurl",
    "presigneddownloadurl",
    "originalfileurl",
    "originaldownloadurl",
    "originalurl",
    "temporarydownloadurl",
    "tempdownloadurl",
    "securedownloadurl",
    "mediadownloadurl",
    "videodownloadurl",
    "cdnurl",
    "storageurl",
    "attachmenturl",
    "mediaurl",
    "videourl",
    "audiourl",
    "streamurl",
    "sourceurl",
}


_V14_DOWNLOAD_CONTAINERS = {
    "download",
    "downloads",
    "downloadinfo",
    "downloaddetails",
    "downloaddata",
    "downloadlinks",
    "downloadurls",
    "filedownload",
    "filedownloads",
    "directdownload",
    "directlinks",
    "signedurls",
    "presignedurls",
    "downloadoptions",
    "downloadsources",
    "filesources",
    "mediasources",
}


_V14_WRAPPER_FIELDS = {
    "data",
    "result",
    "results",
    "response",
    "payload",
    "file",
    "files",
    "fileinfo",
    "filedata",
    "filedetails",
    "metadata",
    "attributes",
    "content",
    "links",
    "sources",
    "items",
    "details",
}


_V14_GENERIC_FIELDS = {
    "url",
    "uri",
    "href",
    "link",
    "src",
    "path",
}


_V14_BLOCKED_FIELDS = {
    "thumbnail",
    "thumbnails",
    "thumbnailurl",
    "thumb",
    "thumburl",
    "poster",
    "posterurl",
    "preview",
    "previewurl",
    "avatar",
    "avatarurl",
    "profile",
    "profileurl",
    "advertisement",
    "advertisements",
    "analytics",
    "tracking",
    "banner",
    "bannerurl",
    "icon",
    "iconurl",
    "logo",
    "logourl",
    "shareurl",
    "sharelink",
    "sharingurl",
    "redirecturl",
    "callbackurl",
    "loginurl",
    "paymenturl",
}


def _v14_failed_node(node):
    """Ignore unsuccessful metadata responses."""

    if not isinstance(node, dict):
        return False

    if node.get("success") is False:
        return True

    if node.get("status") is False:
        return True

    status = node.get("status")

    if isinstance(status, str):
        if status.strip().lower() in {
            "failed",
            "failure",
            "error",
            "denied",
            "forbidden",
            "unauthorized",
        }:
            return True

    if isinstance(status, int) and not isinstance(status, bool):
        if status >= 400:
            return True

    return False


def _v14_normalize_candidate(
    raw,
    share_url=None,
    base_url=None,
):
    """Normalize a returned URL without modifying its signature."""

    if not isinstance(raw, str):
        return None

    raw = raw.strip()

    if not raw or len(raw) > _V14_MAX_URL_LENGTH:
        return None

    # Unescape JSON-style escaped slashes.
    raw = raw.replace("\\/", "/")

    if not raw.lower().startswith(
        ("https://", "http://", "/")
    ):
        return None

    try:
        value = _normalize_url(
            raw,
            base_url or share_url,
        )

        if not value:
            return None

        if any(character.isspace() for character in value):
            return None

        if not _valid_file_url(value, share_url):
            return None

        return value

    except (
        ValueError,
        TypeError,
        AttributeError,
        UnicodeError,
    ):
        return None


def _v14_scan_download_fields(payload):
    """
    Traverse recognized download-related structures.

    Avoid unrelated links, advertisements, previews
    and generic URLs outside download containers.
    """

    remaining = [_V14_MAX_NODES]

    def visit(
        value,
        depth=0,
        download_context=False,
        field="",
        explicit=False,
    ):
        if depth > _V14_MAX_DEPTH:
            return

        if remaining[0] <= 0:
            return

        remaining[0] -= 1

        if isinstance(value, str):
            value = value.strip()

            if not value:
                return

            if value.startswith(("{", "[", '"')):
                try:
                    decoded = _decode_json(value)
                except (ValueError, TypeError, RecursionError):
                    return

                if isinstance(decoded, (dict, list)):
                    yield from visit(
                        decoded,
                        depth + 1,
                        download_context,
                        field,
                        explicit,
                    )
                    return

                if isinstance(decoded, str):
                    value = decoded.strip()

            if explicit or download_context:
                yield field, value

            return

        if isinstance(value, list):
            for child in value:
                if remaining[0] <= 0:
                    break

                yield from visit(
                    child,
                    depth + 1,
                    download_context,
                    field,
                    explicit,
                )

            return

        if not isinstance(value, dict):
            return

        if _v14_failed_node(value):
            return

        for raw_key, child in value.items():
            if remaining[0] <= 0:
                break

            key = _v14_key(raw_key)

            if not key:
                continue

            if key in _V14_BLOCKED_FIELDS:
                continue

            if key in _V14_EXPLICIT_FIELDS:
                yield from visit(
                    child,
                    depth + 1,
                    True,
                    key,
                    True,
                )
                continue

            if key in _V14_DOWNLOAD_CONTAINERS:
                yield from visit(
                    child,
                    depth + 1,
                    True,
                    key,
                    False,
                )
                continue

            if key in _V14_GENERIC_FIELDS:
                if download_context:
                    yield from visit(
                        child,
                        depth + 1,
                        True,
                        key,
                        False,
                    )

                continue

            if key in _V14_WRAPPER_FIELDS:
                if isinstance(child, (dict, list)):
                    yield from visit(
                        child,
                        depth + 1,
                        download_context,
                        key,
                        False,
                    )

                elif isinstance(child, str):
                    text = child.strip()

                    if text.startswith(("{", "[", '"')):
                        yield from visit(
                            text,
                            depth + 1,
                            False,
                            key,
                            False,
                        )

    yield from visit(payload)


def _v14_priority(field):
    """Prefer direct downloads over media playback URLs."""

    if field in {
        "downloadurl",
        "directdownloadurl",
        "filedownloadurl",
        "downloadlink",
        "directdownloadlink",
        "filedownloadlink",
    }:
        return 40

    if field in {
        "signedurl",
        "presignedurl",
        "signeddownloadurl",
        "presigneddownloadurl",
        "directurl",
        "fileurl",
    }:
        return 45

    if field in {
        "streamurl",
        "videourl",
        "audiourl",
        "mediaurl",
        "sourceurl",
    }:
        return 65

    return 55


def _v14_candidates(
    payload,
    share_url=None,
    base_url=None,
):
    """
    Extended extraction for metadata responses.

    A URL outside fileInfo is associated with its metadata
    only when there is exactly one identifiable file.
    """

    if not isinstance(payload, (dict, list)):
        return

    if _v14_failed_node(payload):
        return

    try:
        nodes = list(_file_nodes(payload))
    except (ValueError, TypeError, RecursionError):
        return

    if not nodes:
        return

    # Avoid attaching a URL to the wrong file.
    if len(nodes) != 1:
        log.info(
            "V14 FALLBACK SKIPPED | file_nodes=%d",
            len(nodes),
        )
        return

    info = nodes[0]

    if not isinstance(info, dict):
        return

    if _v14_failed_node(info):
        return

    seen = set()
    results = []

    for field, raw in _v14_scan_download_fields(payload):

        if len(results) >= _V14_MAX_RESULTS:
            break

        value = _v14_normalize_candidate(
            raw,
            share_url,
            base_url,
        )

        if not value or value in seen:
            continue

        seen.add(value)

        normalized_info = dict(info)
        normalized_info["download_url"] = value

        results.append(
            {
                "url": value,
                "info": normalized_info,
                "field": "download_url",
                "priority": _v14_priority(field),
            }
        )

        log.info(
            "V14 VALID DOWNLOAD FIELD | field=%s",
            field,
        )

    results.sort(
        key=lambda item: item["priority"]
    )

    yield from results


def _v14_extract_metadata(
    payload,
    share_url,
    base_url,
):
    """
    Preserve original extraction and use V14 as fallback.
    """

    original = list(
        _file_candidates(
            payload,
            share_url,
            base_url,
        )
    )

    if original:
        return original

    try:
        recovered = list(
            _v14_candidates(
                payload,
                share_url,
                base_url,
            )
        )

    except (
        ValueError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as exc:
        log.warning(
            "V14 EXTRACTION ERROR | type=%s",
            type(exc).__name__,
        )
        return []

    if recovered:
        log.info(
            "V14 RECOVERY SUCCESS | candidates=%d",
            len(recovered),
        )
    else:
        log.info(
            "V14 RECOVERY | no validated download URL"
        )

    return recovered

# ============================================================
# End Resolver V14
# ============================================================

'''


def check_syntax(source, filename):
    """Verify Python syntax before replacing the original."""

    ast.parse(source, filename=filename)

    compile(
        source,
        filename,
        "exec",
    )


def install_patch():

    print("=" * 60)
    print("DiskwalaV1 - Resolver V14 Installer")
    print("=" * 60)

    if not TARGET.is_file():
        raise SystemExit(
            "ERROR: handlers/resolver.py was not found."
        )

    original = TARGET.read_text(encoding="utf-8")

    if MARKER in original:
        print("Resolver V14 is already installed.")
        return

    required = (
        "def _file_candidates(",
        "def _file_nodes(",
        "def _decode_json(",
        "def _normalize_url(",
        "def _valid_file_url(",
        "def _find_url(",
        "R13-05",
    )

    for entry in required:
        if entry not in original:
            raise SystemExit(
                f"ERROR: Incompatible resolver: missing {entry}"
            )

    print("[1/6] Checking original resolver...")

    check_syntax(original, str(TARGET))

    insertion_point = "def _find_url(payload):"

    if original.count(insertion_point) != 1:
        raise SystemExit(
            "ERROR: Cannot identify the resolver insertion point."
        )

    print("[2/6] Installing V14 extraction functions...")

    updated = original.replace(
        insertion_point,
        V14_CODE + "\n" + insertion_point,
        1,
    )

    old_extraction = """                    found = list(
                        _file_candidates(
                            payload,
                            share_url,
                            url,
                        )
                    )"""

    new_extraction = """                    if is_metadata:
                        found = _v14_extract_metadata(
                            payload,
                            share_url,
                            url,
                        )

                        if found and not recognized_fields:
                            recognized_fields = sorted({
                                candidate["field"]
                                for candidate in found
                            })
                    else:
                        found = list(
                            _file_candidates(
                                payload,
                                share_url,
                                url,
                            )
                        )"""

    if updated.count(old_extraction) != 1:
        raise SystemExit(
            "ERROR: Original metadata extraction block "
            "was not found exactly once. "
            "No changes have been written."
        )

    print("[3/6] Updating browser metadata extraction...")

    updated = updated.replace(
        old_extraction,
        new_extraction,
        1,
    )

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

    print("[4/6] Verifying updated Python syntax...")

    check_syntax(updated, str(TARGET))

    print("[5/6] Creating original resolver backup...")

    if not BACKUP.exists():
        shutil.copy2(TARGET, BACKUP)
        print(f"Backup created: {BACKUP}")
    else:
        print("Existing backup preserved.")

    print("[6/6] Saving updated resolver...")

    temporary = TARGET.with_name(
        "resolver.py.v14.tmp"
    )

    try:
        temporary.write_text(
            updated,
            encoding="utf-8",
        )

        shutil.copymode(TARGET, temporary)

        check_syntax(
            temporary.read_text(encoding="utf-8"),
            str(TARGET),
        )

        os.replace(temporary, TARGET)

    finally:
        if temporary.exists():
            temporary.unlink()

    print()
    print("=" * 60)
    print("RESOLVER V14 INSTALLED SUCCESSFULLY")
    print("=" * 60)
    print("Updated: handlers/resolver.py")
    print("Backup:  handlers/resolver.py.v13.bak")
    print("Syntax:  OK")
    print()
    print("Next steps:")
    print("1. Run the resolver tests.")
    print("2. Commit handlers/resolver.py.")
    print("3. Redeploy your bot.")
    print("=" * 60)


if __name__ == "__main__":
    install_patch()
