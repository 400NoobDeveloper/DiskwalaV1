"""
DiskwalaV1 - HTTP 431 Fix

Run from the repository root:

    python fix_431.py

This script updates:
    handlers/resolver.py
    handlers/download.py

Original files are backed up before modification.

No third-party dependencies are required.
"""

import ast
import os
import shutil
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent

RESOLVER = ROOT / "handlers" / "resolver.py"
DOWNLOAD = ROOT / "handlers" / "download.py"

RESOLVER_MARKER = "# DISKWALA_HTTP431_RESOLVER_FIX_V1"
DOWNLOAD_MARKER = "# DISKWALA_HTTP431_DOWNLOAD_FIX_V1"


# ============================================================
# Resolver header protection
# ============================================================

RESOLVER_HELPERS = r'''
# DISKWALA_HTTP431_RESOLVER_FIX_V1

def _safe_download_headers_431(
    share_url,
    direct_url,
    browser_cookies,
):
    """
    Build small, destination-specific download headers.

    Do not forward unrelated browser cookies.
    """

    import re
    import time
    from urllib.parse import urlsplit

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }

    try:
        share = urlsplit(str(share_url))
        target = urlsplit(str(direct_url))
    except (TypeError, ValueError):
        return headers

    host = (target.hostname or "").lower().rstrip(".")
    path = target.path or "/"

    if not host:
        return headers

    # Use the origin instead of a potentially very long
    # share URL containing extra query parameters.
    if (
        share.scheme in ("http", "https")
        and share.hostname
        and not share.username
        and not share.password
    ):
        origin = f"{share.scheme}://{share.netloc}"

        if (
            len(origin.encode("utf-8")) <= 512
            and "\r" not in origin
            and "\n" not in origin
        ):
            headers["Origin"] = origin
            headers["Referer"] = origin + "/"

    # Do not transfer browser cookies to unrelated
    # third-party domains.
    if not _host_matches(host):
        return headers

    now = time.time()

    selected = []
    seen = set()

    cookie_pattern = re.compile(
        r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$"
    )

    for cookie in browser_cookies or []:
        if not isinstance(cookie, dict):
            continue

        name = cookie.get("name")
        value = cookie.get("value")
        raw_domain = str(
            cookie.get("domain") or ""
        ).lower().rstrip(".")

        if not name or value is None or not raw_domain:
            continue

        name = str(name)
        value = str(value)

        if not cookie_pattern.fullmatch(name):
            continue

        if any(
            char in value
            for char in ("\r", "\n", ";", "\x00")
        ):
            continue

        if not value.isascii():
            continue

        if any(
            ord(char) < 32 or ord(char) == 127
            for char in value
        ):
            continue

        domain_cookie = raw_domain.startswith(".")
        domain = raw_domain.lstrip(".")

        if not domain or not _host_matches(domain):
            continue

        if domain_cookie:
            if not (
                host == domain
                or host.endswith("." + domain)
            ):
                continue

        elif host != domain:
            continue

        # Secure cookies must only travel over HTTPS.
        if cookie.get("secure") and target.scheme != "https":
            continue

        # Do not transfer partitioned cookies without
        # their original browser context.
        if cookie.get("partitionKey"):
            continue

        cookie_path = str(
            cookie.get("path") or "/"
        )

        if not (
            path == cookie_path
            or (
                path.startswith(cookie_path)
                and (
                    cookie_path.endswith("/")
                    or path[len(cookie_path):].startswith("/")
                )
            )
        ):
            continue

        try:
            expiry = float(cookie.get("expires", -1))
        except (TypeError, ValueError):
            continue

        if expiry >= 0 and expiry <= now:
            continue

        # Exclude common analytics cookies.
        lower_name = name.lower()

        if lower_name.startswith(
            (
                "_ga",
                "_gid",
                "_gat",
                "_fbp",
                "_gcl_",
                "_clck",
                "_clsk",
                "_hj",
                "__utm",
                "amp_",
            )
        ):
            continue

        identity = (
            name,
            domain,
            cookie_path,
        )

        if identity in seen:
            continue

        seen.add(identity)

        pair = f"{name}={value}"

        selected.append(
            (
                len(cookie_path),
                pair,
            )
        )

    # More specific cookie paths come first.
    selected.sort(
        key=lambda entry: entry[0],
        reverse=True,
    )

    cookie_header = "; ".join(
        pair for _, pair in selected
    )

    cookie_size = len(
        cookie_header.encode("utf-8")
    )

    # This is a conservative local budget, not an
    # HTTP protocol limit.
    MAX_COOKIE_BYTES = 3072

    if cookie_header and cookie_size <= MAX_COOKIE_BYTES:
        headers["Cookie"] = cookie_header

    elif cookie_size > MAX_COOKIE_BYTES:
        log.warning(
            "Omitting oversized Cookie header: %d bytes",
            cookie_size,
        )

    log.info(
        "Prepared download headers: "
        "host=%s cookie_bytes=%d header_count=%d",
        host,
        len(headers.get("Cookie", "").encode("utf-8")),
        len(headers),
    )

    return headers

'''


