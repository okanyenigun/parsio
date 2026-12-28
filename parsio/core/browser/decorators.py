import logging
import re
import time
from functools import wraps
from typing import Callable, Any, Optional
from selenium.common.exceptions import (
    InvalidArgumentException,
    InvalidSelectorException,
    WebDriverException,
)
from urllib3.exceptions import HTTPError

logger = logging.getLogger(__name__)

# Browser and driver failures. A dead chromedriver surfaces as a urllib3 or
# socket error rather than as a WebDriverException.
_BROWSER_ERRORS = (WebDriverException, HTTPError, ConnectionError, TimeoutError)
# WebDriver errors caused by bad input, which cannot succeed on another attempt.
_INPUT_ERRORS = (InvalidArgumentException, InvalidSelectorException)


class BrowserCrashed(Exception):
    """Raised by :func:`retry_browser` when the driver died and the call is not
    retried.  The dead driver has been discarded; ``__cause__`` is the error."""


def error_summary(exc: BaseException) -> str:
    """*exc* on one line, without the stack trace chromedriver appends."""
    text = (exc.msg if isinstance(exc, WebDriverException) else str(exc)) or ""
    first_line = text.strip().split("\n", 1)[0]
    name = type(exc).__name__
    return f"{name}: {first_line}" if first_line else name


def network_error_code(exc: BaseException) -> Optional[str]:
    """Return Chrome's ``net::ERR_*`` code if *exc* is a WebDriver error that
    carries one."""
    if not isinstance(exc, WebDriverException):
        return None
    match = re.search(r"net::ERR_\w+", exc.msg or "")
    return match.group() if match else None


def page_timed_out(exc: BaseException) -> bool:
    """Whether *exc* is chromedriver's ``timeout:`` error: the page did not
    load within the page-load timeout, or its renderer stopped answering.

    A ``TimeoutException`` from ``WebDriverWait`` (an element that did not
    appear) carries no such message and does not count.
    """
    if getattr(exc, "page_timed_out", False):
        return True  # guard.PageTimedOut
    return isinstance(exc, WebDriverException) and (exc.msg or "").lstrip().startswith(
        "timeout:"
    )


def _is_page_problem(exc: BaseException) -> bool:
    """Whether *exc* comes from the page or the network rather than from the
    browser, so that refreshing the page or restarting the browser cannot
    help."""
    return bool(network_error_code(exc)) or page_timed_out(exc)


def _is_final(exc: BaseException) -> bool:
    """Whether the page hangs or has used up its time (``guard.PageTimedOut``)."""
    return getattr(exc, "final", False) is True


def _is_retryable(exc: BaseException) -> bool:
    if _is_final(exc):
        return False
    if isinstance(exc, _INPUT_ERRORS):
        return False
    if network_error_code(exc) == "net::ERR_NAME_NOT_RESOLVED":
        return False
    return isinstance(exc, _BROWSER_ERRORS)


def retry_browser(
    max_retries: int = 3,
    enable_progressive: bool = True,
    retries_attr: Optional[str] = None,
):
    """
    Decorator that retries a method with progressive fallback strategies.

    Strategy:
    1. Normal retries
    2. After retries fail: refresh page and retry
    3. If still failing: reset driver and retry

    Only browser and driver failures are retried. Other exceptions, invalid
    selectors or arguments and unknown host names are raised immediately.
    Network errors and page timeouts get the normal retries only, since
    refreshing or restarting the browser does not help with them.

    When the driver process has died (the instance's ``_driver_has_died`` says
    so), the session cannot be retried or refreshed. The driver is discarded,
    and unless ``_retry_after_crash`` is false, a new browser is started for one
    more attempt. If that crashes too, or retrying is off, :class:`BrowserCrashed`
    is raised.

    Args:
        max_retries: Number of attempts per strategy
        enable_progressive: Enable progressive fallback (refresh -> reset)
        retries_attr: Name of an instance attribute holding a number of
            retries. When given, each strategy makes that many attempts plus
            one, instead of ``max_retries``.
    """

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(self, *args, **kwargs) -> Any:
            last_exception = None
            crashed = False
            per_phase = (
                max_retries if retries_attr is None else getattr(self, retries_attr) + 1
            )

            def attempt_phase(label: str, attempts: int = per_phase):
                """Return ``(True, result)`` on success, ``(False, None)`` once
                the attempts are used up or the driver has died."""
                nonlocal last_exception, crashed
                for attempt in range(attempts):
                    try:
                        return True, func(self, *args, **kwargs)
                    except Exception as e:
                        if not _is_retryable(e):
                            raise
                        logger.warning(
                            "Attempt %d%s failed: %s", attempt + 1, label, error_summary(e)
                        )
                        last_exception = e
                        has_died = getattr(self, "_driver_has_died", None)
                        if has_died is not None and has_died(e):
                            crashed = True
                            return False, None  # the session is gone for good
                        if attempt < attempts - 1:
                            sleep = getattr(self, "_sleep", time.sleep)
                            sleep(self._wait_time * (attempt + 1))
                return False, None

            def after_crash() -> Any:
                """Discard the dead driver and, if allowed, try once more in a
                new browser."""
                nonlocal crashed
                self._discard_driver()
                if getattr(self, "_retry_after_crash", True):
                    logger.warning("The browser crashed; trying once more in a new one")
                    crashed = False
                    self._initialize_driver()
                    succeeded, result = attempt_phase(" in a new browser", 1)
                    if succeeded:
                        return result
                    if not crashed:
                        raise last_exception
                    self._discard_driver()
                raise BrowserCrashed() from last_exception

            # Phase 1: Normal retries
            succeeded, result = attempt_phase("")
            if succeeded:
                return result
            if crashed:
                return after_crash()

            if not enable_progressive or _is_page_problem(last_exception):
                raise last_exception

            def refresh() -> None:  # Phase 2
                self._store_current_url()
                self._refresh_and_restore()

            def reset() -> None:  # Phase 3
                self._reset_and_restore(self._get_stored_url())

            for label, recover in (
                (" after refresh", refresh),
                (" after reset", reset),
            ):
                try:
                    recover()
                except Exception as e:
                    if _is_final(e):
                        raise
                    logger.warning("Recovery%s failed: %s", label, error_summary(e))
                    continue
                succeeded, result = attempt_phase(label)
                if succeeded:
                    return result
                if crashed:
                    return after_crash()

            raise last_exception

        return wrapper

    return decorator
