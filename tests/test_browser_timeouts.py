"""Page-load timeouts, navigation retries and navigation checks; no browser is started."""

from unittest import mock

import pytest
from selenium.common.exceptions import TimeoutException, WebDriverException

from parsio.core.browser import NavigationError, create_client
from parsio.core.browser import client as client_module
from parsio.core.browser.client import SeleniumClient
from parsio.core.browser.decorators import page_timed_out

RENDERER_TIMEOUT = "timeout: Timed out receiving message from renderer: -0.001"
URL = "http://slow.example/"


def fake_driver():
    driver = mock.Mock()
    driver.window_handles = ["main"]
    driver.current_url = URL
    driver.execute_script.return_value = [URL, 200]
    return driver


def client_with(driver, **options):
    """A client around *driver* whose browser restarts are recorded, not run."""
    client = SeleniumClient(driver=driver, wait_time=0, **options)

    def initialize():
        client._driver = driver

    client._initialize_driver = mock.Mock(side_effect=initialize)
    return client


# --- page_load_timeout -------------------------------------------------------------


@pytest.fixture
def started_drivers():
    """Every driver the client starts, without starting Chrome."""
    drivers = []

    def start(**kwargs):
        drivers.append(mock.Mock())
        return drivers[-1]

    with mock.patch.object(client_module.uc, "Chrome", side_effect=start), mock.patch.object(
        client_module, "detect_chrome_path_and_version", return_value=("/chrome", 150)
    ), mock.patch.object(client_module, "patched_chromedriver", return_value="/cache/chromedriver"):
        yield drivers


def test_page_load_timeout_is_applied_to_every_browser(started_drivers):
    client = create_client(page_load_timeout=10, navigation_retries=1, wait_time=0)
    client.restart_browser()
    client._reset_and_restore(None)
    assert len(started_drivers) == 3
    for driver in started_drivers:
        driver.set_page_load_timeout.assert_called_once_with(10)
        driver.set_script_timeout.assert_called_once_with(60)
    assert client._navigation_retries == 1


def test_page_load_timeout_defaults_to_60_seconds(started_drivers):
    SeleniumClient(wait_time=0)
    started_drivers[0].set_page_load_timeout.assert_called_once_with(60)


def test_a_given_driver_keeps_its_own_timeout():
    driver = fake_driver()
    SeleniumClient(driver=driver, page_load_timeout=10)
    driver.set_page_load_timeout.assert_not_called()


@pytest.mark.parametrize(
    "options", [{"page_load_timeout": 0}, {"page_load_timeout": -1}, {"navigation_retries": -1}]
)
def test_invalid_options(options):
    with pytest.raises(ValueError, match=next(iter(options))):
        SeleniumClient(driver=fake_driver(), **options)


# --- navigation_retries and page timeouts --------------------------------------------


@pytest.mark.parametrize(
    "error",
    [TimeoutException(RENDERER_TIMEOUT), WebDriverException(RENDERER_TIMEOUT)],
    ids=["TimeoutException", "WebDriverException"],
)
def test_page_timeout_gets_the_plain_retries_only(error):
    driver = fake_driver()
    driver.get.side_effect = error
    client = client_with(driver, navigation_retries=1)

    with pytest.raises(NavigationError, match="timed out while loading") as raised:
        client.go_to(URL)

    assert raised.value.url == URL
    assert raised.value.status is None
    assert raised.value.__cause__ is error
    assert driver.get.call_count == 2
    driver.refresh.assert_not_called()
    driver.quit.assert_not_called()
    client._initialize_driver.assert_not_called()


def test_navigation_retries_zero_makes_one_attempt():
    driver = fake_driver()
    driver.get.side_effect = TimeoutException(RENDERER_TIMEOUT)
    with pytest.raises(NavigationError):
        client_with(driver, navigation_retries=0).go_to(URL)
    assert driver.get.call_count == 1


def test_page_that_loads_on_the_retry():
    driver = fake_driver()
    driver.get.side_effect = [TimeoutException(RENDERER_TIMEOUT), None]
    client = client_with(driver, navigation_retries=1)
    client.go_to(URL)
    assert driver.get.call_count == 2
    assert client.last_status == 200


def test_browser_failure_keeps_the_progressive_retries():
    driver = fake_driver()
    error = WebDriverException("unknown error: session deleted because of page crash")
    driver.get.side_effect = error
    client = client_with(driver)

    with pytest.raises(WebDriverException) as raised:
        client.go_to(URL)

    assert raised.value is error  # not turned into a NavigationError
    # 3 attempts, refresh, 3 attempts, reset (which reloads the page once), 3 attempts
    assert driver.get.call_count == 10
    driver.refresh.assert_called_once()
    driver.quit.assert_called_once()
    client._initialize_driver.assert_called_once()


def test_browser_failure_uses_navigation_retries_in_every_phase():
    driver = fake_driver()
    driver.get.side_effect = WebDriverException("unknown error: session deleted")
    client = client_with(driver, navigation_retries=1)
    with pytest.raises(WebDriverException):
        client.go_to(URL)
    assert driver.get.call_count == 2 + 2 + 1 + 2


def test_page_timed_out():
    assert page_timed_out(TimeoutException(RENDERER_TIMEOUT))
    assert page_timed_out(WebDriverException(RENDERER_TIMEOUT))
    assert not page_timed_out(TimeoutException())  # WebDriverWait: an element did not appear
    assert not page_timed_out(WebDriverException("script timeout: result was not received"))
    assert not page_timed_out(WebDriverException("unknown error: net::ERR_TIMED_OUT"))
    assert not page_timed_out(TimeoutError(RENDERER_TIMEOUT))


def test_missing_wait_element_is_not_a_page_timeout():
    driver = fake_driver()
    client = client_with(driver, navigation_retries=0)
    with mock.patch.object(
        client_module, "WebDriverWait", side_effect=TimeoutException()
    ), pytest.raises(TimeoutException):
        client.go_to(URL, wait_element="nope", wait_by="id")
    driver.refresh.assert_called_once()  # still goes through refresh and reset
    client._initialize_driver.assert_called_once()


# --- _check_navigation ---------------------------------------------------------------


@pytest.mark.parametrize(
    "result",
    [None, [], [URL], [URL, 200, "extra"], "text", [None, 200], [URL, None]],
    ids=["None", "empty", "one item", "three items", "string", "no URL", "no status"],
)
def test_check_navigation_with_an_unexpected_result(result):
    driver = fake_driver()
    driver.execute_script.return_value = result
    client = client_with(driver)
    assert client._check_navigation(URL) is None
    assert client.last_status is None


def test_go_to_survives_an_unexpected_result():
    driver = fake_driver()
    driver.execute_script.return_value = None
    client = client_with(driver)
    client.go_to(URL)
    assert client.last_status is None
    assert driver.get.call_count == 1


@pytest.mark.parametrize(
    ("result", "expected"),
    [([URL, 200], None), ((URL, 404), 404), ([URL, 0], None)],
    ids=["list", "tuple", "no status"],
)
def test_check_navigation_still_reads_the_status(result, expected):
    driver = fake_driver()
    driver.execute_script.return_value = result
    error = client_with(driver)._check_navigation(URL)
    assert (error.status if error else None) == expected
