"""
handlers/uploader.py

Resolve links, download files and upload them to Telegram.

Flow:
  on_message       -> a private message containing links
  force_sub_prompt -> when force_sub_channel is set and the user has not joined
  run_job          -> one job per user message, queued by the QUEUE semaphore
  process_item     -> probe, download, upload one file
  deliver_file     -> send it, or split it into numbered parts when too big

Public names used by handlers/callback.py:
  run_job(client, user, chat_id, url, reply_to=None)
  is_member(client, user_id)
  take_pending(user_id)
  cancel_job(job_id, user_id)
  JOBS
  register(app)

Optional environment variables:
  MAX_CONCURRENT_DOWNLOADS  default 3
  MAX_FILE_SIZE             default 8589934592 (8 GiB)
"""

import asyncio
import logging
import os
import re
import time
import uuid

from pyrogram import enums, filters
from pyrogram.errors import (
    FloodWait,
    MessageNotModified,
    UserNotParticipant,
)
from pyrogram.handlers import MessageHandler
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from core import client as core_client
from core import dbmain
from handlers import download, resolver, toolkits

log = logging.getLogger("uploader")

# ---------------------------------------------------------------------------
# Module state
# ---------------------------------------------------------------------------

JOBS = {}          # job_id -> job dict, removed when the job finishes
PENDING = {}       # user_id -> links, held while waiting for a force-sub join
BUSY = set()       # user ids with a running or queued job

PM = enums.ParseMode.DISABLED

URL_REGEX = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

MAX_FLOOD_RETRIES = 5      # telegram_call gives up after this many FloodWaits

MEDIA_EMOJI = {
    "video": "🎬",
    "audio": "🎵",
    "image": "🖼",
    "document": "📄",
}


# ---------------------------------------------------------------------------
# Environment settings
# ---------------------------------------------------------------------------

def _read_int_env(name, default, minimum=1):
    """
    Read a positive integer from the environment.
    A bad or out-of-range value is reported and the default is used,
    so a typo never stops the bot from starting.
    """
    raw = (os.getenv(name, "") or "").strip()

    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError:
        log.warning("%s is '%s', not a number. Using %s.", name, raw, default)
        return default

    if value < minimum:
        log.warning("%s is %s, below %s. Using %s.", name, value, minimum, default)
        return minimum

    return value


MAX_CONCURRENT = _read_int_env("MAX_CONCURRENT_DOWNLOADS", 3, minimum=1)

MAX_FILE_SIZE = _read_int_env(
    "MAX_FILE_SIZE",
    8589934592,           # 8 GiB
    minimum=1024 * 1024,  # anything smaller is almost certainly a typo
)

QUEUE = asyncio.Semaphore(MAX_CONCURRENT)


# ---------------------------------------------------------------------------
# Link handling
# ---------------------------------------------------------------------------

def extract_links(text):
    """Return the http/https links in a message, de-duplicated, in order."""
    links = []

    for match in URL_REGEX.finditer(text or ""):
        url = match.group(0).rstrip(".,)]}>")

        # source_of() returns None only for links that are not http or https.
        if resolver.source_of(url) and url not in links:
            links.append(url)

    return links


def cancel_markup(job_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancel", callback_data="cx:" + job_id)]
    ])


# ---------------------------------------------------------------------------
# Telegram helpers
# ---------------------------------------------------------------------------

async def telegram_call(function, *args, **kwargs):
    """Retry a Telegram request after FloodWait, up to MAX_FLOOD_RETRIES times."""
    for attempt in range(MAX_FLOOD_RETRIES):
        try:
            return await function(*args, **kwargs)
        except FloodWait as exc:
            wait = int(exc.value) + 1
            log.info("FloodWait %ss, retry %s of %s",
                     wait, attempt + 1, MAX_FLOOD_RETRIES)
            await asyncio.sleep(wait)

    # Last attempt outside the retry wrapper, so the caller sees the real error.
    return await function(*args, **kwargs)


async def update_status(job, text, force=False, buttons=True):
    """Edit the job's status message, at most once every PROGRESS_INTERVAL seconds."""
    now = time.monotonic()

    if not force and now - job["last_edit"] < toolkits.PROGRESS_INTERVAL:
        return

    if job["last_text"] == text:
        return

    message = job.get("message")

    if not message:
        return

    job["last_edit"] = now

    try:
        await telegram_call(
            message.edit_text,
            text,
            parse_mode=PM,
            reply_markup=cancel_markup(job["id"]) if buttons else None,
        )
        job["last_text"] = text

    except MessageNotModified:
        pass

    except Exception as exc:
        log.warning("Status update failed: %s", type(exc).__name__)


