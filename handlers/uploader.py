"""
handlers/uploader.py

Main link handler (private chat, any message containing a link).

Order for every request:
  force-sub check -> resolve -> for each file: download -> send by media type
  -> delete temp file. Folders show "3/25" in the status message.

Also handles: user settings, size limit and splitting, thumbnails, the
upload pipeline (next file downloads while the current one uploads),
FloodWait, request logs to the Log Channel and the final failed list.

Used by handlers/callback.py:
  cancel_job(job_id, user_id) -> bool
  is_member(client, user_id)  -> bool
  take_pending(user_id)       -> url or None
  run_job(client, user, chat_id, url, reply_to=None)

register(app) is called from bot.py.
"""

import asyncio
import logging
import os
import time
import uuid

from pyrogram import enums, filters
from pyrogram.errors import FloodWait, MessageNotModified, RPCError, UserNotParticipant
from pyrogram.handlers import MessageHandler
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from core import client as core_client
from core import config, dbmain
from handlers import download, resolver, toolkits

log = logging.getLogger("uploader")

PM = enums.ParseMode.DISABLED          # file names with _ or * must not break formatting
COMMANDS = ["settings", "usettings", "bsetting"]
FILE_PAUSE = 2                         # seconds between files of a folder
PART_PAUSE = 1                         # seconds between parts
ALERT_GAP = 3600                       # admin alerts at most once per hour per kind
MAX_FAILED_LINES = 30

JOBS = {}          # job_id -> {"user_id": int, "cancel": asyncio.Event}
ACTIVE = set()     # user ids with a running job
PENDING = {}       # user_id -> url waiting for force-sub
_ffmpeg_told = set()
_alerts = {}
_peer_ok = set()


class UploadError(Exception):
    """Message is safe to show to the user."""


class Ctx:
    """Everything one job needs."""

    def __init__(self, bot, user, chat_id, job_id, cancel, status, settings):
        self.bot = bot
        self.user = user
        self.chat_id = chat_id
        self.job_id = job_id
        self.cancel = cancel
        self.status = status
        self.settings = settings
        self.position = ""
        self.premium = False
        self.log_channel = None
        self.items = []
        self.index = 0
        self.prefetch = None       # (index, task, path)
        self.temp_paths = set()


# ---------------------------------------------------------------------------
# Status message
# ---------------------------------------------------------------------------

class Status:
    def __init__(self, msg, job_id):
        self.msg = msg
        self.job_id = job_id
        self.throttle = toolkits.Throttle()
        self.last = ""

    def _markup(self, buttons):
        if not buttons:
            return None
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("Cancel", callback_data="cx:" + self.job_id)]]
        )

    async def set(self, text, force=False, buttons=True):
        if not force and not self.throttle.ready():
            return
        if force:
            self.throttle.ready(force=True)
        if text == self.last:
            return
        self.last = text
        try:
            await self.msg.edit_text(text, parse_mode=PM, reply_markup=self._markup(buttons))
        except (FloodWait, MessageNotModified):
            pass
        except RPCError as exc:
            log.info("Status edit failed: %s", type(exc).__name__)


def _dl_progress(ctx, label):
    meter = toolkits.SpeedMeter()

    async def cb(done, total):
        speed, eta = meter.stats(done, total)
        await ctx.status.set(
            toolkits.progress_text("Downloading", label, done, total, speed, eta, ctx.position)
        )
    return cb


def _up_progress(ctx, tg_client, label):
    meter = toolkits.SpeedMeter()

    async def cb(current, total):
        if ctx.cancel.is_set():
            tg_client.stop_transmission()
        if not ctx.status.throttle.ready():
            return
        speed, eta = meter.stats(current, total)
        await ctx.status.set(
            toolkits.progress_text("Uploading", label, current, total, speed, eta, ctx.position),
            force=True,
        )
    return cb


# ---------------------------------------------------------------------------
# Admin and log helpers
# ---------------------------------------------------------------------------

