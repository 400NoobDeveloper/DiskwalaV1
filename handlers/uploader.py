"""
handlers/uploader.py

Telegram link handler.

Features:
- Detects one or multiple links
- Resolves links through handlers.resolver
- Global download queue
- Per-user running-job protection
- Download progress
- Upload progress
- Cancel button
- Video upload with streaming support
- Thumbnail generation
- Document fallback
- FloodWait handling
- File splitting for Telegram upload limits
- Temporary-file cleanup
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
    RPCError,
    UserNotParticipant,
)
from pyrogram.handlers import MessageHandler
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from core import config, dbmain
from handlers import download, resolver, toolkits

log = logging.getLogger("uploader")

PM = enums.ParseMode.DISABLED

JOBS = {}
PENDING = {}
BUSY = set()

STATUS_INTERVAL = 5
MAX_LINKS_PER_MESSAGE = 10
MAX_FILES_PER_LINK = 500

GLOBAL_LIMIT = max(
    1,
    int(
        getattr(
            config,
            "MAX_CONCURRENT_DOWNLOADS",
            os.getenv(
                "MAX_CONCURRENT_DOWNLOADS",
                "2",
            ),
        )
        or 2
    ),
)

GLOBAL_QUEUE = asyncio.Semaphore(GLOBAL_LIMIT)

URL_REGEX = re.compile(
    r"https?://[^\s<>\"']+",
    re.IGNORECASE,
)


def extract_links(text):
    links = []

    for match in URL_REGEX.finditer(text or ""):
        url = match.group(0).rstrip(
            ".,;:!?)]}>\"'"
        )

        if not url:
            continue

        if not resolver.source_of(url):
            continue

        if url not in links:
            links.append(url)

    return links


def _cancel_markup(job_id):
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Cancel",
                    callback_data="cx:" + job_id,
                )
            ]
        ]
    )


async def _telegram_call(function, *args, **kwargs):
    """Retry Telegram API calls after FloodWait."""

    while True:
        try:
            return await function(
                *args,
                **kwargs,
            )

        except FloodWait as exc:
            wait = int(
                getattr(exc, "value", 5)
            )

            await asyncio.sleep(
                max(wait, 1) + 1
            )


async def _edit_status(
    job,
    text,
    force=False,
    buttons=True,
):
    now = time.monotonic()

    if not force:
        if now - job["last_edit"] < STATUS_INTERVAL:
            return

    if text == job["last_text"]:
        return

    message = job.get("status_message")

    if message is None:
        return

    job["last_edit"] = now
    markup = (
        _cancel_markup(job["id"])
        if buttons
        else None
    )

    try:
        await _telegram_call(
            message.edit_text,
            text,
            parse_mode=PM,
            reply_markup=markup,
        )

        job["last_text"] = text

    except MessageNotModified:
        pass

    except RPCError as exc:
        log.warning(
            "Status message edit failed: %s",
            type(exc).__name__,
        )


def _progress_callback(job, action, name):
    meter = toolkits.SpeedMeter()

    async def progress(done, total):
        if job["cancel"].is_set():
            raise download.Cancelled()

        speed, eta = meter.stats(
            done,
            total,
        )

        text = toolkits.progress_text(
            action=action,
            name=name,
            done=done,
            total=total,
            speed=speed,
            eta=eta,
        )

        await _edit_status(job, text)

    return progress


def _chat_target(value):
    value = str(value).strip()

    if value.lstrip("-").isdigit():
        return int(value)

    return value


async def is_member(client, user_id):
    channel = await dbmain.get_bot_setting(
        "force_sub_channel"
    )

    if not channel:
        return True

    try:
        if int(user_id) == int(config.ADMIN_ID):
            return True
    except (TypeError, ValueError):
        pass

    try:
        member = await client.get_chat_member(
            _chat_target(channel),
            user_id,
        )

        status = str(
            getattr(member, "status", "")
        ).lower()

        return status not in {
            "left",
            "kicked",
            "banned",
        }

    except UserNotParticipant:
        return False

    except Exception as exc:
        log.warning(
            "Force-sub check failed: %s",
            type(exc).__name__,
        )

        # Do not block every user if Telegram temporarily
        # refuses the membership check.
        return True


async def _force_sub_prompt(
    client,
    message,
    links,
):
    user_id = message.from_user.id

    PENDING[user_id] = links

    channel = await dbmain.get_bot_setting(
        "force_sub_channel"
    )

    rows = []

    try:
        channel_text = str(channel)

        if channel_text.startswith("@"):
            invite = (
                "https://t.me/"
                + channel_text.lstrip("@")
            )
        else:
            chat = await client.get_chat(
                _chat_target(channel)
            )

            if getattr(chat, "username", None):
                invite = (
                    "https://t.me/"
                    + chat.username
                )
            else:
                invite = getattr(
                    chat,
                    "invite_link",
                    None,
                )

        if invite:
            rows.append(
                [
                    InlineKeyboardButton(
                        "Join channel",
                        url=invite,
                    )
                ]
            )

    except Exception as exc:
        log.warning(
            "Could not create force-sub link: %s",
            type(exc).__name__,
        )

    rows.append(
        [
            InlineKeyboardButton(
                "I joined",
                callback_data="fs:retry",
            )
        ]
    )

    await _telegram_call(
        client.send_message,
        message.chat.id,
        "Please join our channel before downloading.",
        reply_markup=InlineKeyboardMarkup(rows),
        reply_to_message_id=message.id,
    )


def take_pending(user_id):
    return PENDING.pop(
        int(user_id),
        None,
    )


def cancel_job(job_id, user_id):
    job = JOBS.get(str(job_id))

    if not job:
        return False

    owner = job["user_id"]

    try:
        is_admin = int(user_id) == int(config.ADMIN_ID)
    except (TypeError, ValueError):
        is_admin = False

    if int(user_id) != int(owner) and not is_admin:
        return False

    job["cancel"].set()

    task = job.get("task")

    if task and not task.done():
        task.cancel()

    return True


def _file_limit():
    """
    Telegram bot upload limit is approximately 2 GB.
    Keep a small safety margin.
    """

    return 2_000 * 1024 * 1024


def _caption(item, note=""):
    name = item.get("name") or "video"

    lines = [
        "🎬 " + name,
    ]

    if item.get("folder"):
        lines.append(
            "Folder: " + str(item["folder"])
        )

    if item.get("size"):
        lines.append(
            "Size: "
            + toolkits.human_size(
                item["size"]
            )
        )

    if item.get("duration"):
        lines.append(
            "Duration: "
            + toolkits.human_time(
                item["duration"]
            )
        )

    if item.get("quality"):
        lines.append(
            "Quality: "
            + str(item["quality"])
        )

    if note:
        lines.append(note)

    return "\n".join(lines)[:1024]


async def _upload_file(
    client,
    job,
    item,
    path,
    settings,
):
    name = toolkits.clean_filename(
        item.get("name") or "file"
    )

    media = item.get("media") or "document"

    upload_progress = _progress_callback(
        job,
        "Uploading",
        name,
    )

    thumbnails = {
        "thumb": None,
        "preview": None,
    }

    try:
        if media == "video":
            metadata = await asyncio.to_thread(
                toolkits.video_meta,
                path,
            )

            duration = int(
                metadata.get("duration") or 0
            )

            width = int(
                metadata.get("width") or 0
            )

            height = int(
                metadata.get("height") or 0
            )

            try:
                thumbnails = await toolkits.make_thumbs(
                    path,
                    duration,
                    settings.get(
                        "thumb_quality",
                        "normal",
                    ),
                )
            except Exception as exc:
                log.warning(
                    "Thumbnail generation failed: %s",
                    type(exc).__name__,
                )

            # User selected document mode.
            if settings.get("video_as_document"):
                return await _telegram_call(
                    client.send_document,
                    chat_id=job["chat_id"],
                    document=path,
                    file_name=name,
                    caption=_caption(item),
                    parse_mode=PM,
                    thumb=thumbnails.get("thumb"),
                    force_document=True,
                    progress=upload_progress,
                )

            # Preferred streamable-video upload.
            try:
                return await _telegram_call(
                    client.send_video,
                    chat_id=job["chat_id"],
                    video=path,
                    file_name=name,
                    caption=_caption(item),
                    parse_mode=PM,
                    duration=duration,
                    width=width,
                    height=height,
                    thumb=thumbnails.get("thumb"),
                    supports_streaming=True,
                    progress=upload_progress,
                )

            except FloodWait:
                raise

            except Exception as exc:
                log.warning(
                    "Video upload failed; using document fallback: %s",
                    type(exc).__name__,
                )

                await _edit_status(
                    job,
                    "Video upload failed. Retrying as document...",
                    force=True,
                )

                return await _telegram_call(
                    client.send_document,
                    chat_id=job["chat_id"],
                    document=path,
                    file_name=name,
                    caption=_caption(item),
                    parse_mode=PM,
                    thumb=thumbnails.get("thumb"),
                    force_document=True,
                    progress=upload_progress,
                )

        if media == "audio":
            return await _telegram_call(
                client.send_audio,
                chat_id=job["chat_id"],
                audio=path,
                file_name=name,
                caption=_caption(item),
                parse_mode=PM,
                progress=upload_progress,
            )

        if media == "image":
            if await asyncio.to_thread(
                toolkits.photo_ok,
                path,
            ):
                return await _telegram_call(
                    client.send_photo,
                    chat_id=job["chat_id"],
                    photo=path,
                    caption=_caption(item),
                    parse_mode=PM,
                )

        return await _telegram_call(
            client.send_document,
            chat_id=job["chat_id"],
            document=path,
            file_name=name,
            caption=_caption(item),
            parse_mode=PM,
            thumb=thumbnails.get("thumb"),
            force_document=True,
            progress=upload_progress,
        )

    finally:
        await asyncio.to_thread(
            toolkits.drop_thumbs,
            thumbnails,
        )


async def _send_large_file(
    client,
    job,
    item,
    path,
    settings,
):
    """
    Split files over Telegram's normal bot limit
    into numbered document parts.
    """

    limit = _file_limit()
    size = os.path.getsize(path)

    if size <= limit:
        result = await _upload_file(
            client,
            job,
            item,
            path,
            settings,
        )

        if not result:
            raise RuntimeError(
                "Telegram did not accept the upload."
            )

        return

    ranges = toolkits.part_ranges(
        size,
        limit,
    )

    for index, start, end in ranges:
        if job["cancel"].is_set():
            raise download.Cancelled()

        part_name = toolkits.part_name(
            item.get("name") or "file",
            index,
        )

        part_path = toolkits.new_temp_path(
            job["id"],
            part_name,
        )

        try:
            await _edit_status(
                job,
                "Splitting file\n"
                f"Part {index} of {len(ranges)}",
                force=True,
            )

            await download.cut_part(
                source=path,
                destination=part_path,
                start=start,
                end=end,
                cancel=job["cancel"],
            )

            part_item = dict(item)
            part_item["name"] = part_name
            part_item["media"] = "document"
            part_item["size"] = end - start + 1

            result = await _upload_file(
                client,
                job,
                part_item,
                part_path,
                settings,
            )

            if not result:
                raise RuntimeError(
                    "A file part upload failed."
                )

        finally:
            toolkits.remove_file(part_path)

    await _telegram_call(
        client.send_message,
        job["chat_id"],
        "All file parts were uploaded. "
        "Join them in numerical order using 7-Zip, "
        "ZArchiver, or another file utility.",
        parse_mode=PM,
    )


async def _process_item(
    client,
    job,
    item,
    settings,
):
    name = toolkits.clean_filename(
        item.get("name") or "video.mp4"
    )

    item["name"] = name

    path = toolkits.new_temp_path(
        job["id"],
        name,
    )

    try:
        await _edit_status(
            job,
            "Checking file...\n" + name,
            force=True,
        )

        info = await download.probe(item)

        size = int(info.get("size") or 0)

        content_type = str(
            info.get("content_type") or ""
        ).lower()

        if content_type.startswith(
            (
                "text/html",
                "application/xhtml+xml",
            )
        ):
            raise download.DownloadError(
                "The resolver returned a web page "
                "instead of a video file."
            )

        if size <= 0:
            raise download.DownloadError(
                "The remote file size is unknown."
            )

        max_size = int(
            getattr(
                config,
                "MAX_FILE_SIZE",
                os.getenv(
                    "MAX_FILE_SIZE",
                    str(8 * 1024 * 1024 * 1024),
                ),
            )
            or 8 * 1024 * 1024 * 1024
        )

        if size > max_size:
            raise download.DownloadError(
                "File exceeds the configured limit of "
                + toolkits.human_size(max_size)
                + "."
            )

        if not toolkits.disk_fits(size):
            raise download.DownloadError(
                "Not enough free disk space."
            )

        item["size"] = size

        if content_type.startswith("video/"):
            item["media"] = "video"

        connections = download.connections_for(
            settings.get(
                "speed_mode",
                "fast",
            )
        )

        await _edit_status(
            job,
            "Downloading...\n"
            + name
            + "\n"
            + toolkits.human_size(size),
            force=True,
        )

        await download.download(
            item=item,
            path=path,
            start=0,
            end=size - 1,
            connections=connections,
            ranges=bool(info.get("ranges")),
            progress=_progress_callback(
                job,
                "Downloading",
                name,
            ),
            cancel=job["cancel"],
            refresh=resolver.refresh_url,
        )

        if job["cancel"].is_set():
            raise download.Cancelled()

        if not os.path.isfile(path):
            raise download.DownloadError(
                "Downloaded file was not created."
            )

        actual_size = os.path.getsize(path)

        if actual_size != size:
            raise download.DownloadError(
                "Downloaded file size does not match."
            )

        await _edit_status(
            job,
            "Uploading...\n" + name,
            force=True,
        )

        await _send_large_file(
            client,
            job,
            item,
            path,
            settings,
        )

    finally:
        toolkits.remove_file(path)
        toolkits.remove_file(path + ".part")


async def run_job(
    client,
    user,
    chat_id,
    urls,
    reply_to=None,
):
    user_id = int(
        getattr(user, "id", user)
    )

    if user_id in BUSY:
        await _telegram_call(
            client.send_message,
            chat_id,
            "You already have a download running. "
            "Please wait or cancel it.",
        )
        return

    if isinstance(urls, str):
        urls = [urls]

    urls = list(urls or [])

    job_id = uuid.uuid4().hex[:12]

    job = {
        "id": job_id,
        "user_id": user_id,
        "chat_id": chat_id,
        "cancel": asyncio.Event(),
        "status_message": None,
        "last_edit": 0.0,
        "last_text": "",
        "task": asyncio.current_task(),
    }

    JOBS[job_id] = job
    BUSY.add(user_id)

    uploaded = 0
    failed = []

    try:
        job["status_message"] = await _telegram_call(
            client.send_message,
            chat_id,
            "Added to the download queue...",
            reply_markup=_cancel_markup(job_id),
            reply_to_message_id=reply_to,
        )

        async with GLOBAL_QUEUE:
            settings = await dbmain.get_user_settings(
                user_id
            )

            for link_number, link in enumerate(
                urls,
                start=1,
            ):
                if job["cancel"].is_set():
                    raise download.Cancelled()

                await _edit_status(
                    job,
                    f"Resolving link "
                    f"{link_number}/{len(urls)}...",
                    force=True,
                )

                try:
                    items = await resolver.resolve(
                        link
                    )

                except resolver.ResolveError as exc:
                    error = str(exc)

                    if "503" in error:
                        error = (
                            "Diskwala service is temporarily "
                            "unavailable. Please try again later."
                        )

                    failed.append(
                        f"Link {link_number}: {error}"
                    )

                    log.warning(
                        "Resolver rejected link %s: %s",
                        link_number,
                        error,
                    )

                    continue

                except Exception as exc:
                    log.exception(
                        "Resolver crashed for link %s",
                        link_number,
                    )

                    failed.append(
                        f"Link {link_number}: resolver error "
                        f"({type(exc).__name__})"
                    )

                    continue

                if not items:
                    failed.append(
                        f"Link {link_number}: no files found"
                    )
                    continue

                for item_number, item in enumerate(
                    items[:MAX_FILES_PER_LINK],
                    start=1,
                ):
                    if job["cancel"].is_set():
                        raise download.Cancelled()

                    try:
                        await _process_item(
                            client,
                            job,
                            item,
                            settings,
                        )

                        uploaded += 1

                    except download.Cancelled:
                        raise

                    except download.LinkExpired as exc:
                        failed.append(
                            item.get("name", "file")
                            + ": link expired"
                        )

                        log.warning(
                            "Expired link: %s",
                            str(exc),
                        )

                    except download.Blocked as exc:
                        failed.append(
                            item.get("name", "file")
                            + ": blocked unsafe URL"
                        )

                        log.warning(
                            "Blocked URL: %s",
                            str(exc),
                        )

                    except download.DownloadError as exc:
                        failed.append(
                            item.get("name", "file")
                            + ": "
                            + str(exc)[:300]
                        )

                        log.warning(
                            "Download failed: %s",
                            str(exc),
                        )

                    except FloodWait as exc:
                        await asyncio.sleep(
                            int(
                                getattr(
                                    exc,
                                    "value",
                                    5,
                                )
                            )
                            + 1
                        )

                        failed.append(
                            item.get("name", "file")
                            + ": Telegram rate limit"
                        )

                    except asyncio.CancelledError:
                        raise

                    except Exception as exc:
                        log.exception(
                            "Item delivery failed"
                        )

                        failed.append(
                            item.get("name", "file")
                            + ": "
                            + type(exc).__name__
                        )

        if job["cancel"].is_set():
            final = (
                "Cancelled.\n\n"
                "Uploaded: "
                + str(uploaded)
            )
        else:
            final = (
                "Uploaded: "
                + str(uploaded)
                + "\n"
                + "Failed: "
                + str(len(failed))
            )

        if failed:
            final += "\n\n" + "\n".join(
                "• " + reason
                for reason in failed[:20]
            )

        await _edit_status(
            job,
            final[:4000],
            force=True,
            buttons=False,
        )

    except download.Cancelled:
        await _edit_status(
            job,
            "Download cancelled.",
            force=True,
            buttons=False,
        )

    except asyncio.CancelledError:
        job["cancel"].set()

        await _edit_status(
            job,
            "Download cancelled.",
            force=True,
            buttons=False,
        )

    except Exception as exc:
        log.exception(
            "Download job crashed"
        )

        await _edit_status(
            job,
            "Something went wrong: "
            + type(exc).__name__,
            force=True,
            buttons=False,
        )

    finally:
        JOBS.pop(job_id, None)
        BUSY.discard(user_id)


async def _on_message(client, message):
    try:
        if not message.from_user:
            return

        text = message.text or message.caption or ""

        if text.startswith("/"):
            return

        links = extract_links(text)

        if not links:
            return

        if len(links) > MAX_LINKS_PER_MESSAGE:
            await message.reply_text(
                "Please send a maximum of "
                + str(MAX_LINKS_PER_MESSAGE)
                + " links at once."
            )
            return

        user = message.from_user

        await dbmain.add_user(
            user.id,
            user.first_name or "",
        )

        if not await is_member(
            client,
            user.id,
        ):
            await _force_sub_prompt(
                client,
                message,
                links,
            )
            return

        asyncio.create_task(
            run_job(
                client=client,
                user=user,
                chat_id=message.chat.id,
                urls=links,
                reply_to=message.id,
            )
        )

    except Exception:
        log.exception(
            "Link message handler failed"
        )

        try:
            await message.reply_text(
                "Unable to process this request. "
                "Please try again."
            )
        except Exception:
            pass


def register(app):
    app.add_handler(
        MessageHandler(
            _on_message,
            filters.private
            & filters.incoming
            & ~filters.me
            & (filters.text | filters.caption),
        ),
        group=10,
    )
