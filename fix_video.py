"""
DiskwalaV1 automatic video repair installer.

Run manually:
    python3 fix_video.py

Or use the Dockerfile provided with this script.

The installer:
    - Creates backups of changed Python files.
    - Installs video validation.
    - Improves URL selection.
    - Adds download response validation.
    - Validates Python syntax before writing changes.
    - Can safely be run again after successful installation.
"""

import ast
import os
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parent
HANDLERS = ROOT / "handlers"

MARKER = "# DISKWALA_VIDEO_FIX_V1"

DOWNLOAD = HANDLERS / "download.py"
RESOLVER = HANDLERS / "resolver.py"
UPLOADER = HANDLERS / "uploader.py"
VALIDATOR = HANDLERS / "video_validator.py"


VALIDATOR_CODE = r'''
"""Video validation and metadata extraction for DiskwalaV1."""

import asyncio
import json
import logging
import math
import os
import shutil

from pathlib import Path


log = logging.getLogger("video-validator")


class VideoValidationError(Exception):
    """A safe validation error that can be shown to users."""


VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".avi",
    ".mov",
    ".webm",
    ".m4v",
    ".3gp",
    ".flv",
    ".wmv",
    ".mpeg",
    ".mpg",
    ".ts",
    ".m2ts",
    ".m3u8",
}


def is_video_item(item, name):
    media = str(item.get("media") or "").lower()
    mime = str(item.get("content_type") or "").lower()
    extension = Path(str(name)).suffix.lower()

    return (
        media == "video"
        or mime.startswith("video/")
        or extension in VIDEO_EXTENSIONS
    )


def check_file_content(path):
    if not os.path.isfile(path):
        raise VideoValidationError(
            "The downloaded video file was not found."
        )

    size = os.path.getsize(path)

    if size <= 0:
        raise VideoValidationError(
            "The downloaded video is empty."
        )

    with open(path, "rb") as handle:
        sample = handle.read(8192)

    if not sample:
        raise VideoValidationError(
            "The downloaded video contains no data."
        )

    normalized = sample.lstrip(
        b"\xef\xbb\xbf \t\r\n"
    ).lower()

    if normalized.startswith(
        (
            b"<!doctype html",
            b"<html",
            b"<head",
            b"<body",
            b"<?xml",
            b"<error",
            b"<accessdenied",
        )
    ):
        raise VideoValidationError(
            "DiskWala returned a web page or an error "
            "instead of a video."
        )

    if normalized.startswith((b"{", b"[")):
        raise VideoValidationError(
            "DiskWala returned JSON metadata instead "
            "of a video."
        )

    if normalized.startswith(b"#extm3u"):
        raise VideoValidationError(
            "DiskWala returned a streaming playlist "
            "instead of a downloadable video file."
        )

    if len(sample) >= 4096 and not any(sample):
        raise VideoValidationError(
            "The downloaded video begins with empty data."
        )

    return size


async def run_process(arguments, timeout):
    process = None

    try:
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, stderr = await asyncio.wait_for(
            process.communicate(),
            timeout=timeout,
        )

        return (
            process.returncode,
            stdout,
            stderr,
        )

    except asyncio.TimeoutError as exc:
        raise VideoValidationError(
            "Video validation timed out."
        ) from exc

    except FileNotFoundError as exc:
        raise VideoValidationError(
            "FFmpeg or FFprobe is not installed "
            "on the server."
        ) from exc

    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass

            await process.wait()


def positive_number(value):
    try:
        number = float(value)

        if math.isfinite(number) and number > 0:
            return number

    except (TypeError, ValueError, OverflowError):
        pass

    return 0.0


async def inspect_video(path):
    size = await asyncio.to_thread(
        check_file_content,
        path,
    )

    absolute_path = os.path.abspath(path)

    if not shutil.which("ffprobe"):
        raise VideoValidationError(
            "FFprobe is missing from the server."
        )

    if not shutil.which("ffmpeg"):
        raise VideoValidationError(
            "FFmpeg is missing from the server."
        )

    probe_arguments = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        (
            "mov,mp4,m4a,3gp,3g2,mj2,"
            "matroska,webm,avi,mpegts,mpeg,"
            "flv,asf,ogg"
        ),
        "-select_streams",
        "V:0",
        "-show_entries",
        (
            "stream=index,codec_name,width,height,duration:"
            "format=duration,format_name,size"
        ),
        "-of",
        "json",
        "-i",
        absolute_path,
    ]

    code, stdout, stderr = await run_process(
        probe_arguments,
        timeout=90,
    )

    if code != 0:
        log.warning(
            "FFprobe rejected downloaded media. "
            "Size=%d bytes",
            size,
        )

        raise VideoValidationError(
            "The downloaded file is not a valid "
            "or supported video."
        )

    try:
        information = json.loads(
            stdout.decode("utf-8", errors="replace")
        )

    except (ValueError, TypeError) as exc:
        raise VideoValidationError(
            "Unable to read video metadata."
        ) from exc

    streams = information.get("streams") or []

    if not streams:
        raise VideoValidationError(
            "The downloaded file contains no video stream."
        )

    stream = streams[0]
    container = information.get("format") or {}

    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)

    duration = positive_number(
        stream.get("duration")
    )

    if not duration:
        duration = positive_number(
            container.get("duration")
        )

    codec = str(
        stream.get("codec_name") or "unknown"
    )

    format_name = str(
        container.get("format_name") or ""
    )

    if width <= 0 or height <= 0:
        raise VideoValidationError(
            "The downloaded video has invalid resolution."
        )

    if duration <= 0:
        raise VideoValidationError(
            "The downloaded video has zero or "
            "unknown duration."
        )

    decode_arguments = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        (
            "mov,mp4,m4a,3gp,3g2,mj2,"
            "matroska,webm,avi,mpegts,mpeg,"
            "flv,asf,ogg"
        ),
        "-threads",
        "2",
        "-i",
        absolute_path,
        "-map",
        "0:V:0",
        "-frames:v",
        "1",
        "-an",
        "-sn",
        "-vf",
        "scale=64:64",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "pipe:1",
    ]

    code, frame, stderr = await run_process(
        decode_arguments,
        timeout=120,
    )

    if code != 0 or len(frame) < 64 * 64 * 3:
        raise VideoValidationError(
            "The video stream exists, but FFmpeg "
            "could not decode a video frame."
        )

    metadata = {
        "duration": max(1, math.ceil(duration)),
        "width": width,
        "height": height,
        "codec": codec,
        "format": format_name,
        "size": size,
    }

    log.info(
        "VIDEO VALIDATION PASSED | "
        "size=%d | duration=%ds | "
        "resolution=%dx%d | codec=%s | format=%s",
        size,
        metadata["duration"],
        width,
        height,
        codec,
        format_name,
    )

    return metadata


def supports_streaming(metadata, name):
    extension = Path(str(name)).suffix.lower()

    formats = set(
        str(metadata.get("format") or "").split(",")
    )

    return (
        extension in {".mp4", ".m4v"}
        and "mp4" in formats
        and metadata.get("codec") == "h264"
    )
'''


