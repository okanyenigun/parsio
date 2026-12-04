"""Internal helpers for :mod:`parsio.core.html`."""

import hashlib
import mimetypes
import re
from bs4 import BeautifulSoup, Comment, Tag
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse
from .content import FetcherOptions, HTMLFetcher


# Tags that contribute no visible content and should be stripped before text extraction.
_NON_CONTENT_TAGS = [
    "script",
    "style",
    "noscript",
    "head",
    "meta",
    "link",
    "iframe",
    "object",
    "embed",
]

# URL schemes that are not navigable page links.
_SKIP_SCHEMES = {"javascript", "mailto", "tel", "data", "vbscript"}

# Image download defaults and limits.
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


def _parse(html: str) -> BeautifulSoup:
    """Return a BeautifulSoup tree, always using the pure-Python parser."""
    return BeautifulSoup(html, "html.parser")


def _load_html(
    html: Optional[str], url: Optional[str], fetcher_options: FetcherOptions
) -> Tuple[str, Optional[str]]:
    """Return ``(html, page_url)``, fetching *url* only when *html* is ``None``."""
    # Checked even when nothing is fetched, so a misspelt argument of the calling
    # use case is not silently swallowed by its **fetcher_options.
    unknown = sorted(set(fetcher_options) - FetcherOptions.__optional_keys__)
    if unknown:
        raise TypeError(f"Unexpected keyword argument(s): {', '.join(unknown)}")
    if html is not None:
        return html, url
    if url is None:
        raise ValueError("Either html or url must be given.")
    with HTMLFetcher(**fetcher_options) as fetcher:
        return fetcher.fetch_with_url(url)


def _require(**arguments: Any) -> None:
    """Reject arguments left out; they only have defaults because *html* does."""
    missing = [name for name, value in arguments.items() if value is None]
    if missing:
        raise TypeError(f"Missing required argument(s): {', '.join(missing)}")


def _guard_html(html: str) -> bool:
    """Return True when the input is a non-empty string worth parsing."""
    return isinstance(html, str) and bool(html.strip())


def _option_entry(option: Tag) -> Dict[str, str]:
    """Value and label of an ``<option>``, following browser defaults."""
    # Only direct text: with unclosed tags, later options are parsed as children.
    text = " ".join(
        "".join(
            node
            for node in option.find_all(string=True, recursive=False)
            if not isinstance(node, Comment)
        ).split()
    )
    return {
        "value": option.get("value", text),
        "label": option.get("label") or text,
    }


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
