"""Downloads, URLs that open no page, pages that hang, the time limit per page, logging."""

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest
from selenium.common.exceptions import TimeoutException, WebDriverException

from conftest import Page
from parsio.core.browser import (
    NavigationError,
    create_client,
    scrape_infinite_scroll_html,
    scrape_page_html,
)
from parsio.core.browser.client import SeleniumClient
from parsio.core.browser.decorators import error_summary
from parsio.core.browser.guard import PageGuard, PageTimedOut

RENDERER_TIMEOUT = "timeout: Timed out receiving message from renderer: 3.000"
URL = "http://page.example/"


class FakeDriver:
    """A driver whose commands run *behaviour*, and whose chromedriver can be killed."""

    def __init__(self, behaviour=lambda command: None):
        self.behaviour = behaviour
        self.killed = threading.Event()
        self.quits = 0
        self.service = mock.Mock()
        self.service.process.kill.side_effect = self.killed.set

    def execute(self, command, params=None):
        return self.behaviour(command)

    def quit(self):
        self.quits += 1


def raising(error):
    def behaviour(command):
        raise error

    return behaviour


# --- PageGuard -----------------------------------------------------------------------


def test_a_command_past_the_limit_is_ended_from_any_thread():
    def blocked(command):
        assert driver.killed.wait(5)
        raise ConnectionError("chromedriver is gone")

    driver = FakeDriver(blocked)
    guard = PageGuard(0.2)
    guard.attach(driver)
    caught = []

    def work():
        guard.new_page(URL)
        guard.start_clock()
        try:
            driver.execute("getPageSource")
        except Exception as exc:
            caught.append(exc)

    started = time.monotonic()
    thread = threading.Thread(target=work)
    thread.start()
    thread.join(5)
    assert 0.15 < time.monotonic() - started < 2
    assert isinstance(caught[0], NavigationError) and isinstance(caught[0], TimeoutException)
    assert caught[0].url == URL and "timed out" in str(caught[0])
    assert guard.broken and driver.quits == 1

    driver.behaviour = lambda command: pytest.fail("ran on a browser that was shut down")
    with pytest.raises(NavigationError):
        driver.execute("getTitle")
    guard.attach(FakeDriver())
    assert not guard.broken


def test_time_used_between_commands_counts_but_keeps_the_browser():
    driver = FakeDriver()
    guard = PageGuard(0.1)
    guard.attach(driver)
    guard.new_page(URL)
    guard.start_clock()
    driver.execute("getTitle")
    with pytest.raises(NavigationError):
        guard.sleep(5)
    with pytest.raises(NavigationError):
        driver.execute("getTitle")
    assert not guard.broken and not driver.killed.is_set()
    guard.new_page(URL)
    driver.execute("getTitle")


def test_sleeping_up_to_the_limit_with_a_clock_that_lags():
    """On Windows, time.sleep can return while time.monotonic is a tick behind."""
    driver = FakeDriver()
    guard = PageGuard(5)
    guard.attach(driver)
    guard.new_page(URL)
    with mock.patch("parsio.core.browser.guard.time") as clock:
        clock.monotonic.return_value = 100.0
        guard.start_clock()
        guard.sleep(4)  # within the limit
        clock.monotonic.return_value = 104.99
        with pytest.raises(NavigationError):
            guard.sleep(1)
        with pytest.raises(NavigationError):
            driver.execute("getTitle")
    assert not guard.broken and not driver.killed.is_set()


def test_no_limit_by_default():
    guard = PageGuard()
    driver = FakeDriver()
    guard.attach(driver)
    guard.start_clock()
    with mock.patch("parsio.core.browser.guard.threading.Timer") as timer:
        driver.execute("getTitle")
    timer.assert_not_called()
    assert guard.remaining() is None


def test_renderer_timeouts():
    error = TimeoutException(RENDERER_TIMEOUT)
    driver = FakeDriver(raising(error))
    guard = PageGuard()
    guard.attach(driver)
    with pytest.raises(TimeoutException) as raised:
        driver.execute("get")
    assert raised.value is error  # left to go_to and its retries
    with pytest.raises(PageTimedOut) as raised:
        driver.execute("executeScript")
    assert raised.value.__cause__ is error and not raised.value.final
    assert guard.suspect and not guard.broken