NEW_FIND_URL = r'''
def _find_url(payload):
    """
    Prefer explicit download fields and fileInfo URLs.

    Avoid blindly accepting unrelated generic URLs
    from metadata and advertising responses.
    """

    priority_keys = (
        "download_url",
        "downloadUrl",
        "download_link",
        "downloadLink",
        "direct_url",
        "directUrl",
        "direct_link",
        "directLink",
        "file_url",
        "fileUrl",
        "file_link",
        "fileLink",
        "media_url",
        "mediaUrl",
    )

    stream_keys = (
        "stream_url",
        "streamUrl",
        "stream_link",
        "streamLink",
    )

    video_extensions = (
        ".mp4",
        ".mkv",
        ".webm",
        ".avi",
        ".mov",
        ".m4v",
        ".3gp",
        ".flv",
        ".wmv",
        ".mp3",
        ".m4a",
    )

    rejected_extensions = (
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".svg",
        ".css",
        ".js",
        ".html",
        ".htm",
        ".json",
        ".m3u8",
        ".mpd",
    )

    def usable(value):
        if not _is_http_url(value):
            return False

        value = value.strip()

        try:
            parsed = urlparse(value)
            path = parsed.path.lower()

            if not parsed.hostname:
                return False

            if parsed.username or parsed.password:
                return False

            if path.endswith(rejected_extensions):
                return False

            if _is_temp_info_url(value):
                return False

            if any(
                marker in path
                for marker in (
                    "/thumbnail/",
                    "/thumbnails/",
                    "/poster/",
                    "/advertisement/",
                )
            ):
                return False

            return True

        except (TypeError, ValueError):
            return False

    nodes = list(_walk(payload))

    file_nodes = []

    for node in nodes:
        for key in (
            "fileInfo",
            "file_info",
            "file",
        ):
            info = node.get(key)

            if isinstance(info, dict):
                file_nodes.append(info)

    for node in file_nodes:
        for key in priority_keys + ("url",):
            value = node.get(key)

            if usable(value):
                return value.strip()

    for key in priority_keys:
        for node in nodes:
            value = node.get(key)

            if usable(value):
                return value.strip()

    for node in nodes:
        for key in ("url", "link", "src"):
            value = node.get(key)

            if not usable(value):
                continue

            path = urlparse(value.strip()).path.lower()

            if path.endswith(video_extensions):
                return value.strip()

            if "/download/" in path:
                return value.strip()

    for key in stream_keys:
        for node in nodes:
            value = node.get(key)

            if usable(value):
                return value.strip()

    return None
'''


