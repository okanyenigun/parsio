from __future__ import annotations

import requests
from email.message import Message
from typing import Optional, Self, TypedDict
from urllib.parse import urlparse
from bs4.dammit import EncodingDetector
from requests.adapters import HTTPAdapter
from urllib3.exceptions import HTTPError as Urllib3Error
from urllib3.util.retry import Retry


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class FetchError(Exception):
    """Raised when the HTML content cannot be retrieved."""


class InvalidURLError(FetchError):
    """Raised when the supplied URL is structurally invalid or uses a forbidden scheme."""


class ContentTooLargeError(FetchError):
    """Raised when the response body exceeds the configured size limit."""


class NonHTMLResponseError(FetchError):
    """Raised when the server returns a non-HTML content type."""


# ---------------------------------------------------------------------------
# HTML Fetcher
# ---------------------------------------------------------------------------


class FetcherOptions(TypedDict, total=False):
    """Keyword arguments of :class:`HTMLFetcher`; see its constructor."""

    timeout: tuple[int, int]
    max_retries: int
    backoff_factor: float
    max_retry_after: float
    max_content_bytes: int
    user_agent: str
    default_headers: Optional[dict[str, str]]
    default_cookies: Optional[dict[str, str]]
    proxies: Optional[dict[str, str]]
    verify_ssl: bool
    allow_redirects: bool
    max_redirects: int
    encoding: Optional[str]


