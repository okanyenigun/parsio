"""Time limits for the WebDriver commands of a client, and the errors they raise."""

import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.remote.command import Command

from .decorators import page_timed_out

# Commands that load a page. Their timeout says nothing about the page being
# unusable for good, and go_to handles it.
_LOAD_COMMANDS = (Command.GET, Command.REFRESH, Command.GO_BACK, Command.GO_FORWARD)


class NavigationError(WebDriverException):
    """
    Raised when a page cannot be loaded: an HTTP 4xx/5xx response, a network,
    TLS or redirect failure, a URL that opens no page (a download or an empty
    response), a page that does not load or answer in time, or a browser crash.

    :ivar url: The requested URL.
    :ivar status: HTTP status code, or ``None`` when there was no HTTP error
        response.
    """

    def __init__(self, url: str, reason: str, status: Optional[int] = None):
        super().__init__(f"{reason} while loading {url!r}")
        self.url = url
        self.status = status


class PageTimedOut(NavigationError, TimeoutException):
    """
    A page that stopped answering, or that used up ``max_page_time``.  Also a
    ``TimeoutException``, which is what a page that hangs used to raise.

    :ivar final: Trying the page again is pointless.
    """

    page_timed_out = True

    def __init__(self, url: str, final: bool = False):
        super().__init__(url, "timed out")
        self.final = final


class PageGuard:
    """
    Runs every command of a driver under the time limit of the current page.

    A command that is still running at the limit cannot be cancelled, so its
    chromedriver is killed from a timer thread, which works from any calling
    thread, and the browser is shut down.  The guard is then :attr:`broken` and
    refuses commands until :meth:`attach` is called with a new driver.

    It holds no reference to the client, so that a client that is dropped
    without being closed is still cleaned up at once.
    """

    def __init__(self, max_page_time: Optional[float] = None):
        self._max_page_time = max_page_time
        self._url = "the page"
        self._deadline: Optional[float] = None
        self._limit: Optional[float] = None
        self.clock_started = False
        #: A command timed out: the page may have hung, or was just slow.
        self.suspect = False
        #: The browser was shut down because it stopped answering.
        self.broken = False

    ######## Page clock ########

    def new_page(self, url: Optional[str] = None) -> None:
        """Forget the clock of the previous page."""
        self._url = url or "the page"
        self._deadline = None
        self.clock_started = False

    def start_clock(self) -> None:
        self.clock_started = True
        if self._max_page_time is not None:
            self._deadline = time.monotonic() + self._max_page_time

    def remaining(self) -> Optional[float]:
        """Seconds left for the page, or ``None`` without a limit."""
        return None if self._deadline is None else self._deadline - time.monotonic()

    def require(self, seconds: float = 0) -> None:
        """Raise :class:`PageTimedOut` unless more than *seconds* are left."""
        remaining = self.remaining()
        if remaining is not None and remaining <= seconds:
            raise PageTimedOut(self._url, final=True)

    def sleep(self, seconds: float) -> None:
        """``time.sleep`` that ends with :class:`PageTimedOut` at the limit."""
        remaining = self.remaining()
        if remaining is None:
            time.sleep(seconds)
            return
        if seconds < remaining:
            time.sleep(seconds)
            return
        time.sleep(max(0, remaining))
        # Not left to the clock: on Windows it can still be a tick short of the
        # deadline here, and the next command would get those few milliseconds.
        self._deadline = float("-inf")
        self.require()

    ######## Commands ########

    def attach(self, driver: Any) -> None:
        """Run the commands of *driver*, and of its elements, through the guard."""
        self.suspect = self.broken = False
        original = getattr(driver, "execute", None)
        if original is None:
            return  # not a WebDriver, nothing to run

        def execute(command: str, params: Optional[dict] = None) -> Any:
            return self._run(driver, command, lambda: original(command, params))

        driver.execute = execute

    @contextmanager
    def limit(self, seconds: float) -> Iterator[None]:
        """Limit each command in the block to *seconds*."""
        self._limit = seconds
        try:
            yield
        finally:
            self._limit = None

    def shut_down(self, driver: Any) -> None:
        """Close a browser that no longer answers."""
        self.broken = True
        try:
            driver.quit()
        except Exception:
            pass

    def _run(self, driver: Any, command: str, call: Callable[[], Any]) -> Any:
        if command == Command.QUIT:
            return call()
        if self.broken:
            raise PageTimedOut(self._url, final=True)
        self.require()

        limits = [s for s in (self.remaining(), self._limit) if s is not None]
        watchdog = _Watchdog(driver, min(limits)) if limits else None
        error: Optional[Exception] = None
        result = None
        try:
            result = call()
        except Exception as exc:
            error = exc
        finally:
            expired = watchdog is not None and watchdog.stop()

        if expired:
            self.shut_down(driver)
            raise PageTimedOut(self._url, final=True) from error
        if error is None:
            return result
        if page_timed_out(error):
            self.suspect = True
            if command not in _LOAD_COMMANDS:
                raise PageTimedOut(self._url) from error
        raise error


class _Watchdog:
    """Kills the chromedriver of *driver* after *seconds* unless stopped first."""

    def __init__(self, driver: Any, seconds: float):
        self._driver = driver
        self._lock = threading.Lock()
        self._stopped = False
        self._expired = False
        self._timer = threading.Timer(max(0, seconds), self._expire)
        self._timer.daemon = True
        self._timer.start()

    def stop(self) -> bool:
        """Stop waiting and return whether the time had run out."""
        self._timer.cancel()
        with self._lock:
            self._stopped = True
            return self._expired

    def _expire(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._expired = True
            try:
                self._driver.service.process.kill()
            except (AttributeError, OSError):
                pass  # not a local chromedriver, or already gone
