"""SeleniumClient navigation in a real browser."""

import os
import socket
import sys

import pytest
from selenium.common.exceptions import WebDriverException

from conftest import Page
from parsio.core.browser import NavigationError, create_client, scrape_page_text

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


# --- pages that crash the browser ----------------------------------------------------


@pytest.fixture
def crash_site(make_site, client):
    """Pages whose request kills the client's chromedriver, as some real pages
    do in a visible browser."""

    def killer(times):
        def route(count):
            if count <= times:
                client._driver.service.process.kill()
            return Page("<p>crash</p>")

        return route

    return make_site({"/ok": OK, "/crash": killer(99), "/crash-once": killer(1)})


def test_crashing_page_raises_after_one_try_in_a_new_browser(client, crash_site):
    with pytest.raises(NavigationError, match="crashed"):
        client.go_to(crash_site.url("/crash"))
    assert crash_site.paths().count("/crash") == 2  # the first and the new browser
    assert outcome(client, crash_site.url("/ok")) == ("ok", 200)


def test_page_that_crashes_once_loads_in_a_new_browser(client, crash_site):
    assert outcome(client, crash_site.url("/crash-once")) == ("ok", 200)
    assert crash_site.paths().count("/crash-once") == 2


def test_crash_without_retry(client, crash_site):
    client._retry_after_crash = False
    try:
        with pytest.raises(NavigationError, match="crashed"):
            client.go_to(crash_site.url("/crash"))
    finally:
        client._retry_after_crash = True
    assert crash_site.paths().count("/crash") == 1
    assert outcome(client, crash_site.url("/ok")) == ("ok", 200)


# --- pages that do not load in time --------------------------------------------------


def test_slow_page_times_out_after_the_retries(client, make_site):
    site = make_site({"/slow": Page(OK, delay=4), "/ok": OK})
    client._driver.set_page_load_timeout(1)
    client._navigation_retries = 1
    try:
        with pytest.raises(NavigationError, match="timed out"):
            client.go_to(site.url("/slow"))
    finally:
        client._driver.set_page_load_timeout(client._page_load_timeout)
        client._navigation_retries = 2
    assert site.paths().count("/slow") == 2  # no refresh, no new browser
    assert outcome(client, site.url("/ok")) == ("ok", 200)


# --- several clients at once ---------------------------------------------------------


def test_a_second_client_leaves_the_first_one_working(client, site):
    """Starting a browser used to delete the chromedriver the others were running
    from, so that their next error crashed them."""
    process = client._driver.service.process
    other = create_client()
    try:
        assert other._driver.service.path == client._driver.service.path  # one shared file
        assert os.path.exists(client._driver.service.path)
        if sys.platform.startswith("linux"):
            assert not os.readlink(f"/proc/{process.pid}/exe").endswith("(deleted)")
        for browser in (client, other):
            # chromedriver reads its own binary for the stack trace of an error
            assert outcome(browser, "http://no-such-host.invalid/") == ("error", None)
            assert outcome(browser, site.url("/ok")) == ("ok", 200)
        assert client._driver.service.process is process  # it did not crash and restart
    finally:
        other.close()
    assert outcome(client, site.url("/ok")) == ("ok", 200)
