"""Shared fixtures: a local HTTP server for test pages and Chrome clients."""

import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import pytest


@dataclass
class Page:
    """A canned HTTP response."""

    body: str | bytes = b""
    status: int = 200
    content_type: Optional[str] = "text/html"
    headers: Dict[str, str] = field(default_factory=dict)
    delay: float = 0.0
    content_length: bool = True  # False: the body ends when the connection closes


Route = Page | str | bytes | Callable[[int], Page]


class LocalSite:
    """
    Serve *routes* on 127.0.0.1 and record each request.

    A route is a :class:`Page`, a body (served as HTML with status 200), or a
    function that receives how many times the path was requested, counting this
    request, and returns a :class:`Page`.  Unknown paths answer 404.
    """

    def __init__(self, routes: Dict[str, Route]):
        self.routes = routes
        self.requests: List[Tuple[str, Dict[str, str]]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                site.requests.append((self.path, dict(self.headers)))
                path = urlsplit(self.path).path
                route = site.routes.get(path, Page(b"not found", status=404))
                if callable(route):
                    route = route(sum(1 for p, _ in site.requests if urlsplit(p).path == path))
                elif not isinstance(route, Page):
                    route = Page(route)
                body = route.body.encode() if isinstance(route.body, str) else route.body
                try:
                    time.sleep(route.delay)
                    self.send_response(route.status)
                    if route.content_type:
                        self.send_header("Content-Type", route.content_type)
                    for name, value in route.headers.items():
                        self.send_header(name, value)
                    if route.content_length:
                        self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass  # the client gave up, e.g. after a timeout

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, path: str = "/") -> str:
        return self.base + path

    def paths(self) -> List[str]:
        return [path for path, _ in self.requests]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture(scope="session")
def make_site():
    """Factory for :class:`LocalSite`; every site is shut down after the run."""
    sites: List[LocalSite] = []

    def make(routes: Dict[str, Route]) -> LocalSite:
        site = LocalSite(routes)
        sites.append(site)
        return site

    yield make
    for site in sites:
        site.close()


@pytest.fixture(scope="session")
def chrome():
    """Skip the test unless Chrome is installed."""
    from parsio.core.browser.utils import detect_chrome_path_and_version

    try:
        return detect_chrome_path_and_version()
    except RuntimeError as exc:
        pytest.skip(f"Chrome is not available: {exc}")


@pytest.fixture(scope="session")
def client(chrome):
    """
    A headless browser shared by the browser tests.

    Tests never run a second browser next to it.  Starting another client makes
    the next commands of a running one fail once with RemoteDisconnected, a
    known bug.
    """
    from parsio.core.browser import create_client

    browser = create_client()
    yield browser
    browser.close()


@pytest.fixture
def lax_client(client):
    """The shared browser, returning HTTP error pages instead of raising."""
    client._raise_on_http_error = False
    yield client
    client._raise_on_http_error = True
