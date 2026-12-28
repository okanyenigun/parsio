import logging
import os
import signal
import subprocess
import time
import undetected_chromedriver as uc
from selenium.common.exceptions import (
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from typing import Any, Callable, Optional, List, Tuple
from .chromedriver import patched_chromedriver
from .decorators import (
    BrowserCrashed,
    error_summary,
    network_error_code,
    page_timed_out,
    retry_browser,
)
from .guard import NavigationError, PageGuard, PageTimedOut
from .utils import (
    detect_chrome_path_and_version,
    get_chrome_version,
    to_selenium,
)


logger = logging.getLogger(__name__)

# Seconds a page that has already timed out once gets to answer a trivial script.
_ANSWER_TIME = 5
# Rough time a browser takes to start; none is started with less left for a page.
_START_TIME = 5


class SeleniumClient:
    """
    A Chrome browser driven through undetected-chromedriver.

    :param driver: An existing ``uc.Chrome`` to use instead of starting one.
        ``page_load_timeout`` is not applied to it, only to browsers the client
        starts itself.
    :param headless: Start Chrome without a window.
    :param wait_time: Base delay in seconds after navigation and between
        retries.
    :param timeout: Seconds to wait for an element in :meth:`click` and
        :meth:`wait_for_element`. It does not limit page loads.
    :param page_load_timeout: Seconds a page may take to load in :meth:`go_to`
        before the attempt fails. Applied to every browser the client starts,
        including after a restart or a crash.
    :param navigation_retries: How many times :meth:`go_to` tries a failed page
        load again (default 2, so up to 3 attempts). A page that times out or a
        network error gets only these retries, then raises
        :class:`NavigationError`. A browser failure gets them again after
        refreshing the page, and again after restarting the browser.
    :param raise_on_http_error: Raise :class:`NavigationError` for a 4xx/5xx
        response; when off, the page is kept and its status is in
        :attr:`last_status`.
    :param retry_after_crash: When a page crashes the browser, try it once more
        in a new browser before raising :class:`NavigationError`.
    :param binary_location: Chrome or Chromium executable; found automatically
        when not given.
    :param version_main: Major version of that executable, if it cannot be
        determined from it.
    :param driver_executable_path: A chromedriver to use. By default the client
        downloads the latest chromedriver for the Chrome version once, patches
        it and keeps it in parsio's cache folder, shared by every client and
        process. undetected-chromedriver patches a given chromedriver in place
        if it has not been patched yet.
    :param allow_downloads: Whether a URL that serves a file may save it to the
        user's download folder. When off, every browser the client starts
        refuses downloads. Not applied to a given *driver*. Either way
        :meth:`go_to` raises :class:`NavigationError` for such a URL.
    :param max_page_time: The most seconds one page may take in all: loading it,
        the retries, and everything done with it until the next :meth:`go_to`,
        such as scrolling and reading the source. Past it, the call in progress
        or the next one raises :class:`NavigationError` ("timed out"), and a
        browser that is still busy is closed. ``None`` (default) for no limit.
        Starting a browser, or replacing one that the previous page left
        hanging, does not count.
    """

    def __init__(
        self,
        driver: Optional[uc.Chrome] = None,
        headless: bool = True,
        wait_time: int = 1,
        timeout: int = 30,
        binary_location: Optional[str] = None,
        version_main: Optional[int] = None,
        raise_on_http_error: bool = True,
        retry_after_crash: bool = True,
        page_load_timeout: float = 60,
        navigation_retries: int = 2,
        driver_executable_path: Optional[str] = None,
        allow_downloads: bool = True,
        max_page_time: Optional[float] = None,
    ):
        if page_load_timeout <= 0:
            raise ValueError(f"page_load_timeout must be positive, not {page_load_timeout}")
        if navigation_retries < 0:
            raise ValueError(f"navigation_retries must be 0 or more, not {navigation_retries}")
        if max_page_time is not None and max_page_time <= 0:
            raise ValueError(f"max_page_time must be positive, not {max_page_time}")
        self._guard = PageGuard(max_page_time)
        self._allow_downloads = allow_downloads
        # The page-load timeout set in the browser; None: a given driver's own.
        self._applied_load_timeout: Optional[float] = None
        self._page_load_timeout = page_load_timeout
        self._navigation_retries = navigation_retries
        self._raise_on_http_error = raise_on_http_error
        self._retry_after_crash = retry_after_crash
        self._last_status: Optional[int] = None
        self._binary_location = binary_location
        self._version_main = version_main
        self._driver_executable_path = driver_executable_path
        self._headless = headless
        self._wait_time = wait_time
        self._timeout = timeout
        self._stored_url: Optional[str] = None
        if driver is None:
            self._initialize_driver()
        else:
            self._driver = driver
            self._guard.attach(driver)

    @property
    def page_source(self) -> str:
        return self._driver.page_source

    @property
    def current_url(self) -> str:
        return self._driver.current_url

    @property
    def last_status(self) -> Optional[int]:
        """HTTP status of the page loaded by the last :meth:`go_to`, or ``None``
        if the browser did not report one."""
        return self._last_status

    ######## Public API ########

    def close(self) -> None:
        if self._driver:
            try:
                if not self._guard.broken:  # else it was closed already
                    self._driver.quit()
            except Exception as e:
                logger.info("Error closing driver: %s", error_summary(e))
                self._kill_own_processes()
            finally:
                self._driver = None

    def quit(self) -> None:
        self.close()

    def refresh_page(self) -> None:
        self._driver.refresh()
        self._sleep(self._wait_time)

    def restart_browser(self) -> None:
        self._guard.new_page()
        self.close()
        self._sleep(self._wait_time * 2)
        self._initialize_driver()

    def go_to(
        self,
        url: str,
        wait_element: Optional[str] = None,
        wait_by: Optional[str] = None,
    ) -> None:
        """
        Navigate to *url* and optionally wait for an element.

        :param wait_element: Value of the element to wait for.
        :param wait_by: Locator strategy for *wait_element*, see
            :data:`~parsio.core.browser.utils.Locator`.
        :raises NavigationError: The page could not be loaded, or the server
            answered with a 4xx/5xx status and ``raise_on_http_error`` is set.
            Also raised when none of the ``navigation_retries`` + 1 attempts
            loaded the page within ``page_load_timeout``, and when the browser
            crashed on the page, after one more attempt in a new browser
            unless ``retry_after_crash`` is off; the next :meth:`go_to` then
            starts a new browser.
            Also raised when the URL opens no page, because it serves a
            download or an empty response such as 204; the browser is then left
            on a blank page. A page that hangs is not tried again, and the next
            :meth:`go_to` starts a new browser, without the cookies of the old
            one.
        :raises ValueError: *wait_by* is not a supported strategy.
        """
        wait_locator: Optional[Tuple[str, str]] = None
        if wait_element and wait_by:
            wait_locator = to_selenium((wait_by, wait_element))

        self._guard.new_page(url)
        try:
            error = self._load(url, wait_locator)
        except NavigationError:
            raise
        except BrowserCrashed as exc:
            raise NavigationError(url, "the browser crashed") from exc.__cause__
        except WebDriverException as exc:
            code = network_error_code(exc)
            if code:
                raise NavigationError(url, code) from exc
            if page_timed_out(exc):
                raise NavigationError(url, "timed out") from exc
            raise
        if error:
            raise error

    @retry_browser(enable_progressive=True, retries_attr="_navigation_retries")
    def _load(
        self, url: str, wait_locator: Optional[Tuple[str, str]]
    ) -> Optional[NavigationError]:
        self._last_status = None
        if not self._guard.clock_started:
            self._prepare_browser()
            self._guard.start_clock()
        elif self._driver is None:
            self._initialize_driver()  # an earlier restart failed
        elif self._guard.suspect and not self._page_answers():
            # The previous attempt did not just load slowly: the page hangs.
            self._guard.shut_down(self._driver)
            raise PageTimedOut(url, final=True)
        self._ensure_window()
        self._fit_load_timeout()
        started = time.monotonic()
        self._driver.get(url)
        self._sleep(self._wait_time)

        # Returned rather than raised, so that an error page is not retried.
        if self._opened_no_page(url, started):
            self._leave_page()
            return NavigationError(
                url, "no page opened (a download or an empty response)"
            )
        error = self._check_navigation(url)
        if error:
            return error

        if wait_locator:
            WebDriverWait(self._driver, self._wait_time * 10).until(
                EC.presence_of_element_located(wait_locator)
            )
        return None

    def find_element(self, by: str, value: str) -> Optional[object]:
        return self._driver.find_element(*to_selenium((by, value)))

    def find_elements(self, by: str, value: str) -> List[object]:
        return self._driver.find_elements(*to_selenium((by, value)))

    def scroll_to_bottom(self) -> bool:
        """
        Scroll the page to the bottom and return whether the viewport actually moved.

        Returns ``True`` when ``window.scrollY`` changed after the scroll
        (i.e. the page accepted the scroll command), ``False`` when the position
        stayed the same — which usually means an overlay or popup is blocking
        interaction, or the page is not scrollable.
        """
        prev_y: int = self._driver.execute_script("return window.scrollY;")
        self._driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        self._sleep(self._wait_time)
        new_y: int = self._driver.execute_script("return window.scrollY;")
        return new_y > prev_y

    def scroll_to_bottom_slowly(self, step: int = 500, step_delay: float = 0.3) -> bool:
        """
        Scroll to the bottom in incremental steps so that lazy-loaded content
        has time to appear as each portion of the page enters the viewport.

        :param step: Pixels to scroll per step.
        :param step_delay: Seconds to pause between each step.
        :returns: ``True`` if the viewport moved at all, ``False`` otherwise.
        """
        prev_y: int = self._driver.execute_script("return window.scrollY;")
        total_height: int = self._driver.execute_script(
            "return document.body.scrollHeight;"
        )
        current_y: int = prev_y

        while current_y < total_height:
            current_y = min(current_y + step, total_height)
            self._driver.execute_script(f"window.scrollTo(0, {current_y});")
            self._sleep(step_delay)

        new_y: int = self._driver.execute_script("return window.scrollY;")
        return new_y > prev_y

    def click(self, wait_element: str, wait_by: str) -> None:
        element = WebDriverWait(self._driver, self._timeout).until(
            EC.element_to_be_clickable(to_selenium((wait_by, wait_element)))
        )
        element.click()
        self._sleep(self._wait_time)

    ######## Context Manager & Destructor #######
    def __enter__(self):
        """Context manager entry"""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - ensures cleanup"""
        self.close()
        return False

    def __del__(self):
        """Destructor to ensure browser cleanup on object deletion"""
        try:
            self.close()
        except Exception:
            pass

    ######## Internal Methods ########

    def _sleep(self, seconds: float) -> None:
        """Sleep, but not past the time limit of the page."""
        self._guard.sleep(seconds)

    def _prepare_browser(self) -> None:
        """Start a browser if there is none, or if the previous page hangs: its
        renderer would block every later page too."""
        if self._driver is not None and not self._guard.broken:
            # The first command after a navigation that got stuck times out as
            # well, but the next one works.
            if not self._guard.suspect and self._page_answers(
                self._page_load_timeout + _ANSWER_TIME
            ):
                return
            if not self._guard.broken and self._page_answers():
                return
            logger.warning("The previous page hangs; starting a new browser")
            self._guard.shut_down(self._driver)
        self.close()
        self._initialize_driver()

    def _page_answers(self, seconds: float = _ANSWER_TIME) -> bool:
        """Whether the current page runs a trivial script within *seconds*."""
        try:
            with self._guard.limit(seconds):
                self._driver.execute_script("return 1")
        except PageTimedOut:
            return False
        except Exception:
            return True  # another problem, which the navigation will run into
        self._guard.suspect = False
        return True

    def _fit_load_timeout(self) -> None:
        """Let a page load end just before the time limit of the page, so that a
        page that is only slow does not cost the browser."""
        remaining = self._guard.remaining()
        if remaining is None or self._applied_load_timeout is None:
            return
        seconds = min(self._page_load_timeout, max(remaining - 0.5, 0.1))
        if seconds != self._applied_load_timeout:
            self._driver.set_page_load_timeout(seconds)
            self._applied_load_timeout = seconds

    def _opened_no_page(self, url: str, started: float) -> bool:
        """
        Whether the navigation to *url*, begun at *started*, left the previous
        page in place.  Chrome reports nothing when a URL turns out to be a
        download or an empty response, but the document is then older than the
        navigation.
        """
        try:
            result = self._run_on_loaded_page(
                "const strip = u => u.split('#')[0];"
                " let same = false;"
                " try { same = arguments[0].includes('#') &&"
                " strip(new URL(arguments[0]).href) === strip(document.URL); }"
                " catch (e) {}"
                " return [performance.now() / 1000, same];",
                url,
            )
        except NavigationError:
            raise
        except WebDriverException:
            return False  # e.g. an alert is open
        elapsed = time.monotonic() - started
        if not isinstance(result, (list, tuple)) or len(result) != 2:
            return False
        age, moved_within_page = result
        if isinstance(age, bool) or not isinstance(age, (int, float)):
            return False
        return age > elapsed and moved_within_page is not True

    def _run_on_loaded_page(self, script: str, *args) -> Any:
        """Run *script*, once more if it met a navigation that got stuck (a page
        that redirects itself to a slow one).

        :raises PageTimedOut: The page hangs.
        """
        try:
            return self._driver.execute_script(script, *args)
        except PageTimedOut as exc:
            if exc.final:
                raise
            if not self._page_answers():
                exc.final = True
                raise
        return self._driver.execute_script(script, *args)

    def _leave_page(self) -> None:
        """Open a blank page, so that nothing of the previous page can be taken
        for the content of the requested one."""
        try:
            self._driver.get("about:blank")
        except WebDriverException as exc:
            logger.debug("Could not open a blank page: %s", error_summary(exc))

    def _kill_own_processes(self) -> None:
        """Force-kill the chromedriver and browser behind this client's driver,
        leaving other browsers on the machine alone."""
        service = getattr(self._driver, "service", None)
        chromedriver = getattr(service, "process", None)
        if chromedriver is not None:
            try:
                chromedriver.kill()
            except OSError:
                pass

        browser_pid = getattr(self._driver, "browser_pid", None)
        if isinstance(browser_pid, int) and browser_pid > 0:
            try:
                # Windows has no SIGKILL; SIGTERM terminates the process there.
                os.kill(browser_pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            except OSError:
                pass  # Already gone

    def _initialize_driver(self):
        self._guard.require(_START_TIME)
        options = uc.ChromeOptions()
        if self._binary_location:
            options.binary_location = self._binary_location

        # Set page load strategy to 'eager' to not wait for all resources
        options.page_load_strategy = "eager"

        # Critical stability options
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1920,1080")
        options.add_argument("--disable-infobars")
        options.add_argument("--disable-notifications")
        options.add_argument("--disable-popup-blocking")

        # Additional stability options to prevent crashes
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--disable-extensions")
        options.add_argument("--no-first-run")
        options.add_argument("--no-default-browser-check")
        options.add_argument("--disable-background-networking")
        options.add_argument("--disable-background-timer-throttling")
        options.add_argument("--disable-backgrounding-occluded-windows")
        options.add_argument("--disable-breakpad")
        options.add_argument("--disable-component-extensions-with-background-pages")
        options.add_argument("--disable-features=TranslateUI,BlinkGenPropertyTrees")
        options.add_argument("--disable-ipc-flooding-protection")
        options.add_argument("--disable-renderer-backgrounding")
        options.add_argument("--force-color-profile=srgb")
        options.add_argument("--metrics-recording-only")
        options.add_argument("--mute-audio")

        # Renderer timeout prevention
        options.add_argument("--disable-hang-monitor")
        options.add_argument("--disable-prompt-on-repost")
        options.add_argument("--disable-sync")

        # Let Chrome pick a free remote-debugging port; required for Canary stability
        options.add_argument("--remote-debugging-port=0")

        # Auto-detect Chrome/Canary if not provided
        if not self._binary_location:
            detected_path, detected_version = detect_chrome_path_and_version()
            self._binary_location = detected_path
            options.binary_location = self._binary_location
            if not self._version_main:
                self._version_main = detected_version
        elif not self._version_main:
            self._version_main = get_chrome_version(self._binary_location)

        # Without a path of its own, undetected-chromedriver deletes and
        # downloads its chromedriver on every start, crashing the chromedrivers
        # of other clients still running from the deleted file.
        driver_executable_path = self._driver_executable_path or patched_chromedriver(
            self._version_main
        )
        self._driver = uc.Chrome(
            options=options,
            version_main=self._version_main,
            headless=self._headless,
            browser_executable_path=self._binary_location,
            driver_executable_path=driver_executable_path,
            use_subprocess=True,  # Keeps chromedriver process independent; more stable with Canary
        )

        self._guard.attach(self._driver)
        try:
            # Give Chrome more time to stabilize
            self._sleep(self._wait_time * 3)

            self._driver.set_page_load_timeout(self._page_load_timeout)
            self._applied_load_timeout = self._page_load_timeout
            self._driver.set_script_timeout(60)
            if not self._allow_downloads:
                self._driver.execute_cdp_cmd(
                    "Browser.setDownloadBehavior", {"behavior": "deny"}
                )
        except Exception:
            self.close()  # do not leave a half-configured browser running
            raise

        # Maximize window for better stability
        try:
            self._driver.maximize_window()
        except Exception:
            pass

    def wait_for_element(
        self, locator: Tuple[str, str], timeout: Optional[int] = None
    ) -> None:
        wait_timeout = timeout or self._timeout
        WebDriverWait(self._driver, wait_timeout).until(
            EC.presence_of_element_located(locator)
        )

    def wait_until(
        self, condition: Callable[[], Any], timeout: Optional[float] = None
    ) -> Any:
        """
        Poll *condition* until it returns a truthy value and return that value,
        or ``False`` if *timeout* seconds pass first.  Missing and stale element
        errors raised by *condition* count as "not yet".

        *timeout* defaults to ``wait_time * 10`` seconds.
        """
        if timeout is None:
            timeout = self._wait_time * 10
        wait = WebDriverWait(
            self._driver,
            timeout,
            ignored_exceptions=(StaleElementReferenceException,),
        )
        try:
            return wait.until(lambda _: condition())
        except NavigationError:
            raise  # the page hangs or ran out of time
        except TimeoutException:
            return False

    def find_elements_when_present(
        self, locator: Tuple[str, str], timeout: Optional[float] = None
    ) -> List:
        """Like :meth:`find_elements_by_locator`, but wait for at least one match.
        Returns an empty list if none appears within *timeout* seconds."""
        return (
            self.wait_until(lambda: self.find_elements_by_locator(locator), timeout)
            or []
        )

    def find_element_when_present(
        self, locator: Tuple[str, str], timeout: Optional[float] = None
    ):
        """Like :meth:`find_element_by_locator`, but wait for the element to appear.
        Raises ``NoSuchElementException`` if it does not within *timeout* seconds."""
        elements = self.find_elements_when_present(locator, timeout)
        return elements[0] if elements else self.find_element_by_locator(locator)

    def find_elements_by_locator(self, locator: Tuple[str, str]) -> List:
        """Find all elements matching a raw Selenium ``(By, value)`` locator tuple
        without waiting."""
        return self._driver.find_elements(*locator)

    def find_element_by_locator(self, locator: Tuple[str, str]):
        """Find a single element matching a raw Selenium ``(By, value)`` locator tuple
        without waiting.
        Raises ``NoSuchElementException`` when no match is found."""
        return self._driver.find_element(*locator)

    def execute_script(self, script: str, *args):
        """Execute arbitrary JavaScript in the current browser context."""
        return self._driver.execute_script(script, *args)

    def dismiss_overlays(self) -> bool:
        """
        Attempt to automatically detect and dismiss a visible popup or overlay.

        Uses JavaScript to scan the DOM for the most likely dismiss button using
        three passes in priority order:

        1. **Known consent-platform selectors** — OneTrust, Cookiebot, Cookie
           Consent, and similar SDKs have predictable element IDs/classes.
        2. **Dialog roles** — Any ``role="dialog"`` or ``role="alertdialog"``
           container that is visible on screen; inside it, the first button
           whose text contains a common dismiss keyword (accept, agree, close,
           OK, etc.) is clicked.
        3. **Full-page button scan** — All ``<button>`` and ``[role="button"]``
           elements are checked for exact-match dismiss phrases such as
           ``"accept all"`` or ``"kabul et"`` (Turkish).

        Returns ``True`` when a button was found and clicked, ``False`` when
        nothing matched (page has no detectable overlay).
        """
        _JS = """
        // --- Pass 1: known consent-platform element selectors ---
        var knownSelectors = [
            '#onetrust-accept-btn-handler',
            '#accept-recommended-btn-handler',
            '.onetrust-accept-btn-handler',
            '#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll',
            '#CybotCookiebotDialogBodyButtonAccept',
            '[data-cookiebanner="accept_button"]',
            '.cc-btn.cc-allow',
            '.cc-accept-all',
            '[aria-label="Accept cookies"]',
            '[aria-label="Accept all cookies"]',
            '[data-testid="cookie-accept"]',
            '[data-testid="accept-all-cookies"]',
            'button[id*="accept"][id*="cookie"]',
            'button[class*="accept"][class*="cookie"]',
            'button[id*="consent"][id*="accept"]',
        ];
        for (var i = 0; i < knownSelectors.length; i++) {
            try {
                var el = document.querySelector(knownSelectors[i]);
                if (el && el.offsetParent !== null && el.getBoundingClientRect().width > 0) {
                    return el;
                }
            } catch(e) {}
        }

        // --- Pass 2: visible dialog containers with dismiss-like button text ---
        var dismissKeywords = ['accept', 'agree', 'allow', 'ok', 'close', 'got it',
                               'continue', 'confirm', 'acknowledge',
                               'kabul', 'tamam', 'kapat', 'anladim', 'anladım'];
        var dialogs = document.querySelectorAll(
            '[role="dialog"], [role="alertdialog"], '
            + '[class*="cookie"], [class*="consent"], [class*="gdpr"], '
            + '[class*="modal"], [class*="overlay"], [class*="popup"], '
            + '[id*="cookie"], [id*="consent"], [id*="gdpr"]'
        );
        for (var d = 0; d < dialogs.length; d++) {
            var container = dialogs[d];
            if (container.offsetParent === null) continue;
            var rect = container.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0) continue;
            var btns = container.querySelectorAll(
                'button, a[role="button"], [type="button"], [type="submit"]'
            );
            for (var b = 0; b < btns.length; b++) {
                var btn = btns[b];
                if (btn.offsetParent === null) continue;
                var txt = (btn.innerText || btn.textContent || '').trim().toLowerCase();
                for (var k = 0; k < dismissKeywords.length; k++) {
                    if (txt.indexOf(dismissKeywords[k]) !== -1) return btn;
                }
            }
        }

        // --- Pass 3: full-page scan for exact dismiss phrases ---
        var exactPhrases = [
            'accept all', 'accept all cookies', 'allow all', 'allow all cookies',
            'i agree', 'agree to all', 'i accept', 'accept & close',
            'kabul et', 'tümünü kabul et', 'hepsini kabul et'
        ];
        var allBtns = document.querySelectorAll('button, [role="button"]');
        for (var i = 0; i < allBtns.length; i++) {
            var btn = allBtns[i];
            if (btn.offsetParent === null) continue;
            var r = btn.getBoundingClientRect();
            if (r.width === 0 || r.height === 0) continue;
            var txt = (btn.innerText || btn.textContent || '').trim().toLowerCase();
            for (var p = 0; p < exactPhrases.length; p++) {
                if (txt === exactPhrases[p] || txt.indexOf(exactPhrases[p]) !== -1) {
                    return btn;
                }
            }
        }

        return null;
        """
        try:
            el = self._driver.execute_script(_JS)
            if el is not None:
                el.click()
                self._sleep(0.8)
                return True
        except NavigationError:
            raise  # the page hangs or ran out of time
        except Exception:
            pass
        return False

    def save_screenshot(self, path: str) -> None:
        """Save a PNG screenshot of the current viewport to *path*."""
        self._driver.save_screenshot(path)

    def get_window_size(self) -> dict:
        """Return the current window size as ``{"width": int, "height": int}``."""
        return self._driver.get_window_size()

    def set_window_size(self, width: int, height: int) -> None:
        """Resize the browser window."""
        self._driver.set_window_size(width, height)

    def _check_navigation(self, url: str) -> Optional[NavigationError]:
        """Record the status of the current document and return the error it
        represents, if any."""
        try:
            result = self._run_on_loaded_page(
                "const e = performance.getEntriesByType('navigation')[0];"
                " return [document.URL, (e && e.responseStatus) || 0];"
            )
        except NavigationError:
            raise
        except WebDriverException:
            return None  # e.g. an alert is open; the outcome cannot be determined
        # A renderer that stopped answering can return nothing at all.
        if not isinstance(result, (list, tuple)) or len(result) != 2:
            return None
        document_url, status = result
        if not isinstance(document_url, str) or not isinstance(status, (int, float)):
            return None

        self._last_status = status or None
        # Chrome renders its own page for failures instead of raising.
        is_browser_error_page = document_url.startswith("chrome-error://")

        if status >= 400:
            if self._raise_on_http_error:
                return NavigationError(url, f"HTTP {status}", status)
        elif is_browser_error_page:
            return NavigationError(url, "Browser error page")
        return None

    def _ensure_window(self) -> None:
        """Recover from a closed window (common with Chrome Canary nightly builds).

        1. If at least one handle exists, switch to the last one and return.
        2. Otherwise, use CDP to open a fresh blank target and switch to it.
        """
        try:
            handles = self._driver.window_handles
            if handles:
                self._driver.switch_to.window(handles[-1])
                return
        except Exception:
            pass

        # No open windows — create one via CDP
        try:
            self._driver.execute_cdp_cmd("Target.createTarget", {"url": ""})
            self._sleep(1.0)
            handles = self._driver.window_handles
            if handles:
                self._driver.switch_to.window(handles[-1])
        except Exception:
            pass  # Will surface as the original error on the next line

    def _driver_has_died(self, error: BaseException) -> bool:
        """Whether *error* came from a chromedriver process that has exited, so
        that the session can no longer be used."""
        if isinstance(error, WebDriverException):
            return False  # chromedriver answered, so it is running
        process = getattr(getattr(self._driver, "service", None), "process", None)
        if not isinstance(process, subprocess.Popen):
            return False
        try:
            # The connection can drop just before the process has exited.
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            return False
        return True

    def _discard_driver(self) -> None:
        """Stop what is left of a crashed driver; the next go_to starts a new one."""
        self.close()

    def _store_current_url(self) -> None:
        try:
            self._stored_url = self._driver.current_url
        except Exception:
            pass

    def _get_stored_url(self) -> Optional[str]:
        return self._stored_url

    def _refresh_and_restore(self) -> None:
        self._driver.refresh()
        self._sleep(self._wait_time * 2)

    def _reset_and_restore(self, url: Optional[str]) -> None:
        self.close()
        self._sleep(self._wait_time * 2)
        self._initialize_driver()
        if url:
            try:
                self._driver.get(url)
                self._sleep(self._wait_time)
            except WebDriverException:
                pass  # The retried call navigates itself; a dead URL must not stop it


def resolve_client(
    driver: Optional[SeleniumClient],
    headless: bool,
    timeout: int,
) -> Tuple[SeleniumClient, bool]:
    """
    Return ``(client, owned)`` where *owned* is True when this call created the
    client and therefore is responsible for closing it.
    """
    if driver is not None:
        return driver, False
    return SeleniumClient(headless=headless, timeout=timeout), True