def make_progress(job, action, name):
    """Build the progress callback passed to download.download()."""
    meter = toolkits.SpeedMeter()

    async def progress(current, total):
        if job["cancel"].is_set():
            raise asyncio.CancelledError()

        speed, eta = meter.stats(current, total)

        await update_status(job, toolkits.progress_text(
            action=action,
            name=name,
            done=current,
            total=total,
            speed=speed,
            eta=eta,
        ))

    return progress


# ---------------------------------------------------------------------------
# Force subscription
# ---------------------------------------------------------------------------

async def is_member(client, user_id):
    """True when no force-sub channel is set, the user is the admin, or they joined."""
    channel = await dbmain.get_bot_setting("force_sub_channel")

    if not channel or toolkits.is_admin(user_id):
        return True

    try:
        if str(channel).lstrip("-").isdigit():
            channel = int(channel)

        member = await client.get_chat_member(channel, user_id)

        return member.status not in (
            enums.ChatMemberStatus.LEFT,
            enums.ChatMemberStatus.BANNED,
        )

    except UserNotParticipant:
        return False

    except Exception:
        log.exception("Force subscription check failed")
        return False


async def force_sub_prompt(client, message, links):
    """Remember the links and ask the user to join the channel."""
    user_id = message.from_user.id

    PENDING[user_id] = links

    channel = await dbmain.get_bot_setting("force_sub_channel")

    rows = []

    try:
        if str(channel).startswith("@"):
            invite = "https://t.me/" + str(channel).lstrip("@")
        else:
            chat = await client.get_chat(int(channel))

            if chat.username:
                invite = "https://t.me/" + chat.username
            else:
                invite = chat.invite_link

        if invite:
            rows.append([InlineKeyboardButton("📢 Join Channel", url=invite)])

    except Exception as exc:
        log.warning("Invite link failed: %s", type(exc).__name__)

    rows.append([InlineKeyboardButton("✅ I Joined", callback_data="fs:retry")])

    await message.reply_text(
        "Please join our channel before downloading.",
        reply_markup=InlineKeyboardMarkup(rows),
    )


def take_pending(user_id):
    """Return and clear the links stored for a user. Used by the fs:retry button."""
    return PENDING.pop(user_id, None)


def cancel_job(job_id, user_id):
    """Cancel a job. Only its owner or an admin may cancel it."""
    job = JOBS.get(job_id)

    if not job:
        return False

    if job["user_id"] != user_id and not toolkits.is_admin(user_id):
        return False

    job["cancel"].set()

    task = job.get("task")

    if task and not task.done():
        task.cancel()

    return True


# ---------------------------------------------------------------------------
# Uploading
# ---------------------------------------------------------------------------

