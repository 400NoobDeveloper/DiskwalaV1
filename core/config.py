import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv


# ==========================================
# LOAD ENVIRONMENT VARIABLES
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")


# ==========================================
# HELPER FUNCTIONS
# ==========================================

def get_int(name, default, minimum=1, maximum=None):
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default

    value = max(minimum, value)

    if maximum is not None:
        value = min(value, maximum)

    return value


def get_bool(name, default=False):
    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in (
        "true",
        "yes",
        "1",
        "on"
    )


# ==========================================
# APPLICATION SETTINGS
# ==========================================

APP_NAME = "DiskwalaV1"

DOWNLOAD_DIR = Path(
    os.getenv(
        "DOWNLOAD_DIR",
        str(BASE_DIR / "downloads")
    )
).expanduser().resolve()

DOWNLOAD_DIR.mkdir(
    parents=True,
    exist_ok=True
)


# ==========================================
# DOWNLOAD SETTINGS
# ==========================================

MAX_CONCURRENT_DOWNLOADS = get_int(
    "MAX_CONCURRENT_DOWNLOADS",
    4,
    1,
    16
)

MAX_CONCURRENT_UPLOADS = get_int(
    "MAX_CONCURRENT_UPLOADS",
    2,
    1,
    8
)

CHUNK_SIZE = get_int(
    "CHUNK_SIZE_MB",
    2,
    1,
    16
) * 1024 * 1024

MAX_RETRIES = get_int(
    "MAX_RETRIES",
    3,
    1,
    10
)

CONNECT_TIMEOUT = get_int(
    "CONNECT_TIMEOUT",
    30
)

READ_TIMEOUT = get_int(
    "READ_TIMEOUT",
    300
)

MAX_FILE_SIZE = get_int(
    "MAX_FILE_SIZE_GB",
    10
) * 1024 * 1024 * 1024

PROGRESS_INTERVAL = get_int(
    "PROGRESS_INTERVAL",
    3
)

MIN_FREE_SPACE = get_int(
    "MIN_FREE_SPACE_MB",
    512
) * 1024 * 1024


# ==========================================
# OPTIONAL DISKWALA CONFIGURATION
# ==========================================

DISKWALA_API_URL = os.getenv(
    "DISKWALA_API_URL",
    ""
).strip()

DISKWALA_API_KEY = (
    os.getenv("DISKWALA_API_KEY", "").strip()
    or os.getenv("WEBSITE_API_KEY", "").strip()
)

UPLOAD_FIELD = os.getenv(
    "UPLOAD_FIELD",
    "file"
).strip()

AUTH_HEADER = os.getenv(
    "AUTH_HEADER",
    "Authorization"
).strip()

AUTH_PREFIX = os.getenv(
    "AUTH_PREFIX",
    "Bearer"
).strip()

AUTO_DELETE = get_bool(
    "AUTO_DELETE",
    False
)


# ==========================================
# VALIDATE OPTIONAL UPLOAD URL
# ==========================================

def valid_upload_url(url):
    if not url:
        return False

    try:
        parsed = urlparse(url)

        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and not parsed.username
            and not parsed.password
        )

    except ValueError:
        return False


UPLOAD_ENABLED = valid_upload_url(
    DISKWALA_API_URL
)


# ==========================================
# HTTP SETTINGS
# ==========================================

USER_AGENT = (
    "DiskwalaV1/2.0 "
    "(Python Media Transfer Client)"
)

DOWNLOAD_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "*/*",
    "Accept-Encoding": "identity"
}


# ==========================================
# DISPLAY CONFIGURATION
# ==========================================

def show_config():
    print("=" * 50)
    print(f"Application: {APP_NAME}")
    print(f"Download directory: {DOWNLOAD_DIR}")
    print(
        f"Parallel downloads: "
        f"{MAX_CONCURRENT_DOWNLOADS}"
    )
    print(
        f"Parallel uploads: "
        f"{MAX_CONCURRENT_UPLOADS}"
    )
    print(
        f"Chunk size: "
        f"{CHUNK_SIZE // 1024 // 1024} MB"
    )
    print(
        f"Maximum file size: "
        f"{MAX_FILE_SIZE // 1024**3} GB"
    )
    print(f"Download attempts: {MAX_RETRIES}")

    if UPLOAD_ENABLED:
        print("Upload mode: ENABLED")
    else:
        print("Upload mode: LOCAL DOWNLOAD ONLY")

        if DISKWALA_API_URL:
            print(
                "Warning: Invalid upload endpoint."
            )

        print(
            "Downloaded files will be saved locally."
        )

    print(
        "Website API key: "
        + (
            "CONFIGURED"
            if DISKWALA_API_KEY
            else "NOT CONFIGURED"
        )
    )

    print("=" * 50)
