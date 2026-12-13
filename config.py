import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv


# ==========================================
# ENVIRONMENT
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")


def get_env(name, default=""):
    return os.getenv(name, default).strip()


def get_int(name, default=0):
    try:
        return int(os.getenv(name, str(default)))
    except (ValueError, TypeError):
        return default


def get_bool(name, default=False):
    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in (
        "true",
        "1",
        "yes",
        "on"
    )


# ==========================================
# APPLICATION
# ==========================================

APP_NAME = "DiskwalaV1"

BOT_NAME = get_env(
    "BOT_NAME",
    "DiskwalaV1"
)

SESSION_NAME = get_env(
    "SESSION_NAME",
    "DiskwalaBot"
)


# ==========================================
# TELEGRAM CONFIGURATION
# ==========================================

API_ID = get_int("API_ID")

API_HASH = get_env("API_HASH")

BOT_TOKEN = get_env("BOT_TOKEN")

OWNER_ID = get_int("OWNER_ID")

ADMIN_ID = get_int(
    "ADMIN_ID",
    OWNER_ID
)

ADMINS = [
    int(value)
    for value in get_env(
        "ADMINS",
        str(OWNER_ID)
    ).replace(",", " ").split()
    if value.lstrip("-").isdigit()
    and int(value) != 0
]


# ==========================================
# TELEGRAM CHANNELS
# ==========================================

LOG_CHANNEL = get_int("LOG_CHANNEL")

LOG_CHANNEL_ID = get_int(
    "LOG_CHANNEL_ID",
    LOG_CHANNEL
)

DUMP_CHANNEL = get_int("DUMP_CHANNEL")

DUMP_CHANNEL_ID = get_int(
    "DUMP_CHANNEL_ID",
    DUMP_CHANNEL
)

FORCE_SUB_CHANNEL = get_env(
    "FORCE_SUB_CHANNEL"
)


# ==========================================
# DATABASE
# ==========================================

MONGO_URI = (
    get_env("MONGO_URI")
    or get_env("MONGO_URL")
    or get_env("DATABASE_URL")
    or get_env("DB_URI")
)

MONGO_URL = MONGO_URI

DATABASE_URL = MONGO_URI

DATABASE_URI = MONGO_URI

DB_URI = MONGO_URI

DB_NAME = get_env(
    "DB_NAME",
    "DiskwalaV1"
)

DATABASE_NAME = DB_NAME


# ==========================================
# DISKWALA CONFIGURATION
# ==========================================

DISKWALA_API_KEY = (
    get_env("DISKWALA_API_KEY")
    or get_env("WEBSITE_API_KEY")
)

WEBSITE_API_KEY = DISKWALA_API_KEY

DISKWALA_API_URL = get_env(
    "DISKWALA_API_URL"
)

UPLOAD_URL = DISKWALA_API_URL

UPLOAD_FIELD = get_env(
    "UPLOAD_FIELD",
    "file"
)

AUTH_HEADER = get_env(
    "AUTH_HEADER",
    "Authorization"
)

AUTH_PREFIX = os.getenv(
    "AUTH_PREFIX",
    "Bearer"
).strip()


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
# DOWNLOAD SETTINGS
# ==========================================

DOWNLOAD_DIR = Path(
    get_env(
        "DOWNLOAD_DIR",
        str(BASE_DIR / "downloads")
    )
).expanduser().resolve()

DOWNLOAD_DIR.mkdir(
    parents=True,
    exist_ok=True
)

DOWNLOAD_PATH = str(DOWNLOAD_DIR)

MAX_CONCURRENT_DOWNLOADS = max(
    1,
    min(
        get_int("MAX_CONCURRENT_DOWNLOADS", 4),
        16
    )
)

MAX_CONCURRENT_UPLOADS = max(
    1,
    min(
        get_int("MAX_CONCURRENT_UPLOADS", 2),
        8
    )
)

MAX_CONCURRENT = MAX_CONCURRENT_DOWNLOADS

MAX_RETRIES = max(
    1,
    get_int("MAX_RETRIES", 3)
)

CHUNK_SIZE = max(
    1,
    get_int("CHUNK_SIZE_MB", 2)
) * 1024 * 1024

MAX_FILE_SIZE = max(
    1,
    get_int("MAX_FILE_SIZE_GB", 10)
) * 1024 * 1024 * 1024

MIN_FREE_SPACE = max(
    1,
    get_int("MIN_FREE_SPACE_MB", 256)
) * 1024 * 1024

CONNECT_TIMEOUT = get_int(
    "CONNECT_TIMEOUT",
    30
)

READ_TIMEOUT = get_int(
    "READ_TIMEOUT",
    300
)

PROGRESS_INTERVAL = get_int(
    "PROGRESS_INTERVAL",
    3
)

AUTO_DELETE = get_bool(
    "AUTO_DELETE",
    False
)


# ==========================================
# RENDER CONFIGURATION
# ==========================================

PORT = get_int("PORT", 10000)

HOST = "0.0.0.0"

WEB_SERVER = get_bool(
    "WEB_SERVER",
    True
)


# ==========================================
# HTTP SETTINGS
# ==========================================

USER_AGENT = "DiskwalaV1/2.0"

DOWNLOAD_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "*/*",
    "Accept-Encoding": "identity"
}


# ==========================================
# CONFIGURATION STATUS
# ==========================================

def show_config():
    print("=" * 45)

    print(f"Application: {APP_NAME}")

    print(
        "Telegram bot token:",
        "Configured" if BOT_TOKEN else "Missing"
    )

    print(
        "Database:",
        "Configured" if MONGO_URI else "Missing"
    )

    print(
        "DiskWala API key:",
        "Configured"
        if DISKWALA_API_KEY
        else "Missing"
    )

    print(
        "DiskWala upload endpoint:",
        "Configured"
        if UPLOAD_ENABLED
        else "Not configured"
    )

    print(
        f"Download directory: {DOWNLOAD_DIR}"
    )

    print(
        f"Parallel downloads: "
        f"{MAX_CONCURRENT_DOWNLOADS}"
    )

    print(
        f"Parallel uploads: "
        f"{MAX_CONCURRENT_UPLOADS}"
    )

    print(f"Port: {PORT}")

    print("=" * 45)
