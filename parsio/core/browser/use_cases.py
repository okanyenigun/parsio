import logging
import os
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    ElementClickInterceptedException,
    ElementNotInteractableException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from typing import List, Optional, Dict, Any, Sequence
from .client import NavigationError, SeleniumClient, resolve_client
from .helpers import (
    _click_next_page,
    _select_option,
    _wait_for_new_page,
)
from .utils import lookup_by, to_selenium, Locator
from ..html.use_cases import (
    extract_attributes,
    extract_links,
    extract_links_in_scope,
    extract_table_as_records,
    extract_text_content,
)

logger = logging.getLogger(__name__)


def create_client(
    headless: bool = True,
    timeout: int = 30,
    wait_time: int = 1,
    raise_on_http_error: bool = True,
    binary_location: Optional[str] = None,
    version_main: Optional[int] = None,
    retry_after_crash: bool = True,
    page_load_timeout: float = 60,
    navigation_retries: int = 2,
    driver_executable_path: Optional[str] = None,
    allow_downloads: bool = True,
    max_page_time: Optional[float] = None,
) -> SeleniumClient:
    """
    Create and return a :class:`SeleniumClient` for reuse across multiple use cases.

    ``wait_time`` is the base delay in seconds applied after navigation.  Use
    cases wait up to ``wait_time * 10`` seconds for elements they expect to
    appear; optional fields and end-of-list controls are looked up immediately.

    Use cases raise :class:`~parsio.core.browser.client.NavigationError` when a
    page cannot be loaded.  Set ``raise_on_http_error=False`` to work with 4xx/5xx
    pages instead, for example bot checks that answer 403 or 503 and then reload;
    the status is available as ``client.last_status``.  Network failures raise
    regardless.

    ``timeout`` limits element waits such as clicks, not page loads.  A page
    that has not loaded after ``page_load_timeout`` seconds fails the attempt,
    and a failed load is tried again ``navigation_retries`` times (default 2,
    so up to 3 attempts).  A page that times out or a network error gets only
    these retries and then raises ``NavigationError``, so that a slow page does
    not hold the browser for long::

        # About 10 s per attempt, 2 attempts, then NavigationError
        client = create_client(page_load_timeout=10, navigation_retries=1)

    A browser failure gets the retries again after refreshing the page and
    again after restarting the browser.

    Some pages crash the browser, typically through their bot detection scripts
    in a visible browser.  The client then tries the page once more in a new
    browser before raising ``NavigationError``; set ``retry_after_crash=False``
    to raise straight away and move on.  Either way the next use case starts a
    new browser.

    ``max_page_time`` limits the seconds one page may take in all: loading it,
    the retries, and everything done with it until the next navigation, such as
    scrolling and reading the source.  Past it, ``NavigationError`` ("timed out")
    is raised.  A page whose scripts hang costs its browser; the next use case
    starts a new one, without the old one's cookies.

    A URL that serves a file saves it to the user's download folder and raises
    ``NavigationError``, since it opens no page.  Set ``allow_downloads=False``
    to refuse the file::

        client = create_client(allow_downloads=False, max_page_time=60)

    Progress and retries are logged to the ``parsio`` logger.

    Chrome is located automatically.  Pass ``binary_location`` to use another
    Chrome or Chromium executable, and ``version_main`` (its major version) if
    that cannot be determined from the executable.

    The first client for a Chrome version downloads its chromedriver and keeps
    it in parsio's cache folder (``~/.cache/parsio/chromedriver`` on Linux);
    later clients, in any thread or process, start from that file.  Pass
    ``driver_executable_path`` to use a chromedriver of your own.

    When you pass this client as ``driver`` to any use case function, that function
    will not open or close the browser — lifecycle management stays with you::

        client = create_client(headless=False)
        try:
            html  = scrape_page_html("https://example.com", driver=client)
            links = scrape_links_from_page("https://example.com/page", driver=client)
            text  = scrape_page_text("https://example.com/about", driver=client)
        finally:
            client.close()
    """
    return SeleniumClient(
        headless=headless,
        timeout=timeout,
        wait_time=wait_time,
        raise_on_http_error=raise_on_http_error,
        binary_location=binary_location,
        version_main=version_main,
        retry_after_crash=retry_after_crash,
        page_load_timeout=page_load_timeout,
        navigation_retries=navigation_retries,
        driver_executable_path=driver_executable_path,
        allow_downloads=allow_downloads,
        max_page_time=max_page_time,
    )


def close_client(driver: SeleniumClient) -> None:
    """
    Close and clean up a :class:`SeleniumClient` created with :func:`create_client`.

    Equivalent to calling ``driver.close()`` directly, but provided as a
    module-level function for symmetry::

        client = create_client(headless=False)
        try:
            html = scrape_page_html("https://example.com", driver=client)
        finally:
            close_client(client)
    """
    driver.close()


