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

# Browser and driver failures. A dead chromedriver surfaces as a urllib3 or
# socket error rather than as a WebDriverException.
_BROWSER_ERRORS = (WebDriverException, HTTPError, ConnectionError, TimeoutError)
# WebDriver errors caused by bad input, which cannot succeed on another attempt.
_INPUT_ERRORS = (InvalidArgumentException, InvalidSelectorException)


def network_error_code(exc: BaseException) -> Optional[str]:
    """Return Chrome's ``net::ERR_*`` code if *exc* is a WebDriver error that
    carries one."""
    if not isinstance(exc, WebDriverException):
        return None
    match = re.search(r"net::ERR_\w+", exc.msg or "")
    return match.group() if match else None


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, _INPUT_ERRORS):
        return False
    if network_error_code(exc) == "net::ERR_NAME_NOT_RESOLVED":
        return False
    return isinstance(exc, _BROWSER_ERRORS)


def retry_browser(max_retries: int = 3, enable_progressive: bool = True):
    """
    Decorator that retries a method with progressive fallback strategies.

    Strategy:
    1. Normal retries
    2. After retries fail: refresh page and retry
    3. If still failing: reset driver and retry

    Only browser and driver failures are retried. Other exceptions, invalid
    selectors or arguments and unknown host names are raised immediately.
    Network errors get the normal retries only, since refreshing or restarting
    the browser does not help with them.

    Args:
        max_retries: Maximum number of retry attempts per strategy
        enable_progressive: Enable progressive fallback (refresh -> reset)
    """

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(self, *args, **kwargs) -> Any:
            last_exception = None

            def attempt_phase(label: str):
                """Return ``(True, result)`` on success, ``(False, None)`` once
                the attempts are used up."""
                nonlocal last_exception
                for attempt in range(max_retries):
                    try:
                        return True, func(self, *args, **kwargs)
                    except Exception as e:
                        if not _is_retryable(e):
                            raise
                        print(f"[WARN] Attempt {attempt + 1}{label} failed: {e}")
                        last_exception = e
                        if attempt < max_retries - 1:
                            time.sleep(self._wait_time * (attempt + 1))
                return False, None

            # Phase 1: Normal retries
            succeeded, result = attempt_phase("")
            if succeeded:
                return result

            if not enable_progressive or network_error_code(last_exception):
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
                    print(f"[WARN] Recovery{label} failed: {e}")
                    continue
                succeeded, result = attempt_phase(label)
                if succeeded:
                    return result

            raise last_exception

        return wrapper

    return decorator
