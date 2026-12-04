from __future__ import annotations

import asyncio
import aiofiles
import aiohttp
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional, Sequence
from .helpers import (
    _DEFAULT_CONCURRENCY,
    _DEFAULT_MAX_IMAGE_BYTES,
    _DEFAULT_TIMEOUT_S,
    _DEFAULT_USER_AGENT,
    _resolve_url,
    _safe_filename,
)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class ImageDownloadResult:
    url: str
    success: bool
    saved_path: Optional[Path] = None
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Core async download logic
# ---------------------------------------------------------------------------


async def _download_image(
    session: aiohttp.ClientSession,
    image_url: str,
    output_folder: Path,
    semaphore: asyncio.Semaphore,
    timeout_s: int,
    max_bytes: int,
) -> ImageDownloadResult:
    """Download a single image and write it to *output_folder*."""
    async with semaphore:
        try:
            async with session.get(
                image_url,
                timeout=aiohttp.ClientTimeout(total=timeout_s),
                allow_redirects=True,
            ) as response:
                if response.status != 200:
                    return ImageDownloadResult(
                        url=image_url,
                        success=False,
                        error=f"HTTP {response.status}",
                    )

                content_type = response.headers.get("Content-Type", "")

                # Enforce image content-type guard.
                if content_type and not content_type.startswith("image/"):
                    return ImageDownloadResult(
                        url=image_url,
                        success=False,
                        error=f"Unexpected Content-Type: {content_type!r}",
                    )

                # Enforce size cap before reading.
                content_length = response.headers.get("Content-Length")
                if content_length and int(content_length) > max_bytes:
                    return ImageDownloadResult(
                        url=image_url,
                        success=False,
                        error=f"Content-Length {content_length} exceeds limit of {max_bytes} bytes",
                    )

                # Stream-read with runtime size enforcement.
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.content.iter_chunked(65_536):
                    total += len(chunk)
                    if total > max_bytes:
                        return ImageDownloadResult(
                            url=image_url,
                            success=False,
                            error=f"Response body exceeded limit of {max_bytes} bytes",
                        )
                    chunks.append(chunk)

                raw = b"".join(chunks)
                if not raw:
                    return ImageDownloadResult(
                        url=image_url,
                        success=False,
                        error="Empty response body",
                    )

                filename = _safe_filename(image_url, content_type)
                dest = output_folder / filename

                # Avoid re-downloading an already-saved file.
                if dest.exists():
                    return ImageDownloadResult(
                        url=image_url,
                        success=True,
                        saved_path=dest,
                    )

                async with aiofiles.open(dest, "wb") as fh:
                    await fh.write(raw)

                return ImageDownloadResult(
                    url=image_url,
                    success=True,
                    saved_path=dest,
                )

        except TimeoutError:
            return ImageDownloadResult(
                url=image_url,
                success=False,
                error=f"Timed out after {timeout_s}s",
            )
        except aiohttp.ClientError as exc:
            return ImageDownloadResult(
                url=image_url,
                success=False,
                error=f"Network error: {exc}",
            )
        except OSError as exc:
            return ImageDownloadResult(
                url=image_url,
                success=False,
                error=f"File system error: {exc}",
            )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def download_images(
    urls: str | Sequence[str],
    output_folder: str | Path,
    *,
    concurrency: int = _DEFAULT_CONCURRENCY,
    timeout_s: int = _DEFAULT_TIMEOUT_S,
    max_image_bytes: int = _DEFAULT_MAX_IMAGE_BYTES,
    user_agent: str = _DEFAULT_USER_AGENT,
    base_url: Optional[str] = None,
) -> list[ImageDownloadResult]:
    """
    Download a list of image URLs to *output_folder* concurrently.

    :param urls: A single image URL or a sequence of image URLs.
    :param output_folder: Directory where images will be saved. Created if absent.
    :param concurrency: Maximum number of simultaneous downloads.
    :param timeout_s: Per-image request timeout in seconds.
    :param max_image_bytes: Hard cap on individual image size (default 50 MB).
    :param user_agent: User-Agent header used for requests.
    :param base_url: URL of the page the images come from, used to resolve
        relative URLs.
    :return: A list of :class:`ImageDownloadResult`, one per input URL and in the
        same order.  ``url`` is the input as given.  Inputs that are not HTTP(S)
        URLs, such as ``data:`` URLs or relative URLs without *base_url*, are not
        downloaded and have ``success=False``.
    """
    if isinstance(urls, str):
        urls = [urls]

    targets = [(url, _resolve_url(url, base_url)) for url in urls]
    results = [
        ImageDownloadResult(
            url=url, success=False, error="skipped: not an absolute http(s) URL"
        )
        for url, _ in targets
    ]
    pending = [(index, target) for index, (_, target) in enumerate(targets) if target]
    if not pending:
        return results

    folder = Path(output_folder)
    folder.mkdir(parents=True, exist_ok=True)

    semaphore = asyncio.Semaphore(concurrency)
    connector = aiohttp.TCPConnector(limit=concurrency, ssl=True)
    session_headers = {
        "User-Agent": user_agent,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }

    async with aiohttp.ClientSession(
        connector=connector, headers=session_headers
    ) as session:
        tasks = [
            _download_image(
                session, target, folder, semaphore, timeout_s, max_image_bytes
            )
            for _, target in pending
        ]
        downloaded = await asyncio.gather(*tasks)

    for (index, _), result in zip(pending, downloaded):
        results[index] = replace(result, url=targets[index][0])
    return results