def navigate_to_page(
    url: str,
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> None:
    """
    Open a page in the browser and optionally wait for an element to appear.

    This is a simple navigation function useful for warming up sessions,
    triggering analytics, or preparing the browser state before subsequent
    operations::

        # Simple navigation
        navigate_to_page("https://example.com")

        # Navigate and wait for content to load
        navigate_to_page(
            "https://example.com",
            wait_for=("css", "#main-content")
        )

        # With reusable client
        client = create_client(headless=False)
        try:
            navigate_to_page("https://example.com/page1", driver=client)
            navigate_to_page("https://example.com/page2", driver=client)
        finally:
            close_client(client)

    :param url: URL to navigate to.
    :param wait_for: Optional ``(strategy, value)`` locator to wait for after
        the page loads. Use this to ensure the page is fully rendered before
        returning.
    :param headless: Whether to run the browser in headless mode.
    :param timeout: Maximum seconds to wait for page load and optional element.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)
    finally:
        if owned:
            client.close()


def click_page_element(
    url: str,
    element_locator: Locator,
    wait_for: Optional[Locator] = None,
    wait_after_click: float = 0.5,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> bool:
    """
    Open a page, click a specified element (like a cookie accept button or
    any other clickable element), wait briefly, and close the browser.

    This is useful for dismissing cookie banners, accepting terms, clicking
    through modals, or performing any single-click interaction::

        # Accept cookies
        click_page_element(
            "https://example.com",
            element_locator=("css", "button#accept-cookies")
        )

        # Click a button by ID
        click_page_element(
            "https://example.com",
            element_locator=("id", "agree-button"),
            wait_after_click=1.0
        )

        # Click using various locator strategies
        click_page_element(url, ("class", "dismiss-banner"))
        click_page_element(url, ("xpath", "//button[contains(text(), 'Accept')]"))
        click_page_element(url, ("link_text", "Continue"))

    :param element_locator: ``(strategy, value)`` locator for the element to click.
        Strategies: ``"css"``, ``"id"``, ``"class"``, ``"name"``, ``"xpath"``,
        ``"tag"``, ``"link_text"``, ``"partial_link_text"``; see
        :data:`~parsio.core.browser.utils.Locator` for the aliases.
    :param wait_for: Optional ``(strategy, value)`` locator to wait for before
        attempting the click. Use this if the page needs time to load before
        the clickable element appears.
    :param wait_after_click: Seconds to pause after clicking the element
        (default ``0.5``). Increase this if the page needs time to process
        the click action.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    :return: ``True`` if the element was found and clicked successfully,
        ``False`` if the element was not found or could not be clicked.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        try:
            element = client.find_element_when_present(to_selenium(element_locator))
            element.click()
            client._sleep(wait_after_click)
            return True
        except (
            NoSuchElementException,
            ElementClickInterceptedException,
            ElementNotInteractableException,
        ):
            return False
    finally:
        if owned:
            client.close()


def scrape_page_text(
    url: str,
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> str:
    """
    Open a page in a browser, wait for it if needed, extract visible page text,
    and close the browser.

    :param wait_for: Optional ``(strategy, value)`` locator to wait for before
        reading the page. Example: ``("css", ".main-content")``.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)
        html = client.page_source
    finally:
        if owned:
            client.close()
    return extract_text_content(html)


def scrape_page_html(
    url: str,
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> str:
    """
    Open a page, optionally wait for a target element, return page source,
    and close the browser.

    :param wait_for: Optional ``(strategy, value)`` locator to wait for before
        reading the page. Example: ``("id", "content")``.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)
        return client.page_source
    finally:
        if owned:
            client.close()


def scrape_links_from_page(
    url: str,
    link_locator: Locator = ("tag", "a"),
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    unique_only: bool = True,
    driver: Optional[SeleniumClient] = None,
) -> List[str]:
    """
    Open a page, collect links matching the locator, and close the browser.

    - Default ``("tag", "a")`` extracts all links on the page.
    - ``("css", "nav a")`` scopes extraction to elements inside the selector.
    - All other strategies fall back to full-page link extraction.

    :param link_locator: ``(strategy, value)`` locator. Strategy is a plain string.
    :param wait_for: Optional ``(strategy, value)`` locator to wait for first.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)
        html = client.page_source
    finally:
        if owned:
            client.close()

    strategy, value = link_locator
    if lookup_by(strategy) == By.CSS_SELECTOR:
        links = extract_links_in_scope(html, value, base_url=url)
    else:
        links = extract_links(html, base_url=url)

    if unique_only:
        seen: set = set()
        deduped: List[str] = []
        for link in links:
            if link not in seen:
                seen.add(link)
                deduped.append(link)
        return deduped

    return links


def scrape_table_from_page(
    url: str,
    table_locator: Locator,
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> List[Dict[str, Any]]:
    """
    Open a page, extract a structured HTML table, and close the browser.

    The first row of the table is used as column headers; every subsequent row
    becomes a dict keyed by those headers.

    :param table_locator: ``(strategy, value)`` locator identifying the target table.
        ``("css", "table.prices")`` is the most flexible form.
        ``("id", "results")`` and ``("class", "data-table")`` are also supported.
        All other strategies fall back to the first table found in the page.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)
        html = client.page_source
    finally:
        if owned:
            client.close()

    strategy, value = table_locator
    by = lookup_by(strategy)
    if by == By.CSS_SELECTOR:
        css = value
    elif by == By.ID:
        css = f"#{value}"
    elif by == By.CLASS_NAME:
        css = "".join(f".{name}" for name in value.split())
    else:
        css = None

    return extract_table_as_records(html, selector=css)