NEW_HANDLE_ITEM = r'''
async def _handle_item(
    bot,
    user,
    chat_id,
    job_id,
    item,
    settings,
    reporter,
    position,
):
    name = toolkits.clean_filename(
        item.get("name"),
        "file",
    )

    path = toolkits.new_temp_path(
        job_id,
        name,
    )

    connections = download.SPEED_CONNECTIONS.get(
        settings.get("speed_mode"),
        8,
    )

    current_item = dict(item)

    video_expected = video_validator.is_video_item(
        current_item,
        name,
    )

    attempts = 3 if video_expected else 2

    last_error = None
    metadata = None
    size = 0

    try:
        for attempt in range(attempts):
            toolkits.remove_file(path)

            if attempt == 0:
                action = "Downloading"
            else:
                action = "Retrying download"

            reporter.phase(
                action,
                name,
                position,
            )

            current_connections = (
                connections if attempt == 0 else 1
            )

            try:
                log.info(
                    "Starting download | "
                    "attempt=%d | connections=%d | "
                    "source=%s",
                    attempt + 1,
                    current_connections,
                    current_item.get("source", "unknown"),
                )

                size = await download.fetch(
                    current_item,
                    path,
                    current_connections,
                    reporter.update,
                )

                if not os.path.isfile(path):
                    raise download.DownloadError(
                        "The downloaded file was not found."
                    )

                actual_size = os.path.getsize(path)

                if actual_size <= 0:
                    raise download.DownloadError(
                        "The downloaded file is empty."
                    )

                if actual_size != size:
                    raise download.DownloadError(
                        "The downloaded file size is incorrect."
                    )

                log.info(
                    "Download finished | size=%d bytes",
                    actual_size,
                )

                if video_expected:
                    reporter.phase(
                        "Validating video",
                        name,
                        position,
                    )

                    await reporter.update(0, 0)

                    metadata = await (
                        video_validator.inspect_video(path)
                    )

                    current_item["media"] = "video"

                last_error = None
                break

            except asyncio.CancelledError:
                raise

            except (
                download.DownloadError,
                video_validator.VideoValidationError,
            ) as exc:
                last_error = exc

                log.warning(
                    "Download or validation failed | "
                    "attempt=%d/%d | reason=%s",
                    attempt + 1,
                    attempts,
                    str(exc),
                )

                toolkits.remove_file(path)

                if attempt + 1 >= attempts:
                    break

                should_refresh = (
                    isinstance(exc, download.LinkExpired)
                    or (
                        current_item.get("source")
                        == "diskwala"
                        and attempt >= 1
                    )
                )

                if should_refresh:
                    reporter.phase(
                        "Refreshing download link",
                        name,
                        position,
                    )

                    fresh = await resolver.refresh_url(
                        current_item
                    )

                    if fresh:
                        current_item = dict(fresh)

                        video_expected = (
                            video_expected
                            or video_validator.is_video_item(
                                current_item,
                                name,
                            )
                        )

                    elif isinstance(
                        exc,
                        download.LinkExpired,
                    ):
                        break

                await asyncio.sleep(
                    min(2 ** attempt, 5)
                )

        if last_error is not None:
            raise download.DownloadError(
                "Download failed.\n\n"
                + str(last_error)
                + "\n\nNo invalid file was uploaded. "
                "Please send a fresh download link."
            )

        if video_expected and metadata is None:
            raise download.DownloadError(
                "The video could not be validated."
            )

        upload_settings = dict(settings)

        if metadata is not None:
            upload_settings["_verified_video_meta"] = metadata

        await _send_file(
            bot,
            chat_id,
            path,
            name,
            size,
            current_item,
            upload_settings,
            reporter,
            position,
        )

        limit, premium = await core_client.get_limit()

        await _log_event(
            bot,
            user,
            name,
            size,
            premium and size > core_client.LIMIT_NORMAL,
        )

        log.info(
            "Upload completed | size=%d bytes",
            size,
        )

    finally:
        toolkits.remove_file(path)
'''