def test_other_errors_pass_unchanged():
    error = WebDriverException("unknown error")
    driver = FakeDriver(raising(error))
    guard = PageGuard(5)
    guard.attach(driver)
    guard.start_clock()
    with pytest.raises(WebDriverException) as raised:
        driver.execute("get")
    assert raised.value is error and not guard.suspect


# --- options and logging --------------------------------------------------------------


def test_invalid_max_page_time():
    with pytest.raises(ValueError, match="max_page_time"):
        SeleniumClient(driver=mock.Mock(), max_page_time=0)


def test_error_summary_leaves_out_the_stack_trace():
    error = WebDriverException("unknown error: net::ERR_X\n  (Session info)", None, ["#0 0x1"])
    assert error_summary(error) == "WebDriverException: unknown error: net::ERR_X"
    assert error_summary(TimeoutException()) == "TimeoutException"
    assert error_summary(ConnectionError("a\nb")) == "ConnectionError: a"


def test_retries_are_logged_and_not_printed(capfd, caplog):
    driver = mock.Mock(window_handles=["main"])
    driver.get.side_effect = WebDriverException("net::ERR_FAILED\n  (Session)", None, ["#0 0x1"])
    client = SeleniumClient(driver=driver, wait_time=0, navigation_retries=0)
    with caplog.at_level(logging.DEBUG, logger="parsio"), pytest.raises(NavigationError):
        client.go_to(URL)
    assert [r.getMessage() for r in caplog.records] == [
        "Attempt 1 failed: WebDriverException: net::ERR_FAILED"
    ]
    assert caplog.records[0].name.startswith("parsio.")
    assert capfd.readouterr() == ("", "")


# --- in a real browser ----------------------------------------------------------------

PAGE = "<html><body style='height:3000px'>FIRST PAGE</body></html>"
HANG = "<body>text<script>setTimeout(() => { while (true) {} }, %d)</script></body>"


@pytest.fixture(scope="module")
def site(make_site):
    return make_site(
        {
            "/first": PAGE,
            "/file": Page(b"x" * 1000, content_type="application/octet-stream"),
            "/attachment": Page(
                "<p>saved</p>", headers={"Content-Disposition": "attachment; filename=a.html"}
            ),
            "/204": Page(status=204, content_length=False),
            "/hang": HANG % 1200,
            "/hang-at-once": "<body>text<script>while (true) {}</script></body>",
            "/slow": Page(PAGE, delay=6),
            "/redirects-to-slow": "<p>moving</p><script>location.href = '/slow'</script>",
        }
    )


def start(**options):
    return create_client(**{"page_load_timeout": 3, "navigation_retries": 1, **options})


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder of its own, so that nothing is saved in the user's."""
    monkeypatch.setenv(
        "XDG_CACHE_HOME", os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def saved_files(home):
    return [p.name for p in home.rglob("*") if p.name in ("file", "a.html")]


@pytest.mark.browser
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="relies on HOME")
@pytest.mark.parametrize("allowed", [True, False])
def test_urls_that_open_no_page(chrome, home, site, allowed):
    client = start(allow_downloads=allowed)
    try:
        for restarted in (False, True):
            if restarted:
                client.restart_browser()
            for path in ("/file", "/attachment", "/204"):
                client.go_to(site.url("/first"))
                site.requests.clear()
                with pytest.raises(NavigationError, match="no page opened") as raised:
                    client.go_to(site.url(path))
                assert raised.value.url == site.url(path)
                assert site.paths() == [path]  # not retried
                assert "FIRST PAGE" not in client.page_source
        with pytest.raises(NavigationError, match="no page opened"):
            client.go_to(site.url("/file"))  # with no page open before
        time.sleep(1)
        assert bool(saved_files(home)) is allowed
    finally:
        client.close()


@pytest.mark.browser
def test_navigation_within_a_page_is_not_a_missing_page(client, site):
    client.go_to(site.url("/first"))
    client.execute_script("window.kept = true")
    client.go_to(site.url("/first#a"))
    client.go_to(site.url("/first#a"))
    assert client.execute_script("return window.kept") is True
    client.go_to(site.url("/first"))
    client.go_to(site.url("/first"))
    assert "FIRST PAGE" in client.page_source


def profile_processes(profile):
    listing = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, check=True)
    return [line for line in listing.stdout.splitlines() if profile in line]


def assert_gone(driver, chromedriver):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if chromedriver.poll() is not None and (
            sys.platform == "win32" or not profile_processes(driver.user_data_dir)
        ):
            return
        time.sleep(0.2)
    pytest.fail("processes of the old browser are still running")


