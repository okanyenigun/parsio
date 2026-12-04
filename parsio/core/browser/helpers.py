"""Internal helpers for :mod:`parsio.core.browser.use_cases`."""

from selenium.common.exceptions import NoSuchElementException
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select
from typing import Any, List, Optional, Tuple
from .client import SeleniumClient
from .utils import to_selenium, Locator


def _select_option(client: SeleniumClient, element: Any, value: str) -> None:
    """Select a ``<select>`` option by visible text, falling back to its value
    attribute.  Waits for options that are populated after the page loads."""
    select = Select(element)

    def attempt() -> bool:
        try:
            select.select_by_visible_text(value)
        except NoSuchElementException:
            select.select_by_value(value)
        return True

    if not client.wait_until(attempt):
        attempt()  # raises NoSuchElementException


def _item_texts(client: SeleniumClient, elements: List[Any]) -> List[str]:
    """Visible text of each element, read in a single browser round-trip."""
    return client.execute_script(
        "return arguments[0].map(e => e.getClientRects().length"
        " ? (e.innerText || e.textContent || '').trim() : '');",
        elements,
    )


def _find_enabled_control(client: SeleniumClient, locator: Locator) -> Any:
    """Return the first match for *locator* unless it is marked as disabled,
    either itself or through its parent, in which case return ``None``."""
    element = client.find_element_by_locator(to_selenium(locator))
    marked_disabled = client.execute_script(
        "return [arguments[0], arguments[0].parentElement].some(n => n &&"
        " (n.getAttribute('aria-disabled') === 'true'"
        " || n.classList.contains('disabled')));",
        element,
    )
    return element if element.is_enabled() and not marked_disabled else None


def _click_next_page(
    client: SeleniumClient, item_locator: Locator, next_page_locator: Locator
) -> Optional[Tuple[str, List[Any], List[str]]]:
    """Click the next-page control and return the URL, items and item texts as
    they were just before the click, or ``None`` if the control is disabled."""
    control = _find_enabled_control(client, next_page_locator)
    if control is None:
        return None
    items = client.find_elements_by_locator(to_selenium(item_locator))
    before = (client.current_url, items, _item_texts(client, items))
    control.click()
    return before


def _wait_for_new_page(
    client: SeleniumClient,
    item_locator: Locator,
    previous_url: str,
    previous_items: List[Any],
    previous_texts: List[str],
    timeout: float,
) -> bool:
    """
    Wait until the listing shows a different page that has stopped changing
    between two polls.  A page is different when the item texts differ, or when
    the URL changed and the old items were replaced.  Returns ``False`` if that
    does not happen within *timeout* seconds.
    """
    last_texts: Optional[List[str]] = None

    def settled() -> bool:
        nonlocal last_texts
        items = client.find_elements_by_locator(to_selenium(item_locator))
        texts = _item_texts(client, items)
        stable, last_texts = texts == last_texts, texts
        if not stable or not items:
            return False
        if any(previous_texts) and not any(texts):
            return False  # blank placeholders shown while loading
        if texts != previous_texts:
            return True
        # Identical text can still be a new page after a real navigation.
        return client.current_url != previous_url and bool(
            EC.staleness_of(previous_items[0])(None)
        )

    return bool(client.wait_until(settled, timeout))
