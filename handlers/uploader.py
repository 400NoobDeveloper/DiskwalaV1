import json
import mimetypes
import time

from pathlib import Path

import aiohttp

from config import (
    DISKWALA_API_URL,
    DISKWALA_API_KEY,
    UPLOAD_ENABLED,
    UPLOAD_FIELD,
    AUTH_HEADER,
    AUTH_PREFIX,
    USER_AGENT,
    AUTO_DELETE
)

from downloader import format_size


# ==========================================
# CUSTOM UPLOAD ERROR
# ==========================================

class UploadError(Exception):
    pass


# ==========================================
# MIME TYPE DETECTION
# ==========================================

def detect_mime_type(filename, fallback=None):
    mime_type, _ = mimetypes.guess_type(
        filename
    )

    if mime_type:
        return mime_type

    if fallback and "/" in fallback:
        return fallback

    return "application/octet-stream"


# ==========================================
# BUILD REQUEST HEADERS
# ==========================================

def get_upload_headers():
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json"
    }

    if DISKWALA_API_KEY:
        if AUTH_PREFIX:
            headers[AUTH_HEADER] = (
                f"{AUTH_PREFIX} "
                f"{DISKWALA_API_KEY}"
            )
        else:
            headers[AUTH_HEADER] = (
                DISKWALA_API_KEY
            )

    return headers


# ==========================================
# EXTRACT SHARE URL
# ==========================================

def extract_share_url(data):
    if not isinstance(data, dict):
        return None

    possible_keys = (
        "share_url",
        "shareUrl",
        "sharing_url",
        "share_link",
        "shareLink",
        "download_url",
        "file_url",
        "url",
        "link"
    )

    for key in possible_keys:
        value = data.get(key)

        if (
            isinstance(value, str)
            and value.startswith(
                ("https://", "http://")
            )
        ):
            return value

    for key in (
        "data",
        "result",
        "file"
    ):
        nested = data.get(key)

        if isinstance(nested, dict):
            result = extract_share_url(nested)

            if result:
                return result

    return None


# ==========================================
# VALIDATE UPLOAD RESPONSE
# ==========================================

def validate_response(data):
    if not isinstance(data, dict):
        raise UploadError(
            "Unexpected upload response format."
        )

    if data.get("success") is False:
        raise UploadError(
            "Upload rejected by destination."
        )

    status = str(
        data.get("status", "")
    ).lower()

    if status in (
        "error",
        "failed",
        "failure",
        "false"
    ):
        raise UploadError(
            "Destination reported upload failure."
        )

    if data.get("error"):
        raise UploadError(
            "Destination returned an error."
        )

    share_url = extract_share_url(data)

    confirmed = (
        data.get("success") is True
        or data.get("status") is True
        or status in (
            "success",
            "completed",
            "uploaded",
            "ok"
        )
        or bool(share_url)
    )

    if not confirmed:
        raise UploadError(
            "Upload response could not be verified. "
            "Local file has been retained."
        )

    return share_url


# ==========================================
# UPLOAD FILE
# ==========================================

async def upload_file(session, file_info):
    filepath = Path(file_info["filepath"])

    filename = file_info["filename"]

    file_size = file_info["size"]

    if not filepath.is_file():
        raise UploadError(
            "Downloaded file does not exist."
        )

    # No upload endpoint configured.
    # Keep the file instead of failing.

    if not UPLOAD_ENABLED:
        return {
            "status": "saved_locally",
            "filename": filename,
            "filepath": str(filepath),
            "size": file_size,
            "share_url": None
        }

    if not UPLOAD_FIELD:
        raise UploadError(
            "Upload field is not configured."
        )

    mime_type = detect_mime_type(
        filename,
        file_info.get("mime_type")
    )

    headers = get_upload_headers()

    started = time.monotonic()

    print(
        f"[UPLOAD STARTED] {filename}\n"
        f"Size: {format_size(file_size)}\n"
        f"Type: {mime_type}",
        flush=True
    )

    try:
        with filepath.open("rb") as file:
            form = aiohttp.FormData()

            form.add_field(
                UPLOAD_FIELD,
                file,
                filename=filename,
                content_type=mime_type
            )

            async with session.post(
                DISKWALA_API_URL,
                headers=headers,
                data=form,
                allow_redirects=False
            ) as response:

                if response.status in (401, 403):
                    raise UploadError(
                        "Upload authentication failed. "
                        "Check the website API key "
                        "and authentication format."
                    )

                if response.status == 404:
                    raise UploadError(
                        "Upload endpoint not found."
                    )

                if response.status == 413:
                    raise UploadError(
                        "Destination rejected the "
                        "file because it is too large."
                    )

                if response.status == 429:
                    raise UploadError(
                        "Destination rate limit reached. "
                        "Try again later."
                    )

                if not 200 <= response.status < 300:
                    raise UploadError(
                        f"Upload failed: "
                        f"HTTP {response.status}"
                    )

                response_body = bytearray()

                async for chunk in (
                    response.content.iter_chunked(
                        65536
                    )
                ):
                    response_body.extend(chunk)

                    if len(response_body) > 1024 * 1024:
                        raise UploadError(
                            "Upload response is too large."
                        )

                try:
                    data = json.loads(
                        response_body
                    )

                except (
                    ValueError,
                    UnicodeDecodeError
                ) as error:
                    raise UploadError(
                        "Expected a JSON upload response. "
                        "Check the upload endpoint."
                    ) from error

                share_url = validate_response(
                    data
                )

        elapsed = max(
            time.monotonic() - started,
            0.001
        )

        speed = file_size / elapsed

        print(
            f"[UPLOAD COMPLETED] {filename}\n"
            f"Average speed: "
            f"{format_size(speed)}/s",
            flush=True
        )

        retained_path = str(filepath)

        # Only delete after confirmed upload
        # and receipt of a destination URL.

        if AUTO_DELETE and share_url:
            try:
                filepath.unlink(
                    missing_ok=True
                )

                retained_path = None

            except OSError:
                print(
                    "Warning: Could not remove "
                    "the local file."
                )

        return {
            "status": "uploaded",
            "filename": filename,
            "filepath": retained_path,
            "size": file_size,
            "share_url": share_url
        }

    except UploadError:
        raise

    except aiohttp.ClientError as error:
        raise UploadError(
            f"Upload connection failed: "
            f"{type(error).__name__}"
        ) from error

    except TimeoutError as error:
        raise UploadError(
            "Upload timed out."
        ) from error

    except OSError as error:
        raise UploadError(
            f"File access error: {error}"
        ) from error
