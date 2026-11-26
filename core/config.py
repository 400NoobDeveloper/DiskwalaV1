"""
core/config.py

Reads only these environment variables:
API_ID, API_HASH, BOT_TOKEN, DATABASE_URI, ADMIN_ID (required)
PORT (optional, default 8080)

Every other setting is stored in MongoDB.
"""

import os
import sys

REQUIRED_VARS = ("API_ID", "API_HASH", "BOT_TOKEN", "DATABASE_URI", "ADMIN_ID")


def _fail(message):
    print("Config error: " + message, flush=True)
    sys.exit(1)


def _read_required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        _fail(name + " is missing. Set it in your environment variables.")
    return value


def _read_int(name, value):
    try:
        return int(value)
    except ValueError:
        _fail(name + " must be a number.")
    return 0


def _load():
    api_id = _read_int("API_ID", _read_required("API_ID"))
    api_hash = _read_required("API_HASH")
    bot_token = _read_required("BOT_TOKEN")
    database_uri = _read_required("DATABASE_URI")
    admin_id = _read_int("ADMIN_ID", _read_required("ADMIN_ID"))

    port_raw = os.environ.get("PORT", "").strip() or "8080"
    port = _read_int("PORT", port_raw)
    if port < 1 or port > 65535:
        _fail("PORT must be between 1 and 65535.")

    if ":" not in bot_token:
        _fail("BOT_TOKEN does not look like a valid bot token.")
    if not database_uri.startswith(("mongodb://", "mongodb+srv://")):
        _fail("DATABASE_URI must start with mongodb:// or mongodb+srv://")

    return api_id, api_hash, bot_token, database_uri, admin_id, port


API_ID, API_HASH, BOT_TOKEN, DATABASE_URI, ADMIN_ID, PORT = _load()


def validate():
    """Called first by bot.py. Loading already ran on import and exits on error."""
    for name in REQUIRED_VARS:
        if not globals().get(name):
            _fail(name + " is missing.")
    return True