async def send_log(bot, text):
    channel = await dbmain.get_bot_setting("log_channel")
    if not channel:
        return
    try:
        await bot.send_message(channel, text, parse_mode=PM)
    except FloodWait as exc:
        await asyncio.sleep(int(exc.value or 0))
    except RPCError as exc:
        log.warning("Log channel post failed: %s", type(exc).__name__)


async def alert_admin(bot, kind, text):
    """Tell the admin in PM, or in the Log Channel if PM fails. Once per hour per kind."""
    now = time.time()
    if now - _alerts.get(kind, 0) < ALERT_GAP:
        return
    _alerts[kind] = now
    try:
        await bot.send_message(config.ADMIN_ID, text, parse_mode=PM)
        return
    except RPCError as exc:
        log.warning("Admin PM failed: %s", type(exc).__name__)
    await send_log(bot, text)


async def with_flood(fn, *args, **kwargs):
    """Wait exactly the FloodWait time, then retry the same call. Never skip."""
    while True:
        try:
            return await fn(*args, **kwargs)
        except FloodWait as exc:
            wait = int(exc.value or 0)
            log.info("FloodWait %s seconds", wait)
            await asyncio.sleep(wait)


# ---------------------------------------------------------------------------
# Force subscribe
# ---------------------------------------------------------------------------

async def is_member(bot, user_id):
    channel = await dbmain.get_bot_setting("force_sub_channel")
    if not channel:
        return True
    try:
        member = await bot.get_chat_member(channel, user_id)
    except UserNotParticipant:
        return False
    except RPCError as exc:
        # Bot is not admin there any more. Do not block users for that.
        log.warning("Force sub check failed: %s", type(exc).__name__)
        await alert_admin(bot, "forcesub", "Force sub check failed. Make sure the bot is admin in the Force Sub Channel.")
        return True
    return member.status not in (enums.ChatMemberStatus.BANNED, enums.ChatMemberStatus.LEFT)


async def _invite_link(bot, channel):
    try:
        chat = await bot.get_chat(channel)
        if chat.username:
            return "https://t.me/" + chat.username
        if chat.invite_link:
            return chat.invite_link
        return await bot.export_chat_invite_link(channel)
    except RPCError:
        return None


async def ask_to_join(bot, chat_id):
    channel = await dbmain.get_bot_setting("force_sub_channel")
    link = await _invite_link(bot, channel) if channel else None
    rows = []
    if link:
        rows.append([InlineKeyboardButton("Join channel", url=link)])
    rows.append([InlineKeyboardButton("I joined, try again", callback_data="fs:retry")])
    await bot.send_message(
        chat_id,
        "Please join our channel first. Then tap the button below.",
        reply_markup=InlineKeyboardMarkup(rows),
        parse_mode=PM,
    )


def take_pending(user_id):
    return PENDING.pop(int(user_id), None)


def cancel_job(job_id, user_id):
    job = JOBS.get(job_id)
    if not job:
        return False
    if job["user_id"] != int(user_id) and not toolkits.is_admin(user_id):
        return False
    job["cancel"].set()
    return True


# ---------------------------------------------------------------------------
# Limit mode
# ---------------------------------------------------------------------------

async def current_limit(ctx):
    limit, premium = await core_client.get_limit()
    if premium:
        if not await core_client.check_premium(notify=False):
            await alert_admin(ctx.bot, "premium",
                              "Premium check failed. The bot uses normal mode (2000 MiB) now. "
                              "Check the string session in /bsetting.")
            limit, premium = core_client.LIMIT_NORMAL, False
    ctx.premium = premium
    ctx.log_channel = await dbmain.get_bot_setting("log_channel")
    return limit


async def _ensure_peer(user_client, chat_id):
    """An in-memory user session must meet the channel once before posting."""
    if chat_id in _peer_ok:
        return
    try:
        await user_client.get_chat(chat_id)
        _peer_ok.add(chat_id)
        return
    except RPCError:
        pass
    async for dialog in user_client.get_dialogs(limit=300):
        if dialog.chat and dialog.chat.id == chat_id:
            _peer_ok.add(chat_id)
            return
    raise UploadError("The Premium account cannot see the Log Channel. The admin must add it there.")


