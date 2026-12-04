from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional, Sequence, Union
from urllib.parse import urljoin, urlparse

import aiofiles
import aiohttp

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_CONCURRENCY: int = 8  # max simultaneous image downloads
_DEFAULT_TIMEOUT_S: int = 30  # seconds per image request
_DEFAULT_MAX_IMAGE_BYTES: int = 50 * 1024 * 1024  # 50 MB per image
_DEFAULT_USER_AGENT: str = (
    "Mozilla/5.0 (compatible; Parsio/1.0; +https://github.com/parsio)"
)
_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})

# Extensions we are willing to save; anything else is skipped.
_ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif"}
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
# Helpers
# ---------------------------------------------------------------------------


def _safe_filename(url: str, content_type: Optional[str] = None) -> str:
    """
    Derive a safe, unique filename from an image URL.

    Uses a short URL-hash prefix to prevent collisions when different URLs
    produce the same base filename (e.g. 'image.jpg' from multiple domains).
    """
    parsed = urlparse(url)
    path_part = parsed.path.rstrip("/")
    stem = Path(path_part).stem if path_part else ""
    suffix = Path(path_part).suffix.lower()

    # If suffix is missing or not in the allowed set, try to derive it from
    # the Content-Type header.
    if suffix not in _ALLOWED_EXTENSIONS:
        if content_type:
            guessed = mimetypes.guess_extension(content_type.split(";")[0].strip())
            suffix = guessed or ".bin"
        else:
            suffix = ".bin"

    # Sanitise: keep only safe filesystem characters.
    clean_stem = re.sub(r"[^\w\-]", "_", stem)[:60] or "image"
    short_hash = hashlib.sha1(url.encode()).hexdigest()[:8]
    return f"{clean_stem}_{short_hash}{suffix}"


def _resolve_url(src: str, base_url: Optional[str] = None) -> Optional[str]:
    """Return *src*, resolved against *base_url* if given, when the result is an
    absolute HTTP/HTTPS URL, else None."""
    if not src or not src.strip() or src.startswith("data:"):
        return None
    try:
        if base_url:
            src = urljoin(base_url, src)
        scheme = urlparse(src).scheme.lower()
        return src if scheme in _ALLOWED_SCHEMES else None
    except Exception:
        return None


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

        except asyncio.TimeoutError:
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
    urls: Union[str, Sequence[str]],
    output_folder: Union[str, Path],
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
