"""
handlers/uploader.py

Resolve links, download files and upload them directly to Telegram.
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
from core import config, dbmain
from handlers import download, resolver, toolkits

log = logging.getLogger("uploader")

JOBS = {}
PENDING = {}
BUSY = set()

MAX_CONCURRENT = max(
    1, int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "3"))
)

MAX_FILE_SIZE = int(
    os.getenv("MAX_FILE_SIZE", "8589934592")
)

QUEUE = asyncio.Semaphore(MAX_CONCURRENT)

PM = enums.ParseMode.DISABLED

URL_REGEX = re.compile(
    r"https?://[^\s<>\"']+",
    re.IGNORECASE,
)


def extract_links(text):
    links = []

    for match in URL_REGEX.finditer(text or ""):
        url = match.group(0).rstrip(".,)]}>")

        if resolver.source_of(url) and url not in links:
            links.append(url)

    return links


def cancel_markup(job_id):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "❌ Cancel",
                callback_data="cx:" + job_id,
            )
        ]
    ])


async def telegram_call(function, *args, **kwargs):
    """Retry Telegram requests after FloodWait."""

    while True:
        try:
            return await function(*args, **kwargs)

        except FloodWait as exc:
            await asyncio.sleep(int(exc.value) + 1)


async def update_status(job, text, force=False, buttons=True):
    now = time.monotonic()

    if not force and now - job["last_edit"] < 5:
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
            reply_markup=(
                cancel_markup(job["id"]) if buttons else None
            ),
        )

        job["last_text"] = text

    except MessageNotModified:
        pass

    except Exception as exc:
        log.warning(
            "Status update failed: %s",
            type(exc).__name__,
        )


def make_progress(job, action, name):
    meter = toolkits.SpeedMeter()

    async def progress(current, total):
        if job["cancel"].is_set():
            raise asyncio.CancelledError()

        speed, eta = meter.stats(current, total)

        text = toolkits.progress_text(
            action=action,
            name=name,
            done=current,
            total=total,
            speed=speed,
            eta=eta,
        )

        await update_status(job, text)

    return progress


async def is_member(client, user_id):
    channel = await dbmain.get_bot_setting(
        "force_sub_channel"
    )

    if not channel or toolkits.is_admin(user_id):
        return True

    try:
        if str(channel).lstrip("-").isdigit():
            channel = int(channel)

        member = await client.get_chat_member(
            channel,
            user_id,
        )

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
    user_id = message.from_user.id

    PENDING[user_id] = links

    channel = await dbmain.get_bot_setting(
        "force_sub_channel"
    )

    rows = []

    try:
        if str(channel).startswith("@"):
            invite = (
                "https://t.me/"
                + str(channel).lstrip("@")
            )
        else:
            chat = await client.get_chat(int(channel))

            if chat.username:
                invite = "https://t.me/" + chat.username
            else:
                invite = chat.invite_link

        if invite:
            rows.append([
                InlineKeyboardButton(
                    "📢 Join Channel",
                    url=invite,
                )
            ])

    except Exception as exc:
        log.warning(
            "Invite link failed: %s",
            type(exc).__name__,
        )

    rows.append([
        InlineKeyboardButton(
            "✅ I Joined",
            callback_data="fs:retry",
        )
    ])

    await message.reply_text(
        "Please join our channel before downloading.",
        reply_markup=InlineKeyboardMarkup(rows),
    )


def take_pending(user_id):
    return PENDING.pop(user_id, None)


def cancel_job(job_id, user_id):
    job = JOBS.get(job_id)

    if not job:
        return False

    if (
        job["user_id"] != user_id
        and not toolkits.is_admin(user_id)
    ):
        return False

    job["cancel"].set()

    task = job.get("task")

    if task and not task.done():
        task.cancel()

    return True


async def send_media(client, job, item, path, settings):
    """Upload a video or fall back to a document."""

    name = toolkits.clean_filename(item["name"])

    size = await asyncio.to_thread(
        os.path.getsize,
        path,
    )

    caption = (
        f"🎬 {name}\n\n"
        f"📦 Size: {toolkits.human_size(size)}"
    )

    progress = make_progress(
        job,
        "📤 Uploading",
        name,
    )

    thumbs = {}

    try:
        if item.get("media") == "video":
            metadata = await asyncio.to_thread(
                toolkits.video_meta,
                path,
            )

            duration = int(metadata.get("duration") or 0)
            width = int(metadata.get("width") or 0)
            height = int(metadata.get("height") or 0)

            if duration:
                caption += (
                    "\n⏱ Duration: "
                    + toolkits.human_time(duration)
                )

            try:
                thumbs = await toolkits.make_thumbs(
                    path,
                    duration,
                    settings.get("thumb_quality", "normal"),
                )

            except Exception as exc:
                log.warning(
                    "Thumbnail creation failed: %s",
                    type(exc).__name__,
                )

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
                    log.warning(
                        "Video upload failed: %s",
                        type(exc).__name__,
                    )

                    await update_status(
                        job,
                        "Video upload failed.\n"
                        "Trying as document...",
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
            if await asyncio.to_thread(
                toolkits.photo_ok,
                path,
            ):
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
        await asyncio.to_thread(
            toolkits.drop_thumbs,
            thumbs,
        )

        for suffix in (".frame.jpg", ".thumb.jpg"):
            await asyncio.to_thread(
                toolkits.remove_file,
                path + suffix,
            )


async def deliver_file(client, job, item, path, settings):
    """
    Send the file using the bot account's upload limit.
    Larger files are delivered as numbered documents.
    """

    size = await asyncio.to_thread(
        os.path.getsize,
        path,
    )

    limit = core_client.LIMIT_NORMAL

    if size <= limit:
        result = await send_media(
            client,
            job,
            item,
            path,
            settings,
        )

        if not result:
            raise RuntimeError("Telegram upload failed.")

        return

    ranges = toolkits.part_ranges(size, limit)

    for index, start, end in ranges:
        if job["cancel"].is_set():
            raise asyncio.CancelledError()

        part_name = toolkits.part_name(
            item["name"],
            index,
        )

        part_path = toolkits.new_temp_path(
            job["id"],
            part_name,
        )

        try:
            await update_status(
                job,
                f"✂️ Splitting file\n"
                f"Part {index} of {len(ranges)}",
                force=True,
            )

            await download.cut_part(
                path,
                part_path,
                start,
                end,
                cancel=job["cancel"],
            )

            part_item = dict(item)
            part_item["name"] = part_name
            part_item["media"] = "document"
            part_item["size"] = end - start + 1

            result = await send_media(
                client,
                job,
                part_item,
                part_path,
                settings,
            )

            if not result:
                raise RuntimeError("Part upload failed.")

        finally:
            await asyncio.to_thread(
                toolkits.remove_file,
                part_path,
            )

    await telegram_call(
        client.send_message,
        job["chat_id"],
        "All parts uploaded. Join the numbered files "
        "with a file archive utility in numerical order.",
        parse_mode=PM,
    )


async def process_item(client, job, item, settings):
    """Probe, download, upload and clean up one file."""

    name = toolkits.clean_filename(
        item.get("name") or "video.mp4"
    )

    item["name"] = name

    path = toolkits.new_temp_path(
        job["id"],
        name,
    )

    try:
        await update_status(
            job,
            f"🔍 Checking file...\n{name}",
            force=True,
        )

        info = await download.probe(item)

        size = int(info.get("size") or 0)
        content_type = (
            info.get("content_type") or ""
        ).lower()

        if content_type.startswith(
            ("text/html", "application/xhtml+xml")
        ):
            raise download.DownloadError(
                "The server returned a web page, "
                "not a downloadable video."
            )

        if size <= 0:
            raise download.DownloadError(
                "The server did not provide a file size."
            )

        if size > MAX_FILE_SIZE:
            raise download.DownloadError(
                "File exceeds the configured size limit: "
                + toolkits.human_size(MAX_FILE_SIZE)
            )

        if not await asyncio.to_thread(
            toolkits.disk_fits,
            size,
        ):
            raise download.DownloadError(
                "Not enough server storage."
            )

        item["size"] = size

        if content_type.startswith("video/"):
            item["media"] = "video"

        connections = download.connections_for(
            settings.get("speed_mode", "fast")
        )

        await update_status(
            job,
            f"📥 Downloading\n{name}\n"
            f"📦 {toolkits.human_size(size)}",
            force=True,
        )

        # Correct arguments for your existing download.py.
        item = await download.download(
            item=item,
            path=path,
            start=0,
            end=size - 1,
            connections=connections,
            ranges=info.get("ranges", False),
            progress=make_progress(
                job,
                "📥 Downloading",
                name,
            ),
            cancel=job["cancel"],
            refresh=resolver.refresh_url,
        )

        if job["cancel"].is_set():
            raise asyncio.CancelledError()

        actual_size = await asyncio.to_thread(
            os.path.getsize,
            path,
        )

        if actual_size != size:
            raise download.DownloadError(
                "Downloaded file size does not match."
            )

        await update_status(
            job,
            f"📤 Uploading to Telegram\n{name}",
            force=True,
        )

        await deliver_file(
            client,
            job,
            item,
            path,
            settings,
        )

    finally:
        await asyncio.to_thread(
            toolkits.remove_file,
            path,
        )


async def run_job(client, user, chat_id, url, reply_to=None):
    user_id = getattr(user, "id", user)

    if user_id in BUSY:
        await client.send_message(
            chat_id,
            "You already have a running or queued download.",
        )
        return

    links = url if isinstance(url, list) else [url]

    job_id = uuid.uuid4().hex[:12]

    job = {
        "id": job_id,
        "user_id": user_id,
        "chat_id": chat_id,
        "cancel": asyncio.Event(),
        "message": None,
        "last_edit": 0.0,
        "last_text": "",
        "task": asyncio.current_task(),
    }

    JOBS[job_id] = job
    BUSY.add(user_id)

    sent = 0
    failed = []

    try:
        job["message"] = await telegram_call(
            client.send_message,
            chat_id,
            "⏳ Added to download queue...",
            reply_markup=cancel_markup(job_id),
            reply_to_message_id=reply_to,
        )

        async with QUEUE:
            settings = await dbmain.get_user_settings(
                user_id
            )

            for number, link in enumerate(links, 1):
                if job["cancel"].is_set():
                    raise asyncio.CancelledError()

                await update_status(
                    job,
                    f"🔍 Resolving link {number}/{len(links)}...",
                    force=True,
                )

                try:
                    items = await resolver.resolve(link)

                except resolver.ResolveError as exc:
                    failed.append(
                        f"Link {number}: {str(exc)[:300]}"
                    )
                    continue

                except Exception as exc:
                    log.exception("Resolver failed")

                    failed.append(
                        f"Link {number}: resolver error "
                        f"({type(exc).__name__})"
                    )
                    continue

                for item in items[:500]:
                    if job["cancel"].is_set():
                        raise asyncio.CancelledError()

                    try:
                        await process_item(
                            client,
                            job,
                            item,
                            settings,
                        )

                        sent += 1

                    except download.Cancelled:
                        raise asyncio.CancelledError()

                    except download.LinkExpired:
                        failed.append(
                            "Link expired or access denied."
                        )

                    except download.Throttled:
                        failed.append(
                            "File server is busy. Try later."
                        )

                    except download.DownloadError as exc:
                        failed.append(str(exc)[:300])

                    except asyncio.CancelledError:
                        raise

                    except Exception as exc:
                        log.exception("File delivery failed")

                        failed.append(
                            f"File error: {type(exc).__name__}"
                        )

        final = (
            f"✅ Uploaded: {sent}\n"
            f"❌ Failed: {len(failed)}"
        )

        if failed:
            final += "\n\n" + "\n".join(
                "• " + reason
                for reason in failed[:8]
            )

        await update_status(
            job,
            final[:4000],
            force=True,
            buttons=False,
        )

    except asyncio.CancelledError:
        job["cancel"].set()

        await update_status(
            job,
            "❌ Download cancelled.",
            force=True,
            buttons=False,
        )

    except Exception:
        log.exception("Download job failed")

        await update_status(
            job,
            "❌ Something went wrong. Please try again.",
            force=True,
            buttons=False,
        )

    finally:
        JOBS.pop(job_id, None)
        BUSY.discard(user_id)


async def on_message(client, message):
    try:
        if not message.from_user:
            return

        text = message.text or message.caption or ""

        if text.startswith("/"):
            return

        links = extract_links(text)

        if not links:
            return

        if len(links) > 10:
            await message.reply_text(
                "Please send a maximum of 10 links at once."
            )
            return

        user = message.from_user

        await dbmain.add_user(
            user.id,
            user.first_name or "",
        )

        if not await is_member(client, user.id):
            await force_sub_prompt(
                client,
                message,
                links,
            )
            return

        asyncio.create_task(
            run_job(
                client,
                user,
                message.chat.id,
                links,
                reply_to=message.id,
            )
        )

    except Exception:
        log.exception("Message handler failed")

        await message.reply_text(
            "Unable to process your request. Try again."
        )


def register(app):
    app.add_handler(
        MessageHandler(
            on_message,
            filters.private
            & filters.incoming
            & ~filters.me
            & (filters.text | filters.caption),
        ),
        group=10,
    )
