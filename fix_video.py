"""
DiskwalaV1 Video Repair V2

Features:
- Compatible with the updated download engine.
- Does not modify download.py.
- Does not modify resolver.py.
- Does not depend on the old HTML validation code.
- Validates downloaded videos using FFprobe.
- Checks actual video frame decoding using FFmpeg.
- Detects empty files and invalid media.
- Extracts real video duration and resolution.
- Prevents invalid videos from being sent to Telegram.
- Creates a backup before modifying uploader.py.
- Includes a local video validation self-test.
"""

import ast
import asyncio
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile

from pathlib import Path


ROOT = Path(__file__).resolve().parent

HANDLERS = ROOT / "handlers"

UPLOADER = HANDLERS / "uploader.py"

BACKUP = HANDLERS / "uploader.py.original"

MARKER = "# DISKWALA_VIDEO_VALIDATION_V2"

log = logging.getLogger("video-validator")


# ============================================================
# Exceptions
# ============================================================

class VideoValidationError(Exception):
    """Video validation failed."""


# ============================================================
# Configuration
# ============================================================

PROBE_TIMEOUT = 90

DECODE_TIMEOUT = 120

VIDEO_FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,"
    "matroska,webm,avi,mpegts,mpeg,"
    "flv,asf,ogg"
)


# ============================================================
# File validation
# ============================================================

def check_downloaded_file(path):
    path = os.path.abspath(path)

    if not os.path.isfile(path):
        raise VideoValidationError(
            "Downloaded video file was not found."
        )

    size = os.path.getsize(path)

    if size <= 0:
        raise VideoValidationError(
            "Downloaded video is empty."
        )

    with open(path, "rb") as file:
        sample = file.read(8192)

    if not sample:
        raise VideoValidationError(
            "Downloaded video contains no data."
        )

    normalized = sample.lstrip(
        b"\xef\xbb\xbf \t\r\n"
    ).lower()

    html_signatures = (
        b"<!doctype html",
        b"<html",
        b"<head",
        b"<body",
        b"<script",
        b"<?xml",
        b"<error",
        b"<accessdenied",
    )

    if normalized.startswith(html_signatures):
        raise VideoValidationError(
            "The download server returned a web page "
            "instead of a video."
        )

    if normalized.startswith((b"{", b"[")):
        raise VideoValidationError(
            "The download server returned JSON data "
            "instead of a video."
        )

    if normalized.startswith(b"#extm3u"):
        raise VideoValidationError(
            "The download server returned a streaming "
            "playlist instead of a video file."
        )

    if len(sample) >= 4096 and not any(sample):
        raise VideoValidationError(
            "The downloaded file contains empty data."
        )

    log.info(
        "File content check passed | size=%d bytes",
        size,
    )

    return size


# ============================================================
# Process execution
# ============================================================

async def run_command(arguments, timeout):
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
            "Video processing timed out."
        ) from exc

    except FileNotFoundError as exc:
        raise VideoValidationError(
            "FFmpeg or FFprobe is not installed."
        ) from exc

    finally:
        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass

                await process.wait()


# ============================================================
# Number conversion
# ============================================================

def positive_number(value):
    try:
        number = float(value)

        if math.isfinite(number) and number > 0:
            return number

    except (
        ValueError,
        TypeError,
        OverflowError,
    ):
        pass

    return 0.0


# ============================================================
# FFprobe metadata extraction
# ============================================================

async def probe_video(path):
    absolute_path = os.path.abspath(path)

    arguments = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        VIDEO_FORMATS,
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

    code, stdout, stderr = await run_command(
        arguments,
        PROBE_TIMEOUT,
    )

    if code != 0:
        log.warning(
            "FFprobe failed with return code %s",
            code,
        )

        raise VideoValidationError(
            "The downloaded file is not a valid "
            "or supported video."
        )

    try:
        information = json.loads(
            stdout.decode(
                "utf-8",
                errors="replace",
            )
        )

    except (ValueError, TypeError) as exc:
        raise VideoValidationError(
            "Unable to read video metadata."
        ) from exc

    streams = information.get("streams") or []

    if not streams:
        raise VideoValidationError(
            "The downloaded file has no video stream."
        )

    stream = streams[0]

    container = information.get("format") or {}

    width = int(
        stream.get("width") or 0
    )

    height = int(
        stream.get("height") or 0
    )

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

    if width <= 0:
        raise VideoValidationError(
            "The video has an invalid width."
        )

    if height <= 0:
        raise VideoValidationError(
            "The video has an invalid height."
        )

    if duration <= 0:
        raise VideoValidationError(
            "The video has zero or unknown duration."
        )

    metadata = {
        "width": width,
        "height": height,
        "duration": max(
            1,
            math.ceil(duration),
        ),
        "codec": codec,
        "format": format_name,
    }

    log.info(
        "Video metadata | duration=%ds | "
        "width=%d | height=%d | codec=%s",
        metadata["duration"],
        width,
        height,
        codec,
    )

    return metadata