DOWNLOAD_RESPONSE_CHECK = r'''
def _validate_video_response(response):
    """Reject common error responses pretending to be media."""

    content_type = (
        response.headers.get("Content-Type", "")
        .split(";")[0]
        .strip()
        .lower()
    )

    invalid_types = {
        "text/html",
        "application/xhtml+xml",
        "application/json",
        "application/problem+json",
        "application/xml",
        "text/xml",
    }

    if content_type in invalid_types:
        raise NotAFile(
            "The server returned "
            + content_type
            + " instead of a downloadable file."
        )


'''


def replace_function(source, function_name, replacement):
    tree = ast.parse(source)

    matches = [
        node
        for node in tree.body
        if isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef),
        )
        and node.name == function_name
    ]

    if len(matches) != 1:
        raise RuntimeError(
            f"Expected exactly one function: {function_name}"
        )

    node = matches[0]
    lines = source.splitlines(keepends=True)

    lines[node.lineno - 1:node.end_lineno] = [
        replacement.strip() + "\n"
    ]

    return "".join(lines)


def replace_once(source, old, new, label):
    matches = source.count(old)

    if matches != 1:
        raise RuntimeError(
            f"Cannot safely apply {label}. "
            f"Expected one match, found {matches}. "
            "Your repository version may have changed."
        )

    return source.replace(old, new, 1)


def patch_download(source):
    if MARKER in source:
        return source

    source = replace_once(
        source,
        'check_html = item.get("source") == "direct"',
        "check_html = True",
        "HTML validation",
    )

    source = replace_once(
        source,
        'size = info["size"] or int(item.get("size") or 0)',
        '''response_type = str(
                info.get("content_type") or ""
            ).lower()

            video_expected = (
                item.get("media") == "video"
                or str(item.get("content_type") or "")
                .lower().startswith("video/")
            )

            if video_expected and (
                response_type.startswith("text/")
                or response_type in {
                    "application/json",
                    "application/problem+json",
                    "application/xml",
                    "application/xhtml+xml",
                    "application/vnd.apple.mpegurl",
                    "application/x-mpegurl",
                    "application/dash+xml",
                }
            ):
                raise NotAFile(
                    "The server returned "
                    + response_type
                    + " instead of a video file."
                )

            size = info["size"] or int(item.get("size") or 0)

            log.info(
                "Download probe | type=%s | "
                "size=%d | ranges=%s",
                response_type or "unknown",
                size,
                info.get("ranges", False),
            )''',
        "response content type validation",
    )

    source = replace_once(
        source,
        "async def _get_range(",
        DOWNLOAD_RESPONSE_CHECK + "async def _get_range(",
        "download response helper",
    )

    source = replace_once(
        source,
        """                _check_status(response)
                if response.status != 206:""",
        """                _check_status(response)
                if getattr(state, "expect_video", False):
                    _validate_video_response(response)

                if response.status != 206:""",
        "segmented response validation",
    )

    source = replace_once(
        source,
        """                    _check_status(response)
                    if pos and response.status != 206:""",
        """                    _check_status(response)

                    if getattr(state, "expect_video", False):
                        _validate_video_response(response)

                    if response.status == 206:
                        content_range = response.headers.get(
                            "Content-Range", ""
                        )

                        range_match = re.match(
                            r"bytes\\s+(\\d+)-(\\d+)/(\\d+)",
                            content_range,
                            re.IGNORECASE,
                        )

                        if (
                            not range_match
                            or int(range_match.group(1)) != pos
                        ):
                            raise DownloadError(
                                "The server returned an incorrect "
                                "download range."
                            )

                        if size and int(range_match.group(3)) != size:
                            raise DownloadError(
                                "The server changed the file size "
                                "during download."
                            )

                    if pos and response.status != 206:""",
        "single connection response validation",
    )

    source = replace_once(
        source,
        """            state.total = size

            work_url = info["url"]""",
        """            state.total = size
            state.expect_video = video_expected

            work_url = info["url"]""",
        "video download state",
    )

    source = replace_once(
        source,
        """    state.total = written
    state.done = written""",
        """    if state.done != written:
        raise DownloadError(
            "Download byte verification failed. "
            "Please retry the download."
        )

    state.total = written
    state.done = written""",
        "download byte verification",
    )

    return MARKER + "\n" + source


