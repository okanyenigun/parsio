"""parsio's shared chromedriver cache; nothing is downloaded and no browser is started."""

import io
import json
import os
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from unittest import mock

import pytest

from parsio.core.browser import chromedriver

ROOT = Path(__file__).resolve().parent.parent
VERSION = "156.0.8078.80"
ZIP_URL = f"https://example.test/{VERSION}/chromedriver-linux64.zip"
# The block undetected-chromedriver replaces, and its marker for a patched binary.
UNPATCHED = b"\x7fELF...{window.cdc_adoQpoasnfa76pfcZLmcfl_Array=1;}...end"
EXE = "chromedriver.exe" if sys.platform == "win32" else "chromedriver"


def zipped(binary: bytes, member: str = f"chromedriver-linux64/{EXE}") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(member, binary)
    return buffer.getvalue()


class FakeNetwork:
    """Serve Chrome for Testing's milestone index and a chromedriver zip."""

    def __init__(self, binary=UNPATCHED, milestones=None, member=None):
        if milestones is None:
            milestones = {
                "156": {
                    "version": VERSION,
                    "downloads": {
                        "chromedriver": [
                            {"platform": "win64", "url": "https://example.test/win64.zip"},
                            {"platform": "linux64", "url": ZIP_URL},
                        ]
                    },
                }
            }
        self.index = json.dumps({"milestones": milestones}).encode()
        self.archive = zipped(binary, *([member] if member else []))
        self.urls = []
        self.fail_download = False

    def urlopen(self, url, timeout):
        self.urls.append(url)
        if url == chromedriver.MILESTONES_URL:
            return io.BytesIO(self.index)
        if self.fail_download:
            raise OSError("connection reset")
        return io.BytesIO(self.archive)


@pytest.fixture
def network():
    fake = FakeNetwork()
    with mock.patch.object(chromedriver, "urlopen", fake.urlopen), mock.patch.object(
        chromedriver, "_platform_name", return_value="linux64"
    ):
        yield fake


def leftovers(folder: Path):
    return sorted(p.name for p in folder.iterdir() if p.name not in (EXE, ".lock"))


def test_downloads_and_patches_once(tmp_path, network):
    path = chromedriver.patched_chromedriver(156, root=tmp_path)

    assert path == str(tmp_path / "156" / EXE)
    content = Path(path).read_bytes()
    assert b"undetected chromedriver" in content
    assert b"window.cdc_" not in content
    if sys.platform != "win32":
        assert os.access(path, os.X_OK)
    assert network.urls == [chromedriver.MILESTONES_URL, ZIP_URL]

    assert chromedriver.patched_chromedriver(156, root=tmp_path) == path
    assert len(network.urls) == 2  # nothing downloaded the second time
    assert leftovers(tmp_path / "156") == []


def test_an_existing_chromedriver_is_never_rewritten(tmp_path, network):
    existing = tmp_path / "156" / EXE
    existing.parent.mkdir()
    existing.write_bytes(b"running")
    before = existing.stat().st_mtime_ns

    assert chromedriver.patched_chromedriver(156, root=tmp_path) == str(existing)
    assert existing.read_bytes() == b"running"
    assert existing.stat().st_mtime_ns == before
    assert network.urls == []


def test_each_chrome_version_gets_its_own_file(tmp_path, network):
    network.index = json.dumps(
        {
            "milestones": {
                m: {"version": f"{m}.0.1.2", "downloads": {"chromedriver": [
                    {"platform": "linux64", "url": ZIP_URL}]}}
                for m in ("156", "157")
            }
        }
    ).encode()
    old = chromedriver.patched_chromedriver(156, root=tmp_path)
    new = chromedriver.patched_chromedriver(157, root=tmp_path)
    assert old != new
    assert Path(old).exists() and Path(new).exists()


