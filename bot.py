"""
bot.py

The only entry point.

Startup order:
  1. validate config
  2. delete leftover temp files from an earlier crash
  3. connect the database
  4. start the bot client with plugins loaded
  5. register /settings, /usettings and /bsetting with Telegram
  6. start the optional user client if a string session is saved
  7. start the health-check web server on PORT
  8. idle until SIGTERM or SIGINT

Shutdown (SIGTERM, SIGINT, or a startup error):
  cancel running jobs, stop the web server, stop the user client,
  stop the bot client, close the database, delete temp files.
"""

import asyncio
import logging
import signal
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    stream=sys.stdout,
)
logging.getLogger("pyrogram").setLevel(logging.WARNING)
logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

log = logging.getLogger("bot")

# Step 1: validate config. Exits with a clear message if a variable is missing.
from core import config  # noqa: E402

config.validate()
log.info("Config loaded")

# The event loop must exist before the Pyrogram clients are created.
LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)

from pyrogram.types import BotCommand  # noqa: E402

from core import client as core_client  # noqa: E402
from core import dbmain  # noqa: E402
from handlers import callback, toolkits, uploader  # noqa: E402

COMMANDS = [
    BotCommand("settings", "Help and general settings"),
    BotCommand("usettings", "Your download settings"),
    BotCommand("bsetting", "Bot settings (admin only)"),
]

STOP = asyncio.Event()
_started = {"web": False, "bot": False, "db": False}


def _on_signal(signame):
    log.info("Received %s, shutting down", signame)
    LOOP.call_soon_threadsafe(STOP.set)


def _install_signals():
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            LOOP.add_signal_handler(sig, _on_signal, sig.name)
        except (NotImplementedError, RuntimeError):
            # Windows: add_signal_handler is not available.
            signal.signal(sig, lambda s, f: _on_signal(signal.Signals(s).name))


async def startup():
    # Step 2: remove leftovers from an earlier crash.
    toolkits.ensure_temp_dir()
    removed = toolkits.clean_temp_dir()
    log.info("Temp folder cleaned, %s old items removed", removed)

    if core_client.tgcrypto_ok():
        log.info("TgCrypto found")
    else:
        log.warning("TgCrypto is not installed. Uploads and downloads will be slow.")

    # Step 3: database.
    await dbmain.connect()
    _started["db"] = True
    log.info("Database connected")

    # Step 4: bot client. Plugins load from the plugins folder on start.
    uploader.register(core_client.bot)
    callback.register(core_client.bot)
    await core_client.bot.start()
    _started["bot"] = True
    me = await core_client.bot.get_me()
    log.info("Bot started as @%s", me.username)

    # Step 5: commands.
    try:
        await core_client.bot.set_bot_commands(COMMANDS)
        log.info("Commands registered")
    except Exception as exc:
        log.warning("Could not register commands: %s", type(exc).__name__)

    # Step 6: optional user client.
    if await dbmain.get_bot_setting("string_session"):
        if await core_client.start_user():
            mode = "Premium" if core_client.state.get("premium") else "not Premium"
            log.info("User client started (%s)", mode)
        else:
            log.warning("User client could not start, normal mode is used")
    else:
        log.info("No string session saved, normal mode is used")

    limit, premium = await core_client.get_limit()
    log.info("Upload limit: %s (%s mode)", toolkits.human_size(limit),
             "Premium" if premium else "normal")

    if not toolkits.has_ffmpeg():
        log.info("ffmpeg not found, HD and 4K previews are off")

    # Step 7: health server.
    await toolkits.start_web(config.PORT)
    _started["web"] = True

    log.info("Bot is running")


async def shutdown():
    log.info("Stopping")

    for job in list(uploader.JOBS.values()):
        job["cancel"].set()
    await asyncio.sleep(1)

    if _started["web"]:
        await toolkits.stop_web()

    try:
        await core_client.stop_user()
    except Exception as exc:
        log.warning("User client stop error: %s", type(exc).__name__)

    if _started["bot"]:
        try:
            await core_client.bot.stop()
        except Exception as exc:
            log.warning("Bot stop error: %s", type(exc).__name__)

    if _started["db"]:
        dbmain.close()

    toolkits.clean_temp_dir()
    log.info("Stopped cleanly")


async def main():
    _install_signals()
    try:
        await startup()
        # Step 8: idle.
        await STOP.wait()
    except Exception as exc:
        log.error("Startup failed: %s", type(exc).__name__)
        raise
    finally:
        await shutdown()


if __name__ == "__main__":
    exit_code = 0
    try:
        LOOP.run_until_complete(main())
    except KeyboardInterrupt:
        LOOP.run_until_complete(shutdown())
    except Exception:
        exit_code = 1
    finally:
        pending = [t for t in asyncio.all_tasks(LOOP) if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            LOOP.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        LOOP.close()
    sys.exit(exit_code)
