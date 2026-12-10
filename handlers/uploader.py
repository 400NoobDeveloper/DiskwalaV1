"""
handlers/uploader.py

Main link handler: resolve -> download -> send.

Flow:
    1. user sends a link in private chat
    2. force-sub check (if a force-sub channel is set)
    3. resolver.resolve(url) -> list of items
    4. for each item: download to temp -> send to Telegram -> delete temp
    5. folders show a "3/25" style count
    6. oversized files are split into parts
    7. a request log is sent to the Log Channel
    8. a failed-file list is shown at the end

Public API used by other modules:
    JOBS                        - dict of running jobs (read by bot.py on shutdown)
    cancel_job(job_id, user_id) - cancel from the Cancel button
    is_member(client, user_id)  - force-sub check
    take_pending(user_id)       - pop the link saved before force-sub
    run_job(client, user, chat_id, url, reply_to=None)
    register(app)               - attach the message handler

EXPECTED HELPERS (rename here if your files use other names)
    toolkits.human_size(bytes) -> str
    toolkits.clean_name(name) -> str
    toolkits.new_temp_path(name) -> str
    toolkits.remove_file(path)
    toolkits.has_free_space(bytes) -> bool
    toolkits.progress_text(done, total, speed, eta) -> str
    toolkits.make_thumb(path, quality) -> str | None
    toolkits.video_meta(path) -> (duration, width, height)
    download.download(item, path, cancel=..., progress=..., refresh=...)
    download.cut_part(src, dst, start, end)
    download.Blocked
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

log = logging.getLogger(__name__)


# ============================================================================
# State
# ============================================================================

# job_id -> Job. bot.py reads this on shutdown and cancels everything.
JOBS = {}

# user_id -> url, saved when a user is blocked by force-sub
PENDING = {}

# users with a job already running
BUSY = set()

STATUS_EVERY = 5          # seconds between status edits
MAX_FILES = 500           # safety cap for huge folders
MIB = 1024 * 1024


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


# ============================================================================
# Status message helpers
# ============================================================================

def _cancel_markup(job):
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("Cancel", callback_data="cx:" + job.id)]]
    )


async def _set_status(job, text, force=False, keyboard=True):
    """Edit the status message, throttled so we do not hit flood limits."""
    now = time.time()
    if not force and (now - job.last_edit) < STATUS_EVERY:
        return
    if text == job.last_text:
        return

    job.last_edit = now
    job.last_text = text

    markup = _cancel_markup(job) if keyboard else None
    try:
        if job.status_msg is None:
            return
        await job.status_msg.edit_text(text, reply_markup=markup)
    except MessageNotModified:
        pass
    except FloodWait as exc:
        await asyncio.sleep(exc.value + 1)
    except Exception as exc:
        log.debug("status edit failed: %s", type(exc).__name__)


# ============================================================================
# Force-sub
# ============================================================================

async def is_member(client, user_id):
    """True if no force-sub channel is set, or the user has joined it."""
    channel = await dbmain.get_bot_setting("force_sub_channel")
    if not channel:
        return True
    if user_id == config.ADMIN_ID:
        return True

    target = channel.strip()
    if target.lstrip("-").isdigit():
        target = int(target)

    try:
        member = await client.get_chat_member(target, user_id)
    except UserNotParticipant:
        return False
    except Exception as exc:
        # If we cannot check (bot removed, wrong id), do not block the user.
        log.warning("force-sub check failed: %s", type(exc).__name__)
        return True

    status = str(getattr(member, "status", "")).lower()
    return "left" not in status and "banned" not in status and "kicked" not in status


async def _force_sub_prompt(client, chat_id, user_id, url):
    """Save the link and ask the user to join."""
    PENDING[user_id] = url
    channel = await dbmain.get_bot_setting("force_sub_channel")

    buttons = []
    if channel and str(channel).startswith("@"):
        buttons.append(
            [InlineKeyboardButton("Join channel", url="https://t.me/" + str(channel).lstrip("@"))]
        )
    else:
        try:
            target = int(channel) if str(channel).lstrip("-").isdigit() else channel
            invite = await client.export_chat_invite_link(target)
            buttons.append([InlineKeyboardButton("Join channel", url=invite)])
        except Exception:
            pass
    buttons.append([InlineKeyboardButton("I joined, try again", callback_data="fs:retry")])

    await client.send_message(
        chat_id,
        "You must join our channel before using this bot.\n\n"
        "Join, then press the button below.",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


def take_pending(user_id):
    """Pop the link saved before the force-sub check, or None."""
    return PENDING.pop(user_id, None)


# ============================================================================
# Cancel
# ============================================================================

async def cancel_job(job_id, user_id):
    """Cancel a job from the Cancel button. Returns a short result string."""
    job = JOBS.get(job_id)
    if job is None:
        return "gone"
    if job.user_id != user_id and user_id != config.ADMIN_ID:
        return "denied"
    job.cancel.set()
    return "ok"


# ============================================================================
# Upload limit and sender selection
# ============================================================================

async def _limit_bytes():
    """Current upload limit in bytes (2000 or 4000 MiB)."""
    return core_client.get_limit() * MIB


def _premium_sender():
    """Return the Premium user client if it can be used, else None."""
    state = getattr(core_client, "state", {}) or {}
    if state.get("premium") and state.get("user"):
        return state["user"]
    return None


# ============================================================================
# Sending one file
# ============================================================================

def _caption(item, part_note=""):
    name = item["name"]
    size = toolkits.human_size(item.get("size") or 0)
    folder = item.get("folder") or ""
    lines = [name]
    if folder:
        lines.append("Folder: " + folder)
    lines.append("Size: " + size)
    if part_note:
        lines.append(part_note)
    return "\n".join(lines)


async def _progress_cb(job, label, name):
    """Build a progress callback for download or upload."""
    start = time.time()

    async def cb(done, total):
        if job.cancel.is_set():
            raise asyncio.CancelledError()
        elapsed = max(time.time() - start, 0.001)
        speed = done / elapsed
        eta = int((total - done) / speed) if speed > 0 and total else 0
        try:
            bar = toolkits.progress_text(done, total, speed, eta)
        except Exception:
            bar = toolkits.human_size(done) + " / " + toolkits.human_size(total or 0)
        await _set_status(job, label + "\n" + name + "\n" + bar)

    return cb


async def _send_media(client, job, item, path, caption, thumb=None):
    """Send one local file with the right media type. Retries on FloodWait."""
    settings = await dbmain.get_user_settings(job.user_id)
    as_doc = bool(settings.get("video_as_document"))
    media = item.get("media") or "document"
    chat_id = job.chat_id

    progress = await _progress_cb(job, "Uploading", item["name"])

    async def _progress(current, total):
        await progress(current, total)

    for attempt in range(3):
        try:
            if media == "video" and not as_doc:
                duration = width = height = 0
                try:
                    duration, width, height = toolkits.video_meta(path)
                except Exception:
                    pass
                return await client.send_video(
                    chat_id,
                    video=path,
                    caption=caption,
                    thumb=thumb,
                    duration=int(duration or 0),
                    width=int(width or 0),
                    height=int(height or 0),
                    supports_streaming=True,
                    progress=_progress,
                )
            if media == "audio" and not as_doc:
                return await client.send_audio(
                    chat_id, audio=path, caption=caption, thumb=thumb, progress=_progress
                )
            if media == "photo" and not as_doc:
                return await client.send_photo(chat_id, photo=path, caption=caption)
            return await client.send_document(
                chat_id,
                document=path,
                caption=caption,
                thumb=thumb,
                force_document=True,
                progress=_progress,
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
            log.warning("send failed (%s), retrying", type(exc).__name__)
            await asyncio.sleep(3)
    return None


async def _deliver(client, job, item, path):
    """Send a downloaded file, splitting it first if it is too big."""
    limit = await _limit_bytes()
    size = os.path.getsize(path)

    thumb = None
    try:
        settings = await dbmain.get_user_settings(job.user_id)
        if (item.get("media") == "video") and size <= limit:
            thumb = toolkits.make_thumb(path, settings.get("thumb_quality", "normal"))
    except Exception as exc:
        log.debug("thumb failed: %s", type(exc).__name__)

    try:
        if size <= limit:
            await _send_media(client, job, item, path, _caption(item), thumb)
            return

        # Too big: cut into parts of <= limit bytes each.
        parts = (size + limit - 1) // limit
        base = item["name"]
        for index in range(parts):
            if job.cancel.is_set():
                raise asyncio.CancelledError()
            start = index * limit
            end = min(start + limit, size) - 1
            part_name = base + ".part" + str(index + 1).zfill(3)
            part_path = toolkits.new_temp_path(part_name)
            await _set_status(
                job,
                "Splitting " + base + "\nPart " + str(index + 1) + " of " + str(parts),
                force=True,
            )
            await download.cut_part(path, part_path, start, end)
            try:
                part_item = dict(item)
                part_item["name"] = part_name
                part_item["media"] = "document"
                note = "Part " + str(index + 1) + " of " + str(parts)
                await _send_media(client, job, part_item, part_path, _caption(item, note))
            finally:
                toolkits.remove_file(part_path)
    finally:
        if thumb:
            toolkits.remove_file(thumb)


# ============================================================================
# Log channel
# ============================================================================

async def _log_request(client, job, user, items, sent, failed):
    channel = await dbmain.get_bot_setting("log_channel")
    if not channel:
        return
    target = channel.strip()
    if target.lstrip("-").isdigit():
        target = int(target)

    took = int(time.time() - job.started)
    name = getattr(user, "first_name", "") or "user"
    text = (
        "New request\n"
        "User: " + name + " (" + str(job.user_id) + ")\n"
        "Link: " + job.url + "\n"
        "Files: " + str(len(items)) + " | sent " + str(sent) + " | failed " + str(len(failed)) + "\n"
        "Time: " + str(took) + "s"
    )
    try:
        await client.send_message(target, text, disable_web_page_preview=True)
    except Exception as exc:
        log.warning("log channel send failed: %s", type(exc).__name__)


# ============================================================================
# Main job
# ============================================================================

async def run_job(client, user, chat_id, url, reply_to=None):
    """Resolve a link, then download and send every file in it."""
    user_id = getattr(user, "id", user)

    if user_id in BUSY:
        await client.send_message(
            chat_id, "You already have a download running. Wait for it or cancel it."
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

        # ---- resolve -------------------------------------------------------
        try:
            items = await resolver.resolve(url)
        except resolver.ResolveError as exc:
            await _set_status(job, str(exc), force=True, keyboard=False)
            return
        except Exception as exc:
            log.exception("resolve crashed")
            await _set_status(
                job, "Could not read this link (" + type(exc).__name__ + ").",
                force=True, keyboard=False,
            )
            return

        if not items:
            await _set_status(job, "No files found in this link.", force=True, keyboard=False)
            return

        if len(items) > MAX_FILES:
            items = items[:MAX_FILES]
            await client.send_message(
                chat_id, "This folder has too many files. Only the first "
                + str(MAX_FILES) + " will be sent."
            )

        total = len(items)

        # ---- download and send, one by one ---------------------------------
        for index, item in enumerate(items, start=1):
            if job.cancel.is_set():
                break

            head = "File " + str(index) + " of " + str(total) + "\n" if total > 1 else ""
            path = None

            try:
                size = int(item.get("size") or 0)
                if size and not toolkits.has_free_space(size):
                    failed.append((item["name"], "not enough disk space"))
                    continue

                await _set_status(job, head + "Downloading\n" + item["name"], force=True)
                path = toolkits.new_temp_path(item["name"])
                progress = await _progress_cb(job, head + "Downloading", item["name"])

                await download.download(
                    item,
                    path,
                    cancel=job.cancel,
                    progress=progress,
                    refresh=resolver.refresh_url,
                )

                if job.cancel.is_set():
                    break

                if not os.path.exists(path) or os.path.getsize(path) == 0:
                    failed.append((item["name"], "empty download"))
                    continue

                item["size"] = os.path.getsize(path)
                await _set_status(job, head + "Uploading\n" + item["name"], force=True)
                await _deliver(client, job, item, path)
                sent += 1

            except asyncio.CancelledError:
                job.cancel.set()
                break
            except download.Blocked as exc:
                failed.append((item.get("name", "file"), "blocked: " + str(exc)))
            except FloodWait as exc:
                await asyncio.sleep(int(getattr(exc, "value", 10)) + 1)
                failed.append((item.get("name", "file"), "telegram limit"))
            except Exception as exc:
                log.warning("file failed: %s", type(exc).__name__)
                failed.append((item.get("name", "file"), type(exc).__name__))
            finally:
                if path:
                    toolkits.remove_file(path)

        # ---- final message -------------------------------------------------
        if job.cancel.is_set():
            final = "Cancelled.\nSent " + str(sent) + " of " + str(len(items)) + " files."
        elif sent == 0:
            final = "Nothing could be sent."
        elif failed:
            final = "Done. Sent " + str(sent) + " of " + str(len(items)) + " files."
        else:
            final = "Done. Sent " + str(sent) + " file" + ("s" if sent != 1 else "") + "."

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
        log.exception("job crashed")
        try:
            await _set_status(
                job, "Something went wrong (" + type(exc).__name__ + ").",
                force=True, keyboard=False,
            )
        except Exception:
            pass
    finally:
        JOBS.pop(job.id, None)
        BUSY.discard(user_id)


# ============================================================================
# Message handler
# ============================================================================

async def _on_message(client, message):
    text = message.text or message.caption or ""
    url = resolver.first_url(text)

    if not url or resolver.source_of(url) is None:
        return

    user = message.from_user
    if user is None:
        return

    await dbmain.add_user(user.id, getattr(user, "first_name", "") or "")

    if not await is_member(client, user.id):
        await _force_sub_prompt(client, message.chat.id, user.id, url)
        return

    asyncio.create_task(
        run_job(client, user, message.chat.id, url, reply_to=message.id)
    )


def register(app):
    """Attach the link handler to the bot client."""
    app.add_handler(
        MessageHandler(
            _on_message,
            filters.private & ~filters.me & (filters.text | filters.caption),
        )
    )