# ---------------------------------------------------------------------------
# Delivery (bot direct, or user client to Log Channel then copy)
# ---------------------------------------------------------------------------

async def _deliver(ctx, kind, path, label, **kwargs):
    """Send one file. Returns the message in the user chat, or None if cancelled."""
    size = os.path.getsize(path)
    big = size > core_client.LIMIT_NORMAL
    if big:
        user_client = core_client.get_user_client()
        if not (ctx.premium and user_client and ctx.log_channel):
            raise UploadError("File is above 2000 MiB and Premium mode is not active.")
        await _ensure_peer(user_client, ctx.log_channel)
        tg, target = user_client, ctx.log_channel
    else:
        tg, target = ctx.bot, ctx.chat_id

    senders = {
        "video": tg.send_video,
        "audio": tg.send_audio,
        "photo": tg.send_photo,
        "document": tg.send_document,
    }
    kwargs["progress"] = _up_progress(ctx, tg, label)
    msg = await with_flood(senders[kind], target, path, **kwargs)
    if msg is None:
        if ctx.cancel.is_set():
            raise download.Cancelled()
        raise UploadError("Upload did not finish.")
    if big:
        return await with_flood(ctx.bot.copy_message, ctx.chat_id, ctx.log_channel, msg.id)
    return msg


def _caption(item, size, extra=""):
    lines = [item["name"], "Size: " + toolkits.human_size(size)]
    if item.get("folder"):
        lines.append("Folder: " + item["folder"])
    if extra:
        lines.append(extra)
    return "\n".join(lines)


async def _send_document(ctx, path, name, caption, thumb=None):
    return await _deliver(ctx, "document", path, name, caption=caption,
                          file_name=name, thumb=thumb, parse_mode=PM)


async def _send_video(ctx, item, path, size):
    name = item["name"]
    caption = _caption(item, size)
    quality = ctx.settings["thumb_quality"]
    if quality in ("hd", "4k") and not toolkits.has_ffmpeg():
        if ctx.user.id not in _ffmpeg_told:
            _ffmpeg_told.add(ctx.user.id)
            await ctx.bot.send_message(
                ctx.chat_id,
                "HD and 4K previews need ffmpeg, which this server does not have. Normal mode is used.",
                parse_mode=PM,
            )
        quality = "normal"

    meta = await asyncio.to_thread(toolkits.video_meta, path)
    thumbs = await toolkits.make_thumbs(path, meta["duration"], quality)
    try:
        if ctx.settings["video_as_document"]:
            return await _send_document(ctx, path, name, caption, thumbs["thumb"])
        try:
            msg = await _deliver(
                ctx, "video", path, name,
                caption=caption, parse_mode=PM,
                duration=meta["duration"], width=meta["width"], height=meta["height"],
                thumb=thumbs["thumb"], file_name=name, supports_streaming=True,
            )
        except RPCError as exc:
            log.info("Send as video failed (%s), sending as document", type(exc).__name__)
            return await _send_document(ctx, path, name, caption, thumbs["thumb"])

        preview = thumbs.get("preview")
        if preview and os.path.isfile(preview):
            try:
                if quality == "hd":
                    await with_flood(ctx.bot.send_photo, ctx.chat_id, preview,
                                     caption="HD preview", reply_to_message_id=msg.id, parse_mode=PM)
                elif quality == "4k":
                    await with_flood(ctx.bot.send_document, ctx.chat_id, preview,
                                     caption="4K preview", file_name="preview_4k.jpg",
                                     reply_to_message_id=msg.id, parse_mode=PM)
            except RPCError as exc:
                log.info("Preview send failed: %s", type(exc).__name__)
        return msg
    finally:
        toolkits.drop_thumbs(thumbs)


async def _send_audio(ctx, item, path, size):
    name = item["name"]
    caption = _caption(item, size)
    meta = await asyncio.to_thread(toolkits.audio_meta, path)
    try:
        return await _deliver(
            ctx, "audio", path, name, caption=caption, parse_mode=PM,
            duration=meta["duration"], title=meta["title"], performer=meta["performer"],
            file_name=name,
        )
    except RPCError as exc:
        log.info("Send as audio failed (%s), sending as document", type(exc).__name__)
        return await _send_document(ctx, path, name, caption)


