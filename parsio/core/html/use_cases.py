import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Comment, Tag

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


def _parse(html: str) -> BeautifulSoup:
    """Return a BeautifulSoup tree, always using the pure-Python parser."""
    return BeautifulSoup(html, "html.parser")


def _guard_html(html: str) -> bool:
    """Return True when the input is a non-empty string worth parsing."""
    return isinstance(html, str) and bool(html.strip())


def extract_text_content(html: str) -> str:
    """
    Extract all human-readable text content from the given HTML.

    Removes scripts, styles, and non-visible elements, returning a clean text body.

    :param html: Raw HTML string.
    :return: Cleaned plain text.
    """
    if not _guard_html(html):
        return ""

    soup = _parse(html)

    for tag in soup(_NON_CONTENT_TAGS):
        tag.decompose()

    text = soup.get_text(separator=" ", strip=True)
    # Collapse runs of whitespace / newlines left by removed tags.
    return re.sub(r"\s+", " ", text).strip()


def extract_links_in_scope(
    html: str, container_selector: str, base_url: Optional[str] = None
) -> List[str]:
    """
    Extract hyperlink URLs only from within elements matching a CSS selector.

    Useful for scoping link extraction to a specific section of a page
    (e.g., a nav bar, a product grid, a sidebar).

    :param html: Raw HTML string.
    :param container_selector: CSS selector identifying the container(s) to search within.
    :param base_url: Optional base URL for resolving relative links.
    :return: Deduplicated list of URLs found inside the matched containers.
    """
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


def extract_links(html: str, base_url: Optional[str] = None) -> List[str]:
    """
    Extract all hyperlink URLs from the HTML.

    Optionally resolves relative URLs using a base URL.

    :param html: Raw HTML string.
    :param base_url: Optional base URL for resolving relative links.
    :return: List of absolute or raw URLs.
    """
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


def extract_images(html: str) -> List[Dict[str, Optional[str]]]:
    """
    Extract all image sources and metadata from the HTML.

    :param html: Raw HTML string.
    :return: List of dictionaries containing image attributes (e.g., src, alt).
    """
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


def extract_table_data(html: str) -> List[List[List[str]]]:
    """
    Extract all tables from the HTML.

    Each table is represented as a list of rows, and each row is a list of cell values.

    :param html: Raw HTML string.
    :return: List of tables.
    """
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
    html: str,
    selector: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Extract a single HTML table as a list of records (dicts).

    The first non-empty row is treated as the header row and its cell values
    become the dictionary keys. If duplicate header names exist they are
    suffixed with their column index to avoid key collisions.

    :param html: Raw HTML string.
    :param selector: Optional CSS selector to target a specific table.
        When omitted, the first table found in the document is used.
    :return: List of row dicts, or an empty list when no table is found.
    """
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


def extract_elements_by_selector(html: str, selector: str) -> List[str]:
    """
    Extract text or HTML content of elements matching a CSS selector.

    :param html: Raw HTML string.
    :param selector: CSS selector string.
    :return: List of extracted element contents.
    """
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


def extract_attributes(html: str, tag: str, attribute: str) -> List[str]:
    """
    Extract specific attribute values from all matching tags.

    :param html: Raw HTML string.
    :param tag: HTML tag name (e.g., 'a', 'img').
    :param attribute: Attribute name (e.g., 'href', 'src').
    :return: List of attribute values.
    """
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


def extract_metadata(html: str) -> Dict[str, Optional[str]]:
    """
    Extract metadata from the HTML head section.

    Includes title, meta description, and common Open Graph tags.

    :param html: Raw HTML string.
    :return: Dictionary of metadata fields.
    """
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
    html: str, container_selector: str
) -> List[Dict[str, Any]]:
    """
    Extract repeated structured blocks (e.g., product cards, articles).

    Each block is returned as a dictionary of extracted fields.

    :param html: Raw HTML string.
    :param container_selector: CSS selector identifying each block.
    :return: List of structured data dictionaries.
    """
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


def extract_form_fields(html: str) -> List[Dict[str, Any]]:
    """
    Extract all form input fields and their attributes.

    :param html: Raw HTML string.
    :return: List of dictionaries describing form fields (name, type, value, etc.).
        ``<select>`` entries also have ``options``, a list of
        ``{"value": ..., "label": ...}`` dictionaries.
    """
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


def extract_headings(html: str) -> Dict[str, List[str]]:
    """
    Extract all heading elements (h1-h6) from the HTML.

    :param html: Raw HTML string.
    :return: Dictionary mapping heading levels (e.g., 'h1') to lists of text.
    """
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
    html: str,
    item_selector: str,
    fields: Dict[str, str],
) -> List[Dict[str, Optional[str]]]:
    """
    Extract repeated items from static HTML using CSS selectors.

    Locate every element matching *item_selector*, then for each item find
    sub-elements with the per-field selectors and return their text.

    :param html: Raw HTML string (e.g. the value returned by
        :func:`scrape_infinite_scroll_html`).
    :param item_selector: CSS selector that matches each repeated item element.
        Example: ``"div[itemprop='itemListElement']"``.
    :param fields: Mapping of ``field_name -> CSS selector`` for sub-elements
        to extract within each item.  When a sub-element is not found the
        field value is ``None``.
        Example: ``{"name": "h2.product-name", "price": "span.price"}``.
    :return: List of dicts, one per matched item.
    """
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