# ============================================================
# Actual frame decoding
# ============================================================

async def verify_video_frame(path):
    absolute_path = os.path.abspath(path)

    arguments = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        VIDEO_FORMATS,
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

    code, frame, stderr = await run_command(
        arguments,
        DECODE_TIMEOUT,
    )

    expected_bytes = 64 * 64 * 3

    if code != 0:
        log.warning(
            "FFmpeg frame decoding failed | code=%s",
            code,
        )

        raise VideoValidationError(
            "The downloaded video cannot be decoded."
        )

    if len(frame) < expected_bytes:
        raise VideoValidationError(
            "The video contains no decodable frame."
        )

    log.info(
        "Video frame decoding successful."
    )

    return True


# ============================================================
# Main video validation
# ============================================================

async def validate_video(path):
    if not shutil.which("ffmpeg"):
        raise VideoValidationError(
            "FFmpeg is missing from the server."
        )

    if not shutil.which("ffprobe"):
        raise VideoValidationError(
            "FFprobe is missing from the server."
        )

    size = await asyncio.to_thread(
        check_downloaded_file,
        path,
    )

    metadata = await probe_video(path)

    await verify_video_frame(path)

    metadata["size"] = size

    formats = set(
        metadata["format"].split(",")
    )

    metadata["supports_streaming"] = (
        metadata["codec"] == "h264"
        and "mp4" in formats
        and Path(path).suffix.lower() in {
            ".mp4",
            ".m4v",
        }
    )

    log.info(
        "VIDEO VALIDATION PASSED | "
        "size=%d bytes | "
        "duration=%ds | "
        "resolution=%dx%d | "
        "codec=%s | "
        "streaming=%s",
        size,
        metadata["duration"],
        metadata["width"],
        metadata["height"],
        metadata["codec"],
        metadata["supports_streaming"],
    )

    return metadata


# ============================================================
# Uploader integration
# ============================================================

VALIDATION_FUNCTION = '''
async def _diskwala_validate_video_v2(path):
    from fix_video import validate_video, VideoValidationError

    try:
        return await validate_video(path)

    except asyncio.CancelledError:
        raise

    except VideoValidationError as exc:
        log.warning(
            "Video validation failed: %s",
            str(exc),
        )

        raise JobError(
            "Video upload stopped.\\\\n\\\\n"
            + str(exc)
            + "\\\\n\\\\nPlease send a fresh video link."
        ) from exc

    except OSError as exc:
        log.error(
            "Video file operation failed: %s",
            type(exc).__name__,
        )

        raise JobError(
            "Could not access the downloaded video."
        ) from exc
'''


# ============================================================
# AST-based uploader modification
# ============================================================

class UploaderTransformer(ast.NodeTransformer):

    def __init__(self):
        self.inside_send_whole = False
        self.metadata_changes = 0
        self.streaming_changes = 0
        self.found_send_whole = False

    def visit_AsyncFunctionDef(self, node):
        if node.name != "_send_whole":
            return self.generic_visit(node)

        self.found_send_whole = True

        previous = self.inside_send_whole

        self.inside_send_whole = True

        node = self.generic_visit(node)

        self.inside_send_whole = previous

        return node

    def visit_Await(self, node):
        if not self.inside_send_whole:
            return self.generic_visit(node)

        call = node.value

        if not isinstance(call, ast.Call):
            return self.generic_visit(node)

        function_name = ast.unparse(
            call.func
        )

        if function_name != "asyncio.to_thread":
            return self.generic_visit(node)

        if len(call.args) < 2:
            return self.generic_visit(node)

        target = ast.unparse(
            call.args[0]
        )

        if target != "toolkits.video_meta":
            return self.generic_visit(node)

        replacement = ast.Await(
            value=ast.Call(
                func=ast.Name(
                    id="_diskwala_validate_video_v2",
                    ctx=ast.Load(),
                ),
                args=[
                    call.args[1]
                ],
                keywords=[],
            )
        )

        self.metadata_changes += 1

        return ast.copy_location(
            replacement,
            node,
        )

    def visit_Dict(self, node):
        node = self.generic_visit(node)

        if not self.inside_send_whole:
            return node

        for index, key in enumerate(node.keys):
            if not isinstance(key, ast.Constant):
                continue

            if key.value != "supports_streaming":
                continue

            replacement = ast.parse(
                'meta.get("supports_streaming", False)',
                mode="eval",
            ).body

            node.values[index] = replacement

            self.streaming_changes += 1

        return node


