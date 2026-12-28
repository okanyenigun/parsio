"""
A patched chromedriver per Chrome version, shared by every client.

Left to itself, undetected-chromedriver deletes its chromedriver and downloads
a new one each time a browser starts, always at the same path.  A chromedriver
still running from the deleted file crashes on its next error: it cannot read
its own binary to write the stack trace that comes with every error response.
So a second client, or a restart after a crash, crashed every other client in
the process.

Instead, parsio downloads chromedriver once per Chrome major version into its
own cache, patches it the way undetected-chromedriver does, and hands that path
to ``uc.Chrome``.  A file in the cache is never deleted or rewritten, since a
chromedriver may be running from it; another Chrome version gets another file.
"""

import json
import logging
import os
import platform
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional
from urllib.request import urlopen

from undetected_chromedriver.patcher import Patcher

logger = logging.getLogger(__name__)

# Chrome for Testing: the latest chromedriver of each Chrome milestone (115+).
MILESTONES_URL = (
    "https://googlechromelabs.github.io/chrome-for-testing/"
    "latest-versions-per-milestone-with-downloads.json"
)
# Chrome for Testing starts at 115; undetected-chromedriver fetches older
# chromedrivers from elsewhere, so those are left to it.
FIRST_MILESTONE = 115
_DOWNLOAD_TIMEOUT = 60  # seconds per network read

_thread_lock = threading.Lock()


def cache_dir() -> Path:
    """The folder that holds parsio's chromedrivers."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
        return Path(base, "parsio", "Cache", "chromedriver")
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "parsio" / "chromedriver"
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base, "parsio", "chromedriver")


def patched_chromedriver(version_main: int, root: Optional[Path] = None) -> Optional[str]:
    """
    Return the path of a patched chromedriver for Chrome *version_main*,
    downloading and patching it the first time.

    Threads and processes starting a browser at the same time wait for one
    download.  Returns ``None`` for Chrome 114 and older, whose chromedriver
    undetected-chromedriver fetches itself.

    :raises RuntimeError: The chromedriver could not be downloaded or patched.
    """
    if version_main < FIRST_MILESTONE:
        return None
    folder = (root or cache_dir()) / str(version_main)
    path = folder / _exe_name()
    if path.exists():  # only ever created complete, by the rename below
        return str(path)

    folder.mkdir(parents=True, exist_ok=True)
    with _thread_lock, _file_lock(folder / ".lock"):
        if not path.exists():  # another thread or process may have just made it
            _download(version_main, path)
    return str(path)


def _exe_name() -> str:
    return "chromedriver.exe" if sys.platform == "win32" else "chromedriver"


def _platform_name() -> str:
    """Chrome for Testing's name for this platform."""
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    if sys.platform == "win32":
        return "win64" if machine in ("amd64", "x86_64") else "win32"
    if sys.platform == "darwin":
        return "mac-arm64" if arm else "mac-x64"
    return "linux-arm64" if arm else "linux64"


def _download(version_main: int, path: Path) -> None:
    """Download, unpack and patch the chromedriver for *version_main* to *path*."""
    try:
        with urlopen(MILESTONES_URL, timeout=_DOWNLOAD_TIMEOUT) as response:
            milestones = json.load(response)["milestones"]
        release = milestones[str(version_main)]
        platform_name = _platform_name()
        url = next(
            d["url"]
            for d in release["downloads"]["chromedriver"]
            if d["platform"] == platform_name
        )
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        raise RuntimeError(
            f"No chromedriver found for Chrome {version_main} on {_platform_name()} "
            f"in Chrome for Testing ({exc!r}). Pass driver_executable_path to use "
            "your own."
        ) from exc

    logger.info(
        "Downloading chromedriver %s for Chrome %s", release["version"], version_main
    )
    suffix = ".exe" if sys.platform == "win32" else ""
    # Built beside the target, so that the final rename stays on one file system.
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".chromedriver-", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as out, tempfile.TemporaryFile() as archive:
            with urlopen(url, timeout=_DOWNLOAD_TIMEOUT) as response:
                shutil.copyfileobj(response, archive)
            with zipfile.ZipFile(archive) as zf:
                member = next(
                    name for name in zf.namelist() if name.rsplit("/", 1)[-1] == _exe_name()
                )
                with zf.open(member) as binary:
                    shutil.copyfileobj(binary, out)

        patcher = Patcher(executable_path=temp, version_main=version_main)
        patcher.patch_exe()
        if not patcher.is_binary_patched():
            # undetected-chromedriver would rewrite it on every start, which
            # fails while another chromedriver runs from it.
            raise RuntimeError(f"Could not patch chromedriver {release['version']}")
        os.chmod(temp, 0o755)
        os.replace(temp, path)
    except Exception as exc:
        try:
            os.remove(temp)
        except OSError:
            pass
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(
            f"Could not download chromedriver {release['version']} from {url}: {exc!r}"
        ) from exc


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on *path* across processes."""
    with open(path, "a+b") as fh:
        if sys.platform == "win32":
            import msvcrt

            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
