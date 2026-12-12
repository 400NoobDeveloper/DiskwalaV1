"""
core/client.py

Creates and holds the Telegram clients.

  bot          the bot Client, always running, in-memory session
  user         the optional Premium user Client, started from a saved
               string session

Also holds the upload size limits and the Pyrogram speed settings.

Premium mode needs all three:
  - a user Client that is running
  - that account is Telegram Premium
  - a Log Channel is set (log_channel in the database)
"""

import logging

from pyrogram import Client

from core import config, dbmain

log = logging.getLogger("client")

# ---------------------------------------------------------------------------
# Upload limits (bytes)
# ---------------------------------------------------------------------------

LIMIT_NORMAL = 2097152000    # 2000 MiB, Telegram maximum for normal accounts and bots
LIMIT_PREMIUM = 4194304000   # 4000 MiB, Telegram maximum for Premium accounts

# ---------------------------------------------------------------------------
# Pyrogram speed settings
# ---------------------------------------------------------------------------

BOT_WORKERS = 16
SLEEP_THRESHOLD = 10                 # FloodWait above this is raised to our own handler
BOT_MAX_TRANSMISSIONS = 4            # parallel uploads or downloads per client
USER_MAX_TRANSMISSIONS = 4


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

state = {
    "user": None,        # running user Client or None
    "premium": False,    # last result of get_me().is_premium
    "user_name": "",     # first name of the session account, "" when unknown
}

# Whether the admin has already been told about the current Premium status.
# Used so a non-Premium session does not send a message on every check.
_notified = {"premium": None}


def tgcrypto_ok():
    """True when TgCrypto is installed, so Pyrogram can use fast encryption."""
    try:
        import tgcrypto  # noqa: F401
        return True
    except ImportError:
        return False


bot = Client(
    name="bot",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    bot_token=config.BOT_TOKEN,
    in_memory=True,
    plugins=dict(root="plugins"),
    workers=BOT_WORKERS,
    sleep_threshold=SLEEP_THRESHOLD,
    max_concurrent_transmissions=BOT_MAX_TRANSMISSIONS,
)


# ---------------------------------------------------------------------------
# Admin notifications
# ---------------------------------------------------------------------------

async def _tell_admin(text):
    """Send a message to the admin. Failures are logged, never raised."""
    try:
        await bot.send_message(config.ADMIN_ID, text)
        return True
    except Exception as exc:
        log.warning("Could not message admin: %s", type(exc).__name__)
        return False


async def _notify_premium(premium):
    """Tell the admin about a Premium status change, once per status."""
    if _notified["premium"] == premium:
        return

    _notified["premium"] = premium

    if premium:
        name = state.get("user_name") or "the session account"
        await _tell_admin(
            "Premium mode is on (4000 MiB per file).\n"
            "Account: " + name
        )
    else:
        await _tell_admin(
            "Premium mode is off. Normal mode is used (2000 MiB per file).\n"
            "Premium mode needs a Premium string session and a Log Channel."
        )


# ---------------------------------------------------------------------------
# User client
# ---------------------------------------------------------------------------

async def start_user():
    """
    Start the user Client when a string session is saved.
    Returns True when the client is running, False otherwise.
    """
    session = await dbmain.get_bot_setting("string_session")

    if not session:
        state["user"] = None
        state["premium"] = False
        state["user_name"] = ""
        _notified["premium"] = None
        return False

    user = Client(
        name="user",
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        session_string=session,
        in_memory=True,
        no_updates=True,
        sleep_threshold=SLEEP_THRESHOLD,
        max_concurrent_transmissions=USER_MAX_TRANSMISSIONS,
    )

    try:
        await user.start()
    except Exception as exc:
        log.warning("User client failed to start: %s: %s", type(exc).__name__, exc)
        state["user"] = None
        state["premium"] = False
        state["user_name"] = ""
        _notified["premium"] = None
        await _tell_admin(
            "The string session could not start, so normal mode is used.\n"
            "Set a new string session from /bsetting."
        )
        return False

    state["user"] = user
    await check_premium()
    return True


async def stop_user():
    """Stop the user Client and clear the Premium state."""
    user = state.get("user")

    state["user"] = None
    state["premium"] = False
    state["user_name"] = ""
    _notified["premium"] = None

    if user is not None:
        try:
            await user.stop()
        except Exception as exc:
            log.warning("User client stop error: %s: %s", type(exc).__name__, exc)


async def restart_user():
    """Stop and start the user Client. Used after a new string session is saved."""
    await stop_user()
    return await start_user()


async def check_premium():
    """
    Refresh the Premium status from get_me().
    Returns True when Premium mode is available.
    Any problem falls back to normal mode.
    """
    user = state.get("user")

    if user is None:
        state["premium"] = False
        state["user_name"] = ""
        await _notify_premium(False)
        return False

    try:
        me = await user.get_me()
        state["premium"] = bool(getattr(me, "is_premium", False))
        state["user_name"] = me.first_name or ""
    except Exception as exc:
        log.warning("Premium check failed: %s: %s", type(exc).__name__, exc)
        state["premium"] = False
        state["user_name"] = ""

    await _notify_premium(state["premium"])
    return state["premium"]


# ---------------------------------------------------------------------------
# Limit
# ---------------------------------------------------------------------------

async def get_limit():
    """
    Returns (limit_bytes, premium_mode).

    Premium mode needs a running user Client, a Premium account,
    and a Log Channel. Without all three the normal limit is used.
    """
    log_channel = await dbmain.get_bot_setting("log_channel")

    if state.get("user") is not None and state.get("premium") and log_channel:
        return LIMIT_PREMIUM, True

    return LIMIT_NORMAL, False


def get_user_client():
    """Return the running user Client, or None."""
    return state.get("user")
