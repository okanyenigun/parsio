"""Locators, Chrome detection and client setup; no browser is started."""

import os
from unittest import mock

import pytest
from selenium.webdriver.common.by import By

from parsio.core.browser import client as client_module
from parsio.core.browser import create_client, utils
from parsio.core.browser.client import SeleniumClient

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


def launch_arguments(make):
    """The arguments handed to undetected-chromedriver, without starting Chrome."""
    with mock.patch.object(client_module.uc, "Chrome") as chrome, mock.patch.object(
        client_module, "detect_chrome_path_and_version", return_value=("/detected/chrome", 150)
    ), mock.patch.object(client_module, "get_chrome_version", return_value=999):
        make(wait_time=0)
    kwargs = chrome.call_args.kwargs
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
