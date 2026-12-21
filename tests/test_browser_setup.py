"""Locators, Chrome detection and client setup; no browser is started."""

import os
import subprocess
import sys
from unittest import mock

import pytest
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from urllib3.exceptions import ProtocolError

from parsio.core.browser import client as client_module
from parsio.core.browser import create_client, utils
from parsio.core.browser.client import SeleniumClient
from parsio.core.browser.decorators import BrowserCrashed, retry_browser

# --- locators --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("strategy", "expected"),
    [
        ("css", By.CSS_SELECTOR),
        ("css_selector", By.CSS_SELECTOR),
        ("CSS", By.CSS_SELECTOR),
        (By.CSS_SELECTOR, By.CSS_SELECTOR),
        ("id", By.ID),
        ("name", By.NAME),
        ("xpath", By.XPATH),
        ("tag", By.TAG_NAME),
        ("tag_name", By.TAG_NAME),
        ("class", By.CLASS_NAME),
        ("class_name", By.CLASS_NAME),
        ("link", By.LINK_TEXT),
        ("link_text", By.LINK_TEXT),
        (By.LINK_TEXT, By.LINK_TEXT),
        ("partial_link", By.PARTIAL_LINK_TEXT),
        ("partial_link_text", By.PARTIAL_LINK_TEXT),
        ("bogus", None),
    ],
)
def test_lookup_by(strategy, expected):
    assert utils.lookup_by(strategy) == expected


def test_to_selenium_turns_compound_classes_into_css():
    assert utils.to_selenium(("class", "card")) == (By.CLASS_NAME, "card")
    assert utils.to_selenium(("class", "  card   md:flex ")) == (
        By.CSS_SELECTOR,
        '[class~="card"][class~="md:flex"]',
    )


def test_to_selenium_rejects_unknown_strategies():
    with pytest.raises(ValueError, match="bogus"):
        utils.to_selenium(("bogus", "x"))


# --- Chrome detection --------------------------------------------------------------

CANARY = ("LOCALAPPDATA", "Chrome SxS")
PROGRAM_FILES = ("PROGRAMFILES", "Chrome")
PROGRAM_FILES_X86 = ("PROGRAMFILES(X86)", "Chrome")
PER_USER = ("LOCALAPPDATA", "Chrome")
VERSION = ["131.0.6778.86", "Dictionaries", "SetupMetrics"]


def detect_on_windows(tmp_path, installs, variables=("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)")):
    """*installs* maps (variable, product) to the entries beside chrome.exe.
    Returns the install that was picked and its version."""
    environ = {name: str(tmp_path / name) for name in variables}
    executables = {}
    for (variable, product), entries in installs.items():
        app = tmp_path / variable / "Google" / product / "Application"
        app.mkdir(parents=True)
        (app / "chrome.exe").touch()
        for entry in entries:
            if entry.endswith((".manifest", ".exe")):
                (app / entry).touch()
            else:
                (app / entry).mkdir()
        executables[os.path.join(environ[variable], "Google", product, "Application", "chrome.exe")] = (
            variable,
            product,
        )
    with mock.patch.object(utils, "platform", "win32"), mock.patch.dict(
        os.environ, environ, clear=True
    ), mock.patch.object(
        utils.subprocess, "check_output", side_effect=AssertionError("ran chrome.exe")
    ):
        path, version = utils.detect_chrome_path_and_version()
    return executables[path], version


@pytest.mark.parametrize(
    ("installs", "expected"),
    [
        ({CANARY: VERSION}, (CANARY, 131)),
        ({PROGRAM_FILES: VERSION}, (PROGRAM_FILES, 131)),
        ({PROGRAM_FILES_X86: VERSION}, (PROGRAM_FILES_X86, 131)),
        ({PER_USER: VERSION}, (PER_USER, 131)),
        ({PROGRAM_FILES: VERSION, CANARY: ["133.0.1.2"]}, (CANARY, 133)),
        ({PROGRAM_FILES: ["99.0.1.1", "131.0.6778.86"]}, (PROGRAM_FILES, 131)),
        ({PROGRAM_FILES: ["99.0.1.1", "131.0.6778.86", "132.0.1.1", "new_chrome.exe"]},
         (PROGRAM_FILES, 131)),
        ({PROGRAM_FILES: ["130.0.1.1.manifest"]}, (PROGRAM_FILES, 130)),
    ],
    ids=["canary", "program files", "program files x86", "per user", "canary preferred",
         "leftover older folder", "pending update", "manifest file"],
)
def test_windows_detection(tmp_path, installs, expected):
    assert detect_on_windows(tmp_path, installs) == expected


