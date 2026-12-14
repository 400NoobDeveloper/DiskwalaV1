# syntax=docker/dockerfile:1

FROM python:3.11-slim-bookworm

# ============================================================
# DiskwalaV1 - HTTP Recovery V3
# ============================================================

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# ============================================================
# System dependencies
# ============================================================

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    ffmpeg \
    mediainfo \
    libmediainfo0v5 \
    ca-certificates \
    curl \
    wget \
    git \
    gcc \
    g++ \
    build-essential \
    libc6-dev \
    libffi-dev \
    libssl-dev \
    libjpeg62-turbo \
    zlib1g \
    fonts-liberation \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# Python dependencies
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN python -m pip install --upgrade \
    pip \
    setuptools \
    wheel

RUN python -m pip install \
    --no-cache-dir \
    -r /app/requirements.txt

# ============================================================
# Chromium browser installation
# ============================================================

RUN python -m playwright install --with-deps chromium

# ============================================================
# Copy repository
# ============================================================

COPY . /app/

# ============================================================
# Verify repository structure
# ============================================================

RUN test -f /app/bot.py && \
    test -f /app/handlers/download.py && \
    test -f /app/handlers/resolver.py && \
    test -f /app/handlers/uploader.py && \
    test -f /app/handlers/toolkits.py

# ============================================================
# Create runtime directories
# ============================================================

RUN mkdir -p \
    /app/downloads \
    /app/temp \
    /app/logs

# ============================================================
# Verify multimedia dependencies
# ============================================================

RUN ffmpeg -version && \
    ffprobe -version

# ============================================================
# Install previous V2 video validation if available
# ============================================================

RUN if [ -f /app/fix_video.py ] && \
    grep -q "DISKWALA_VIDEO_VALIDATION_V2" /app/fix_video.py; then \
        echo "Installing Video Validation V2"; \
        python -u /app/fix_video.py; \
    else \
        echo "V2 validator not found. Keeping existing uploader."; \
    fi

# ============================================================
# Install HTTP 520 recovery
# ============================================================

RUN python - <<'PYTHON'
import ast
import shutil
from pathlib import Path

print("=" * 65)
print("DiskwalaV1 HTTP Recovery V3")
print("=" * 65)

path = Path("/app/handlers/download.py")
backup = Path("/app/handlers/download.py.before_http_v3")

marker = "# DISKWALA_HTTP_RECOVERY_V3"

source = path.read_text(encoding="utf-8")

if marker in source:
    print("HTTP Recovery V3 already installed.")
    raise SystemExit(0)

tree = ast.parse(
    source,
    filename=str(path),
)

functions = {
    node.name: node
    for node in tree.body
    if isinstance(
        node,
        (ast.FunctionDef, ast.AsyncFunctionDef),
    )
}

required_functions = {
    "_check_status",
    "_wait_retry",
    "probe",
    "fetch",
    "_single",
    "_segmented",
}

missing_functions = required_functions - set(functions)

if missing_functions:
    raise RuntimeError(
        "Unsupported downloader version. Missing functions: "
        + ", ".join(sorted(missing_functions))
    )

classes = {
    node.name
    for node in tree.body
    if isinstance(node, ast.ClassDef)
}

required_classes = {
    "_Retry",
    "_NoRange",
    "DownloadError",
}

missing_classes = required_classes - classes

if missing_classes:
    raise RuntimeError(
        "Missing downloader exceptions: "
        + ", ".join(sorted(missing_classes))
    )

assignments = {}

for node in tree.body:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                assignments[target.id] = node

if "RETRY_STATUSES" not in assignments:
    raise RuntimeError(
        "RETRY_STATUSES is missing from download.py."
    )

retry_node = assignments["RETRY_STATUSES"]

retry_statuses = set(
    ast.literal_eval(retry_node.value)
)

new_statuses = {
    520,
    521,
    522,
    523,
    524,
}

retry_statuses.update(new_statuses)

retry_code = (
    "RETRY_STATUSES = {\n"
    + "".join(
        f"    {number},\n"
        for number in sorted(retry_statuses)
    )
    + "}\n"
)

lines = source.splitlines(keepends=True)

edits = []

edits.append(
    (
        retry_node.lineno - 1,
        retry_node.end_lineno,
        retry_code,
    )
)

print(
    "Configured retry statuses:",
    sorted(retry_statuses),
)

# Handle HTTP 520 during Range requests.
#
# The existing downloader already supports _NoRange.
# This allows it to switch to a normal GET without
# rewriting the entire download engine.

status_function = functions["_check_status"]

status_arguments = [
    argument.arg
    for argument in status_function.args.args
]

if (
    "response" not in status_arguments
    or "ranged" not in status_arguments
):
    raise RuntimeError(
        "Unexpected _check_status function signature."
    )

status_recovery = '''
    # HTTP Recovery V3
    if response.status in {520, 521, 522, 523, 524}:
        ray_id = response.headers.get("CF-Ray", "-")

        log.warning(
            "Upstream HTTP %d | host=%s | "
            "range=%s | cf-ray=%s",
            response.status,
            response.url.host,
            ranged,
            str(ray_id)[:80],
        )

        if response.status == 520 and ranged:
            log.warning(
                "HTTP 520 during Range request. "
                "Switching to normal GET."
            )

            raise _NoRange()

'''

insert_line = status_function.body[0].lineno - 1

edits.append(
    (
        insert_line,
        insert_line,
        status_recovery,
    )
)

# Add clearer error reporting when retries are exhausted.

wait_function = functions["_wait_retry"]

wait_arguments = [
    argument.arg
    for argument in wait_function.args.args
]

