import time
from functools import wraps
from typing import Callable, Any


def retry_browser(max_retries: int = 3, enable_progressive: bool = True):
    """
    Decorator that retries a method with progressive fallback strategies.

    Strategy:
    1. Normal retries
    2. After retries fail: refresh page and retry
    3. If still failing: reset driver and retry

    Args:
        max_retries: Maximum number of retry attempts per strategy
        enable_progressive: Enable progressive fallback (refresh -> reset)
    """

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(self, *args, **kwargs) -> Any:
            last_exception = None

            # Phase 1: Normal retries
            for attempt in range(max_retries):
                try:
                    return func(self, *args, **kwargs)
                except Exception as e:
                    print(f"[WARN] Attempt {attempt + 1} failed: {e}")
                    last_exception = e
                    if attempt < max_retries - 1:
                        time.sleep(self._wait_time * (attempt + 1))

            if not enable_progressive:
                raise last_exception

            # Phase 2: Refresh page and retry
            try:
                self._store_current_url()
                self._refresh_and_restore()

                for attempt in range(max_retries):
                    try:
                        return func(self, *args, **kwargs)
                    except Exception as e:
                        print(f"[WARN] Attempt {attempt + 1} after refresh failed: {e}")
                        last_exception = e
                        if attempt < max_retries - 1:
                            time.sleep(self._wait_time * (attempt + 1))
            except Exception:
                pass

            # Phase 3: Reset driver and retry
            try:
                stored_url = self._get_stored_url()
                self._reset_and_restore(stored_url)

                for attempt in range(max_retries):
                    try:
                        return func(self, *args, **kwargs)
                    except Exception as e:
                        print(f"[WARN] Attempt {attempt + 1} after reset failed: {e}")
                        last_exception = e
                        if attempt < max_retries - 1:
                            time.sleep(self._wait_time * (attempt + 1))
            except Exception:
                pass

            raise last_exception

        return wrapper

    return decorator