# ============================================================
# Downloader header protection
# ============================================================

DOWNLOAD_HELPERS = r'''
# DISKWALA_HTTP431_DOWNLOAD_FIX_V1

def _prepare_headers_431(headers):
    """
    Remove oversized and unnecessary request headers.

    Preserve Range and authentication information unless
    the Cookie header exceeds the configured budget.
    """

    prepared = {}

    ignored = {
        "host",
        "connection",
        "content-length",
        "transfer-encoding",
        "proxy-authorization",
        "accept-encoding",
    }

    for key, value in (headers or {}).items():
        if value is None:
            continue

        key = str(key).strip()
        value = str(value).strip()

        if not key or not value:
            continue

        name = key.lower()

        if name in ignored:
            continue

        if any(
            char in key or char in value
            for char in ("\r", "\n", "\x00")
        ):
            continue

        length = len(value.encode("utf-8"))

        if name == "cookie" and length > 3072:
            log.warning(
                "Removed oversized Cookie header: %d bytes",
                length,
            )
            continue

        if name == "referer" and length > 512:
            from urllib.parse import urlsplit

            try:
                parsed = urlsplit(value)

                if (
                    parsed.scheme in ("http", "https")
                    and parsed.hostname
                    and not parsed.username
                    and not parsed.password
                ):
                    value = (
                        f"{parsed.scheme}://"
                        f"{parsed.netloc}/"
                    )

                    if len(value.encode("utf-8")) > 512:
                        continue

                else:
                    continue

            except ValueError:
                continue

        if name == "origin" and length > 512:
            continue

        if name == "user-agent" and length > 512:
            value = "Mozilla/5.0"

        prepared[key] = value

    prepared["Accept-Encoding"] = "identity"

    return prepared


def _header_size_431(headers):
    """Estimate header bytes without logging secrets."""

    return sum(
        len(str(key).encode("utf-8"))
        + len(str(value).encode("utf-8"))
        + 4
        for key, value in headers.items()
    )


def _reduce_headers_431(headers, stage):
    """
    Reduce optional headers after receiving HTTP 431.

    Keep Range requests intact so parallel downloads
    do not accidentally write incorrect file data.
    """

    result = {}

    for key, value in headers.items():
        name = key.lower()

        if name in {
            "cookie",
            "cookie2",
        }:
            continue

        if stage >= 2 and name not in {
            "range",
            "if-range",
            "authorization",
            "x-api-key",
            "accept-encoding",
        }:
            continue

        result[key] = value

    result["Accept-Encoding"] = "identity"

    if stage >= 2:
        result["User-Agent"] = "Mozilla/5.0"
        result["Accept"] = "*/*"

    return result


async def _request_with_431_recovery(
    session,
    method,
    url,
    headers,
):
    """
    Handle HTTP 431 with progressively smaller headers.

    No redirects are followed here. The existing _Open
    class remains responsible for redirect validation.
    """

    current_headers = _prepare_headers_431(headers)

    for stage in range(3):
        response = await session.request(
            method=method,
            url=url,
            headers=current_headers,
            allow_redirects=False,
        )

        if response.status != 431:
            return response

        request_size = _header_size_431(
            response.request_info.headers
        )

        cookie_size = len(
            response.request_info.headers.get(
                "Cookie", ""
            ).encode("utf-8")
        )

        log.warning(
            "HTTP 431: host=%s attempt=%d "
            "header_bytes=%d cookie_bytes=%d",
            response.url.host,
            stage + 1,
            request_size,
            cookie_size,
        )

        response.release()

        if stage == 2:
            raise DownloadError(
                "The download server rejected even the "
                "reduced request headers (HTTP 431). "
                "Please try a fresh download link."
            )

        next_headers = _reduce_headers_431(
            current_headers,
            stage + 1,
        )

        # Skip an identical retry when no cookies exist.
        if (
            stage == 0
            and next_headers == current_headers
        ):
            next_headers = _reduce_headers_431(
                current_headers,
                2,
            )

        if next_headers == current_headers:
            raise DownloadError(
                "The server rejected the minimal request "
                "headers (HTTP 431)."
            )

        current_headers = next_headers

    raise DownloadError(
        "Unable to recover from HTTP 431."
    )

'''


# ============================================================
# General helpers
# ============================================================

def read_source(path):
    if not path.is_file():
        raise RuntimeError(
            f"Required file not found: {path}"
        )

    return path.read_text(encoding="utf-8")