if "exc" in wait_arguments and "attempt" in wait_arguments:

    wait_recovery = '''
    # HTTP Recovery V3 retry diagnostics
    upstream_status = getattr(exc, "status", 0)

    if upstream_status in {520, 521, 522, 523, 524}:
        log.warning(
            "Upstream HTTP %d | retry=%d/%d",
            upstream_status,
            attempt,
            MAX_RETRIES,
        )

        if attempt >= MAX_RETRIES:
            raise DownloadError(
                f"Download server returned HTTP "
                f"{upstream_status} after multiple attempts. "
                "Please try again later or send a fresh link."
            ) from exc

'''

    insert_line = wait_function.body[0].lineno - 1

    edits.append(
        (
            insert_line,
            insert_line,
            wait_recovery,
        )
    )

    print("Retry diagnostics enabled.")

# Apply modifications from bottom to top so line numbers
# remain valid throughout installation.

for start, end, replacement in sorted(
    edits,
    key=lambda change: change[0],
    reverse=True,
):
    lines[start:end] = [replacement]

updated = marker + "\n" + "".join(lines)

# Verify the resulting Python source before saving it.

compile(
    updated,
    str(path),
    "exec",
)

updated_tree = ast.parse(updated)

updated_assignments = {}

for node in updated_tree.body:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                updated_assignments[target.id] = node

installed_statuses = set(
    ast.literal_eval(
        updated_assignments["RETRY_STATUSES"].value
    )
)

if not new_statuses.issubset(installed_statuses):
    raise RuntimeError(
        "HTTP retry status installation failed."
    )

if not backup.exists():
    shutil.copy2(
        path,
        backup,
    )

temporary = path.with_suffix(".py.tmp")

temporary.write_text(
    updated,
    encoding="utf-8",
)

temporary.replace(path)

print("HTTP 520 recovery enabled.")
print("HTTP 521 recovery enabled.")
print("HTTP 522 recovery enabled.")
print("HTTP 523 recovery enabled.")
print("HTTP 524 recovery enabled.")
print("Range fallback enabled.")
print("Existing download validation preserved.")
print("Existing download progress preserved.")
print("Existing cancellation support preserved.")
print("Existing public IP checks preserved.")
print("Python syntax validation passed.")

print("=" * 65)
print("HTTP RECOVERY V3 INSTALLED SUCCESSFULLY")
print("=" * 65)
PYTHON

# ============================================================
# Test HTTP recovery using simulated responses
# No external download requests are made during this test.
# ============================================================

RUN python - <<'PYTHON'
import ast
import logging
from pathlib import Path
from types import SimpleNamespace

path = Path("/app/handlers/download.py")

source = path.read_text(encoding="utf-8")

tree = ast.parse(source)

selected_nodes = []

required_classes = {
    "DownloadError",
    "LinkExpired",
    "NotAFile",
    "_NoRange",
    "_BadRequest",
    "_Blocked",
    "_Retry",
}

required_constants = {
    "RETRY_STATUSES",
    "EXPIRED_STATUSES",
    "LIMIT_STATUSES",
}

for node in tree.body:

    if isinstance(node, ast.ClassDef):
        if node.name in required_classes:
            selected_nodes.append(node)

    elif isinstance(node, ast.FunctionDef):
        if node.name == "_check_status":
            selected_nodes.append(node)

    elif isinstance(node, ast.Assign):
        names = {
            target.id
            for target in node.targets
            if isinstance(target, ast.Name)
        }

        if names & required_constants:
            selected_nodes.append(node)

test_module = ast.Module(
    body=selected_nodes,
    type_ignores=[],
)

ast.fix_missing_locations(test_module)

namespace = {
    "log": logging.getLogger("http-recovery-test"),
    "_retry_after": lambda response: None,
}

exec(
    compile(
        test_module,
        "<http-recovery-test>",
        "exec",
    ),
    namespace,
)

check_status = namespace["_check_status"]

Retry = namespace["_Retry"]

NoRange = namespace["_NoRange"]

DownloadError = namespace["DownloadError"]


def response(status):
    return SimpleNamespace(
        status=status,
        headers={},
        url=SimpleNamespace(
            host="test.invalid"
        ),
    )


print("=" * 65)
print("Running HTTP recovery self-tests")
print("=" * 65)

for status in (520, 521, 522, 523, 524):

    try:
        check_status(
            response(status),
            ranged=False,
        )

    except Retry as exc:
        if exc.status != status:
            raise RuntimeError(
                f"Incorrect retry status for HTTP {status}"
            )

        print(f"PASS: HTTP {status} is retryable.")

    else:
        raise RuntimeError(
            f"HTTP {status} retry test failed."
        )


try:
    check_status(
        response(520),
        ranged=True,
    )

except NoRange:
    print("PASS: HTTP 520 Range fallback.")

else:
    raise RuntimeError(
        "HTTP 520 Range fallback test failed."
    )


check_status(
    response(200),
    ranged=False,
)

print("PASS: HTTP 200 accepted.")


check_status(
    response(206),
    ranged=True,
)

print("PASS: HTTP 206 accepted.")


try:
    check_status(
        response(404),
        ranged=False,
    )

except DownloadError:
    print("PASS: HTTP 404 remains a download error.")

else:
    raise RuntimeError(
        "HTTP 404 should not be accepted."
    )


print("=" * 65)
print("ALL HTTP RECOVERY SELF-TESTS PASSED")
print("=" * 65)
PYTHON

# ============================================================
# Verify Python syntax
# ============================================================

RUN python -m compileall -q \
    /app/bot.py \
    /app/core \
    /app/handlers \
    /app/plugins

# ============================================================
# Network
# ============================================================

EXPOSE 8080

# ============================================================
# Start Telegram bot
# ============================================================

CMD ["python", "-u", "/app/bot.py"]
