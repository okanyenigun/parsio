"""SeleniumClient navigation in a real browser."""

import socket

import pytest
from selenium.common.exceptions import WebDriverException

from conftest import Page
from parsio.core.browser import NavigationError, scrape_page_text

pytestmark = pytest.mark.browser

OK = "<html><body>ok<div id=x>x</div></body></html>"


@pytest.fixture(scope="module")
def site(make_site):
    return make_site(
        {
            "/ok": OK,
            "/404": Page("<html><body>missing<div id=x>x</div></body></html>", status=404),
            "/404-empty": Page(b"", status=404),
            "/500": Page("<html><body>boom</body></html>", status=500),
            "/503": Page("<html><body>busy<div id=x>x</div></body></html>", status=503),
            "/401": Page("<html><body>auth</body></html>", status=401,
                         headers={"WWW-Authenticate": 'Basic realm="x"'}),
            "/redirect": Page(status=302, headers={"Location": "/ok"}),
            "/loop": Page(status=302, headers={"Location": "/loop"}),
        }
    )


@pytest.fixture(scope="module")
def closed_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def outcome(client, url, **go_to):
    try:
        client.go_to(url, **go_to)
    except NavigationError as error:
        return "error", error.status
    return "ok", client.last_status


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/ok", ("ok", 200)),
        ("/ok#fragment", ("ok", 200)),
        ("/redirect", ("ok", 200)),
        ("/404", ("error", 404)),
        ("/404-empty", ("error", 404)),
        ("/500", ("error", 500)),
        ("/503", ("error", 503)),
        ("/401", ("error", 401)),
        ("/loop", ("error", None)),
    ],
)
def test_http_status(client, site, path, expected):
    assert outcome(client, site.url(path)) == expected


def test_error_pages_are_not_retried(client, site):
    site.requests.clear()
    assert outcome(client, site.url("/404"), wait_element="nope", wait_by="id") == ("error", 404)
    assert site.paths() == ["/404"]


def test_network_errors(client, closed_port, site):
    assert outcome(client, f"http://127.0.0.1:{closed_port}/") == ("error", None)
    assert outcome(client, "http://no-such-host.invalid/") == ("error", None)
    assert outcome(client, site.url("/ok")) == ("ok", 200)  # still usable


@pytest.mark.parametrize(
    ("url", "expected"),
    [("data:text/html,<p>hi", ("ok", 200)), ("about:blank", ("ok", None))],
)
def test_non_http_urls(client, url, expected):
    assert outcome(client, url) == expected


@pytest.mark.parametrize(("path", "status"), [("/404", 404), ("/503", 503)])
def test_lax_client_returns_error_pages(lax_client, site, path, status):
    assert outcome(lax_client, site.url(path), wait_element="x", wait_by="id") == ("ok", status)


def test_unknown_wait_strategy_raises_without_loading(client, site):
    site.requests.clear()
    with pytest.raises(ValueError):
        client.go_to(site.url("/ok"), wait_element="x", wait_by="bogus")
    assert site.requests == []


def test_use_cases_raise_navigation_errors(client, site):
    with pytest.raises(WebDriverException, match="HTTP 404") as raised:
        scrape_page_text(site.url("/404"), driver=client)
    assert isinstance(raised.value, NavigationError)


def test_lax_use_cases_return_error_pages(lax_client, site):
    assert "missing" in scrape_page_text(site.url("/404"), driver=lax_client)


def test_recovers_after_the_session_ends(client, site):
    client.go_to(site.url("/ok"))
    client._driver.quit()
    client.go_to(site.url("/ok"))
    assert "ok" in client.page_source
