"""download_images against a local server."""

import asyncio
import base64

import pytest

from conftest import Page
from parsio.core import download_images

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
SKIPPED = "skipped: not an absolute http(s) URL"
DATA_URL = "data:image/png;base64,AAAA"


@pytest.fixture
def site(make_site):
    image = Page(PNG, content_type="image/png")
    return make_site(
        {
            path: image
            for path in ["/a.png", "/b.png", "/x/y/c.png", "/root.png", "/x/up.png", "/proto.png"]
        }
        | {
            "/missing.png": Page(b"", status=404, content_type="image/png"),
            "/page.png": Page(b"<html></html>"),
        }
    )


def download(urls, folder, **kwargs):
    results = asyncio.run(download_images(urls, folder, **kwargs))
    return [
        (r.url, "ok" if r.success and r.saved_path.read_bytes() == PNG else r.error)
        for r in results
    ]


def test_one_result_per_input_in_order(site, tmp_path):
    a, b = site.url("/a.png"), site.url("/b.png")
    assert download([a, "img/rel.png", DATA_URL, b], tmp_path) == [
        (a, "ok"),
        ("img/rel.png", SKIPPED),
        (DATA_URL, SKIPPED),
        (b, "ok"),
    ]


def test_base_url_resolves_relative_urls(site, tmp_path):
    host = site.base.removeprefix("http://")
    urls = ["c.png", "/root.png", "../up.png", f"//{host}/proto.png", site.url("/a.png")]
    assert download(urls, tmp_path, base_url=site.url("/x/y/page.html")) == [
        (url, "ok") for url in urls
    ]
    assert sorted(site.paths()) == ["/a.png", "/proto.png", "/root.png", "/x/up.png", "/x/y/c.png"]


def test_unusable_inputs_are_skipped_without_requests(site, tmp_path):
    urls = [DATA_URL, "", "   ", "mailto:a@b.c", "ftp://h/x.png", "http://[bad"]
    assert download(urls, tmp_path, base_url=site.url("/page.html")) == [
        (url, SKIPPED) for url in urls
    ]
    assert site.requests == []


def test_folder_is_not_created_when_everything_is_skipped(tmp_path):
    folder = tmp_path / "never"
    assert download(["a.png", DATA_URL], folder) == [("a.png", SKIPPED), (DATA_URL, SKIPPED)]
    assert not folder.exists()


def test_single_string_input(tmp_path):
    assert download("rel.png", tmp_path) == [("rel.png", SKIPPED)]


def test_empty_input(tmp_path):
    assert download([], tmp_path) == []


def test_failures_are_reported(site, tmp_path):
    missing, page = site.url("/missing.png"), site.url("/page.png")
    assert download([missing, page], tmp_path) == [
        (missing, "HTTP 404"),
        (page, "Unexpected Content-Type: 'text/html'"),
    ]


def test_size_limit(site, tmp_path):
    [(_, error)] = download([site.url("/a.png")], tmp_path, max_image_bytes=10)
    assert "exceeds limit" in error


def test_saved_file_name_keeps_the_extension(site, tmp_path):
    [result] = asyncio.run(download_images(site.url("/a.png"), tmp_path))
    assert result.saved_path.parent == tmp_path
    assert result.saved_path.name.startswith("a_") and result.saved_path.suffix == ".png"