class HTMLFetcher:
    """
    A configurable HTTP client for fetching HTML pages.

    All behaviour is set at construction time, allowing a single instance to be
    reused across many requests without rebuilding sessions or repeating kwargs.

    Usage::

        fetcher = HTMLFetcher(timeout=(5, 20), max_retries=2)
        html = fetcher.fetch("https://example.com")

    The fetcher is also usable as a context manager::

        with HTMLFetcher() as fetcher:
            html = fetcher.fetch("https://example.com")
    """

    _RETRY_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
    _ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
    _CHUNK_SIZE: int = 65_536  # 64 KB read chunks

    def __init__(
        self,
        *,
        timeout: tuple[int, int] = (10, 30),
        max_retries: int = 3,
        backoff_factor: float = 0.5,
        max_retry_after: float = 10,
        max_content_bytes: int = 10 * 1024 * 1024,
        user_agent: str = "Mozilla/5.0 (compatible; Parsio/1.0; +https://github.com/parsio)",
        default_headers: Optional[dict[str, str]] = None,
        default_cookies: Optional[dict[str, str]] = None,
        proxies: Optional[dict[str, str]] = None,
        verify_ssl: bool = True,
        allow_redirects: bool = True,
        max_redirects: int = 10,
        encoding: Optional[str] = None,
    ) -> None:
        """
        :param timeout: (connect_timeout, read_timeout) in seconds.
        :param max_retries: Retry attempts on transient failures.
        :param backoff_factor: Exponential back-off multiplier between retries.
        :param max_retry_after: The most seconds to wait before a retry that the
            server asked for with a ``Retry-After`` header. A longer wait is cut
            to this: without it a server can hold the request for hours (urllib3's
            own limit is 6 hours), and a request in a thread can't be stopped.
        :param max_content_bytes: Hard cap on response body size (default 10 MB).
        :param user_agent: User-Agent header sent with every request.
        :param default_headers: Extra headers merged into every request.
        :param default_cookies: Cookies sent with every request.
        :param proxies: Proxy mapping, e.g. {"https": "http://proxy:8080"}.
        :param verify_ssl: Verify TLS certificates. Keep True in production.
        :param allow_redirects: Follow HTTP redirects.
        :param max_redirects: Maximum redirect hops before raising FetchError.
        :param encoding: Force a character encoding. When None, it is taken from
            the byte order mark, the Content-Type charset or the document's own
            declaration; failing those, UTF-8 is tried and then Windows-1252.
        """
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor
        self.max_retry_after = max_retry_after
        self.max_content_bytes = max_content_bytes
        self.user_agent = user_agent
        self.default_headers = default_headers or {}
        self.default_cookies = default_cookies or {}
        self.proxies = proxies
        self.verify_ssl = verify_ssl
        self.allow_redirects = allow_redirects
        self.max_redirects = max_redirects
        self.encoding = encoding

        self._session: requests.Session = self._build_session()

    # ------------------------------------------------------------------
    # Context-manager support
    # ------------------------------------------------------------------

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Release the underlying TCP connections."""
        self._session.close()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def fetch(
        self,
        url: str,
        *,
        extra_headers: Optional[dict[str, str]] = None,
        extra_cookies: Optional[dict[str, str]] = None,
    ) -> str:
        """
        Fetch the HTML document at *url* and return it as a string.

        :param url: Full HTTP/HTTPS URL.
        :param extra_headers: Per-request headers merged on top of defaults.
        :param extra_cookies: Per-request cookies merged on top of defaults.
        :return: HTML document as a string.
        :raises InvalidURLError: Malformed or forbidden URL.
        :raises ContentTooLargeError: Response body exceeds *max_content_bytes*.
        :raises NonHTMLResponseError: Server did not return HTML.
        :raises FetchError: Any other network or HTTP-level failure.
        """
        html, _ = self.fetch_with_url(
            url, extra_headers=extra_headers, extra_cookies=extra_cookies
        )
        return html

    def fetch_with_url(
        self,
        url: str,
        *,
        extra_headers: Optional[dict[str, str]] = None,
        extra_cookies: Optional[dict[str, str]] = None,
    ) -> tuple[str, str]:
        """
        Like :meth:`fetch`, but also return the URL the document was served from,
        which differs from *url* after redirects.

        :return: ``(html, final_url)``.
        """
        self._validate_url(url)

        merged_headers = {**self.default_headers, **(extra_headers or {})}
        merged_cookies = {**self.default_cookies, **(extra_cookies or {})}

        try:
            response = self._session.get(
                url,
                timeout=self.timeout,
                headers=merged_headers,
                cookies=merged_cookies,
                proxies=self.proxies,
                verify=self.verify_ssl,
                allow_redirects=self.allow_redirects,
                stream=True,
            )
            raw_bytes = self._read_response(url, response)

        except FetchError:
            raise
        except requests.exceptions.SSLError as exc:
            raise FetchError(f"SSL error fetching {url!r}: {exc}") from exc
        except requests.exceptions.ConnectionError as exc:
            raise FetchError(f"Connection error fetching {url!r}: {exc}") from exc
        except requests.exceptions.Timeout as exc:
            raise FetchError(f"Request timed out fetching {url!r}: {exc}") from exc
        except requests.exceptions.TooManyRedirects as exc:
            raise FetchError(
                f"Too many redirects ({self.max_redirects}) fetching {url!r}: {exc}"
            ) from exc
        except requests.exceptions.RequestException as exc:
            raise FetchError(f"Request failed for {url!r}: {exc}") from exc
        except (Urllib3Error, ValueError) as exc:
            # requests lets some errors through unwrapped, mostly for malformed
            # hosts and redirect targets, e.g. urllib3's LocationParseError.
            raise FetchError(f"Request failed for {url!r}: {exc}") from exc

        try:
            response.raise_for_status()
        except requests.exceptions.HTTPError as exc:
            raise FetchError(f"HTTP {response.status_code} for {url!r}: {exc}") from exc

        self._assert_html_content_type(response)

        return self._decode(raw_bytes, response), response.url

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _build_session(self) -> requests.Session:
        retry = Retry(
            total=self.max_retries,
            connect=self.max_retries,
            read=self.max_retries,
            status=self.max_retries,
            backoff_factor=self.backoff_factor,
            status_forcelist=self._RETRY_STATUS_CODES,
            allowed_methods={"GET"},
            raise_on_status=False,
            respect_retry_after_header=True,
            retry_after_max=self.max_retry_after,
        )
        adapter = HTTPAdapter(max_retries=retry)
        session = requests.Session()
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.max_redirects = self.max_redirects
        # Accept-Encoding is deliberately left at the requests default, which only
        # lists encodings that can be decoded with the installed packages.
        session.headers.update(
            {
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
                "DNT": "1",
                "Connection": "keep-alive",
                "Upgrade-Insecure-Requests": "1",
            }
        )
        return session

    def _read_response(self, url: str, response: requests.Response) -> bytes:
        # A malformed Content-Length is ignored, as browsers do; the size limit is
        # still enforced below while reading.
        content_length = response.headers.get("Content-Length", "")
        if content_length.isdecimal() and int(content_length) > self.max_content_bytes:
            raise ContentTooLargeError(
                f"Content-Length {content_length} bytes exceeds the "
                f"{self.max_content_bytes}-byte limit for {url!r}."
            )

        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=self._CHUNK_SIZE):
            total += len(chunk)
            if total > self.max_content_bytes:
                raise ContentTooLargeError(
                    f"Response body exceeds the {self.max_content_bytes}-byte "
                    f"limit for {url!r}."
                )
            chunks.append(chunk)

        return b"".join(chunks)

    def _validate_url(self, url: str) -> None:
        if not url or not url.strip():
            raise InvalidURLError("URL must be a non-empty string.")
        try:
            parsed = urlparse(url)
        except Exception as exc:
            raise InvalidURLError(f"Could not parse URL: {url!r}") from exc
        if parsed.scheme.lower() not in self._ALLOWED_SCHEMES:
            raise InvalidURLError(
                f"Forbidden URL scheme {parsed.scheme!r}. "
                "Only 'http' and 'https' are allowed."
            )
        if not parsed.netloc:
            raise InvalidURLError(f"URL has no host: {url!r}")

    def _assert_html_content_type(self, response: requests.Response) -> None:
        content_type = response.headers.get("Content-Type", "").lower()
        if "html" not in content_type and "xhtml" not in content_type:
            raise NonHTMLResponseError(
                f"Expected HTML response but got Content-Type: {content_type!r}"
            )

    def _decode(self, raw_bytes: bytes, response: requests.Response) -> str:
        if self.encoding:
            return raw_bytes.decode(self.encoding, errors="replace")

        # In order of authority: byte order mark, charset in the Content-Type
        # header, charset declared inside the document. response.encoding is not
        # used because requests reports ISO-8859-1 for any text/* type that has
        # no charset.
        body, bom_encoding = EncodingDetector.strip_byte_order_mark(raw_bytes)
        declared = (
            bom_encoding,
            self._header_charset(response),
            EncodingDetector.find_declared_encoding(body, is_html=True),
        )
        for encoding in filter(None, declared):
            try:
                return body.decode(encoding, errors="replace")
            except (LookupError, ValueError):
                continue  # unknown or non-text codec name

        # Nothing usable is declared. Statistical detection often misreads short
        # Western European pages, so try UTF-8 and then the common browser default.
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError:
            return body.decode("cp1252", errors="replace")

    def _header_charset(self, response: requests.Response) -> Optional[str]:
        message = Message()
        message["Content-Type"] = response.headers.get("Content-Type", "")
        return message.get_content_charset()