def test_windows_detection_skips_unset_variables(tmp_path):
    result = detect_on_windows(tmp_path, {PROGRAM_FILES: VERSION}, variables=("PROGRAMFILES",))
    assert result == (PROGRAM_FILES, 131)


def test_windows_without_chrome(tmp_path):
    with pytest.raises(RuntimeError, match="not found on Windows"):
        detect_on_windows(tmp_path, {})


def test_windows_without_version_folder(tmp_path):
    with pytest.raises(RuntimeError, match="Failed to get version"):
        detect_on_windows(tmp_path, {PROGRAM_FILES: []})


def test_mac_falls_back_to_regular_chrome():
    with mock.patch.object(utils, "platform", "darwin"), mock.patch.object(
        utils.os.path, "exists", lambda path: "Canary" not in path
    ), mock.patch.object(
        utils.subprocess, "check_output", return_value=b"Google Chrome 140.0.1.2"
    ):
        assert utils.detect_chrome_path_and_version() == (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            140,
        )


def test_detects_the_installed_chrome(chrome):
    path, version = chrome
    assert os.path.exists(path)
    assert version > 0


# --- client setup ------------------------------------------------------------------


def launch_kwargs(make):
    """Everything handed to undetected-chromedriver, without starting Chrome or
    downloading chromedriver."""
    with mock.patch.object(client_module.uc, "Chrome") as chrome, mock.patch.object(
        client_module, "detect_chrome_path_and_version", return_value=("/detected/chrome", 150)
    ), mock.patch.object(client_module, "get_chrome_version", return_value=999), mock.patch.object(
        client_module, "patched_chromedriver", side_effect=lambda version: f"/cache/{version}/chromedriver"
    ):
        make(wait_time=0)
    return chrome.call_args.kwargs


def launch_arguments(make):
    kwargs = launch_kwargs(make)
    return kwargs["browser_executable_path"], kwargs["version_main"], kwargs["options"].binary_location


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (create_client, ("/detected/chrome", 150, "/detected/chrome")),
        (lambda **kw: create_client(binary_location="/my/chrome", version_main=123, **kw),
         ("/my/chrome", 123, "/my/chrome")),
        (lambda **kw: SeleniumClient(binary_location="/my/chrome", **kw), ("/my/chrome", 999, "/my/chrome")),
        (lambda **kw: SeleniumClient(version_main=140, **kw), ("/detected/chrome", 140, "/detected/chrome")),
    ],
    ids=["detected", "both given", "binary only", "version only"],
)
def test_chrome_binary_and_version(make, expected):
    assert launch_arguments(make) == expected


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (create_client, "/cache/150/chromedriver"),
        (lambda **kw: SeleniumClient(version_main=140, **kw), "/cache/140/chromedriver"),
        (lambda **kw: create_client(driver_executable_path="/my/chromedriver", **kw), "/my/chromedriver"),
    ],
    ids=["detected version", "given version", "own chromedriver"],
)
def test_chromedriver_comes_from_the_cache(make, expected):
    """undetected-chromedriver gets a path, so it never deletes or downloads one."""
    assert launch_kwargs(make)["driver_executable_path"] == expected