def patch_resolver(source):
    if MARKER in source:
        return source

    source = replace_function(
        source,
        "_find_url",
        NEW_FIND_URL,
    )

    source = replace_once(
        source,
        '''        response_headers.get("content-type")
        or file_info.get("type")
        or file_info.get("mime")
        or file_info.get("mimeType")
        or ""''',
        '''        file_info.get("mimeType")
        or file_info.get("mime")
        or file_info.get("type")
        or ""''',
        "resolver content type",
    )

    source = replace_once(
        source,
        '''    filename = _make_filename(file_info)
    size = _find_size(file_info)''',
        '''    if not isinstance(file_info, dict):
        file_info = {}

    filename = _make_filename(file_info)
    size = _find_size(file_info)''',
        "resolver metadata safety",
    )

    source = replace_once(
        source,
        '''    cookie_header = "; ".join(''',
        '''    # Only send cookies belonging to the media host.
    media_url = urlparse(direct_url)
    media_host = (media_url.hostname or "").lower()
    media_path = media_url.path or "/"

    def cookie_matches(cookie):
        domain = str(
            cookie.get("domain") or ""
        ).lower()

        if not domain:
            return False

        if domain.startswith("."):
            base = domain.lstrip(".")

            if not (
                media_host == base
                or media_host.endswith("." + base)
            ):
                return False

        elif media_host != domain:
            return False

        if (
            cookie.get("secure")
            and media_url.scheme != "https"
        ):
            return False

        cookie_path = cookie.get("path") or "/"

        return (
            media_path == cookie_path
            or (
                media_path.startswith(cookie_path)
                and (
                    cookie_path.endswith("/")
                    or media_path[len(cookie_path):].startswith("/")
                )
            )
        )

    cookies = [
        cookie
        for cookie in cookies
        if cookie_matches(cookie)
    ]

    cookie_header = "; ".join(''',
        "cookie host filtering",
    )

    source = replace_once(
        source,
        '''        if captured_media_urls:
            payload = {}''',
        '''        captured_media_urls = [
            value
            for value in captured_media_urls
            if _is_http_url(value)
            and not _is_temp_info_url(value)
            and not urlparse(value).path.lower().endswith(
                (
                    ".m3u8",
                    ".mpd",
                    ".json",
                    ".html",
                    ".jpg",
                    ".jpeg",
                    ".png",
                    ".webp",
                    ".gif",
                    ".js",
                    ".css",
                )
            )
        ]

        def media_priority(value):
            path = urlparse(value).path.lower()

            if path.endswith(
                (".mp4", ".mkv", ".webm", ".mov", ".m4v")
            ):
                return 0

            if "/download/" in path:
                return 1

            if "/stream/" in path:
                return 2

            return 3

        captured_media_urls.sort(key=media_priority)

        if captured_media_urls:
            payload = {}''',
        "media URL fallback priority",
    )

    start_marker = (
        "        # 4. Return a useful diagnostic error."
    )

    end_marker = (
        "    async def resolve(self, share_url):"
    )

    if start_marker not in source or end_marker not in source:
        raise RuntimeError(
            "Cannot locate resolver diagnostic section."
        )

    start = source.index(start_marker)
    end = source.index(end_marker, start)

    source = (
        source[:start]
        + '''        log.warning(
            "DiskWala resolution failed | "
            "metadata=%d | responses=%d",
            len(captured_temp_info),
            len(captured_responses),
        )

        raise ResolveError(
            "DiskWala did not provide a usable "
            "direct download URL. Please try a "
            "fresh public share link."
        )

'''
        + source[end:]
    )

    return MARKER + "\n" + source