def test_threads_starting_together_share_one_download(tmp_path, network):
    barrier = threading.Barrier(5)
    paths = []

    def start():
        barrier.wait()
        paths.append(chromedriver.patched_chromedriver(156, root=tmp_path))

    threads = [threading.Thread(target=start) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(set(paths)) == 1 and len(paths) == 5
    assert network.urls.count(ZIP_URL) == 1


def test_processes_starting_together_share_one_download(tmp_path):
    """The file lock: each process stands in a slow download that logs itself."""
    log = tmp_path / "log"
    script = f"""
import os, sys, time
sys.path.insert(0, {str(ROOT)!r})
from pathlib import Path
from parsio.core.browser import chromedriver

def download(version_main, path):
    with open({str(log)!r}, "a") as f:
        f.write("start\\n")
    time.sleep(0.5)
    path.write_bytes(b"driver")
    with open({str(log)!r}, "a") as f:
        f.write("end\\n")

chromedriver._download = download
print(chromedriver.patched_chromedriver(156, root=Path({str(tmp_path / "cache")!r})))
"""
    processes = [
        subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
        for _ in range(3)
    ]
    outputs = {p.communicate(timeout=60)[0].strip() for p in processes}
    assert all(p.returncode == 0 for p in processes)
    assert outputs == {str(tmp_path / "cache" / "156" / EXE)}
    assert log.read_text().split() == ["start", "end"]


def test_chrome_114_and_older_are_left_to_undetected_chromedriver(tmp_path, network):
    assert chromedriver.patched_chromedriver(114, root=tmp_path) is None
    assert network.urls == []
    assert list(tmp_path.iterdir()) == []


def test_unknown_milestone(tmp_path, network):
    with pytest.raises(RuntimeError, match="No chromedriver found for Chrome 999"):
        chromedriver.patched_chromedriver(999, root=tmp_path)
    assert leftovers(tmp_path / "999") == []


def test_failed_download_leaves_nothing_and_is_tried_again(tmp_path, network):
    network.fail_download = True
    with pytest.raises(RuntimeError, match="Could not download chromedriver"):
        chromedriver.patched_chromedriver(156, root=tmp_path)
    assert leftovers(tmp_path / "156") == []
    assert not (tmp_path / "156" / EXE).exists()

    network.fail_download = False
    assert Path(chromedriver.patched_chromedriver(156, root=tmp_path)).exists()


def test_binary_that_cannot_be_patched_is_not_kept(tmp_path):
    fake = FakeNetwork(binary=b"\x7fELF no injection block")
    with mock.patch.object(chromedriver, "urlopen", fake.urlopen), mock.patch.object(
        chromedriver, "_platform_name", return_value="linux64"
    ), pytest.raises(RuntimeError, match="Could not patch"):
        chromedriver.patched_chromedriver(156, root=tmp_path)
    assert leftovers(tmp_path / "156") == []
    assert not (tmp_path / "156" / EXE).exists()


def test_archive_without_chromedriver(tmp_path):
    fake = FakeNetwork(member="chromedriver-linux64/LICENSE")
    with mock.patch.object(chromedriver, "urlopen", fake.urlopen), mock.patch.object(
        chromedriver, "_platform_name", return_value="linux64"
    ), pytest.raises(RuntimeError, match="Could not download"):
        chromedriver.patched_chromedriver(156, root=tmp_path)
    assert leftovers(tmp_path / "156") == []


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("linux", "x86_64", "linux64"),
        ("linux", "aarch64", "linux-arm64"),
        ("darwin", "arm64", "mac-arm64"),
        ("darwin", "x86_64", "mac-x64"),
        ("win32", "AMD64", "win64"),
        ("win32", "x86", "win32"),
    ],
)
def test_platform_name(system, machine, expected):
    with mock.patch.object(chromedriver.sys, "platform", system), mock.patch.object(
        chromedriver.platform, "machine", return_value=machine
    ):
        assert chromedriver._platform_name() == expected


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="Linux cache folder")
def test_cache_dir_follows_xdg_cache_home(tmp_path):
    with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(tmp_path)}):
        assert chromedriver.cache_dir() == tmp_path / "parsio" / "chromedriver"
