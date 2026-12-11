"""
handlers/uploader.py

Main link handler: resolve -> probe -> download -> send to Telegram.

Flow:
 1. user sends a link in a private chat
 2. force-sub check, if a force-sub channel is set
 3. resolver.resolve(url) -> list of items (Terabox, Diskwala or direct)
 4. for each item: probe the file server for the real size and Range
    support, download to a temp file, send it, delete the temp file
 5. folders show a "3 of 25" count
 6. files over the upload limit are split into parts
 7. a short request log is sent to the Log Channel
 8. failed files are listed at the end

Used by handlers/callback.py:
 JOBS - dict of running jobs (bot.py cancels these on shutdown)
 cancel_job(job_id, user_id) - plain function, returns True or False
 is_member(client, user_id) - force-sub check
 take_pending(user_id) - the link saved before the force-sub prompt
 run_job(client, user, chat_id, url, reply_to=None)
 register(app) - attaches the message handler

Diskwala note:
 There is no special Diskwala branch here. The resolver returns a normal item
 with a real url, so Diskwala files go through the same download path as
 everything else.
"""

import asyncio
import logging
import os
import time
import uuid

from pyrogram import filters
from pyrogram.errors import FloodWait, MessageNotModified, UserNotParticipant
from pyrogram.handlers import MessageHandler
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from core import client as core_client
from core import config, dbmain
from handlers import download, resolver, toolkits

log = logging.getLogger("uploader")

# ===========================================================================
# State
# ===========================================================================

JOBS = {}          # job_id -> Job
PENDING = {}       # user_id -> url saved before force-sub
BUSY = set()       # user ids with a job running

STATUS_EVERY = 5   # seconds between status edits
MAX_FILES = 500   # safety cap for very large folders
RESOLVE_TIMEOUT = 30 # FIX: was 75s (25s x 3) -> now 30s max


class Job:
    """One download request."""

    def __init__(self, user_id, chat_id, url):
        self.id = uuid.uuid4().hex[:10]
        self.user_id = user_id
        self.chat_id = chat_id
        self.url = url
        self.cancel = asyncio.Event()
        self.status_msg = None
        self.last_edit = 0.0
        self.last_text = ""
        self.started = time.time()


# ===========================================================================
# toolkits helpers with safe fallbacks
# ===========================================================================

def _human_size(num):
    helper = getattr(toolkits, "human_size", None)
    if callable(helper):
        try:
            return helper(num)
        except Exception:
            pass
    try:
        num = float(num or 0)
    except (TypeError, ValueError):
        num = 0.0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return ("%.2f" % num).rstrip("0").rstrip(".") + " " + unit
        num /= 1024
    return "0 B"


def _temp_path(job_id, name):
    helper = getattr(toolkits, "new_temp_path", None)
    if callable(helper):
        try:
            return helper(job_id, name)
        except Exception:
            pass
    folder = getattr(toolkits, "TEMP_DIR", "./tempdata")
    os.makedirs(folder, exist_ok=True)
    clean = getattr(toolkits, "clean_filename", None)
    if callable(clean):
        try:
            name = clean(name)
        except Exception:
            pass
    return os.path.join(folder, str(job_id) + "_" + name)


def _remove_file(path):
    helper = getattr(toolkits, "remove_file", None)
    if callable(helper):
        try:
            helper(path)
            return
        except Exception:
            pass
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _has_free_space(size):
    for attr in ("disk_fits", "has_free_space", "enough_space", "check_space"):
        helper = getattr(toolkits, attr, None)
        if callable(helper):
            try:
                return bool(helper(size))
            except Exception:
                pass
    return True