def patch_uploader(source):
    if MARKER in source:
        return source

    source = replace_once(
        source,
        "from handlers import download, resolver, toolkits",
        (
            "from handlers import download, resolver, toolkits\n"
            "from handlers import video_validator"
        ),
        "video validator import",
    )

    source = replace_function(
        source,
        "_handle_item",
        NEW_HANDLE_ITEM,
    )

    source = replace_once(
        source,
        '''            meta = await asyncio.to_thread(toolkits.video_meta, path)''',
        '''            meta = settings.get("_verified_video_meta")

            if not meta:
                try:
                    meta = await video_validator.inspect_video(path)
                except video_validator.VideoValidationError as exc:
                    raise JobError(str(exc)) from exc

            if (
                meta["duration"] <= 0
                or meta["width"] <= 0
                or meta["height"] <= 0
            ):
                raise JobError(
                    "Video metadata is invalid. "
                    "Upload has been stopped."
                )''',
        "verified video metadata",
    )

    source = replace_once(
        source,
        '''"supports_streaming": True''',
        '''"supports_streaming": video_validator.supports_streaming(
                              meta, name
                          )''',
        "streaming compatibility",
    )

    return MARKER + "\n" + source


def validate_python(path, content):
    try:
        ast.parse(
            content,
            filename=str(path),
        )

        compile(
            content,
            str(path),
            "exec",
        )

    except SyntaxError as exc:
        raise RuntimeError(
            f"Syntax validation failed for {path}: {exc}"
        ) from exc


def write_atomic(path, content):
    temporary = path.with_name(
        path.name + ".repair-tmp"
    )

    try:
        temporary.write_text(
            content,
            encoding="utf-8",
        )

        os.replace(
            temporary,
            path,
        )

    finally:
        if temporary.exists():
            temporary.unlink()


def main():
    print("=" * 60)
    print("DiskwalaV1 Video Repair Installer")
    print("=" * 60)

    for path in (
        DOWNLOAD,
        RESOLVER,
        UPLOADER,
    ):
        if not path.is_file():
            raise FileNotFoundError(
                f"Required source file missing: {path}"
            )

    originals = {
        DOWNLOAD: DOWNLOAD.read_text(encoding="utf-8"),
        RESOLVER: RESOLVER.read_text(encoding="utf-8"),
        UPLOADER: UPLOADER.read_text(encoding="utf-8"),
    }

    if VALIDATOR.exists():
        existing = VALIDATOR.read_text(
            encoding="utf-8"
        )

        if MARKER not in existing:
            raise RuntimeError(
                "An unrelated video_validator.py already exists. "
                "Refusing to overwrite it."
            )

        originals[VALIDATOR] = existing

    print("Preparing download improvements...")

    changed = {
        DOWNLOAD: patch_download(
            originals[DOWNLOAD]
        ),
        RESOLVER: patch_resolver(
            originals[RESOLVER]
        ),
        UPLOADER: patch_uploader(
            originals[UPLOADER]
        ),
        VALIDATOR: (
            MARKER
            + "\n"
            + VALIDATOR_CODE.strip()
            + "\n"
        ),
    }

    print("Checking Python syntax...")

    for path, content in changed.items():
        validate_python(
            path,
            content,
        )

        print(f"Syntax OK: {path.name}")

    print("Creating backup files...")

    for path in originals:
        backup = path.with_name(
            path.name + ".bak"
        )

        if not backup.exists():
            shutil.copy2(
                path,
                backup,
            )

            print(
                f"Backup created: {backup.name}"
            )

    written = []

    try:
        for path, content in changed.items():
            if originals.get(path) == content:
                print(
                    f"Already installed: {path.name}"
                )
                continue

            write_atomic(
                path,
                content,
            )

            written.append(path)

            print(f"Updated: {path.name}")

    except BaseException:
        print("Installation failed. Restoring files...")

        for path in reversed(written):
            if path in originals:
                write_atomic(
                    path,
                    originals[path],
                )

            elif path.exists():
                path.unlink()

        raise

    print("=" * 60)
    print("Video repair installed successfully.")
    print("Restart the bot to activate the changes.")
    print("=" * 60)


if __name__ == "__main__":
    main()