async def _send_image(ctx, item, path, size):
    name = item["name"]
    caption = _caption(item, size)
    if await asyncio.to_thread(toolkits.photo_ok, path):
        try:
            return await _deliver(ctx, "photo", path, name, caption=caption, parse_mode=PM)
        except RPCError as exc:
            log.info("Send as photo failed (%s), sending as document", type(exc).__name__)
    return await _send_document(ctx, path, name, caption)


async def send_by_type(ctx, item, path, size):
    media = item["media"]
    if media == "video":
        return await _send_video(ctx, item, path, size)
    if media == "audio":
        return await _send_audio(ctx, item, path, size)
    if media == "image":
        return await _send_image(ctx, item, path, size)
    return await _send_document(ctx, path, item["name"], _caption(item, size))


# ---------------------------------------------------------------------------
# Download steps
# ---------------------------------------------------------------------------

async def _probe(item):
    """Probe, and refresh the link once if it expired."""
    try:
        return item, await download.probe(item)
    except download.LinkExpired:
        fresh = await resolver.refresh_url(item)
        if not fresh:
            raise UploadError("The download link expired and could not be renewed.")
        return fresh, await download.probe(fresh)


def _fix_media(item, info):
    if not os.path.splitext(item["name"])[1] and info.get("content_type"):
        item["media"] = toolkits.media_type(item["name"], info["content_type"])
    return item


def _new_path(ctx, idx, name):
    path = toolkits.new_temp_path(ctx.job_id + "_" + str(idx), name)
    ctx.temp_paths.add(path)
    return path


async def _fetch_whole(ctx, item, path, show):
    """Probe and download a whole file. Used for single files and prefetch."""
    item, info = await _probe(item)
    item = _fix_media(item, info)
    size = info["size"] or item["size"]
    if size <= 0:
        raise UploadError("File size is unknown, so it cannot be downloaded.")
    conns = download.connections_for(ctx.settings["speed_mode"])
    progress = _dl_progress(ctx, item["name"]) if show else None
    item = await download.download(
        item, path, 0, size - 1, conns, info["ranges"],
        progress=progress, cancel=ctx.cancel, refresh=resolver.refresh_url,
    )
    return item, info, size


def _start_prefetch(ctx, limit):
    """Download the next folder file in the background while this one uploads."""
    nxt = ctx.index + 1
    if ctx.prefetch is not None or nxt >= len(ctx.items):
        return
    item = ctx.items[nxt]
    size = int(item.get("size") or 0)
    if size <= 0 or size > limit:
        return                       # unknown size or split file: stay sequential
    if not toolkits.disk_fits(size):
        return                       # not enough disk for both files
    path = _new_path(ctx, nxt, item["name"])
    task = asyncio.create_task(_fetch_whole(ctx, dict(item), path, show=False))
    ctx.prefetch = (nxt, task, path)


async def _take_prefetch(ctx):
    """Returns (item, info, size, path) if the current file was prefetched."""
    if ctx.prefetch is None or ctx.prefetch[0] != ctx.index:
        return None
    _, task, path = ctx.prefetch
    ctx.prefetch = None
    try:
        item, info, size = await task
        return item, info, size, path
    except download.Cancelled:
        raise
    except Exception as exc:
        log.info("Prefetch failed (%s), downloading again", type(exc).__name__)
        toolkits.remove_file(path)
        return None


async def _drop_prefetch(ctx):
    if ctx.prefetch is None:
        return
    _, task, path = ctx.prefetch
    ctx.prefetch = None
    task.cancel()
    try:
        await task
    except BaseException:
        pass
    toolkits.remove_file(path)


# ---------------------------------------------------------------------------
# One file: single or split
# ---------------------------------------------------------------------------