def _progress_text(action, name, done, total, speed, eta):
    helper = getattr(toolkits, "progress_text", None)
    if callable(helper):
        try:
            return helper(action, name, done, total, speed, eta)
        except Exception:
            pass
    percent = (done * 100.0 / total) if total else 0.0
    filled = int(percent // 10)
    bar = "#" * filled + "." * (10 - filled)
    lines = [
        action + ": " + name,
        "[" + bar + "] " + ("%.1f" % percent) + "%",
        _human_size(done) + " of " + _human_size(total),
        "Speed: " + _human_size(speed) + "/s",
    ]
    if eta and eta > 0:
        lines.append("ETA " + str(int(eta)) + "s")
    return "\n".join(lines)


async def _make_thumbs(path, duration, quality):
    helper = getattr(toolkits, "make_thumbs", None)
    if callable(helper):
        try:
            return await helper(path, duration, quality) or {}
        except Exception:
            return {}
    return {}


def _drop_thumbs(thumbs):
    if not thumbs:
        return
    helper = getattr(toolkits, "drop_thumbs", None)
    if callable(helper):
        try:
            helper(thumbs)
            return
        except Exception:
            pass
    for key in ("thumb", "preview"):
        _remove_file(thumbs.get(key))


def _video_meta(path):
    helper = getattr(toolkits, "video_meta", None)
    if callable(helper):
        try:
            meta = helper(path)
            if isinstance(meta, dict):
                return (
                    int(meta.get("duration") or 0),
                    int(meta.get("width") or 0),
                    int(meta.get("height") or 0),
                )
            if isinstance(meta, (tuple, list)) and len(meta) == 3:
                return int(meta[0] or 0), int(meta[1] or 0), int(meta[2] or 0)
        except Exception:
            pass
    return 0, 0, 0


def _audio_meta(path):
    helper = getattr(toolkits, "audio_meta", None)
    if callable(helper):
        try:
            meta = helper(path)
            if isinstance(meta, dict):
                return (
                    int(meta.get("duration") or 0),
                    meta.get("title"),
                    meta.get("performer"),
                )
        except Exception:
            pass
    return 0, None, None


def _photo_ok(path):
    helper = getattr(toolkits, "photo_ok", None)
    if callable(helper):
        try:
            return bool(helper(path))
        except Exception:
            return False
    return True


def _part_name(name, index):
    helper = getattr(toolkits, "part_name", None)
    if callable(helper):
        try:
            return helper(name, index)
        except Exception:
            pass
    return "{}.{:03d}".format(name, index)


def _join_help(name, count):
    helper = getattr(toolkits, "join_help", None)
    if callable(helper):
        try:
            return helper(name, count)
        except Exception:
            pass
    return "All " + str(count) + " parts of " + name + " were sent."


# ===========================================================================
# Status message
# ===========================================================================

def _cancel_markup(job):
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("Cancel", callback_data="cx:" + job.id)]]
    )


async def _set_status(job, text, force=False, keyboard=True):
    now = time.time()
    if not force and (now - job.last_edit) < STATUS_EVERY:
        return
    if text == job.last_text:
        return
    job.last_edit = now
    job.last_text = text
    if job.status_msg is None:
        return
    try:
        await job.status_msg.edit_text(
            text,
            reply_markup=_cancel_markup(job) if keyboard else None,
        )
    except MessageNotModified:
        pass
    except FloodWait as exc:
        await asyncio.sleep(int(getattr(exc, "value", 5)) + 1)
    except Exception as exc:
        log.debug("Status edit failed: %s", type(exc).__name__)


# ===========================================================================
# Force-sub
# ===========================================================================

def _channel_target(channel):
    channel = str(channel).strip()
    if channel.lstrip("-").isdigit():
        return int(channel)
    return channel


async def is_member(client, user_id):
    channel = await dbmain.get_bot_setting("force_sub_channel")
    if not channel:
        return True
    if user_id == config.ADMIN_ID:
        return True
    try:
        member = await client.get_chat_member(_channel_target(channel), user_id)
    except UserNotParticipant:
        return False
    except Exception as exc:
        log.warning("Force-sub check failed: %s", type(exc).__name__)
        return True
    status = str(getattr(member, "status", "")).lower()
    return ("left" not in status) and ("banned" not in status) and ("kicked" not in status)


