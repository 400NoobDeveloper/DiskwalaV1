"""
DiskwalaV1 - V18 Download Control Detection

Dynamic, conservative download control detection.
Designed for asynchronous Playwright.
"""

import asyncio
import logging
import re
import time

from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError


log = logging.getLogger("diskwala-resolver")


CONTROL_SELECTOR = """
button,
a[href],
[role="button"],
[role="link"],
input[type="button"],
input[type="submit"],
[onclick],
[tabindex="0"],
[aria-label],
[title],
[data-testid],
[download]
"""


CONTROL_INSPECT_JS = r"""
(element) => {
    const normalize = value => {
        return String(value || "")
            .replace(/\s+/g, " ")
            .trim()
            .toLowerCase();
    };

    const style = window.getComputedStyle(element);
    const rect = element.getBoundingClientRect();

    const visible =
        rect.width > 0 &&
        rect.height > 0 &&
        style.display !== "none" &&
        style.visibility !== "hidden" &&
        Number(style.opacity) !== 0;

    const disabled =
        element.matches(":disabled") ||
        element.hasAttribute("disabled") ||
        element.getAttribute("aria-disabled") === "true" ||
        element.closest("[inert]") !== null ||
        style.pointerEvents === "none";

    const text = normalize(
        element.innerText ||
        element.value ||
        ""
    );

    const aria = normalize(
        element.getAttribute("aria-label")
    );

    const title = normalize(
        element.getAttribute("title")
    );

    const testId = normalize(
        element.getAttribute("data-testid")
    );

    const tag = element.tagName.toLowerCase();

    const role = normalize(
        element.getAttribute("role")
    );

    const href = element.href || "";

    const interactive =
        tag === "button" ||
        tag === "input" ||
        (tag === "a" && !!href) ||
        role === "button" ||
        role === "link" ||
        typeof element.onclick === "function" ||
        (
            element.tabIndex === 0 &&
            style.cursor === "pointer"
        );

    const nestedControls = element.querySelectorAll(
        'button, a[href], [role="button"], input[type="submit"]'
    ).length;

    const nestedLabels = Array.from(
        element.querySelectorAll("span, strong, b, small")
    )
        .slice(0, 12)
        .map(node => normalize(node.innerText))
        .filter(value => value && value.length <= 80);

    return {
        tag,
        role,
        text: text.slice(0, 250),
        aria: aria.slice(0, 120),
        title: title.slice(0, 120),
        testId: testId.slice(0, 120),
        href,
        visible,
        disabled,
        interactive,
        nestedControls,
        nestedLabels,
        hasDownload: element.hasAttribute("download")
    };
}
"""


BLOCKED_LABEL = re.compile(
    r"\b("
    r"app|application|apk|install|android|ios|"
    r"play\s*store|google\s*play|app\s*store|"
    r"advertisement|sponsored|premium|upgrade|"
    r"subscribe|login|sign\s*in|register|"
    r"extension|software"
    r")\b",
    re.IGNORECASE,
)


DOWNLOAD_LABEL = re.compile(
    r"^(?:"
    r"download|"
    r"download file|"
    r"download this file|"
    r"download the file|"
    r"download now|"
    r"download original|"
    r"download original file|"
    r"free download|"
    r"direct download|"
    r"get file|"
    r"save file|"
    r"click here to download|"
    r"click here to download file|"
    r"click here to download this file|"
    r"click to download|"
    r"click to download file|"
    r"click to download this file"
    r")$",
    re.IGNORECASE,
)


SIZE_PATTERN = re.compile(
    r"\(?\s*\d+(?:\.\d+)?\s*"
    r"(?:bytes?|kb|mb|gb|tb|kib|mib|gib|tib)"
    r"\s*\)?",
    re.IGNORECASE,
)


def normalize_label(value):
    value = str(value or "").lower()

    value = SIZE_PATTERN.sub(" ", value)

    value = re.sub(
        r"[^a-z0-9\s]",
        " ",
        value,
    )

    return " ".join(value.split())


def permitted_destination(href, share_url):
    if not href:
        return True

    try:
        parsed = urlsplit(href)
        original = urlsplit(share_url)

        if parsed.scheme not in ("http", "https"):
            return False

        if parsed.username or parsed.password:
            return False

        host = (parsed.hostname or "").lower()
        source = (original.hostname or "").lower()

        if not host or not source:
            return False

        return host == source

    except (TypeError, ValueError):
        return False


