"""HTMLFetcher against a local server."""

import time

import pytest
import requests

from conftest import Page
from parsio.core import (
    ContentTooLargeError,
    FetchError,
    FetcherOptions,
    HTMLFetcher,
    InvalidURLError,
    NonHTMLResponseError,
)

TEXT = "Price £51.77 – café, naïve, Yenigün, İstanbul, Привет"
LATIN = "Le prix du café est très élevé à côté de la fenêtre. " * 20


def page(head: str = "", text: str = TEXT) -> str:
    return f"<!DOCTYPE html><html><head>{head}<title>t</title></head><body><p>{text}</p></body></html>"


ENCODING_CASES = {
    # name: (Content-Type, body, text the result must contain)
    "utf-8 without any declaration": ("text/html", page().encode(), TEXT),
    "utf-8 meta only": ("text/html", page('<meta charset="utf-8">').encode(), TEXT),
    "windows-1251 http-equiv meta": (
        "text/html",
        page(
            '<meta http-equiv="Content-Type" content="text/html; charset=windows-1251">',
            "Привет мир",
        ).encode("cp1251"),
        "Привет мир",
    ),
    "header charset wins over meta": (
        "text/html; charset=utf-8",
        page('<meta charset="iso-8859-1">').encode(),
        TEXT,
    ),
    "header charset latin-1": (
        "text/html; charset=ISO-8859-1",
        page(text=LATIN).encode("latin-1"),
        "café est très élevé",
    ),
    "quoted uppercase charset": ('text/html; Charset="UTF-8"', page().encode(), TEXT),
    "undeclared latin-1": ("text/html", page(text=LATIN).encode("latin-1"), "très élevé"),
    "short undeclared latin-1": (
        "text/html",
        "<html><body>Café crème</body></html>".encode("latin-1"),
        "Café crème",
    ),
    "undeclared cp1252 quotes": (
        "text/html",
        "<html><body>“hi” – it’s</body></html>".encode("cp1252"),
        "“hi” – it’s",
    ),
    "xhtml content type": ("application/xhtml+xml", page().encode(), TEXT),
    "unknown header charset": ("text/html; charset=not-a-codec", page().encode(), TEXT),
    "unknown header charset, valid meta": (
        "text/html; charset=nope",
        page("<meta charset=windows-1251>", "Привет").encode("cp1251"),
        "Привет",
    ),
    "non-text codec in meta": ("text/html", page('<meta charset="base64">').encode(), TEXT),
    "utf-8 BOM": ("text/html", page().encode("utf-8-sig"), TEXT),
    "utf-16 BOM": ("text/html", page().encode("utf-16"), TEXT),
    "BOM wins over header": ("text/html; charset=ISO-8859-1", page().encode("utf-8-sig"), TEXT),
    "one invalid byte with utf-8 meta": (
        "text/html",
        page('<meta charset="utf-8">').encode() + b"\xff",
        TEXT,
    ),
    "empty body": ("text/html", b"", ""),
}


@pytest.fixture(scope="module")
def site(make_site):
    routes = {
        f"/enc/{index}": Page(body, content_type=ctype)
        for index, (ctype, body, _) in enumerate(ENCODING_CASES.values())
    }
    routes.update(
        {
            "/page": page(),
            "/missing": Page(page(), status=404),
            "/json": Page(b"{}", content_type="application/json"),
            "/big": Page(b"x" * 2000),
            "/big-unsized": Page(b"x" * 2000, content_length=False),
            "/slow": Page(page(), delay=1.5),
            "/busy": Page(b"busy", status=503),
            "/redirect": Page(status=302, headers={"Location": "/page"}),
            "/loop": Page(status=302, headers={"Location": "/loop"}),
        }
    )
    return make_site(routes)


@pytest.mark.parametrize(
    ("index", "name"), list(enumerate(ENCODING_CASES)), ids=list(ENCODING_CASES)
)
def test_decoding(site, index, name):
    expected = ENCODING_CASES[name][2]
    with HTMLFetcher() as fetcher:
        html = fetcher.fetch(site.url(f"/enc/{index}"))
    assert expected in html
    assert not html.startswith("﻿")


def test_forced_encoding(site):
    with HTMLFetcher(encoding="ascii") as fetcher:
        assert "caf�" in fetcher.fetch(site.url("/page"))


def test_fetch_with_url_returns_the_final_url(site):
    with HTMLFetcher() as fetcher:
        html, final_url = fetcher.fetch_with_url(site.url("/redirect"))
    assert TEXT in html
    assert final_url == site.url("/page")


@pytest.mark.parametrize(
    "url",
    ["", "   ", "ftp://example.com/x", "file:///etc/passwd", "javascript:alert(1)", "http://"],
)
def test_invalid_urls_are_rejected(url):
    with HTMLFetcher() as fetcher, pytest.raises(InvalidURLError):
        fetcher.fetch(url)