def test_every_browser_start_uses_the_cached_chromedriver():
    with mock.patch.object(client_module.uc, "Chrome") as chrome, mock.patch.object(
        client_module, "detect_chrome_path_and_version", return_value=("/detected/chrome", 150)
    ), mock.patch.object(
        client_module, "patched_chromedriver", return_value="/cache/150/chromedriver"
    ) as cached:
        client = SeleniumClient(wait_time=0)
        client.restart_browser()
        client._reset_and_restore(None)
    assert [c.kwargs["driver_executable_path"] for c in chrome.call_args_list] == [
        "/cache/150/chromedriver"
    ] * 3
    assert cached.call_args_list == [mock.call(150)] * 3


def test_missing_binary_is_named_in_the_error():
    with mock.patch.object(client_module.uc, "Chrome"), pytest.raises(RuntimeError, match="/nope/chrome"):
        SeleniumClient(binary_location="/nope/chrome", wait_time=0)


@pytest.mark.parametrize(
    "attributes",
    [
        {"spec": ["quit"]},
        {"spec": ["quit", "browser_pid", "service"], "browser_pid": 0, "service": None},
        {"spec": ["quit", "browser_pid", "service"], "browser_pid": 2**22 + 12345, "service": None},
    ],
    ids=["no process handles", "browser_pid zero", "process already gone"],
)
def test_close_survives_a_failing_quit(attributes):
    driver = mock.Mock(**attributes)
    driver.quit.side_effect = RuntimeError("quit failed")
    client = SeleniumClient(driver=driver)
    with mock.patch.object(os, "kill", wraps=os.kill) as patched:
        client.close()
    assert client._driver is None
    assert all(call.args[0] > 0 for call in patched.call_args_list)


# --- retries after the driver died ---------------------------------------------------


class FakeClient:
    """Just enough of SeleniumClient for retry_browser."""

    _wait_time = 0

    def __init__(self, failures, died=True, retry_after_crash=True):
        self.failures, self.died, self._retry_after_crash = failures, died, retry_after_crash
        self.calls, self.events = 0, []

    @retry_browser(max_retries=3)
    def load(self):
        self.calls += 1
        if self.calls <= self.failures:
            raise ProtocolError("Connection aborted.")
        return "page"

    def _driver_has_died(self, error):
        return self.died

    def _discard_driver(self):
        self.events.append("discard")

    def _initialize_driver(self):
        self.events.append("start")

    def _store_current_url(self):
        pass

    def _refresh_and_restore(self):
        self.events.append("refresh")

    def _reset_and_restore(self, url):
        self.events.append("reset")

    def _get_stored_url(self):
        return None


def test_crash_is_retried_once_in_a_new_browser():
    fake = FakeClient(failures=1)
    assert fake.load() == "page"
    assert (fake.calls, fake.events) == (2, ["discard", "start"])


def test_second_crash_raises():
    fake = FakeClient(failures=99)
    with pytest.raises(BrowserCrashed) as raised:
        fake.load()
    assert isinstance(raised.value.__cause__, ProtocolError)
    assert (fake.calls, fake.events) == (2, ["discard", "start", "discard"])


def test_crash_without_retry_raises_at_once():
    fake = FakeClient(failures=99, retry_after_crash=False)
    with pytest.raises(BrowserCrashed):
        fake.load()
    assert (fake.calls, fake.events) == (1, ["discard"])


def test_errors_from_a_live_driver_keep_the_progressive_retries():
    fake = FakeClient(failures=99, died=False)
    with pytest.raises(ProtocolError):
        fake.load()
    assert (fake.calls, fake.events) == (9, ["refresh", "reset"])


def test_driver_has_died():
    def client_with(process):
        client = SeleniumClient(driver=mock.Mock(spec=["service", "quit"]))
        client._driver.service = mock.Mock(process=process)
        return client

    finished = subprocess.Popen([sys.executable, "-c", "pass"])
    finished.wait()
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert client_with(finished)._driver_has_died(ProtocolError("gone"))
        assert not client_with(finished)._driver_has_died(WebDriverException("answered"))
        assert not client_with(running)._driver_has_died(ProtocolError("gone"))
        assert not client_with(None)._driver_has_died(ProtocolError("gone"))
    finally:
        running.kill()
        running.wait()