async def send_media(client, job, item, path, settings):
    """Send one file as video, audio, photo or document. Returns the Message or None."""
    name = toolkits.clean_filename(item["name"])

    size = await asyncio.to_thread(os.path.getsize, path)

    emoji = MEDIA_EMOJI.get(item.get("media"), "📄")

    caption = (
        emoji + " " + name + "\n\n"
        + "📦 Size: " + toolkits.human_size(size)
    )

    progress = make_progress(job, "📤 Uploading", name)

    thumbs = {}

    try:
        if item.get("media") == "video":
            metadata = await asyncio.to_thread(toolkits.video_meta, path)

            duration = int(metadata.get("duration") or 0)
            width = int(metadata.get("width") or 0)
            height = int(metadata.get("height") or 0)

            if duration:
                caption += "\n⏱ Duration: " + toolkits.human_time(duration)

            try:
                thumbs = await toolkits.make_thumbs(
                    path,
                    duration,
                    settings.get("thumb_quality", "normal"),
                )
            except Exception as exc:
                log.warning("Thumbnail creation failed: %s", type(exc).__name__)

            if job["cancel"].is_set():
                raise asyncio.CancelledError()

            if not settings.get("video_as_document"):
                try:
                    result = await telegram_call(
                        client.send_video,
                        chat_id=job["chat_id"],
                        video=path,
                        file_name=name,
                        caption=caption[:1024],
                        parse_mode=PM,
                        duration=duration,
                        width=width,
                        height=height,
                        thumb=thumbs.get("thumb"),
                        supports_streaming=True,
                        progress=progress,
                    )

                    if result:
                        return result

                except asyncio.CancelledError:
                    raise

                except Exception as exc:
                    log.warning("Video upload failed: %s", type(exc).__name__)

                    await update_status(
                        job,
                        "Video upload failed.\nTrying as document...",
                        force=True,
                    )

        elif item.get("media") == "audio":
            return await telegram_call(
                client.send_audio,
                chat_id=job["chat_id"],
                audio=path,
                caption=caption[:1024],
                parse_mode=PM,
                progress=progress,
            )

        elif item.get("media") == "image":
            if await asyncio.to_thread(toolkits.photo_ok, path):
                return await telegram_call(
                    client.send_photo,
                    chat_id=job["chat_id"],
                    photo=path,
                    caption=caption[:1024],
                    parse_mode=PM,
                    progress=progress,
                )

        if job["cancel"].is_set():
            raise asyncio.CancelledError()

        return await telegram_call(
            client.send_document,
            chat_id=job["chat_id"],
            document=path,
            file_name=name,
            caption=caption[:1024],
            parse_mode=PM,
            thumb=thumbs.get("thumb"),
            force_document=True,
            progress=progress,
        )

    finally:
        await asyncio.to_thread(toolkits.drop_thumbs, thumbs)

        for suffix in (".frame.jpg", ".thumb.jpg"):
            await asyncio.to_thread(toolkits.remove_file, path + suffix)


async def deliver_file(client, job, item, path, settings):
    """
    Send the file, or split it into numbered documents when it is over the limit.

    The limit comes from core_client.get_limit(), so Premium mode (4000 MiB)
    is actually used. Previously this was hardcoded to LIMIT_NORMAL.
    """
    size = await asyncio.to_thread(os.path.getsize, path)

    limit, premium = await core_client.get_limit()

    if premium:
        await update_status(
            job,
            "📤 Uploading (Premium mode, " + toolkits.human_size(limit) + " per file)",
            force=True,
        )

    if size <= limit:
        result = await send_media(client, job, item, path, settings)

        if not result:
            raise RuntimeError("Telegram upload failed.")

        return

    ranges = toolkits.part_ranges(size, limit)

    for index, start, end in ranges:
        if job["cancel"].is_set():
            raise asyncio.CancelledError()

        part_name = toolkits.part_name(item["name"], index)
        part_path = toolkits.new_temp_path(job["id"], part_name)

        try:
            await update_status(
                job,
                "✂️ Splitting file\nPart " + str(index) + " of " + str(len(ranges)),
                force=True,
            )

            await download.cut_part(path, part_path, start, end, cancel=job["cancel"])

            part_item = dict(item)
            part_item["name"] = part_name
            part_item["media"] = "document"
            part_item["size"] = end - start + 1

            result = await send_media(client, job, part_item, part_path, settings)

            if not result:
                raise RuntimeError("Part upload failed.")

        finally:
            await asyncio.to_thread(toolkits.remove_file, part_path)

    await telegram_call(
        client.send_message,
        job["chat_id"],
        "All " + str(len(ranges)) + " parts uploaded.\n"
        + toolkits.join_help(item["name"], len(ranges)),
        parse_mode=PM,
    )


# ---------------------------------------------------------------------------
# One file
# ---------------------------------------------------------------------------

async def process_item(client, job, item, settings):
    """Probe, download, upload and clean up one file."""
    name = toolkits.clean_filename(item.get("name") or "video.mp4")

    item["name"] = name

    path = toolkits.new_temp_path(job["id"], name)

    try:
        await update_status(job, "🔍 Checking file...\n" + name, force=True)

        info = await download.probe(item)

        size = int(info.get("size") or 0)
        content_type = (info.get("content_type") or "").lower()

        if content_type.startswith(("text/html", "application/xhtml+xml")):
            raise download.DownloadError(
                "The server returned a web page, not a downloadable file."
            )

        if size <= 0:
            raise download.DownloadError("The server did not provide a file size.")

        if size > MAX_FILE_SIZE:
            raise download.DownloadError(
                "File exceeds the configured size limit: "
                + toolkits.human_size(MAX_FILE_SIZE)
            )

        if not await