@pytest.mark.parametrize(
    ("path", "error"),
    [
        ("/missing", FetchError),
        ("/json", NonHTMLResponseError),
        ("/big", ContentTooLargeError),
        ("/big-unsized", ContentTooLargeError),
        ("/loop", FetchError),
    ],
)
def test_failures_raise(site, path, error):
    with HTMLFetcher(max_content_bytes=1000, max_retries=0) as fetcher, pytest.raises(error):
        fetcher.fetch(site.url(path))


@pytest.mark.parametrize(
    "url", ["http://a..b.com/", f"http://{'a' * 64}.com/", "http://exämple..com/"]
)
def test_malformed_hosts_raise_fetch_error(url):
    with HTMLFetcher(max_retries=0) as fetcher, pytest.raises(FetchError) as caught:
        fetcher.fetch(url)
    assert caught.value.__cause__ is not None


@pytest.mark.parametrize(
    "location",
    ["http://a..b.com/", f"http://{'a' * 64}.com/", "http://[bad/", "http://\xff\xfe.com/"],
)
def test_redirects_to_malformed_urls_raise_fetch_error(make_site, location):
    site = make_site({"/": Page(status=302, headers={"Location": location})})
    with HTMLFetcher(max_retries=0) as fetcher, pytest.raises(FetchError) as caught:
        fetcher.fetch(site.url("/"))
    assert caught.value.__cause__ is not None


def test_repeated_content_length_is_accepted(make_site):
    page = Page(b"text", headers={"Content-Length": "4, 4"}, content_length=False)
    site = make_site({"/": page})
    with HTMLFetcher(max_retries=0) as fetcher:
        assert fetcher.fetch(site.url("/")) == "text"


@pytest.mark.parametrize("value", ["abc", "-5", "\xb2"])
def test_malformed_content_length_is_ignored(make_site, value):
    headers = {"Content-Length": value}
    site = make_site(
        {
            "/": Page(b"text", headers=headers, content_length=False),
            "/big": Page(b"x" * 2000, headers=headers, content_length=False),
        }
    )
    with HTMLFetcher(max_content_bytes=1000, max_retries=0) as fetcher:
        assert fetcher.fetch(site.url("/")) == "text"
        with pytest.raises(ContentTooLargeError):
            fetcher.fetch(site.url("/big"))


def test_all_errors_are_fetch_errors():
    for error in (InvalidURLError, ContentTooLargeError, NonHTMLResponseError):
        assert issubclass(error, FetchError)


def test_timeout(site):
    with HTMLFetcher(timeout=(1, 1), max_retries=0) as fetcher, pytest.raises(FetchError, match="timed out"):
        fetcher.fetch(site.url("/slow"))


@pytest.mark.parametrize(("retries", "requests_made"), [(0, 1), (2, 3)])
def test_retries_on_server_errors(make_site, retries, requests_made):
    site = make_site({"/busy": Page(b"busy", status=503)})
    with HTMLFetcher(max_retries=retries, backoff_factor=0) as fetcher, pytest.raises(FetchError, match="503"):
        fetcher.fetch(site.url("/busy"))
    assert len(site.requests) == requests_made


def test_retry_after_wait_is_capped(make_site):
    site = make_site({"/busy": Page(b"busy", status=503, headers={"Retry-After": "3600"})})
    with HTMLFetcher(max_retries=1, max_retry_after=0.2) as fetcher, pytest.raises(FetchError, match="503"):
        started = time.monotonic()
        fetcher.fetch(site.url("/busy"))
    assert time.monotonic() - started < 2
    assert len(site.requests) == 2


def test_redirect_settings(site):
    with HTMLFetcher(max_redirects=0) as fetcher, pytest.raises(FetchError):
        fetcher.fetch(site.url("/redirect"))
    with HTMLFetcher(allow_redirects=False) as fetcher:
        _, final_url = fetcher.fetch_with_url(site.url("/redirect"))
    assert final_url == site.url("/redirect")


def test_headers_and_cookies(make_site):
    site = make_site({"/": page()})
    with HTMLFetcher(
        user_agent="TestAgent/1.0",
        default_headers={"X-Default": "d", "X-Both": "default"},
        default_cookies={"a": "1"},
    ) as fetcher:
        fetcher.fetch(
            site.url("/"), extra_headers={"X-Both": "extra"}, extra_cookies={"b": "2"}
        )
    headers = site.requests[0][1]
    assert headers["User-Agent"] == "TestAgent/1.0"
    assert headers["X-Default"] == "d"
    assert headers["X-Both"] == "extra"
    assert sorted(headers["Cookie"].split("; ")) == ["a=1", "b=2"]


def test_accept_encoding_lists_only_supported_encodings(make_site):
    site = make_site({"/": page()})
    with HTMLFetcher() as fetcher:
        fetcher.fetch(site.url("/"))
    expected = requests.utils.default_headers()["Accept-Encoding"]
    assert site.requests[0][1]["Accept-Encoding"] == expected


def test_context_manager_returns_the_instance():
    class Custom(HTMLFetcher):
        pass

    with Custom() as fetcher:
        assert type(fetcher) is Custom


def test_fetcher_options_match_the_constructor():
    import inspect

    parameters = set(inspect.signature(HTMLFetcher.__init__).parameters) - {"self"}
    assert parameters == set(FetcherOptions.__optional_keys__)