async def _force_sub_prompt(client, chat_id, user_id, url):
    PENDING[user_id] = url
    channel = await dbmain.get_bot_setting("force_sub_channel")
    buttons = []
    if channel and str(channel).startswith("@"):
        buttons.append(
            [InlineKeyboardButton("Join channel", url="https://t.me/" + str(channel).lstrip("@"))]
        )
    else:
        try:
            invite = await client.export_chat_invite_link(_channel_target(channel))
            buttons.append([InlineKeyboardButton("Join channel", url=invite)])
        except Exception as exc:
            log.warning("Could not make an invite link: %s", type(exc).__name__)
    buttons.append([InlineKeyboardButton("I joined, try again", callback_data="fs:retry")])
    await client.send_message(
        chat_id,
        "Please join our channel before using this bot.\n\n"
        "Join, then press the button below.",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


def take_pending(user_id):
    return PENDING.pop(user_id, None)


# ===========================================================================
# Cancel
# ===========================================================================

def cancel_job(job_id, user_id):
    job = JOBS.get(job_id)
    if job is None:
        return False
    if job.user_id != user_id and user_id != config.ADMIN_ID:
        return False
    job.cancel.set()
    return True


# ===========================================================================
# Upload limit
# ===========================================================================

async def _limit_bytes():
    try:
        limit, _premium = await core_client.get_limit()
        limit = int(limit)
    except Exception:
        limit = 2097152000
    return max(limit, 1)


# ===========================================================================
# Sending one file
# ===========================================================================

def _caption(item, note=""):
    lines = [item.get("name", "file")]
    folder = item.get("folder") or ""
    if folder:
        lines.append("Folder: " + folder)
    lines.append("Size: " + _human_size(item.get("size") or 0))
    if note:
        lines.append(note)
    return "\n".join(lines)


def _make_progress(job, action, name):
    start = time.monotonic()
    async def callback(done, total):
        if job.cancel.is_set():
            raise asyncio.CancelledError()
        elapsed = max(time.monotonic() - start, 0.001)
        speed = done / elapsed
        eta = int((total - done) / speed) if (speed > 0 and total) else 0
        await _set_status(job, _progress_text(action, name, done, total, speed, eta))
    return callback


async def _send_media(client, job, item, path, caption, thumb=None):
    settings = {}
    try:
        settings = await dbmain.get_user_settings(job.user_id) or {}
    except Exception:
        pass
    as_document = bool(settings.get("video_as_document"))
    media = item.get("media") or "document"
    progress = _make_progress(job, "Uploading", item.get("name", "file"))
    for attempt in range(3):
        try:
            if media == "video" and not as_document:
                duration, width, height = _video_meta(path)
                return await client.send_video(
                    job.chat_id,
                    video=path,
                    caption=caption,
                    thumb=thumb,
                    duration=int(duration or 0),
                    width=int(width or 0),
                    height=int(height or 0),
                    supports_streaming=True,
                    progress=progress,
                )
            if media == "audio" and not as_document:
                duration, title, performer = _audio_meta(path)
                return await client.send_audio(
                    job.chat_id,
                    audio=path,
                    caption=caption,
                    thumb=thumb,
                    duration=int(duration or 0),
                    title=title,
                    performer=performer,
                    progress=progress,
                )
            if media == "image" and not as_document and _photo_ok(path):
                return await client.send_photo(job.chat_id, photo=path, caption=caption)
            return await client.send_document(
                job.chat_id,
                document=path,
                caption=caption,
                thumb=thumb,
                force_document=True,
                progress=progress,
            )
        except FloodWait as exc:
            wait = int(getattr(exc, "value", 10))
            await _set_status(job, "Telegram limit hit. Waiting " + str(wait) + "s...", force=True)
            await asyncio.sleep(wait + 1)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if attempt == 2:
                raise
            log.warning("Send failed (%s), retrying", type(exc).__name__)
            await asyncio.sleep(3)
    return None


async def _deliver(client, job, item, path):
    limit = await _limit_bytes()
    size = os.path.getsize(path)
    thumbs = {}
    if item.get("media") == "video" and size <= limit:
        try:
            settings = await dbmain.get_user_settings(job.user_id) or {}
            duration, _w, _h = _video_meta(path)
            thumbs = await _make_thumbs(path, duration, settings.get("thumb_quality", "normal"))
        except Exception as exc:
            log.debug("Thumbnail failed: %s", type(exc).__name__)
    thumb = thumbs.get("thumb")
    try:
        if size <= limit:
            await _send_media(client, job, item, path, _caption(item), thumb)
            return
        parts = (size + limit - 1) // limit
        base = item.get("name", "file")
        for index in range(1, parts + 1):
            if job.cancel.is_set():
                raise asyncio.CancelledError()
            start = (index - 1) * limit
            end = min(start + limit, size) - 1
            part_name = _part_name(base, index)
            part_path = _temp_path(job.id, part_name)
            await _set_status(
                job,
                "Splitting " + base + "\nPart " + str(index) + " of " + str(parts),
                force=True,
            )
            try:
                await download.cut_part(path, part_path, start, end, cancel=job.cancel)
                part_item = dict(item)
                part_item["name"] = part_name
                part_item["size"] = end - start + 1
                part_item["media"] = "document"
                note = "Part " + str(index) + " of " + str(parts)
                await _send_media(client, job, part_item, part_path, _caption(part_item, note))
            finally:
                _remove_file(part_path)
        try:
            await client.send_message(job.chat_id, _join_help(base, parts))
        except Exception:
            pass
    finally:
        _drop_thumbs(thumbs)


# ===========================================================================
# Log channel
# ===========================================================================

async def _log_request(client, job, user, items, sent, failed):
    try:
        channel = await dbmain.get_bot_setting("log_channel")
    except Exception:
        return
    if not channel:
        return
    took = int(time.time() - job.started)
    name = getattr(user, "first_name", "") or "user"
    text = (
        "New request\n"
        "User: " + name + " (" + str(job.user_id) + ")\n"
        "Link: " + job.url + "\n"
        "Files: " + str(len(items))
        + " | sent " + str(sent)
        + " | failed " + str(len(failed)) + "\n"
        "Time: " + str(took) + "s"
    )
    try:
        await client.send_message(
            _channel_target(channel), text, disable_web_page_preview=True
        )
    except Exception as exc:
        log.warning("Log channel send failed: %s", type(exc).__name__)


# ===========================================================================
# Main job - FIXED RESOLVER TIMEOUT
# ===========================================================================

async def run_job(client, user, chat_id, url, reply_to=None):
    user_id = getattr(user, "id", user)
    if user_id in BUSY:
        await client.send_message(
            chat_id, "You already have a download running. Wait for it, or cancel it."
        )
        return
    job = Job(user_id, chat_id, url)
    JOBS[job.id] = job
    BUSY.add(user_id)
    sent = 0
    failed = []
    items = []
    try:
        job.status_msg = await client.send_message(
            chat_id, "Checking link...", reply_to_message_id=reply_to
        )

        # ---- resolve (FIXED: 75s -> 30s with live ticker) -----
        async def _ticker():
            start = time.time()
            while True:
                if job.cancel.is_set():
                    break
                elapsed = int(time.time() - start)
                try:
                    await _set_status(job, f"Resolving the public DiskWala share... ⏳ {elapsed}s / ~{RESOLVE_TIMEOUT}s", force=True)
                except Exception:
                    pass
                await asyncio.sleep(2)
                if elapsed >= RESOLVE_TIMEOUT:
                    break

        ticker_task = asyncio.create_task(_ticker())
        try:
            try:
                # This enforces 30s max even if resolver has 25s x 3 retries inside
                items = await asyncio.wait_for(resolver.resolve(url), timeout=RESOLVE_TIMEOUT)
            except asyncio.TimeoutError:
                raise resolver.ResolveError(
                    "DiskWala is not responding (timeout 30s).\n"
                    "Server is slow or this share is app-only / needs authorization."
                )
        except resolver.ResolveError as exc:
            await _set_status(job, str(exc), force=True, keyboard=False)
            return
        except Exception as exc:
            log.exception("Resolve crashed")
            await _set_status(
                job,
                "Could not read this link (" + type(exc).__name__ + ").",
                force=True,
                keyboard=False,
            )
            return
        finally:
            ticker_task.cancel()
            try:
                await ticker_task
            except asyncio.CancelledError:
                pass
            # allow one final edit
            job.last_edit = 0

        if not items:
            await _set_status(job, "No files were found in this link.", force=True, keyboard=False)
            return
        if len(items) > MAX_FILES:
            items = items[:MAX_FILES]
            await client.send_message(
                chat_id,
                "This folder has many files. Only the first " + str(MAX_FILES) + " will be sent.",
            )
        total = len(items)
        try:
            settings = await dbmain.get_user_settings(job.user_id)
        except Exception:
            settings = {}
        connections = download.connections_for(settings.get("speed_mode", "fast"))

        # ---- download and send --------------------------------------------
        for index, item in enumerate(items, start=1):
            if job.cancel.is_set():
                break
            head = ("File " + str(index) + " of " + str(total) + "\n") if total > 1 else ""
            path = None
            name = item.get("name", "file")
            try:
                await _set_status(job, head + "Checking file...\n" + name, force=True)
                info = await download.probe(item)
                size = int(info.get("size") or item.get("size") or 0)
                if size <= 0:
                    failed.append((name, "could not read the file size"))
                    continue
                item["size"] = size
                if not _has_free_space(size):
                    failed.append((name, "not enough disk space"))
                    continue
                await _set_status(job, head + "Downloading\n" + name, force=True)
                path = _temp_path(job.id, name)
                await download.download(
                    item,
                    path,
                    start=0,
                    end=size - 1,
                    connections=connections,
                    ranges=bool(info.get("ranges")),
                    cancel=job.cancel,
                    progress=_make_progress(job, head + "Downloading", name),
                    refresh=resolver.refresh_url,
                )
                if job.cancel.is_set():
                    break
                if not os.path.exists(path) or os.path.getsize(path) == 0:
                    failed.append((name, "empty download"))
                    continue
                item["size"] = os.path.getsize(path)
                await _set_status(job, head + "Uploading\n" + name, force=True)
                await _deliver(client, job, item, path)
                sent += 1
            except asyncio.CancelledError:
                job.cancel.set()
                break
            except download.Blocked as exc:
                failed.append((name, "blocked: " + str(exc)[:80]))
            except download.Cancelled:
                job.cancel.set()
                break
            except download.DownloadError as exc:
                failed.append((name, str(exc)[:120]))
            except FloodWait as exc:
                await asyncio.sleep(int(getattr(exc, "value", 10)) + 1)
                failed.append((name, "telegram limit"))
            except Exception as exc:
                log.warning("File failed (%s): %s", name, type(exc).__name__)
                failed.append((name, type(exc).__name__))
            finally:
                if path:
                    _remove_file(path)

        # ---- final message -------------------------------------------------
        if job.cancel.is_set():
            final = "Cancelled.\nSent " + str(sent) + " of " + str(len(items)) + " files."
        elif sent == 0:
            final = "Nothing could be sent."
        else:
            final = "Done. Sent " + str(sent) + " of " + str(len(items)) + " file(s)."
        if failed:
            lines = ["", "Failed:"]
            for name, reason in failed[:20]:
                lines.append("- " + name + " (" + reason + ")")
            if len(failed) > 20:
                lines.append("...and " + str(len(failed) - 20) + " more.")
            final += "\n".join(lines)
        await _set_status(job, final, force=True, keyboard=False)
        await _log_request(client, job, user, items, sent, failed)
    except Exception as exc:
        log.exception("Job crashed")
        try:
            await _set_status(
                job,
                "Something went wrong (" + type(exc).__name__ + ").",
                force=True,
                keyboard=False,
            )
        except Exception:
            pass
    finally:
        JOBS.pop(job.id, None)
        BUSY.discard(user_id)


# ===========================================================================
# Message handler
# ===========================================================================

async def _on_message(client, message):
    text = message.text or message.caption or ""
    source, url = resolver.is_supported(text)
    if not source or not url:
        return
    user = message.from_user
    if user is None:
        return
    try:
        await dbmain.add_user(user.id, getattr(user, "first_name", "") or "")
    except Exception as exc:
        log.warning("add_user failed: %s", type(exc).__name__)
    if not await is_member(client, user.id):
        await _force_sub_prompt(client, message.chat.id, user.id, url)
        return
    asyncio.create_task(run_job(client, user, message.chat.id, url, reply_to=message.id))


def register(app):
    app.add_handler(
        MessageHandler(
            _on_message,
            filters.private & ~filters.me & (filters.text | filters.caption),
        )
    )
