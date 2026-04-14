import re
import subprocess
from sys import platform
from selenium.webdriver.common.by import By
from typing import Tuple, Dict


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
            import os

            if os.path.exists(p):
                path = p
                print(f"Using Chrome path: {path}")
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
            if subprocess.run(["which", p], capture_output=True).returncode == 0:
                path = p
                break
        if not path:
            raise RuntimeError("Chrome/Chromium not found on Linux system")
    elif platform == "win32":
        path = r"C:\Users\%USERNAME%\AppData\Local\Google\Chrome SxS\Application\chrome.exe"
    else:
        raise RuntimeError("Unsupported OS")

    try:
        output = subprocess.check_output([path, "--version"], stderr=subprocess.STDOUT)
        ver_str = output.decode().strip()
        full = re.search(r"(\d+\.\d+\.\d+\.\d+)", ver_str).group(1)
        version_main = int(full.split(".")[0])
        return path, version_main
    except Exception as e:
        raise RuntimeError(f"Failed to get version from {path}: {e}")


# Public locator type: (strategy, value) where strategy is a plain string.
# Supported strategies: "css", "id", "xpath", "tag", "class", "name",
#                       "link", "partial_link"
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


def to_selenium(locator: Locator) -> Tuple[str, str]:
    """Convert a user-friendly ``(strategy, value)`` locator to a Selenium ``(By, value)`` tuple."""
    strategy, value = locator
    by = _BY_MAP.get(strategy.lower())
    if by is None:
        raise ValueError(
            f"Unknown locator strategy {strategy!r}. Supported: {', '.join(_BY_MAP)}"
        )
    return by, value
