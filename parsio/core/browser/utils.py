import logging
import os
import re
import subprocess
from sys import platform
from selenium.webdriver.common.by import By
from typing import Tuple, Dict, List, Optional

logger = logging.getLogger(__name__)


def detect_chrome_path_and_version() -> Tuple[str, int]:
    """Returns tuple of (path, version_main) for Chrome/Canary"""
    if platform == "darwin":
        # Try Canary first, fall back to regular Chrome
        possible_paths = [
            "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
        path = None
        for p in possible_paths:
            if os.path.exists(p):
                path = p
                logger.debug("Using Chrome path: %s", path)
                break
        if not path:
            raise RuntimeError("Chrome/Chrome Canary not found on macOS")
    elif platform.startswith("linux"):
        # Chrome Canary is not available for Linux, use regular Chrome
        possible_paths = [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium-browser",
            "/usr/bin/chromium",
        ]
        path = None
        for p in possible_paths:
            if subprocess.run(["which", p], capture_output=True, check=False).returncode == 0:
                path = p
                break
        if not path:
            raise RuntimeError("Chrome/Chromium not found on Linux system")
    elif platform == "win32":
        path = next((p for p in _windows_chrome_paths() if os.path.exists(p)), None)
        if not path:
            raise RuntimeError("Chrome/Chrome Canary not found on Windows")
    else:
        raise RuntimeError("Unsupported OS")

    return path, get_chrome_version(path)


def _windows_chrome_paths() -> List[str]:
    """Standard Windows install locations, Canary first."""
    installs = (
        ("LOCALAPPDATA", "Chrome SxS"),
        ("PROGRAMFILES", "Chrome"),
        ("PROGRAMFILES(X86)", "Chrome"),
        ("LOCALAPPDATA", "Chrome"),
    )
    return [
        os.path.join(os.environ[variable], "Google", name, "Application", "chrome.exe")
        for variable, name in installs
        if os.environ.get(variable)
    ]


def _windows_chrome_version(path: str) -> int:
    """
    Read the major version from the folder (or ``.manifest`` file) named after
    it beside the executable.  ``chrome.exe --version`` prints nothing on Windows.
    """
    directory = os.path.dirname(os.path.abspath(path))
    versions = sorted(
        tuple(int(part) for part in match.group(1).split("."))
        for entry in os.listdir(directory)
        if (match := re.fullmatch(r"(\d+\.\d+\.\d+\.\d+)(\.manifest)?", entry))
    )
    if not versions:
        raise RuntimeError("no version folder beside the executable")
    # While an update awaits a restart, the new version sits beside the current
    # one and its executable is called new_chrome.exe.
    update_pending = os.path.exists(os.path.join(directory, "new_chrome.exe"))
    current = versions[-2] if update_pending and len(versions) > 1 else versions[-1]
    return current[0]


def get_chrome_version(path: str) -> int:
    """Return the major version of the Chrome binary at *path*."""
    try:
        if platform == "win32":
            return _windows_chrome_version(path)
        output = subprocess.check_output([path, "--version"], stderr=subprocess.STDOUT)
        ver_str = output.decode().strip()
        full = re.search(r"(\d+\.\d+\.\d+\.\d+)", ver_str).group(1)
        return int(full.split(".")[0])
    except Exception as e:
        raise RuntimeError(f"Failed to get version from {path}: {e}")


# Public locator type: (strategy, value) where strategy is a plain string.
# Supported strategies: "css", "id", "xpath", "tag", "class", "name",
#                       "link", "partial_link"
# Selenium's names are accepted as aliases: "css_selector", "tag_name",
# "class_name", "link_text", "partial_link_text". Spaces may replace the
# underscores, so the ``selenium.webdriver.common.by.By`` constants work too.
Locator = Tuple[str, str]

_BY_MAP: Dict[str, str] = {
    "css": By.CSS_SELECTOR,
    "id": By.ID,
    "xpath": By.XPATH,
    "tag": By.TAG_NAME,
    "class": By.CLASS_NAME,
    "name": By.NAME,
    "link": By.LINK_TEXT,
    "partial_link": By.PARTIAL_LINK_TEXT,
}

_ALIASES: Dict[str, str] = {
    "css_selector": "css",
    "tag_name": "tag",
    "class_name": "class",
    "link_text": "link",
    "partial_link_text": "partial_link",
}


def lookup_by(strategy: str) -> Optional[str]:
    """Return the Selenium ``By`` value for a strategy name, or ``None``."""
    key = strategy.lower().replace(" ", "_")
    return _BY_MAP.get(_ALIASES.get(key, key))


def _has_class(name: str) -> str:
    """CSS selector for one class name, safe for characters such as ``:``."""
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'[class~="{escaped}"]'


def to_selenium(locator: Locator) -> Tuple[str, str]:
    """
    Convert a user-friendly ``(strategy, value)`` locator to a Selenium
    ``(By, value)`` tuple.  A ``"class"`` value holding several space-separated
    names matches elements that have all of them.

    :raises ValueError: The strategy is not supported.
    """
    strategy, value = locator
    by = lookup_by(strategy)
    if by is None:
        raise ValueError(
            f"Unknown locator strategy {strategy!r}. Supported: "
            f"{', '.join([*_BY_MAP, *_ALIASES])}"
        )
    if by == By.CLASS_NAME and len(value.split()) > 1:
        # Selenium rejects compound class names.
        return By.CSS_SELECTOR, "".join(_has_class(name) for name in value.split())
    return by, value