def validate_source(source, filename):
    try:
        tree = ast.parse(
            source,
            filename=str(filename),
        )

        compile(
            tree,
            str(filename),
            "exec",
        )

        return tree

    except SyntaxError as exc:
        raise RuntimeError(
            f"Syntax error in {filename}: "
            f"line {exc.lineno}: {exc.msg}"
        ) from exc


def find_function(tree, name):
    for node in tree.body:
        if isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
            ),
        ) and node.name == name:
            return node

    raise RuntimeError(
        f"Could not find function: {name}"
    )


def find_class(tree, name):
    for node in tree.body:
        if (
            isinstance(node, ast.ClassDef)
            and node.name == name
        ):
            return node

    raise RuntimeError(
        f"Could not find class: {name}"
    )


def is_assignment_to(node, name):
    return (
        isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id == name
            for target in node.targets
        )
    )


# ============================================================
# Patch resolver.py
# ============================================================

def patch_resolver(source):
    if RESOLVER_MARKER in source:
        print(
            "[SKIP] resolver.py already patched."
        )
        return source

    tree = validate_source(
        source,
        RESOLVER,
    )

    function = find_function(
        tree,
        "_build_item",
    )

    argument_names = {
        argument.arg
        for argument in (
            function.args.posonlyargs
            + function.args.args
            + function.args.kwonlyargs
        )
    }

    required = {
        "share_url",
        "direct_url",
        "cookies",
    }

    if not required.issubset(argument_names):
        raise RuntimeError(
            "Unsupported _build_item arguments. "
            "Original files were not modified."
        )

    headers_assignment = None
    cookie_assignment = None
    cookie_condition = None

    for node in function.body:
        if is_assignment_to(node, "headers"):
            if isinstance(node.value, ast.Dict):
                headers_assignment = node

        if is_assignment_to(node, "cookie_header"):
            cookie_assignment = node

        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "cookie_header"
        ):
            cookie_condition = node

    if not all(
        (
            headers_assignment,
            cookie_assignment,
            cookie_condition,
        )
    ):
        raise RuntimeError(
            "Could not locate the existing resolver "
            "cookie handling block. "
            "Original files were not modified."
        )

    if not (
        headers_assignment.lineno
        < cookie_assignment.lineno
        < cookie_condition.lineno
    ):
        raise RuntimeError(
            "Unexpected resolver header structure."
        )

    lines = source.splitlines(
        keepends=True
    )

    start = headers_assignment.lineno - 1
    end = cookie_condition.end_lineno

    original_block = "".join(
        lines[start:end]
    )

    if (
        "cookie_header" not in original_block
        or "Cookie" not in original_block
        or "Referer" not in original_block
    ):
        raise RuntimeError(
            "Resolver header validation failed."
        )

    replacement = (
        "    headers = _safe_download_headers_431(\n"
        "        share_url=share_url,\n"
        "        direct_url=direct_url,\n"
        "        browser_cookies=cookies,\n"
        "    )\n"
    )

    lines[start:end] = [replacement]

    # Insert helpers before _build_item.
    insert_at = function.lineno - 1

    lines.insert(
        insert_at,
        RESOLVER_HELPERS + "\n",
    )

    result = "".join(lines)

    validate_source(
        result,
        RESOLVER,
    )

    print(
        "[OK] resolver.py cookie filtering prepared."
    )

    return result


# ============================================================
# Patch download.py
# ============================================================

