"""
Extraction helpers for static HTML.

Every public function takes either *html* or a *url* keyword argument; at least
one is required.  With only *url*, the page is fetched with an
:class:`~parsio.core.html.content.HTMLFetcher`, whose
:class:`~parsio.core.html.content.FetchError` exceptions propagate.  Its
constructor arguments can be passed as extra keyword arguments::

    extract_links(url="https://example.com", timeout=(5, 20), max_retries=1)

When *html* is given nothing is fetched.
"""

import re
from urllib.parse import urljoin, urlparse
from typing import Any, Dict, List, Optional, Unpack
from .content import FetcherOptions
from .helpers import (
    _NON_CONTENT_TAGS,
    _SKIP_SCHEMES,
    _guard_html,
    _load_html,
    _option_entry,
    _parse,
    _require,
)


def extract_text_content(
    html: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> str:
    """
    Extract all human-readable text content from the given HTML.

    Removes scripts, styles, and non-visible elements, returning a clean text body.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :return: Cleaned plain text.
    """
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return ""

    soup = _parse(html)

    for tag in soup(_NON_CONTENT_TAGS):
        tag.decompose()

    text = soup.get_text(separator=" ", strip=True)
    # Collapse runs of whitespace / newlines left by removed tags.
    return re.sub(r"\s+", " ", text).strip()


def extract_links_in_scope(
    html: Optional[str] = None,
    container_selector: Optional[str] = None,
    base_url: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[str]:
    """
    Extract hyperlink URLs only from within elements matching a CSS selector.

    Useful for scoping link extraction to a specific section of a page
    (e.g., a nav bar, a product grid, a sidebar).

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :param container_selector: CSS selector identifying the container(s) to search within.
    :param base_url: Base URL for resolving relative links. Defaults to *url*
        (after any redirects when it is fetched).
    :return: Deduplicated list of URLs found inside the matched containers.
    """
    _require(container_selector=container_selector)
    html, page_url = _load_html(html, url, fetcher_options)
    if base_url is None:
        base_url = page_url
    if not _guard_html(html):
        return []
    if not container_selector or not container_selector.strip():
        return []

    soup = _parse(html)

    try:
        containers = soup.select(container_selector)
    except Exception:
        return []

    seen: set = set()
    links: List[str] = []

    for container in containers:
        for tag in container.find_all("a", href=True):
            href = tag["href"].strip()
            if not href or href.startswith("#"):
                continue
            scheme = href.split(":")[0].lower()
            if scheme in _SKIP_SCHEMES:
                continue
            if base_url:
                try:
                    href = urljoin(base_url, href)
                except Exception:
                    continue
                if urlparse(href).scheme.lower() not in ("http", "https"):
                    continue
            if href not in seen:
                seen.add(href)
                links.append(href)

    return links


def extract_links(
    html: Optional[str] = None,
    base_url: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[str]:
    """
    Extract all hyperlink URLs from the HTML.

    Optionally resolves relative URLs using a base URL.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :param base_url: Base URL for resolving relative links. Defaults to *url*
        (after any redirects when it is fetched).
    :return: List of absolute or raw URLs.
    """
    html, page_url = _load_html(html, url, fetcher_options)
    if base_url is None:
        base_url = page_url
    if not _guard_html(html):
        return []

    soup = _parse(html)
    seen: set = set()
    links: List[str] = []

    for tag in soup.find_all("a", href=True):
        href = tag["href"].strip()

        if not href:
            continue

        # Drop fragment-only anchors and non-navigable schemes.
        if href.startswith("#"):
            continue
        scheme = href.split(":")[0].lower()
        if scheme in _SKIP_SCHEMES:
            continue

        if base_url:
            try:
                href = urljoin(base_url, href)
            except Exception:
                continue

            # After resolution, only keep http / https to avoid leaking
            # unexpected schemes that could exist in the document.
            parsed_scheme = urlparse(href).scheme.lower()
            if parsed_scheme not in ("http", "https"):
                continue

        if href not in seen:
            seen.add(href)
            links.append(href)

    return links


def extract_images(
    html: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[Dict[str, Optional[str]]]:
    """
    Extract all image sources and metadata from the HTML.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :return: List of dictionaries containing image attributes (e.g., src, alt).
    """
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return []

    soup = _parse(html)
    images: List[Dict[str, Optional[str]]] = []

    for tag in soup.find_all("img"):
        # Prefer src; fall back to lazy-load attributes common in production sites.
        src = (
            tag.get("src", "").strip()
            or tag.get("data-src", "").strip()
            or tag.get("data-lazy-src", "").strip()
            or None
        )
        images.append(
            {
                "src": src,
                "alt": tag.get("alt", "").strip() or None,
                "title": tag.get("title", "").strip() or None,
                "width": tag.get("width") or None,
                "height": tag.get("height") or None,
            }
        )

    return images


def extract_table_data(
    html: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[List[List[str]]]:
    """
    Extract all tables from the HTML.

    Each table is represented as a list of rows, and each row is a list of cell values.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :return: List of tables.
    """
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return []

    soup = _parse(html)
    tables: List[List[List[str]]] = []

    for table in soup.find_all("table"):
        rows: List[List[str]] = []
        for row in table.find_all("tr"):
            cells = [
                cell.get_text(separator=" ", strip=True)
                for cell in row.find_all(["td", "th"])
            ]
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)

    return tables


def extract_table_as_records(
    html: Optional[str] = None,
    selector: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[Dict[str, Any]]:
    """
    Extract a single HTML table as a list of records (dicts).

    The first non-empty row is treated as the header row and its cell values
    become the dictionary keys. If duplicate header names exist they are
    suffixed with their column index to avoid key collisions.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :param selector: Optional CSS selector to target a specific table.
        When omitted, the first table found in the document is used.
    :return: List of row dicts, or an empty list when no table is found.
    """
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return []

    soup = _parse(html)

    if selector:
        try:
            table = soup.select_one(selector)
        except Exception:
            return []
    else:
        table = soup.find("table")

    if not table:
        return []

    all_rows: List[List[str]] = []
    for row in table.find_all("tr"):
        cells = [
            cell.get_text(separator=" ", strip=True)
            for cell in row.find_all(["td", "th"])
        ]
        if cells:
            all_rows.append(cells)

    if len(all_rows) < 2:
        return []

    # Build unique header keys.
    raw_headers = all_rows[0]
    headers: List[str] = []
    seen_headers: Dict[str, int] = {}
    for i, h in enumerate(raw_headers):
        key = h or f"col_{i}"
        if key in seen_headers:
            seen_headers[key] += 1
            key = f"{key}_{seen_headers[key]}"
        else:
            seen_headers[key] = 0
        headers.append(key)

    records: List[Dict[str, Any]] = []
    for row in all_rows[1:]:
        # Pad short rows; truncate long rows to match header length.
        padded = (row + [""] * len(headers))[: len(headers)]
        records.append(dict(zip(headers, padded)))

    return records


def extract_elements_by_selector(
    html: Optional[str] = None,
    selector: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[str]:
    """
    Extract text or HTML content of elements matching a CSS selector.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :param selector: CSS selector string.
    :return: List of extracted element contents.
    """
    _require(selector=selector)
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return []
    if not selector or not selector.strip():
        return []

    soup = _parse(html)

    try:
        elements = soup.select(selector)
    except Exception:
        # Invalid selector — return empty rather than crashing.
        return []

    return [el.get_text(separator=" ", strip=True) for el in elements]


def extract_attributes(
    html: Optional[str] = None,
    tag: Optional[str] = None,
    attribute: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[str]:
    """
    Extract specific attribute values from all matching tags.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :param tag: HTML tag name (e.g., 'a', 'img').
    :param attribute: Attribute name (e.g., 'href', 'src').
    :return: List of attribute values.
    """
    _require(tag=tag, attribute=attribute)
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return []
    if not tag or not tag.strip() or not attribute or not attribute.strip():
        return []

    soup = _parse(html)
    values: List[str] = []

    for el in soup.find_all(tag.strip()):
        value = el.get(attribute.strip())
        if value is None:
            continue
        # BeautifulSoup returns lists for multi-value attributes (e.g. class).
        if isinstance(value, list):
            values.append(" ".join(value))
        else:
            values.append(str(value).strip())

    return values


def extract_metadata(
    html: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> Dict[str, Optional[str]]:
    """
    Extract metadata from the HTML head section.

    Includes title, meta description, and common Open Graph tags.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :return: Dictionary of metadata fields.
    """
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return {}

    soup = _parse(html)

    metadata: Dict[str, Optional[str]] = {
        "title": None,
        "description": None,
        "og:title": None,
        "og:description": None,
        "og:image": None,
        "og:url": None,
        "og:type": None,
        "twitter:card": None,
        "twitter:title": None,
        "twitter:description": None,
        "twitter:image": None,
        "canonical": None,
    }

    title_tag = soup.find("title")
    if title_tag:
        metadata["title"] = title_tag.get_text(strip=True) or None

    for meta in soup.find_all("meta"):
        name = (meta.get("name") or "").lower().strip()
        prop = (meta.get("property") or "").lower().strip()
        content = (meta.get("content") or "").strip() or None

        if name == "description":
            metadata["description"] = content
        elif prop in metadata:
            metadata[prop] = content
        elif name in metadata:
            metadata[name] = content

    canonical = soup.select_one('link[rel~="canonical" i]')
    if canonical:
        metadata["canonical"] = (canonical.get("href") or "").strip() or None

    return metadata


def extract_structured_blocks(
    html: Optional[str] = None,
    container_selector: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[Dict[str, Any]]:
    """
    Extract repeated structured blocks (e.g., product cards, articles).

    Each block is returned as a dictionary of extracted fields.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :param container_selector: CSS selector identifying each block.
    :return: List of structured data dictionaries.
    """
    _require(container_selector=container_selector)
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return []
    if not container_selector or not container_selector.strip():
        return []

    soup = _parse(html)

    try:
        blocks = soup.select(container_selector)
    except Exception:
        return []

    results: List[Dict[str, Any]] = []

    for block in blocks:
        block_data: Dict[str, Any] = {}

        # Capture the full text of the block for convenience.
        full_text = block.get_text(separator=" ", strip=True)
        if full_text:
            block_data["_text"] = full_text

        # Walk direct-child elements only to avoid deeply duplicated keys.
        for child in block.find_all(True, recursive=False):
            tag_name = child.name
            if tag_name in ("script", "style"):
                continue
            text = child.get_text(separator=" ", strip=True)
            if not text:
                continue
            if tag_name not in block_data:
                block_data[tag_name] = text
            elif isinstance(block_data[tag_name], list):
                block_data[tag_name].append(text)
            else:
                block_data[tag_name] = [block_data[tag_name], text]

        results.append(block_data)

    return results


def extract_form_fields(
    html: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[Dict[str, Any]]:
    """
    Extract all form input fields and their attributes.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :return: List of dictionaries describing form fields (name, type, value, etc.).
        ``<select>`` entries also have ``options``, a list of
        ``{"value": ..., "label": ...}`` dictionaries.
    """
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return []

    soup = _parse(html)
    fields: List[Dict[str, Any]] = []

    for el in soup.find_all(["input", "textarea", "select", "button"]):
        tag_name = el.name

        # Derive a meaningful type string for each element kind.
        if tag_name == "input":
            field_type = (el.get("type") or "text").lower().strip()
        elif tag_name == "button":
            field_type = (el.get("type") or "").lower().strip()
            if field_type not in ("button", "reset"):
                field_type = "submit"  # the default, also for invalid values
        else:
            field_type = tag_name

        field: Dict[str, Any] = {
            "tag": tag_name,
            "type": field_type,
            "name": el.get("name") or None,
            "id": el.get("id") or None,
            "value": el.get("value") or None,
            "placeholder": el.get("placeholder") or None,
            "required": "true" if el.has_attr("required") else None,
            "disabled": "true" if el.has_attr("disabled") else None,
            "readonly": "true" if el.has_attr("readonly") else None,
        }

        if tag_name == "textarea":
            field["value"] = el.get_text(strip=True) or None

        if tag_name == "select":
            field["options"] = [_option_entry(opt) for opt in el.find_all("option")]

        fields.append(field)

    return fields


def extract_headings(
    html: Optional[str] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> Dict[str, List[str]]:
    """
    Extract all heading elements (h1-h6) from the HTML.

    :param html: Raw HTML string. Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :return: Dictionary mapping heading levels (e.g., 'h1') to lists of text.
    """
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return {}

    soup = _parse(html)
    headings: Dict[str, List[str]] = {f"h{i}": [] for i in range(1, 7)}

    for level in range(1, 7):
        key = f"h{level}"
        for heading in soup.find_all(key):
            text = heading.get_text(separator=" ", strip=True)
            if text:
                headings[key].append(text)

    # Drop levels with no headings to keep the result clean.
    return {k: v for k, v in headings.items() if v}


def extract_items(
    html: Optional[str] = None,
    item_selector: Optional[str] = None,
    fields: Optional[Dict[str, str]] = None,
    *,
    url: Optional[str] = None,
    **fetcher_options: Unpack[FetcherOptions],
) -> List[Dict[str, Optional[str]]]:
    """
    Extract repeated items from static HTML using CSS selectors.

    Locate every element matching *item_selector*, then for each item find
    sub-elements with the per-field selectors and return their text.

    :param html: Raw HTML string (e.g. the value returned by
        :func:`scrape_infinite_scroll_html`). Optional when *url* is given.
    :param url: Page to fetch when *html* is not given.
    :param fetcher_options: ``HTMLFetcher`` settings used to fetch *url*.
    :param item_selector: CSS selector that matches each repeated item element.
        Example: ``"div[itemprop='itemListElement']"``.
    :param fields: Mapping of ``field_name -> CSS selector`` for sub-elements
        to extract within each item.  When a sub-element is not found the
        field value is ``None``.
        Example: ``{"name": "h2.product-name", "price": "span.price"}``.
    :return: List of dicts, one per matched item.
    """
    _require(item_selector=item_selector, fields=fields)
    html, _ = _load_html(html, url, fetcher_options)
    if not _guard_html(html):
        return []
    if not item_selector or not item_selector.strip():
        return []

    soup = _parse(html)

    try:
        item_elements = soup.select(item_selector)
    except Exception:
        return []

    results: List[Dict[str, Optional[str]]] = []
    for item in item_elements:
        record: Dict[str, Optional[str]] = {}
        for field_name, selector in fields.items():
            try:
                child = item.select_one(selector)
                record[field_name] = (
                    child.get_text(separator=" ", strip=True) or None if child else None
                )
            except Exception:
                record[field_name] = None
        results.append(record)

    return results
