import asyncio
import sys
import time

import aiohttp

from config import (
    APP_NAME,
    MAX_CONCURRENT_DOWNLOADS,
    MAX_CONCURRENT_UPLOADS,
    CONNECT_TIMEOUT,
    READ_TIMEOUT,
    DOWNLOAD_HEADERS,
    UPLOAD_ENABLED,
    show_config
)

from downloader import (
    download_file,
    validate_url,
    format_size,
    format_time
)

from uploader import upload_file


# ==========================================
# PROCESS SINGLE LINK
# ==========================================

async def process_link(
    index,
    url,
    download_session,
    upload_session,
    download_semaphore,
    upload_semaphore
):
    file_info = None

    try:
        print(
            f"\nProcessing link {index}...",
            flush=True
        )

        if not validate_url(url):
            raise ValueError(
                "Invalid HTTP or HTTPS URL."
            )

        # Download stage

        async with download_semaphore:
            file_info = await download_file(
                download_session,
                url
            )

        # Upload stage

        async with upload_semaphore:
            result = await upload_file(
                upload_session,
                file_info
            )

        result["index"] = index

        if result["status"] == "uploaded":
            print(
                f"Link {index}: Upload successful.",
                flush=True
            )

            if result.get("share_url"):
                print(
                    f"Share URL: "
                    f"{result['share_url']}",
                    flush=True
                )

        else:
            print(
                f"Link {index}: Saved locally.\n"
                f"Location: {result['filepath']}",
                flush=True
            )

        return result

    except Exception as error:
        print(
            f"Link {index}: {error}",
            flush=True
        )

        return {
            "index": index,
            "status": "failed",
            "error": str(error),
            "filepath": (
                str(file_info["filepath"])
                if file_info
                else None
            ),
            "size": (
                file_info["size"]
                if file_info
                else 0
            )
        }


# ==========================================
# PROCESS MULTIPLE LINKS
# ==========================================

async def process_links(urls):
    download_semaphore = asyncio.Semaphore(
        MAX_CONCURRENT_DOWNLOADS
    )

    upload_semaphore = asyncio.Semaphore(
        MAX_CONCURRENT_UPLOADS
    )

    timeout = aiohttp.ClientTimeout(
        total=None,
        connect=CONNECT_TIMEOUT,
        sock_connect=CONNECT_TIMEOUT,
        sock_read=READ_TIMEOUT
    )

    download_connector = aiohttp.TCPConnector(
        limit=MAX_CONCURRENT_DOWNLOADS,
        limit_per_host=MAX_CONCURRENT_DOWNLOADS,
        ttl_dns_cache=300
    )

    upload_connector = aiohttp.TCPConnector(
        limit=MAX_CONCURRENT_UPLOADS,
        limit_per_host=MAX_CONCURRENT_UPLOADS,
        ttl_dns_cache=300
    )

    async with aiohttp.ClientSession(
        connector=download_connector,
        timeout=timeout,
        headers=DOWNLOAD_HEADERS,
        auto_decompress=False,
        cookie_jar=aiohttp.DummyCookieJar()
    ) as download_session:

        async with aiohttp.ClientSession(
            connector=upload_connector,
            timeout=timeout,
            cookie_jar=aiohttp.DummyCookieJar()
        ) as upload_session:

            results = []

            # Limit queued transfers to avoid
            # accumulating too many local files.

            batch_size = (
                MAX_CONCURRENT_DOWNLOADS
                + MAX_CONCURRENT_UPLOADS
            )

            for start in range(
                0,
                len(urls),
                batch_size
            ):
                batch = urls[
                    start:start + batch_size
                ]

                tasks = [
                    process_link(
                        start + offset + 1,
                        url,
                        download_session,
                        upload_session,
                        download_semaphore,
                        upload_semaphore
                    )
                    for offset, url in enumerate(batch)
                ]

                batch_results = await asyncio.gather(
                    *tasks
                )

                results.extend(batch_results)

            return results


# ==========================================
# TRANSFER SUMMARY
# ==========================================

def show_summary(results, elapsed):
    uploaded = 0
    saved = 0
    failed = 0

    total_size = 0

    successful_uploads = []
    local_files = []
    errors = []

    for result in results:
        status = result["status"]

        total_size += result.get(
            "size",
            0
        )

        if status == "uploaded":
            uploaded += 1

            successful_uploads.append(
                result
            )

        elif status == "saved_locally":
            saved += 1

            local_files.append(
                result
            )

        else:
            failed += 1

            errors.append(result)

    print("\n" + "=" * 50)

    print("TRANSFER SUMMARY")

    print("=" * 50)

    print(f"Total links: {len(results)}")
    print(f"Uploaded: {uploaded}")
    print(f"Saved locally: {saved}")
    print(f"Failed: {failed}")

    print(
        f"Total downloaded: "
        f"{format_size(total_size)}"
    )

    print(
        f"Time taken: "
        f"{format_time(elapsed)}"
    )

    if successful_uploads:
        print("\nUPLOADED FILES")

        for result in successful_uploads:
            print(
                f"\nLink {result['index']}: "
                f"{result['filename']}"
            )

            if result.get("share_url"):
                print(
                    result["share_url"]
                )

    if local_files:
        print("\nLOCAL FILES")

        for result in local_files:
            print(
                f"\nLink {result['index']}: "
                f"{result['filepath']}"
            )

    if errors:
        print("\nFAILED TRANSFERS")

        for result in errors:
            print(
                f"\nLink {result['index']}: "
                f"{result['error']}"
            )

            if result.get("filepath"):
                print(
                    "Downloaded file retained: "
                    f"{result['filepath']}"
                )

    if not UPLOAD_ENABLED:
        print(
            "\nUpload endpoint not configured."
        )

        print(
            "Files have been saved locally."
        )

    print("\n" + "=" * 50)


# ==========================================
# GET INPUT LINKS
# ==========================================

def get_links():
    # Command line arguments

    if len(sys.argv) > 1:
        urls = [
            value.strip()
            for value in sys.argv[1:]
            if value.strip()
        ]

    else:
        print(
            "\nEnter direct download URLs."
        )

        print(
            "One URL per line."
        )

        print(
            "Press Enter on an empty line to start.\n"
        )

        urls = []

        while True:
            try:
                value = input().strip()

            except EOFError:
                break

            if not value:
                break

            urls.append(value)

    # Remove duplicate URLs while preserving order

    return list(
        dict.fromkeys(urls)
    )


# ==========================================
# MAIN APPLICATION
# ==========================================

async def main():
    print(
        f"\nStarting {APP_NAME}\n"
    )

    show_config()

    urls = get_links()

    if not urls:
        print(
            "No download links provided."
        )

        return 1

    print(
        f"\nTotal unique links: {len(urls)}"
    )

    started = time.monotonic()

    results = await process_links(urls)

    elapsed = time.monotonic() - started

    show_summary(
        results,
        elapsed
    )

    if any(
        result["status"] == "failed"
        for result in results
    ):
        return 1

    return 0


# ==========================================
# START APPLICATION
# ==========================================

if __name__ == "__main__":
    try:
        exit_code = asyncio.run(main())

        sys.exit(exit_code)

    except KeyboardInterrupt:
        print(
            "\nApplication stopped by user."
        )

        sys.exit(130)

    except Exception as error:
        print(
            f"\nApplication error: {error}"
        )

        sys.exit(1)