def patch_download(source):
    if DOWNLOAD_MARKER in source:
        print(
            "[SKIP] download.py already patched."
        )
        return source

    tree = validate_source(
        source,
        DOWNLOAD,
    )

    open_class = find_class(
        tree,
        "_Open",
    )

    enter_method = find_function(
        open_class,
        "__aenter__",
    )

    matches = []

    for node in ast.walk(enter_method):
        if not isinstance(node, ast.Assign):
            continue

        if not is_assignment_to(node, "response"):
            continue

        if not isinstance(node.value, ast.Await):
            continue

        call = node.value.value

        if not isinstance(call, ast.Call):
            continue

        if not isinstance(call.func, ast.Attribute):
            continue

        if call.func.attr != "request":
            continue

        owner = call.func.value

        if not (
            isinstance(owner, ast.Attribute)
            and owner.attr == "session"
            and isinstance(owner.value, ast.Name)
            and owner.value.id == "self"
        ):
            continue

        matches.append(node)

    if len(matches) != 1:
        raise RuntimeError(
            "Expected exactly one HTTP request "
            "inside _Open.__aenter__. "
            "Original files were not modified."
        )

    request_node = matches[0]
    call = request_node.value.value

    kwargs = {
        keyword.arg: keyword.value
        for keyword in call.keywords
        if keyword.arg
    }

    if len(call.args) >= 2:
        method_node = call.args[0]
        url_node = call.args[1]

    else:
        method_node = kwargs.get("method")
        url_node = kwargs.get("url")

    headers_node = kwargs.get("headers")

    if any(
        node is None
        for node in (
            method_node,
            url_node,
            headers_node,
        )
    ):
        raise RuntimeError(
            "Unsupported HTTP request structure."
        )

    if not (
        isinstance(method_node, ast.Attribute)
        and method_node.attr == "method"
        and isinstance(method_node.value, ast.Name)
        and method_node.value.id == "self"
    ):
        raise RuntimeError(
            "Unexpected HTTP method expression."
        )

    if not isinstance(url_node, ast.Name):
        raise RuntimeError(
            "Unexpected URL expression."
        )

    if not isinstance(headers_node, ast.Name):
        raise RuntimeError(
            "Unexpected HTTP headers expression."
        )

    url_variable = url_node.id
    headers_variable = headers_node.id

    if url_variable not in {
        "url",
        "current",
    }:
        raise RuntimeError(
            "Unsupported download URL variable."
        )

    if headers_variable not in {
        "headers",
        "request_headers",
    }:
        raise RuntimeError(
            "Unsupported download headers variable."
        )

    lines = source.splitlines(
        keepends=True
    )

    start = request_node.lineno - 1
    end = request_node.end_lineno

    indent = " " * request_node.col_offset

    replacement = (
        f"{indent}response = await "
        "_request_with_431_recovery(\n"
        f"{indent}    session=self.session,\n"
        f"{indent}    method=self.method,\n"
        f"{indent}    url={url_variable},\n"
        f"{indent}    headers={headers_variable},\n"
        f"{indent})\n"
    )

    lines[start:end] = [replacement]

    # Insert helpers before the original _Open class.
    lines.insert(
        open_class.lineno - 1,
        DOWNLOAD_HELPERS + "\n",
    )

    result = "".join(lines)

    validate_source(
        result,
        DOWNLOAD,
    )

    print(
        "[OK] download.py HTTP 431 recovery prepared."
    )

    return result


# ============================================================
# Safe file updates
# ============================================================

def backup_file(path):
    backup = path.with_name(
        path.name + ".before431.bak"
    )

    if not backup.exists():
        shutil.copy2(
            path,
            backup,
        )

        print(
            f"[BACKUP] {backup.name}"
        )

    return backup


def write_atomic(path, source):
    temp_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(source)
            temporary.flush()
            os.fsync(
                temporary.fileno()
            )

            temp_path = Path(
                temporary.name
            )

        shutil.copymode(
            path,
            temp_path,
        )

        os.replace(
            temp_path,
            path,
        )

    finally:
        if (
            temp_path is not None
            and temp_path.exists()
        ):
            temp_path.unlink()


# ============================================================
# Main
# ============================================================

def main():
    print("=" * 55)
    print("DiskwalaV1 - HTTP 431 automatic fix")
    print("=" * 55)

    resolver_original = read_source(
        RESOLVER
    )

    download_original = read_source(
        DOWNLOAD
    )

    # Prepare and validate both files before writing either.
    resolver_updated = patch_resolver(
        resolver_original
    )

    download_updated = patch_download(
        download_original
    )

    validate_source(
        resolver_updated,
        RESOLVER,
    )

    validate_source(
        download_updated,
        DOWNLOAD,
    )

    changes = []

    if resolver_original != resolver_updated:
        changes.append(
            (
                RESOLVER,
                resolver_original,
                resolver_updated,
            )
        )

    if download_original != download_updated:
        changes.append(
            (
                DOWNLOAD,
                download_original,
                download_updated,
            )
        )

    if not changes:
        print(
            "[OK] The HTTP 431 fix is already installed."
        )
        return

    for path, _, _ in changes:
        backup_file(path)

    written = []

    try:
        for path, original, updated in changes:
            write_atomic(
                path,
                updated,
            )

            written.append(
                (
                    path,
                    original,
                )
            )

            print(
                f"[UPDATED] {path.name}"
            )

        validate_source(
            read_source(RESOLVER),
            RESOLVER,
        )

        validate_source(
            read_source(DOWNLOAD),
            DOWNLOAD,
        )

    except BaseException:
        print(
            "[ERROR] Restoring original files."
        )

        for path, original in reversed(written):
            write_atomic(
                path,
                original,
            )

        raise

    print("=" * 55)
    print("[SUCCESS] HTTP 431 changes installed.")
    print("[SUCCESS] Both files passed syntax validation.")
    print("[INFO] Restart or redeploy your bot.")
    print("=" * 55)


if __name__ == "__main__":
    try:
        main()

    except Exception as exc:
        print(
            f"[ERROR] {exc}",
            file=sys.stderr,
        )

        sys.exit(1)
