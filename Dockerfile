# syntax=docker/dockerfile:1

# ============================================================
# DISKWALAV1 - V18.1
# Python + Telegram + MongoDB + Playwright + Chromium
# ============================================================

FROM python:3.11-slim-bookworm

# ============================================================
# Environment configuration
# ============================================================

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright \
    TZ=Asia/Kolkata \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    HOME=/home/diskwala \
    TMPDIR=/tmp

WORKDIR /app

# ============================================================
# Install system dependencies
# ============================================================

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        wget \
        unzip \
        build-essential \
        gcc \
        g++ \
        pkg-config \
        libffi-dev \
        libssl-dev \
        zlib1g-dev \
        libjpeg62-turbo-dev \
        libmagic1 \
        ffmpeg \
        mediainfo \
        aria2 \
        tzdata \
        fonts-liberation \
        fonts-noto-core \
        fonts-noto-color-emoji \
        tini && \
    ln -snf /usr/share/zoneinfo/Asia/Kolkata \
        /etc/localtime && \
    echo "Asia/Kolkata" > /etc/timezone && \
    rm -rf /var/lib/apt/lists/*

# ============================================================
# Create non-root application user
# ============================================================

RUN groupadd --system diskwala && \
    useradd \
        --system \
        --create-home \
        --home-dir /home/diskwala \
        --gid diskwala \
        --shell /usr/sbin/nologin \
        diskwala && \
    mkdir -p \
        /opt/playwright \
        /app/downloads \
        /app/temp \
        /app/cache \
        /app/logs && \
    chown -R diskwala:diskwala \
        /home/diskwala \
        /app

# ============================================================
# Install Python dependencies
# ============================================================

COPY requirements.txt /app/requirements.txt

RUN echo "Installing Python dependencies..." && \
    python -m pip install --upgrade \
        pip \
        setuptools \
        wheel && \
    python -m pip install \
        -r /app/requirements.txt && \
    python -m pip check

# ============================================================
# Install Playwright if not provided by requirements.txt
# ============================================================

RUN if ! python -c "import playwright" 2>/dev/null; then \
        python -m pip install "playwright>=1.48,<2"; \
    fi && \
    python -m pip check && \
    python -m playwright --version

# ============================================================
# Install Chromium and matching browser dependencies
# ============================================================

RUN echo "Installing Playwright Chromium..." && \
    python -m playwright install --with-deps chromium && \
    chmod -R a+rX /opt/playwright && \
    rm -rf /var/lib/apt/lists/*

# ============================================================
# Copy application source
# ============================================================

COPY --chown=diskwala:diskwala . /app/

# ============================================================
# Verify application source
# ============================================================

RUN set -eu; \
    echo "================================================"; \
    echo "CHECKING DISKWALAV1 SOURCE FILES"; \
    echo "================================================"; \
    for file in \
        /app/bot.py \
        /app/handlers/resolver.py \
        /app/requirements.txt \
        /app/fix_r18.py; \
    do \
        if [ ! -f "$file" ]; then \
            echo "[ERROR] Missing required file: $file"; \
            exit 1; \
        fi; \
        echo "[OK] Found: $file"; \
    done

# ============================================================
# Validate original Python source
# ============================================================

RUN python -m py_compile \
        /app/bot.py \
        /app/handlers/resolver.py \
        /app/fix_r18.py

# ============================================================
# Install Browser Recovery V15
# ============================================================

RUN set -eu; \
    RESOLVER="/app/handlers/resolver.py"; \
    echo "Checking Browser Recovery V15..."; \
    if grep -Fq \
        "# DISKWALA_BROWSER_RECOVERY_V15" \
        "$RESOLVER"; then \
        echo "[OK] V15 already installed"; \
    else \
        if [ ! -f /app/fix_r15.py ]; then \
            echo "[ERROR] fix_r15.py is missing"; \
            exit 1; \
        fi; \
        python -u /app/fix_r15.py; \
    fi; \
    python -m py_compile "$RESOLVER"; \
    grep -Fq \
        "# DISKWALA_BROWSER_RECOVERY_V15" \
        "$RESOLVER"; \
    echo "[OK] V15 verified"

# ============================================================
# Install Browser Recovery V16
# ============================================================

RUN set -eu; \
    RESOLVER="/app/handlers/resolver.py"; \
    echo "Checking Browser Recovery V16..."; \
    if grep -Fq \
        "# DISKWALA_BROWSER_RECOVERY_V16" \
        "$RESOLVER"; then \
        echo "[OK] V16 already installed"; \
    else \
        if [ ! -f /app/fix_r16.py ]; then \
            echo "[ERROR] fix_r16.py is missing"; \
            exit 1; \
        fi; \
        python -u /app/fix_r16.py; \
    fi; \
    python -m py_compile "$RESOLVER"; \
    grep -Fq \
        "# DISKWALA_BROWSER_RECOVERY_V16" \
        "$RESOLVER"; \
    echo "[OK] V16 verified"

# ============================================================
# Install Browser Recovery V17
# ============================================================

RUN set -eu; \
    RESOLVER="/app/handlers/resolver.py"; \
    echo "Checking Browser Recovery V17..."; \
    if grep -Fq \
        "# DISKWALA_BROWSER_RECOVERY_V17" \
        "$RESOLVER"; then \
        echo "[OK] V17 already installed"; \
    else \
        if [ ! -f /app/fix_r17.py ]; then \
            echo "[ERROR] fix_r17.py is missing"; \
            exit 1; \
        fi; \
        python -u /app/fix_r17.py; \
    fi; \
    python -m py_compile "$RESOLVER"; \
    grep -Fq \
        "# DISKWALA_BROWSER_RECOVERY_V17" \
        "$RESOLVER"; \
    echo "[OK] V17 verified"

# ============================================================
# Install Browser Recovery V18.1
# ============================================================

RUN set -eu; \
    echo "================================================"; \
    echo "INSTALLING BROWSER RECOVERY V18.1"; \
    echo "================================================"; \
    python -u /app/fix_r18.py; \
    python -m py_compile /app/handlers/resolver.py; \
    echo "[OK] V18.1 installer completed"

# ============================================================
# Strict verification of installed resolver
# ============================================================

RUN python - <<'PYTHON'
import ast
import hashlib
from pathlib import Path

resolver = Path("/app/handlers/resolver.py")

if not resolver.is_file():
    raise SystemExit("[ERROR] Resolver missing")

source = resolver.read_text(encoding="utf-8")

tree = ast.parse(
    source,
    filename=str(resolver),
)

compile(
    source,
    str(resolver),
    "exec",
)

required_markers = [
    "# DISKWALA_BROWSER_RECOVERY_V15",
    "# DISKWALA_BROWSER_RECOVERY_V16",
    "# DISKWALA_BROWSER_RECOVERY_V17",
    "# DISKWALA_BROWSER_RECOVERY_V18",
    "V18.1 BROWSER RECOVERY ACTIVE",
    "V18 CONTROL",
    "V18 MATCH SUMMARY",
    "V18 AMBIGUOUS CONTROLS",
    "_V18_EXTRA_LABELS",
    "_V18_EXTRA_BLOCKED",
    "v16_store_candidate",
    "v15_download_received",
    "v16_allowed_url",
]

for marker in required_markers:
    if marker not in source:
        raise SystemExit(
            f"[ERROR] Missing resolver marker: {marker}"
        )

    print(f"[OK] {marker}")

functions = [
    node
    for node in ast.walk(tree)
    if isinstance(
        node,
        (ast.FunctionDef, ast.AsyncFunctionDef),
    )
    and node.name == "v15_click_download"
]

if len(functions) != 1:
    raise SystemExit(
        "[ERROR] Expected exactly one click handler"
    )

handler = ast.get_source_segment(
    source,
    functions[0],
)

if not handler:
    raise SystemExit(
        "[ERROR] Cannot inspect click handler"
    )

if "V18 MATCH SUMMARY" not in handler:
    raise SystemExit(
        "[ERROR] V18 matcher is not installed "
        "inside the active click handler"
    )

if "V17 MATCH SUMMARY" in handler:
    raise SystemExit(
        "[ERROR] Old V17 matcher is still active"
    )

digest = hashlib.sha256(
    source.encode("utf-8")
).hexdigest()

Path("/app/resolver.sha256").write_text(
    digest + "\n",
    encoding="utf-8",
)

print("================================================")
print("[OK] Resolver syntax verified")
print("[OK] V18.1 active matcher verified")
print(f"[OK] Resolver SHA256: {digest}")
print("================================================")
PYTHON

# ============================================================
# Compile application modules
# ============================================================

RUN set -eu; \
    python -m py_compile /app/bot.py; \
    for directory in handlers core plugins; do \
        if [ -d "/app/$directory" ]; then \
            python -m compileall -q "/app/$directory"; \
        fi; \
    done; \
    python -m pip check

# ============================================================
# Prepare runtime directories
# ============================================================

RUN mkdir -p \
        /app/downloads \
        /app/temp \
        /app/cache \
        /app/logs \
        /home/diskwala/.cache && \
    chown -R diskwala:diskwala \
        /app \
        /home/diskwala

# ============================================================
# Create startup verification script
# ============================================================

RUN cat > /usr/local/bin/start-diskwala <<'SCRIPT'
#!/bin/sh

set -eu

cd /app

echo "================================================"
echo "DISKWALAV1 V18.1 CONTAINER STARTING"
echo "================================================"

python - <<'PYTHON'
import hashlib
import os
import sys

from pathlib import Path

resolver = Path("/app/handlers/resolver.py")

expected_file = Path("/app/resolver.sha256")

if not resolver.is_file():
    raise SystemExit("[ERROR] Runtime resolver missing")

if not expected_file.is_file():
    raise SystemExit("[ERROR] Resolver checksum missing")

content = resolver.read_bytes()

expected = expected_file.read_text(
    encoding="utf-8"
).strip()

actual = hashlib.sha256(content).hexdigest()

if actual != expected:
    raise SystemExit(
        "[ERROR] Runtime resolver differs from "
        "the verified build resolver"
    )

source = content.decode("utf-8")

required = [
    "V18.1 BROWSER RECOVERY ACTIVE",
    "V18 MATCH SUMMARY",
    "# DISKWALA_BROWSER_RECOVERY_V18",
]

for marker in required:
    if marker not in source:
        raise SystemExit(
            f"[ERROR] Runtime marker missing: {marker}"
        )

print(f"[OK] Python: {sys.version.split()[0]}")
print(f"[OK] Resolver file: {resolver}")
print(f"[OK] Resolver SHA256: {actual}")
print("[OK] V18.1 resolver verified at startup")

revision = os.getenv("RENDER_GIT_COMMIT")

if revision:
    print(f"[OK] Deployment commit: {revision[:12]}")

print("[OK] Starting Telegram application")
PYTHON

exec python -u /app/bot.py
SCRIPT

RUN chmod 755 /usr/local/bin/start-diskwala

# ============================================================
# Switch to non-root application user
# ============================================================

USER diskwala

# ============================================================
# Offline Chromium smoke test
# ============================================================

RUN python - <<'PYTHON'
import asyncio

from playwright.async_api import async_playwright


async def main():

    async with async_playwright() as playwright:

        browser = await playwright.chromium.launch(
            headless=True,
            args=[
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )

        try:
            page = await browser.new_page()

            await page.set_content(
                """
                <!DOCTYPE html>
                <html>
                <body>
                    <button id="download">
                        Download File
                    </button>

                    <a href="/app">
                        Download App
                    </a>

                    <button disabled>
                        Disabled Button
                    </button>
                </body>
                </html>
                """
            )

            button = page.get_by_role(
                "button",
                name="Download File",
                exact=True,
            )

            if await button.count() != 1:
                raise RuntimeError(
                    "Button detection failed"
                )

            if not await button.is_visible():
                raise RuntimeError(
                    "Button visibility check failed"
                )

            if not await button.is_enabled():
                raise RuntimeError(
                    "Button enabled check failed"
                )

            await button.click(timeout=5000)

            print("[OK] Chromium launched successfully")
            print("[OK] Browser page creation successful")
            print("[OK] Playwright locator successful")
            print("[OK] Local button click successful")
            print(f"[OK] Chromium: {browser.version}")

        finally:
            await browser.close()


asyncio.run(main())
PYTHON

# ============================================================
# Final build summary
# ============================================================

RUN echo "================================================" && \
    echo "DISKWALAV1 V18.1 BUILD COMPLETE" && \
    echo "================================================" && \
    echo "[OK] Python dependencies installed" && \
    echo "[OK] Chromium installed" && \
    echo "[OK] Playwright smoke test completed" && \
    echo "[OK] V18.1 resolver verified" && \
    echo "[OK] Startup verification enabled" && \
    echo "================================================"

# ============================================================
# Container startup
# ============================================================

ENTRYPOINT ["/usr/bin/tini", "--"]

CMD ["/usr/local/bin/start-diskwala"]
