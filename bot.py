"""
bot.py

Entry point: startup, shutdown and signal handling.
Run with:  python3 bot.py

Startup order:
  1. check the environment variables (core/config.py)
  2. open the health-check web server (Render, Koyeb and Heroku need an open port)
  3. clean the temp folder
  4. connect to MongoDB
  5. register the button and link handlers, start the bot
     (the plugins/ commands are loaded by Pyrogram on start)
  6. start the Premium user client when a string session is saved

SIGINT and SIGTERM stop the bot cleanly: running jobs are cancelled,
clients and the database are closed, and the temp folder is cleaned.
"""

import asyncio
import logging
import signal
import sys

# Pyrogram binds to the current event loop when it is imported, so the
# loop must exist before any project module is imported.
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

log = logging.getLogger("bot")


async def main():
    from core import config

    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("pyrogram").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)

    from core import client as core_client
    from core import dbmain
    from handlers import callback, toolkits, uploader

    stop = asyncio.Event()

    def request_stop(*_):
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, request_stop)
        except NotImplementedError:
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))

    started = {"web": False, "db": False, "bot": False}
    try:
        await toolkits.start_web(config.PORT)
        started["web"] = True

        toolkits.clean_temp_dir()

        await dbmain.connect()
        started["db"] = True

        callback.register(core_client.bot)
        uploader.register(core_client.bot)

        await core_client.bot.start()
        started["bot"] = True
        me = await core_client.bot.get_me()
        log.info("Bot started as @%s", me.username)

        try:
            if await core_client.start_user():
                log.info("User client started (Premium: %s)", core_client.state.get("premium"))
        except Exception as exc:
            log.warning("User client did not start: %s", type(exc).__name__)

        await stop.wait()
        log.info("Stopping...")
    finally:
        await shutdown(started, core_client, dbmain, toolkits, uploader)


async def shutdown(started, core_client, dbmain, toolkits, uploader):
    async def step(label, coro):
        try:
            await coro
        except Exception as exc:
            log.warning("Shutdown step '%s' failed: %s", label, type(exc).__name__)

    await step("jobs", uploader.cancel_all())
    await step("user client", core_client.stop_user())
    if started["bot"]:
        await step("bot", core_client.bot.stop())
    if started["db"]:
        dbmain.close()
    if started["web"]:
        await step("web server", toolkits.stop_web())
    try:
        toolkits.clean_temp_dir()
    except Exception as exc:
        log.warning("Temp cleanup failed: %s", type(exc).__name__)
    log.info("Stopped.")


if __name__ == "__main__":
    exit_code = 0
    try:
        loop.run_until_complete(main())
    except KeyboardInterrupt:
        pass
    except SystemExit:
        raise
    except Exception:
        logging.getLogger("bot").exception("The bot stopped because of an error")
        exit_code = 1
    finally:
        loop.close()
    sys.exit(exit_code)