async def _single_file(ctx, item, path, size, limit, downloaded, info):
    try:
        if not downloaded:
            conns = download.connections_for(ctx.settings["speed_mode"])
            item = await download.download(
                item, path, 0, size - 1, conns, info["ranges"],
                progress=_dl_progress(ctx, item["name"]), cancel=ctx.cancel,
                refresh=resolver.refresh_url,
            )
        _start_prefetch(ctx, limit)
        await ctx.status.set("File " + ctx.position + "\nUploading: " + item["name"], force=True)
        await send_by_type(ctx, item, path, size)
    finally:
        toolkits.remove_file(path)
        ctx.temp_paths.discard(path)


async def _split_file(ctx, item, info, size, limit):
    name = item["name"]
    ranges = toolkits.part_ranges(size, limit)
    count = len(ranges)
    conns = download.connections_for(ctx.settings["speed_mode"])
    await ctx.status.set(
        name + " is " + toolkits.human_size(size) + ". It will be sent in " + str(count) + " parts.",
        force=True,
    )
    full = None
    try:
        if not info["ranges"]:
            # No Range support: download the whole file once, then cut parts.
            if not toolkits.disk_fits(size + limit):
                raise UploadError("Not enough free disk space to split this file on this server.")
            full = _new_path(ctx, ctx.index, name)
            item = await download.download(
                item, full, 0, size - 1, 1, False,
                progress=_dl_progress(ctx, name), cancel=ctx.cancel,
                refresh=resolver.refresh_url,
            )

        for index, start, end in ranges:
            if ctx.cancel.is_set():
                raise download.Cancelled()
            pname = toolkits.part_name(name, index)
            ppath = _new_path(ctx, str(ctx.index) + "p" + str(index), pname)
            try:
                if full:
                    await download.cut_part(full, ppath, start, end, ctx.cancel)
                else:
                    item = await download.download(
                        item, ppath, start, end, conns, True,
                        progress=_dl_progress(ctx, pname), cancel=ctx.cancel,
                        refresh=resolver.refresh_url,
                    )
                part_size = os.path.getsize(ppath)
                if part_size <= 0:
                    raise UploadError("Part " + str(index) + " is empty.")
                caption = pname + "\nPart " + str(index) + " of " + str(count) + "\nSize: " + toolkits.human_size(part_size)
                await _send_document(ctx, ppath, pname, caption)
            finally:
                toolkits.remove_file(ppath)
                ctx.temp_paths.discard(ppath)
            await asyncio.sleep(PART_PAUSE)

        await with_flood(ctx.bot.send_message, ctx.chat_id, toolkits.join_help(name, count), parse_mode=PM)
    finally:
        if full:
            toolkits.remove_file(full)
            ctx.temp_paths.discard(full)


async def process_item(ctx, item):
    limit = await current_limit(ctx)
    ready = await _take_prefetch(ctx)
    if ready is not None:
        item, info, size, path = ready
        if size <= limit:
            return await _single_file(ctx, item, path, size, limit, True, info)
        toolkits.remove_file(path)

    item, info = await _probe(item)
    item = _fix_media(item, info)
    size = info["size"] or item["size"]
    if size <= 0:
        raise UploadError("File size is unknown, so it cannot be downloaded.")
    if size <= limit:
        path = _new_path(ctx, ctx.index, item["name"])
        return await _single_file(ctx, item, path, size, limit, False, info)
    return await _split_file(ctx, item, info, size, limit)


# ---------------------------------------------------------------------------
# Job
# ---------------------------------------------------------------------------

async def run_job(bot, user, chat_id, url, reply_to=None):
    if user.id in ACTIVE:
        await bot.send_message(chat_id, "Your previous link is still running. Please wait or cancel it.", parse_mode=PM)
        return
    ACTIVE.add(user.id)
    job_id = uuid.uuid4().hex[:10]
    cancel = asyncio.Event()
    JOBS[job_id] = {"user_id": user.id, "cancel": cancel}
    ctx = None
    try:
        status_msg = await bot.send_message(chat_id, "Checking your link...",
                                            reply_to_message_id=reply_to, parse_mode=PM)
        status = Status(status_msg, job_id)
        settings = await dbmain.get_user_settings(user.id)
        ctx = Ctx(bot, user, chat_id, job_id, cancel, status, settings)
        await send_log(bot, "New request\nUser: " + (user.first_name or "-") + " (" + str(user.id) + ")\nLink: " + url)
        await _run_items(ctx, url)
    except Exception as exc:
        log.warning("Job failed: %s", type(exc).__name__)
        try:
            await bot.send_message(chat_id, "Something went wrong. Please try again later.", parse_mode=PM)
        except RPCError:
            pass
    finally:
        if ctx is not None:
            await _drop_prefetch(ctx)
            for path in list(ctx.temp_paths):
                toolkits.remove_file(path)
        JOBS.pop(job_id, None)
        ACTIVE.discard(user.id)