@pytest.mark.browser
@pytest.mark.parametrize("retries", [0, 1])
def test_a_page_that_hangs_does_not_break_the_next_one(chrome, site, retries):
    client = start(navigation_retries=retries)
    try:
        old, chromedriver = client._driver, client._driver.service.process
        with pytest.raises(NavigationError, match="timed out") as raised:
            scrape_infinite_scroll_html(site.url("/hang"), max_scrolls=2, driver=client)
        assert isinstance(raised.value, TimeoutException)  # what it used to raise
        client.go_to(site.url("/first"))
        assert "FIRST PAGE" in client.page_source
        assert client._driver is not old
        assert_gone(old, chromedriver)
    finally:
        client.close()


@pytest.mark.browser
def test_a_page_that_hangs_after_it_was_read(chrome, site):
    client = start(navigation_retries=0)
    try:
        client.go_to(site.url("/first"))
        client.execute_script("setTimeout(() => { while (true) {} }, 100)")
        time.sleep(0.5)
        client.go_to(site.url("/first"))
        assert "FIRST PAGE" in client.page_source
    finally:
        client.close()


@pytest.mark.browser
def test_a_page_that_hangs_while_loading_is_not_tried_again(chrome, site):
    client = start(navigation_retries=2)
    try:
        site.requests.clear()
        with pytest.raises(NavigationError, match="timed out"):
            client.go_to(site.url("/hang-at-once"))
        assert site.paths().count("/hang-at-once") == 1
        client.go_to(site.url("/first"))
        assert client.last_status == 200
    finally:
        client.close()


@pytest.mark.browser
def test_max_page_time_ends_a_page_that_hangs(chrome, site):
    client = start(page_load_timeout=30, max_page_time=4)
    errors = []

    def work():  # signals would not work here
        started = time.monotonic()
        try:
            scrape_infinite_scroll_html(site.url("/hang"), max_scrolls=2, driver=client)
        except Exception as exc:
            errors.append((exc, time.monotonic() - started))

    try:
        old, chromedriver = client._driver, client._driver.service.process
        thread = threading.Thread(target=work)
        thread.start()
        thread.join(30)
        error, seconds = errors[0]
        assert isinstance(error, NavigationError) and "timed out" in str(error)
        assert 3.5 < seconds < 7
        assert_gone(old, chromedriver)  # at once, not when the client is used again
        client.go_to(site.url("/first"))
        assert "FIRST PAGE" in client.page_source
    finally:
        client.close()


@pytest.mark.browser
def test_max_page_time_covers_retries_and_scrolling_without_losing_the_browser(chrome, site):
    client = start(page_load_timeout=2.5, navigation_retries=5, max_page_time=4)
    try:
        driver = client._driver
        for scrape in (
            lambda: scrape_page_html(site.url("/slow"), driver=client),
            lambda: scrape_infinite_scroll_html(
                site.url("/first"), scroll_step=10, driver=client
            ),
        ):
            started = time.monotonic()
            with pytest.raises(NavigationError, match="timed out"):
                scrape()
            assert 3 < time.monotonic() - started < 5.5
            client.go_to(site.url("/first"))
            assert "FIRST PAGE" in client.page_source
        assert client._driver is driver
    finally:
        client.close()


@pytest.mark.browser
def test_a_page_that_redirects_to_a_slow_one_keeps_the_browser(chrome, site):
    client = start(navigation_retries=0)
    try:
        driver = client._driver
        client.go_to(site.url("/first"))
        client.execute_script("setTimeout(() => { location.href = '/slow' }, 50)")
        time.sleep(0.5)
        client.go_to(site.url("/first"))
        try:
            client.go_to(site.url("/redirects-to-slow"))
        except NavigationError as exc:
            assert "timed out" in str(exc)  # when the redirect starts while loading
        client.go_to(site.url("/first"))
        assert client._driver is driver
    finally:
        client.close()


@pytest.mark.browser
def test_a_refused_connection_prints_nothing(client, capfd, caplog):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    capfd.readouterr()
    with caplog.at_level(logging.DEBUG, logger="parsio"), pytest.raises(NavigationError):
        client.go_to(f"http://127.0.0.1:{port}/")
    assert capfd.readouterr().out == ""
    messages = [r.getMessage() for r in caplog.records if r.name.startswith("parsio")]
    assert messages and all("\n" not in m and "#0" not in m for m in messages)