def scrape_cards_from_listing_page(
    url: str,
    card_locator: Locator,
    fields: Dict[str, Locator],
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    limit: Optional[int] = None,
    driver: Optional[SeleniumClient] = None,
) -> List[Dict[str, Optional[str]]]:
    """
    Open a listing page, locate repeated card elements, extract requested fields
    from each card, and close the browser.

    :param card_locator: ``(strategy, value)`` locator matching each repeated card.
        Example: ``("css", "div.product-card")``.
    :param fields: Mapping of ``field_name -> (strategy, value)`` for sub-elements
        to extract within each card. Non-existent or stale elements are ``None``.
        Example: ``{"title": ("css", "h2"), "price": ("css", ".price")}``.
    :param limit: Cap on the number of cards to process. ``None`` means no limit.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        card_elements = client.find_elements_when_present(to_selenium(card_locator))
        if limit is not None:
            card_elements = card_elements[:limit]

        records: List[Dict[str, Optional[str]]] = []
        for card in card_elements:
            record: Dict[str, Optional[str]] = {}
            for field_name, field_locator in fields.items():
                try:
                    el = card.find_element(*to_selenium(field_locator))
                    record[field_name] = el.text.strip() or None
                except (NoSuchElementException, StaleElementReferenceException):
                    record[field_name] = None
            records.append(record)

        return records
    finally:
        if owned:
            client.close()


def scrape_infinite_scroll_html(
    url: str,
    wait_for: Optional[Locator] = None,
    max_scrolls: int = 20,
    pause_seconds: float = 1.5,
    scroll_step: int = 500,
    step_delay: float = 0.3,
    scroll_anchor_locator: Optional[Locator] = None,
    overlay_locators: Optional[List[Locator]] = None,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> str:
    """
    Open a page with infinite scroll, keep scrolling until no new content
    appears or *max_scrolls* is reached, and return the final page HTML.

    Pass the returned HTML to :func:`parsio.core.html.use_cases.extract_items`
    (or any other HTML use case) to extract structured data without any
    further browser round-trips::

        html  = scrape_infinite_scroll_html(url, driver=driver, max_scrolls=5)
        items = extract_items(html,
                              item_selector="div[itemprop='itemListElement']",
                              fields={"name": "h2", "price": "span.price"})

    **Slow / incremental scrolling**

    By default the function scrolls in ``scroll_step``-pixel increments with a
    ``step_delay``-second pause between each step.  This lets lazy-loaded
    content appear as each section of the page enters the viewport — jumping
    straight to the bottom in one shot often skips past unfetched images and
    product cards.  Tune these values to match the page's load speed::

        # Faster network — smaller pauses
        html = scrape_infinite_scroll_html(url, scroll_step=800, step_delay=0.15)

        # Slower / heavier pages — larger pauses
        html = scrape_infinite_scroll_html(url, scroll_step=300, step_delay=0.5)

    **Overlay / cookie-banner handling**

    If the page has a cookie consent banner or any other popup that blocks
    scrolling, pass its dismiss button(s) as *overlay_locators*::

        html = scrape_infinite_scroll_html(
            url,
            driver=driver,
            overlay_locators=[
                ("css", "button#accept-cookies"),
                ("css", "button.close-modal"),
            ],
        )

    Whenever a scroll attempt does not move the viewport (``scrollY``
    unchanged), the function first tries *overlay_locators*, then falls back
    to automatic overlay detection.  If the retry also fails the function
    stops to prevent an infinite wait.

    :param wait_for: Optional ``(strategy, value)`` locator to wait for before
        starting to scroll.
    :param max_scrolls: Maximum number of scroll attempts (full bottom-sweeps).
    :param pause_seconds: Seconds to wait after each full sweep before checking
        whether new content loaded.
    :param scroll_step: Pixels per incremental scroll step within each sweep.
        Smaller = slower but gives more time for lazy content to load.
    :param step_delay: Seconds to pause between each incremental step.
    :param scroll_anchor_locator: Optional ``(strategy, value)`` locator used
        to detect when new content has loaded. If given, the function counts
        matching elements before and after each scroll; scrolling stops when
        the count stops growing. When ``None`` the page height is used instead.
    :param overlay_locators: Optional list of ``(strategy, value)`` locators
        for overlay / popup dismiss buttons. Tried in order when a scroll does
        not move the viewport.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    :return: Full page HTML after all scrolling is complete.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        if scroll_anchor_locator:
            client.find_elements_when_present(to_selenium(scroll_anchor_locator))

        for _ in range(max_scrolls):
            if scroll_anchor_locator:
                prev_count = len(
                    client.find_elements_by_locator(to_selenium(scroll_anchor_locator))
                )

            prev_height: int = client.execute_script(
                "return document.body.scrollHeight"
            )
            scrolled = client.scroll_to_bottom_slowly(
                step=scroll_step, step_delay=step_delay
            )
            client._sleep(pause_seconds)

            if not scrolled:
                # Viewport did not move — try to dismiss any blocking overlay.
                dismissed = False

                # First: try explicit overlay_locators provided by the caller.
                if overlay_locators:
                    for ol in overlay_locators:
                        try:
                            btn = client.find_element_by_locator(to_selenium(ol))
                            btn.click()
                            client._sleep(0.5)
                            dismissed = True
                            break
                        except (
                            NoSuchElementException,
                            ElementClickInterceptedException,
                            ElementNotInteractableException,
                        ):
                            continue

                # Second: if none of the explicit locators worked, try auto-inference.
                if not dismissed:
                    logger.info("Scroll blocked; looking for an overlay to dismiss")
                    dismissed = client.dismiss_overlays()
                    if dismissed:
                        logger.info("Overlay dismissed; scrolling again")
                    else:
                        logger.info(
                            "No overlay found. The page may not be scrollable, or its "
                            "popup needs to be passed as overlay_locators"
                        )

                if dismissed:
                    # Retry the scroll once after dismissing the overlay.
                    scrolled = client.scroll_to_bottom_slowly(
                        step=scroll_step, step_delay=step_delay
                    )
                    client._sleep(pause_seconds)

                if not scrolled:
                    # Still blocked or already at the bottom — stop.
                    break

            if scroll_anchor_locator:
                new_count = len(
                    client.find_elements_by_locator(to_selenium(scroll_anchor_locator))
                )
                if new_count <= prev_count:
                    break
            else:
                new_height: int = client.execute_script(
                    "return document.body.scrollHeight"
                )
                if new_height <= prev_height:
                    break

        return client.page_source
    finally:
        if owned:
            client.close()


