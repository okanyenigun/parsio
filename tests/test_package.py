"""Package metadata and public imports."""

import importlib
import importlib.metadata
import inspect
import subprocess
import sys
from pathlib import Path

import pytest

import parsio
from parsio import core
from parsio.core import browser, html

ROOT = Path(__file__).resolve().parent.parent


def test_version_matches_installed_metadata():
    assert parsio.__version__ == importlib.metadata.version("parsio")


def test_version_has_a_changelog_section():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{parsio.__version__}]" in changelog


def _defined_in(package: str, modules):
    """Public functions and classes defined in the given modules of *package*."""
    found = {}
    for name in modules:
        module = importlib.import_module(f"{package}.{name}")
        found.update(
            {
                attr: obj
                for attr, obj in vars(module).items()
                if not attr.startswith("_")
                and (inspect.isfunction(obj) or inspect.isclass(obj))
                and obj.__module__ == module.__name__
            }
        )
    return found


@pytest.mark.parametrize(
    ("package", "expected"),
    [
        (html, _defined_in("parsio.core.html", ["content", "download", "use_cases"])),
        (
            browser,
            {
                **_defined_in("parsio.core.browser", ["use_cases"]),
                "NavigationError": browser.NavigationError,
            },
        ),
    ],
    ids=["html", "browser"],
)
def test_subpackage_exports_every_public_name(package, expected):
    assert sorted(package.__all__) == sorted(expected)
    for name, obj in expected.items():
        assert getattr(package, name) is obj


def test_core_reexports_both_subpackages():
    assert sorted(core.__all__) == sorted(html.__all__ + browser.__all__)
    assert len(set(core.__all__)) == len(core.__all__)
    for module in (html, browser):
        for name in module.__all__:
            assert getattr(core, name) is getattr(module, name)


@pytest.mark.parametrize(
    "statement",
    [
        "from parsio.core import extract_text_content, create_client",
        "import parsio.core.html.use_cases",
        "import parsio.core.html.helpers",
        "import parsio.core.html.download",
        "import parsio.core.browser.use_cases",
        "import parsio.core.browser.helpers",
        "import parsio.core.browser.client",
    ],
)
def test_module_imports_in_a_fresh_interpreter(statement):
    """Catches import cycles that depend on what was imported first."""
    subprocess.run(
        [sys.executable, "-W", "error::SyntaxWarning", "-c", statement], check=True
    )