async def _run_items(ctx, url):
    try:
        ctx.items = await resolver.resolve(url)
    except resolver.CookieExpired:
        await alert_admin(ctx.bot, "cookie", "Terabox cookie is missing or expired. Please set a new cookie in /bsetting.")
        await ctx.status.set("Terabox is not working right now. Please try later.", force=True, buttons=False)
        return
    except resolver.ResolveError as exc:
        await ctx.status.set(str(exc), force=True, buttons=False)
        return

    total = len(ctx.items)
    sent = 0
    failed = []
    cancelled = False

    for idx, item in enumerate(ctx.items):
        ctx.index = idx
        ctx.position = str(idx + 1) + "/" + str(total)
        if ctx.cancel.is_set():
            cancelled = True
            break
        try:
            await process_item(ctx, dict(item))
            sent += 1
        except download.Cancelled:
            cancelled = True
            break
        except resolver.CookieExpired:
            await alert_admin(ctx.bot, "cookie", "Terabox cookie expired. Please set a new cookie in /bsetting.")
            failed.append((item["name"], "Terabox cookie expired, try later"))
            break
        except (UploadError, resolver.ResolveError, download.DownloadError, download.LinkExpired) as exc:
            failed.append((item["name"], str(exc)))
        except RPCError as exc:
            failed.append((item["name"], "Telegram error " + type(exc).__name__))
        except Exception as exc:
            log.warning("File failed: %s", type(exc).__name__)
            failed.append((item["name"], "Unexpected error"))
        if idx + 1 < total:
            await asyncio.sleep(FILE_PAUSE)

    await _drop_prefetch(ctx)

    if cancelled:
        head = "Cancelled. Sent " + str(sent) + " of " + str(total) + " files."
    else:
        head = "Done. Sent " + str(sent) + " of " + str(total) + " files."
    lines = [head]
    if failed:
        lines.append("")
        lines.append("Failed files:")
        for name, reason in failed[:MAX_FAILED_LINES]:
            lines.append("- " + name + ": " + reason)
        if len(failed) > MAX_FAILED_LINES:
            lines.append("and " + str(len(failed) - MAX_FAILED_LINES) + " more")
    text = "\n".join(lines)[:4000]
    await ctx.status.set(text, force=True, buttons=False)
    await send_log(ctx.bot, "Request finished\nUser: " + str(ctx.user.id) + "\n" + text)


# ---------------------------------------------------------------------------
# Message handler
# ---------------------------------------------------------------------------

async def on_link(bot, message):
    user = message.from_user
    if user is None:
        return
    text = message.text or message.caption or ""
    source, url = resolver.is_supported(text)
    if url is None:
        await message.reply_text("Send me a Terabox link or a direct file link to download.", parse_mode=PM)
        return
    if source is None:
        await message.reply_text("This link is not supported. Send a Terabox link or a direct http or https file link.", parse_mode=PM)
        return
    await dbmain.add_user(user.id, user.first_name or "")
    if not await is_member(bot, user.id):
        PENDING[user.id] = url
        await ask_to_join(bot, message.chat.id)
        return
    await run_job(bot, user, message.chat.id, url, reply_to=message.id)


def register(app):
    flt = (
        filters.private
        & filters.incoming
        & (filters.text | filters.caption)
        & ~filters.command(COMMANDS)
    )
    app.add_handler(MessageHandler(on_link, flt), group=1)