def classify_control(info, share_url):
    if not info.get("visible"):
        return 0, "hidden"

    if info.get("disabled"):
        return 0, "disabled"

    if not info.get("interactive"):
        return 0, "not_interactive"

    if info.get("nestedControls", 0):
        return 0, "parent_container"

    labels = [
        info.get("text", ""),
        info.get("aria", ""),
        info.get("title", ""),
        info.get("testId", ""),
        *info.get("nestedLabels", []),
    ]

    labels = [
        normalize_label(label)
        for label in labels
        if label
    ]

    combined = " ".join(labels)

    if BLOCKED_LABEL.search(combined):
        return 0, "application_or_promotion"

    if not permitted_destination(
        info.get("href", ""),
        share_url,
    ):
        return 0, "external_destination"

    text = normalize_label(info.get("text"))

    if len(text) > 100:
        return 0, "oversized_label"

    if text and not DOWNLOAD_LABEL.fullmatch(text):
        return 0, "unknown_visible_label"

    if not any(
        DOWNLOAD_LABEL.fullmatch(label)
        for label in labels
    ):
        return 0, "unknown_label"

    score = 50

    if info.get("tag") == "button":
        score += 30

    if info.get("role") == "button":
        score += 20

    if info.get("hasDownload"):
        score += 25

    if "file" in text:
        score += 15

    if text == "download":
        score += 10

    return score, "accepted"


async def find_download_control(page, share_url):
    locator = page.locator(CONTROL_SELECTOR)

    try:
        count = min(await locator.count(), 150)

    except PlaywrightError:
        return None

    matches = []
    rejected = 0
    disabled = 0
    download_like = 0

    for index in range(count):
        element = locator.nth(index)

        try:
            info = await element.evaluate(
                CONTROL_INSPECT_JS,
                timeout=1200,
            )

        except PlaywrightError:
            continue

        raw_labels = " ".join([
            info.get("text", ""),
            info.get("aria", ""),
            info.get("title", ""),
            info.get("testId", ""),
            *info.get("nestedLabels", []),
        ]).lower()

        if not any(
            word in raw_labels
            for word in (
                "download",
                "get file",
                "save file",
            )
        ):
            continue

        download_like += 1

        score, reason = classify_control(
            info,
            share_url,
        )

        if reason == "disabled":
            disabled += 1

        elif score == 0:
            rejected += 1

        log.info(
            "V18 CONTROL | tag=%s "
            "interactive=%s status=%s "
            "reason=%s score=%d",
            info.get("tag"),
            info.get("interactive"),
            "accepted" if score else "rejected",
            reason,
            score,
        )

        if score > 0:
            matches.append(
                (score, element)
            )

    log.info(
        "V18 MATCH SUMMARY | "
        "scanned=%d download_like=%d "
        "accepted=%d disabled=%d rejected=%d",
        count,
        download_like,
        len(matches),
        disabled,
        rejected,
    )

    if not matches:
        return None

    matches.sort(
        key=lambda item: item[0],
        reverse=True,
    )

    return matches[0][1]


async def click_download_control(
    page,
    share_url,
    timeout=30,
    has_result=None,
):
    deadline = time.monotonic() + timeout
    scans = 0

    while time.monotonic() < deadline:
        if page.is_closed():
            return False

        if has_result and has_result():
            return False

        scans += 1

        try:
            remaining = deadline - time.monotonic()

            if remaining <= 0:
                break

            control = await asyncio.wait_for(
                find_download_control(
                    page,
                    share_url,
                ),
                timeout=remaining,
            )

            if control is None:
                await asyncio.sleep(1)
                continue

            if has_result and has_result():
                return False

            if not await control.is_visible():
                await asyncio.sleep(0.5)
                continue

            if not await control.is_enabled():
                await asyncio.sleep(0.5)
                continue

            # Validate again after possible DOM updates.
            info = await control.evaluate(
                CONTROL_INSPECT_JS,
                timeout=1500,
            )

            score, reason = classify_control(
                info,
                share_url,
            )

            if score <= 0:
                log.info(
                    "V18 REVALIDATION REJECTED | reason=%s",
                    reason,
                )
                await asyncio.sleep(0.5)
                continue

            log.info(
                "V18 DOWNLOAD CONTROL FOUND | "
                "tag=%s score=%d",
                info.get("tag"),
                score,
            )

            await control.click(
                timeout=3000,
            )

            log.info(
                "V18 DOWNLOAD CLICK SUCCESS | scans=%d",
                scans,
            )

            return True

        except asyncio.CancelledError:
            raise

        except asyncio.TimeoutError:
            break

        except PlaywrightError as exc:
            log.warning(
                "V18 CLICK ERROR | type=%s",
                type(exc).__name__,
            )

            await asyncio.sleep(0.75)

    log.warning(
        "V18 NO VERIFIED DOWNLOAD CONTROL | scans=%d",
        scans,
    )

    return False