def scrape_infinite_scroll_attributes(
    url: str,
    tag: str,
    attribute: str,
    wait_for: Optional[Locator] = None,
    max_scrolls: int = 20,
    pause_seconds: float = 1.5,
    scroll_step: int = 500,
    step_delay: float = 0.3,
    scroll_anchor_locator: Optional[Locator] = None,
    overlay_locators: Optional[List[Locator]] = None,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> List[str]:
    """
    Scroll through an infinite-scroll page and return a flat list of attribute
    values extracted from every matching tag in the final HTML.

    This is a convenience wrapper around :func:`scrape_infinite_scroll_html`
    and :func:`~parsio.core.html.use_cases.extract_attributes`.  Use it when
    you need a single attribute from a specific tag type across all loaded
    content (e.g. every ``href`` from every ``<a>``, or every ``src`` from
    every ``<img>``) without building a full item/field mapping::

        # All product page URLs (href) from <a> tags after scrolling
        urls = scrape_infinite_scroll_attributes(
            url, tag="a", attribute="href", driver=driver, max_scrolls=5
        )

        # All image sources after scrolling
        srcs = scrape_infinite_scroll_attributes(
            url, tag="img", attribute="src", driver=driver, max_scrolls=5
        )

    All scroll, overlay, and timing parameters behave identically to
    :func:`scrape_infinite_scroll_html`.

    :param tag: HTML tag name to search for (e.g. ``"a"``, ``"img"``).
    :param attribute: Attribute name to extract from each matching tag
        (e.g. ``"href"``, ``"src"``, ``"data-url"``).
    :param wait_for: Optional ``(strategy, value)`` locator to wait for before
        starting to scroll.
    :param max_scrolls: Maximum number of scroll sweeps.
    :param pause_seconds: Seconds to wait after each sweep.
    :param scroll_step: Pixels per incremental scroll step.
    :param step_delay: Seconds to pause between each step.
    :param scroll_anchor_locator: Optional locator used to detect new content.
    :param overlay_locators: Optional list of locators for overlay dismiss buttons.
    :param driver: Optional existing :class:`SeleniumClient`.
    :return: List of attribute value strings (duplicates preserved).
    """
    html = scrape_infinite_scroll_html(
        url=url,
        wait_for=wait_for,
        max_scrolls=max_scrolls,
        pause_seconds=pause_seconds,
        scroll_step=scroll_step,
        step_delay=step_delay,
        scroll_anchor_locator=scroll_anchor_locator,
        overlay_locators=overlay_locators,
        headless=headless,
        timeout=timeout,
        driver=driver,
    )
    return extract_attributes(html, tag=tag, attribute=attribute)


def scrape_scrolled_page_html(
    url: str,
    scrolls: int = 3,
    pause_seconds: float = 1.0,
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> str:
    """
    Open a page, scroll down one screen height *scrolls* times, and return the
    page HTML.

    Unlike :func:`scrape_infinite_scroll_html`, which sweeps to the bottom of the
    page on every scroll, this scrolls a fixed distance, so the time taken
    depends only on *scrolls* and *pause_seconds*, not on the page's length::

        html = scrape_scrolled_page_html(url, scrolls=2, driver=driver)

    Scrolling stops early once the page no longer moves, at the bottom of a page
    that loads nothing more.  Pages that scroll an inner element rather than the
    window do not move.

    :param scrolls: How many times to scroll down by the height of the window.
    :param pause_seconds: Seconds to wait after each scroll, for content to load.
    :param wait_for: Optional ``(strategy, value)`` locator to wait for before
        scrolling.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    :return: Page HTML after scrolling.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        for _ in range(scrolls):
            moved = client.execute_script(
                "const y = window.scrollY;"
                # "instant" overrides CSS smooth scrolling, so scrollY is current.
                " window.scrollBy({top: window.innerHeight, behavior: 'instant'});"
                " return window.scrollY > y;"
            )
            if not moved:
                break
            client._sleep(pause_seconds)

        return client.page_source
    finally:
        if owned:
            client.close()


def scrape_load_more_listing(
    url: str,
    load_more_locator: Locator,
    item_locator: Locator,
    fields: Dict[str, Locator],
    wait_for: Optional[Locator] = None,
    max_clicks: int = 50,
    headless: bool = True,
    timeout: int = 15,
    limit: Optional[int] = None,
    driver: Optional[SeleniumClient] = None,
) -> List[Dict[str, Optional[str]]]:
    """
    Open a listing page, repeatedly click a 'load more' button, extract items,
    and close the browser.

    :param load_more_locator: ``(strategy, value)`` locator for the 'load more' button.
    :param item_locator: ``(strategy, value)`` locator matching each repeated item.
    :param fields: Mapping of ``field_name -> (strategy, value)`` sub-locators
        relative to each item element.
    :param max_clicks: Maximum number of 'load more' clicks before stopping.
    :param timeout: Maximum seconds to wait for new items after a click.
    :param limit: Stop after collecting this many items. ``None`` means no limit.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        collected: List[Dict[str, Optional[str]]] = []
        processed = 0
        client.find_elements_when_present(to_selenium(item_locator))

        for click_num in range(max_clicks + 1):  # +1: harvest initial state first
            elements = client.find_elements_by_locator(to_selenium(item_locator))
            for el in elements[processed:]:
                record: Dict[str, Optional[str]] = {}
                for field_name, field_locator in fields.items():
                    try:
                        child = el.find_element(*to_selenium(field_locator))
                        record[field_name] = child.text.strip() or None
                    except (NoSuchElementException, StaleElementReferenceException):
                        record[field_name] = None
                collected.append(record)
                processed += 1
                if limit is not None and len(collected) >= limit:
                    return collected

            if click_num == max_clicks:
                break

            try:
                btn = client.find_element_by_locator(to_selenium(load_more_locator))
                btn.click()
                client._sleep(1.5)
            except (
                NoSuchElementException,
                ElementClickInterceptedException,
                ElementNotInteractableException,
            ):
                break  # Button gone or disabled — listing exhausted

            # The next batch may still be loading, possibly with the button hidden.
            if not client.wait_until(
                lambda seen=processed: (
                    len(client.find_elements_by_locator(to_selenium(item_locator)))
                    > seen
                ),
                timeout,
            ):
                break  # The click produced no new items — listing exhausted

        return collected
    finally:
        if owned:
            client.close()


def apply_filters_and_scrape_results(
    url: str,
    filter_actions: Sequence[Dict[str, Any]],
    result_item_locator: Locator,
    fields: Dict[str, Locator],
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    limit: Optional[int] = None,
    driver: Optional[SeleniumClient] = None,
) -> List[Dict[str, Optional[str]]]:
    """
    Open a page, apply a sequence of UI filter actions, extract result items,
    and close the browser.

    Each action in ``filter_actions`` is a :class:`dict` with the following keys:

    * ``"locator"`` — ``(strategy, value)`` :data:`Locator` for the UI element.
    * ``"action"`` — one of ``"click"``, ``"type"``, or ``"select"``.
    * ``"value"`` — required for ``"type"`` (text to enter) and ``"select"``
      (visible option text or value attribute). Ignored for ``"click"``.
    * ``"wait_after"`` — optional :class:`float` seconds to pause after the action
      (default ``0.5``).

    Example::

        filter_actions = [
            {"action": "click",  "locator": ("css", "#toggle-filters")},
            {"action": "select", "locator": ("css", "select#category"),
             "value": "Electronics", "wait_after": 1.0},
            {"action": "type",   "locator": ("css", "input#min-price"),
             "value": "100"},
            {"action": "click",  "locator": ("css", "button#apply-filters"),
             "wait_after": 2.0},
        ]

    :param filter_actions: Ordered list of action dicts as described above.
    :param result_item_locator: ``(strategy, value)`` locator matching each result item.
    :param fields: Mapping of ``field_name -> (strategy, value)`` sub-locators
        relative to each item element.
    :param wait_for: Optional locator to wait for before starting filter actions.
    :param limit: Stop after collecting this many items. ``None`` means no limit.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        for action_def in filter_actions:
            locator: Locator = action_def["locator"]
            action: str = action_def["action"].lower()
            value: Any = action_def.get("value")
            wait_after: float = float(action_def.get("wait_after", 0.5))

            el = client.find_element_when_present(to_selenium(locator))

            if action == "click":
                el.click()
            elif action == "type":
                el.clear()
                el.send_keys(str(value))
            elif action == "select":
                _select_option(client, el, str(value))
            else:
                raise ValueError(
                    f"Unknown filter action {action!r}. "
                    "Valid options: 'click', 'type', 'select'."
                )

            if wait_after > 0:
                client._sleep(wait_after)

        collected: List[Dict[str, Optional[str]]] = []
        elements = client.find_elements_when_present(to_selenium(result_item_locator))
        for el in elements:
            record: Dict[str, Optional[str]] = {}
            for field_name, field_locator in fields.items():
                try:
                    child = el.find_element(*to_selenium(field_locator))
                    record[field_name] = child.text.strip() or None
                except (NoSuchElementException, StaleElementReferenceException):
                    record[field_name] = None
            collected.append(record)
            if limit is not None and len(collected) >= limit:
                break

        return collected
    finally:
        if owned:
            client.close()


def login_and_scrape_page(
    url: str,
    username: str,
    password: str,
    username_locator: Locator,
    password_locator: Locator,
    submit_locator: Locator,
    target_url: Optional[str] = None,
    wait_for_login_success: Optional[Locator] = None,
    extract: str = "html",
    headless: bool = True,
    timeout: int = 20,
) -> Any:
    """
    Open a login page, authenticate, optionally navigate to a target page,
    extract content, and close the browser.

    :param url: URL of the login page.
    :param username: Credential to type into the username/email field.
    :param password: Credential to type into the password field.
    :param username_locator: ``(strategy, value)`` locator for the username input.
    :param password_locator: ``(strategy, value)`` locator for the password input.
    :param submit_locator: ``(strategy, value)`` locator for the submit/login button.
    :param target_url: URL to navigate to after a successful login.  When
        ``None`` the current post-login page is used.
    :param wait_for_login_success: Optional locator to wait for after submitting
        credentials to confirm login succeeded before continuing.
    :param extract: What to return from the target page.  One of:

        * ``"html"`` — raw page source (default)
        * ``"text"`` — visible text via :func:`extract_text_content`
        * ``"links"`` — list of links via :func:`extract_links`
    """
    client = SeleniumClient(headless=headless, timeout=timeout)
    try:
        client.go_to(url)

        user_el = client.find_element_when_present(to_selenium(username_locator))
        user_el.clear()
        user_el.send_keys(username)

        pwd_el = client.find_element_when_present(to_selenium(password_locator))
        pwd_el.clear()
        pwd_el.send_keys(password)

        client.find_element_when_present(to_selenium(submit_locator)).click()

        if wait_for_login_success:
            client.wait_for_element(to_selenium(wait_for_login_success), timeout)

        if target_url:
            client.go_to(target_url)

        html = client.page_source

        extract = extract.lower()
        if extract == "text":
            return extract_text_content(html)
        if extract == "links":
            base = target_url or client.current_url
            return extract_links(html, base_url=base)
        return html
    finally:
        client.close()


def submit_form(
    url: str,
    field_values: Dict[str, Any],
    field_locators: Dict[str, Locator],
    submit_locator: Locator,
    success_locator: Optional[Locator] = None,
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 20,
    driver: Optional[SeleniumClient] = None,
) -> Optional[bool]:
    """
    Open a form page, fill fields, submit the form, optionally verify success,
    and close the browser.

    Supported input types are detected automatically:

    * ``<input type="checkbox">`` / ``<input type="radio">`` — checked when the
      value is truthy, unchecked when falsy.
    * ``<select>`` — chosen by visible text, with fallback to value attribute.
    * Everything else — cleared and filled with :meth:`send_keys`.

    :param field_values: Mapping of ``field_name -> value`` to enter.
    :param field_locators: Mapping of ``field_name -> (strategy, value)`` locator.
        Keys must match those in ``field_values``.
    :param submit_locator: ``(strategy, value)`` locator for the submit button.
    :param success_locator: Optional ``(strategy, value)`` locator to wait for
        after submission.  Its presence is used as the success signal, so pick an
        element that only appears once the submission has succeeded.  Without it
        the outcome is not checked.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    :returns: ``True`` if ``success_locator`` appeared within *timeout* seconds,
        ``False`` if it did not, or ``None`` if no ``success_locator`` was given
        (the form was submitted but success was not verified).
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        for field_name, value in field_values.items():
            locator = field_locators.get(field_name)
            if locator is None:
                raise ValueError(f"No locator provided for field {field_name!r}")
            el = client.find_element_when_present(to_selenium(locator))
            tag = el.tag_name.lower()
            input_type = (el.get_attribute("type") or "").lower()

            if tag == "select":
                _select_option(client, el, str(value))
            elif input_type in ("checkbox", "radio"):
                currently_selected = el.is_selected()
                should_select = bool(value)
                if should_select != currently_selected:
                    el.click()
            else:
                el.clear()
                el.send_keys(str(value))

        client.find_element_when_present(to_selenium(submit_locator)).click()

        if success_locator is None:
            return None  # Submitted, but there is nothing to verify against

        try:
            client.wait_for_element(to_selenium(success_locator), timeout)
            return True
        except NavigationError:
            raise  # the page hangs or ran out of time
        except Exception:
            return False
    finally:
        if owned:
            client.close()


def search_site_and_extract_results(
    url: str,
    query: str,
    search_input_locator: Locator,
    result_item_locator: Locator,
    fields: Dict[str, Locator],
    submit_locator: Optional[Locator] = None,
    wait_for: Optional[Locator] = None,
    wait_for_results: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 20,
    limit: Optional[int] = None,
    driver: Optional[SeleniumClient] = None,
) -> List[Dict[str, Optional[str]]]:
    """
    Open a page, type a query into a search input, submit it, extract result
    items, and close the browser.

    Submission strategy:

    * When ``submit_locator`` is given the corresponding button is clicked.
    * When ``submit_locator`` is ``None`` ``RETURN`` is sent to the input
      instead (works for most search bars).

    :param query: Search string to type.
    :param search_input_locator: ``(strategy, value)`` locator for the search box.
    :param submit_locator: Optional ``(strategy, value)`` locator for a search
        button.  Pass ``None`` to submit via ``RETURN`` key.
    :param result_item_locator: ``(strategy, value)`` locator matching each result.
    :param fields: Mapping of ``field_name -> (strategy, value)`` sub-locators
        relative to each result item.
    :param wait_for: Optional locator to wait for before typing the query.
    :param wait_for_results: Optional locator to wait for after submitting to
        let results load before extraction (e.g. the first result item).
    :param limit: Cap on the number of results to return.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        search_el = client.find_element_when_present(to_selenium(search_input_locator))
        search_el.clear()
        search_el.send_keys(query)

        if submit_locator is not None:
            client.find_element_when_present(to_selenium(submit_locator)).click()
        else:
            search_el.send_keys(Keys.RETURN)

        if wait_for_results:
            client.wait_for_element(to_selenium(wait_for_results), timeout)
        else:
            client._sleep(1.5)

        result_elements = client.find_elements_when_present(
            to_selenium(result_item_locator)
        )
        if limit is not None:
            result_elements = result_elements[:limit]

        collected: List[Dict[str, Optional[str]]] = []
        for el in result_elements:
            record: Dict[str, Optional[str]] = {}
            for field_name, field_locator in fields.items():
                try:
                    child = el.find_element(*to_selenium(field_locator))
                    record[field_name] = child.text.strip() or None
                except (NoSuchElementException, StaleElementReferenceException):
                    record[field_name] = None
            collected.append(record)

        return collected
    finally:
        if owned:
            client.close()


def scrape_paginated_listing(
    url: str,
    item_locator: Locator,
    fields: Dict[str, Locator],
    next_page_locator: Locator,
    wait_for: Optional[Locator] = None,
    max_pages: int = 10,
    headless: bool = True,
    timeout: int = 20,
    limit: Optional[int] = None,
    driver: Optional[SeleniumClient] = None,
) -> List[Dict[str, Optional[str]]]:
    """
    Open a paginated listing, traverse pages by clicking the next-page control,
    extract items from each page, and close the browser.

    Both URL-based and in-place (JavaScript) pagination are supported: after
    each click the function waits for the listed items to change.  Traversal
    stops when the next-page control is missing or stays disabled, or when the
    click produces no new page within *timeout* seconds.

    :param item_locator: ``(strategy, value)`` locator matching each item on a page.
    :param fields: Mapping of ``field_name -> (strategy, value)`` sub-locators
        relative to each item element.
    :param next_page_locator: ``(strategy, value)`` locator for the 'next page' button.
    :param max_pages: Hard cap on pages to visit (including the first).
    :param timeout: Maximum seconds to wait for the next page after a click.
    :param limit: Stop after collecting this many items. ``None`` means no limit.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        collected: List[Dict[str, Optional[str]]] = []

        for page_number in range(1, max_pages + 1):
            elements = client.find_elements_when_present(to_selenium(item_locator))
            for el in elements:
                record: Dict[str, Optional[str]] = {}
                for field_name, field_locator in fields.items():
                    try:
                        child = el.find_element(*to_selenium(field_locator))
                        record[field_name] = child.text.strip() or None
                    except (NoSuchElementException, StaleElementReferenceException):
                        record[field_name] = None
                collected.append(record)
                if limit is not None and len(collected) >= limit:
                    return collected

            if page_number == max_pages:
                break

            if not client.find_elements_by_locator(to_selenium(next_page_locator)):
                break  # No next page — listing exhausted

            try:
                # Retried briefly: the control may be disabled or re-rendered
                # while the page finishes loading.
                before = client.wait_until(
                    lambda: _click_next_page(client, item_locator, next_page_locator),
                    1.5,
                )
            except (
                NoSuchElementException,
                ElementClickInterceptedException,
                ElementNotInteractableException,
            ):
                break  # Control cannot be clicked — listing exhausted

            if not before:
                break  # Control stays disabled — listing exhausted

            if not _wait_for_new_page(client, item_locator, *before, timeout):
                break  # The click did not lead to a new page

        return collected
    finally:
        if owned:
            client.close()


def take_page_screenshot(
    url: str,
    output_path: str,
    wait_for: Optional[Locator] = None,
    full_page: bool = False,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> str:
    """
    Open a page, capture a screenshot, save it to *output_path*, and close the
    browser.  Returns the resolved absolute path of the saved file.

    :param output_path: Destination file path (PNG).  Parent directories must
        exist. If the path has no extension ``.png`` is appended automatically.
    :param full_page: When ``True`` the browser window is temporarily resized to
        the full scrollable height of the page before capturing, then restored.
        Requires JavaScript support (standard in all supported browsers).
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    :returns: Absolute path of the saved screenshot file.
    """
    if not output_path.lower().endswith(".png"):
        output_path = output_path + ".png"
    output_path = os.path.abspath(output_path)

    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        if full_page:
            original_size = client.get_window_size()
            total_height = client.execute_script(
                "return document.body.parentNode.scrollHeight"
            )
            viewport_width = original_size["width"]
            client.set_window_size(viewport_width, total_height)
            try:
                client.save_screenshot(output_path)
            finally:
                client.set_window_size(original_size["width"], original_size["height"])
        else:
            client.save_screenshot(output_path)

        return output_path
    finally:
        if owned:
            client.close()


def monitor_page_for_change(
    url: str,
    target_locator: Locator,
    previous_value: Optional[str] = None,
    attribute: Optional[str] = None,
    wait_for: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 15,
    driver: Optional[SeleniumClient] = None,
) -> Dict[str, Any]:
    """
    Open a page, inspect a target element or attribute, compare with a prior
    value, and return a change summary dict.

    The returned dict always contains:

    * ``"found"`` — ``bool``: whether the element was located.
    * ``"current_value"`` — ``str | None``: current text or attribute value.
    * ``"previous_value"`` — ``str | None``: the value passed in.
    * ``"changed"`` — ``bool``: ``True`` when the element was found *and* the
      value differs from *previous_value* (``None`` previous_value always
      reports ``changed=True`` when an element is found).
    * ``"url"`` — the resolved URL of the page at the time of inspection.

    :param target_locator: ``(strategy, value)`` locator for the element to watch.
    :param previous_value: Last known value to compare against. Pass ``None`` if
        this is the first check.
    :param attribute: HTML attribute to read (e.g. ``"href"``, ``"data-count"``).
        When ``None`` the visible ``.text`` of the element is used instead.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        current_value: Optional[str] = None
        found = False
        try:
            el = client.find_element_when_present(to_selenium(target_locator))
            found = True
            if attribute:
                current_value = el.get_attribute(attribute)
            else:
                current_value = el.text.strip() or None
        except NoSuchElementException:
            pass

        changed = found and (current_value != previous_value)

        return {
            "found": found,
            "current_value": current_value,
            "previous_value": previous_value,
            "changed": changed,
            "url": client.current_url,
        }
    finally:
        if owned:
            client.close()


def extract_from_modal_workflow(
    url: str,
    trigger_locator: Locator,
    modal_locator: Locator,
    fields: Dict[str, Locator],
    wait_for: Optional[Locator] = None,
    close_modal_locator: Optional[Locator] = None,
    headless: bool = True,
    timeout: int = 20,
    driver: Optional[SeleniumClient] = None,
) -> Dict[str, Optional[str]]:
    """
    Open a page, click a trigger to open a modal or popup, extract data from
    within it, optionally close it, and close the browser.

    :param trigger_locator: ``(strategy, value)`` locator for the element that
        opens the modal (button, link, etc.).
    :param modal_locator: ``(strategy, value)`` locator for the modal container.
        The function waits for this element to be present before extracting.
    :param fields: Mapping of ``field_name -> (strategy, value)`` sub-locators
        scoped to the modal container element.
    :param wait_for: Optional locator to wait for on the page before clicking
        the trigger (e.g. the trigger button itself becoming available).
    :param close_modal_locator: Optional ``(strategy, value)`` locator for a
        close/dismiss button inside (or outside) the modal.  When provided the
        button is clicked after extraction.  Failures are silently ignored so
        the collected data is always returned.
    :param driver: Optional existing :class:`SeleniumClient`. When provided the
        browser is not closed after the call.
    """
    client, owned = resolve_client(driver, headless, timeout)
    try:
        client.go_to(url)
        if wait_for:
            client.wait_for_element(to_selenium(wait_for), timeout)

        client.find_element_when_present(to_selenium(trigger_locator)).click()
        client.wait_for_element(to_selenium(modal_locator), timeout)
        modal_el = client.find_element_by_locator(to_selenium(modal_locator))

        # The modal's content may load after its container; wait for any field.
        if fields:
            client.wait_until(
                lambda: any(
                    modal_el.find_elements(*to_selenium(field_locator))
                    for field_locator in fields.values()
                )
            )

        record: Dict[str, Optional[str]] = {}
        for field_name, field_locator in fields.items():
            try:
                child = modal_el.find_element(*to_selenium(field_locator))
                record[field_name] = child.text.strip() or None
            except (NoSuchElementException, StaleElementReferenceException):
                record[field_name] = None

        if close_modal_locator:
            try:
                client.find_element_by_locator(to_selenium(close_modal_locator)).click()
            except (
                NoSuchElementException,
                ElementClickInterceptedException,
                ElementNotInteractableException,
            ):
                pass  # Best-effort close — data already collected

        return record
    finally:
        if owned:
            client.close()