# ============================================================
# Safe file writing
# ============================================================

def write_atomic(path, content):
    temporary = path.with_name(
        path.name + ".tmp"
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


# ============================================================
# Install uploader modification
# ============================================================

def install_repair():
    print("=" * 60)
    print("DiskwalaV1 Video Repair V2")
    print("=" * 60)

    if not UPLOADER.is_file():
        raise FileNotFoundError(
            f"Missing uploader file: {UPLOADER}"
        )

    source = UPLOADER.read_text(
        encoding="utf-8"
    )

    if MARKER in source:
        print("Video validation already installed.")
        return

    print("Reading uploader.py...")

    tree = ast.parse(
        source,
        filename=str(UPLOADER),
    )

    transformer = UploaderTransformer()

    tree = transformer.visit(tree)

    if not transformer.found_send_whole:
        raise RuntimeError(
            "The uploader does not contain "
            "the expected _send_whole function."
        )

    if transformer.metadata_changes != 1:
        raise RuntimeError(
            "Could not identify the video metadata "
            "operation in uploader.py. "
            f"Found {transformer.metadata_changes} matches."
        )

    helper = ast.parse(
        VALIDATION_FUNCTION
    )

    tree.body.extend(
        helper.body
    )

    ast.fix_missing_locations(tree)

    updated = (
        MARKER
        + "\n\n"
        + ast.unparse(tree)
        + "\n"
    )

    compile(
        updated,
        str(UPLOADER),
        "exec",
    )

    if not BACKUP.exists():
        shutil.copy2(
            UPLOADER,
            BACKUP,
        )

        print(
            "Created backup: uploader.py.original"
        )

    write_atomic(
        UPLOADER,
        updated,
    )

    print(
        "Video metadata validation installed."
    )

    print(
        "Streaming settings updated:",
        transformer.streaming_changes,
    )

    print(
        "download.py preserved."
    )

    print(
        "resolver.py preserved."
    )

    print(
        "Existing upload pipeline preserved."
    )

    print("=" * 60)
    print("VIDEO REPAIR V2 INSTALLED SUCCESSFULLY")
    print("=" * 60)


# ============================================================
# Automatic self-test
# ============================================================

async def self_test():
    print("=" * 60)
    print("Running automatic video validation self-test")
    print("=" * 60)

    with tempfile.TemporaryDirectory() as directory:
        directory = Path(directory)

        valid_video = directory / "valid.mp4"

        empty_video = directory / "empty.mp4"

        fake_video = directory / "fake.mp4"

        print("Generating local test video...")

        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=320x240:r=25:d=2",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(valid_video),
            ],
            check=True,
            timeout=60,
        )

        metadata = await validate_video(
            str(valid_video)
        )

        if metadata["width"] != 320:
            raise RuntimeError(
                "Video width self-test failed."
            )

        if metadata["height"] != 240:
            raise RuntimeError(
                "Video height self-test failed."
            )

        if metadata["duration"] <= 0:
            raise RuntimeError(
                "Video duration self-test failed."
            )

        print("PASS: Valid video accepted.")

        empty_video.write_bytes(b"")

        try:
            await validate_video(
                str(empty_video)
            )

        except VideoValidationError:
            print("PASS: Empty video rejected.")

        else:
            raise RuntimeError(
                "Empty video was incorrectly accepted."
            )

        fake_video.write_text(
            "<html><body>Download failed</body></html>",
            encoding="utf-8",
        )

        try:
            await validate_video(
                str(fake_video)
            )

        except VideoValidationError:
            print("PASS: Fake HTML video rejected.")

        else:
            raise RuntimeError(
                "HTML video was incorrectly accepted."
            )

        fake_video.write_bytes(
            b'{"error":"Invalid download URL"}'
        )

        try:
            await validate_video(
                str(fake_video)
            )

        except VideoValidationError:
            print("PASS: Fake JSON video rejected.")

        else:
            raise RuntimeError(
                "JSON video was incorrectly accepted."
            )

    print("=" * 60)
    print("ALL VIDEO VALIDATION SELF-TESTS PASSED")
    print("=" * 60)


# ============================================================
# Main
# ============================================================

def main():
    logging.basicConfig(
        level=logging.INFO,
        format=(
            "%(asctime)s | "
            "%(levelname)s | "
            "%(name)s | "
            "%(message)s"
        ),
    )

    if not shutil.which("ffmpeg"):
        raise RuntimeError(
            "FFmpeg installation is missing."
        )

    if not shutil.which("ffprobe"):
        raise RuntimeError(
            "FFprobe installation is missing."
        )

    print("FFmpeg available.")
    print("FFprobe available.")

    asyncio.run(
        self_test()
    )

    install_repair()


if __name__ == "__main__":
    main()
