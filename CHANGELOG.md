# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.0.10] - 2026-12-28

The first published version with the changes listed under 0.0.9.

### Fixed

- `max_page_time` ends a page on time on Windows. The clock there moves in steps
  of about 15 ms, so a pause that used up the page's time could return without
  raising `NavigationError`, and the next command could then close a browser that
  was working.

## [0.0.9] - 2026-12-28

Not published to PyPI: a test failed on Windows, see 0.0.10.

### Added

- `allow_downloads` option on `create_client` and `SeleniumClient`. With
  `allow_downloads=False` every browser the client starts, also after a restart
  or a crash, refuses downloads. The default still saves a file that a URL
  serves to the user's download folder.
- `max_page_time` option: the most seconds one page may take in all, covering
  the load, retries, scrolling and reading the source. Past it,
  `NavigationError` ("timed out") is raised. It works from any thread, and a
  browser that is still busy is closed. No limit by default.

### Fixed

- `go_to` raises `NavigationError` ("no page opened") for a URL that opens no
  page, because it serves a download or an empty response such as 204. It used
  to succeed and leave the previous page in place, whose content was then taken
  for that of the new URL. The browser is left on a blank page.
- A page whose scripts hang no longer makes the next `go_to` fail: the client
  replaces the browser. The new one does not have the old one's cookies.

### Changed

- A page that stops answering after it has loaded raises `NavigationError`. It is
  also still a selenium `TimeoutException`, as before.
- A page that hangs while loading is not tried again; one that is only slow still
  gets its `navigation_retries`.
- Nothing is printed any more. Progress and retries go to the `parsio` logger of
  the `logging` module, without chromedriver's stack traces, and are silent
  unless the application configures logging.

## [0.0.8] - 2026-12-28

### Fixed

- `HTMLFetcher`, and the `url=` form of the extraction functions, no longer let
  other exceptions than `FetchError` through for malformed addresses. A host
  such as `a..b.com`, or one with a label over 63 characters, raised urllib3's
  `LocationParseError`, and a redirect to a malformed address could also raise
  `ValueError` or `UnicodeDecodeError`. The original error is the `__cause__`.
- A page with a malformed `Content-Length` header, such as `abc` or `5, 5`, is
  now fetched instead of raising `ValueError`. `max_content_bytes` still applies.

## [0.0.7] - 2026-12-22

### Fixed

- Several clients in one process no longer crash each other. Each browser
  start let undetected-chromedriver delete its chromedriver and download a new
  one to the same path, and every other client's chromedriver, still running
  from the deleted file, crashed on its next error (a page that does not
  resolve or times out): it writes a stack trace with every error and cannot
  read its own binary for it. Restarting the crashed browser then deleted the
  file again under the others. Seen as `RemoteDisconnected` and "The browser
  crashed" warnings, and pages taking 50 s instead of a few.

### Changed

- The first client for a Chrome version downloads that version's latest
  chromedriver from Chrome for Testing, patches it as undetected-chromedriver
  does, and keeps it in parsio's cache folder (`~/.cache/parsio/chromedriver`
  on Linux, `~/Library/Caches/parsio/chromedriver` on macOS,
  `%LOCALAPPDATA%\parsio\Cache\chromedriver` on Windows). Every later
  client, in any thread or process, starts from that file, so starting a
  browser no longer downloads chromedriver each time (3 s instead of 13 s or
  more here). A new Chrome version gets a new file; a file in the cache is
  never deleted or rewritten. Chrome 114 and older still get their chromedriver
  from undetected-chromedriver.

### Added

- A `driver_executable_path` option on `create_client` and `SeleniumClient`, to
  use a chromedriver of your own instead of the cached one.

## [0.0.6] - 2026-12-18

### Added

- A `page_load_timeout` option on `create_client` and `SeleniumClient`
  (default 60 seconds): how long a page may take to load before the attempt
  fails. It was fixed at 60 seconds; `timeout` only limits element waits. It is
  applied to every browser the client starts, including after a restart or a
  crash.
- A `navigation_retries` option on `create_client` and `SeleniumClient`
  (default 2, so up to 3 attempts, as before): how many times a failed page
  load is tried again. With `page_load_timeout=10, navigation_retries=1` a page
  that does not load gives up after about 20 seconds instead of holding the
  browser for minutes.

### Changed

- A page that does not load within the page-load timeout, or whose renderer
  stops answering (chromedriver's `timeout: Timed out receiving message from
  renderer`), now gets only the plain retries, like a network error, and then
  raises `NavigationError` ("timed out while loading ..."). It used to be
  retried again after refreshing the page and again after restarting the
  browser, up to 9 attempts of 60 seconds each, and then raised Selenium's
  `TimeoutException`. This affects every client, whatever its options; catch
  `NavigationError` to handle every page that cannot be loaded.

### Fixed

- `go_to` (and so every browser use case) no longer fails with `TypeError:
  cannot unpack non-iterable NoneType object` when the browser returns nothing
  while the page's status is checked, as happened after renderer timeouts. The
  status is then unknown and `last_status` is `None`.

## [0.0.5] - 2026-12-15

### Added

- A `retry_after_crash` option on `create_client` and `SeleniumClient`. Set it
  to `False` to raise `NavigationError` as soon as a page crashes the browser,
  instead of trying the page once more in a new browser.

- A `max_retry_after` option on `HTMLFetcher` and the fetcher options of the
  HTML use cases (default 10 seconds): the most a retry waits when the server
  asks for it with a `Retry-After` header.

### Fixed

- A server answering 429 or 503 with a long `Retry-After` no longer holds a
  fetch for hours. The wait was limited only by urllib3's 6 hours, so a
  thread fetching such a page kept its process from exiting.
- When a page crashes chromedriver, `SeleniumClient.go_to` (and so every browser
  use case) no longer retries and refreshes the dead session, and no longer
  leaves the client holding it. It tries the page once more in a new browser,
  then raises `NavigationError` instead of a urllib3 `MaxRetryError`, and the
  next call starts a new browser. In a simulated crash this cut the time spent
  on a crashing page from 17 s to 7 s, and the next page no longer fails.

### Changed

- Requires `urllib3>=2.6.3`, the first release with `Retry(retry_after_max=...)`.

## [0.0.4] - 2026-12-05

### Added

- `scrape_scrolled_page_html` browser use case, which scrolls down one screen
  height a given number of times and returns the page HTML. Its run time
  doesn't depend on the page's length, unlike `scrape_infinite_scroll_html`.

## [0.0.3] - 2026-12-04

### Added

- Support for Python 3.13 and 3.14.
- `parsio.__version__`.
- The HTML use cases accept a `url` keyword argument and fetch the page when
  `html` is not given. Link extraction resolves relative links against it.
- The HTML use cases accept the `HTMLFetcher` settings (`timeout`, `user_agent`,
  `default_headers`, etc.) as keyword arguments, typed by `FetcherOptions`.
- `HTMLFetcher.fetch_with_url`, which also returns the URL after redirects.
- Everything exported by `parsio.core.html` and `parsio.core.browser` can also
  be imported from `parsio.core`.
- `SeleniumClient.wait_until`, `find_element_when_present` and
  `find_elements_when_present` for explicit waits.
- `NavigationError`, `SeleniumClient.last_status`, and a `raise_on_http_error`
  option on `SeleniumClient` and `create_client`.
- All browser use cases can be imported from `parsio.core.browser`.
- `create_client` accepts `binary_location` and `version_main`.
- `download_images` accepts a `base_url` for resolving relative image URLs.
- Browser use cases and `SeleniumClient` methods accept the same locator
  strategy names, including Selenium's (`css_selector`, `link_text`, etc.).
- `parsio.core.html` exports the HTML use cases, `HTMLFetcher` and its
  exceptions, `download_images` and `ImageDownloadResult`.

### Changed

- **Breaking:** `SeleniumClient.go_to` no longer sets a Selenium implicit wait,
  so `find_element`, `find_elements` and their `*_by_locator` variants now return
  immediately. Use the new methods or `wait_for_element` where waiting is needed.
- `scrape_load_more_listing` waits up to `timeout` seconds for new items after
  each click and stops when none appear.
- `scrape_paginated_listing` waits up to `timeout` seconds for the next page
  after each click, and stops early when the next-page control is disabled.
- **Breaking:** `submit_form` returns `None` instead of `True` when no
  `success_locator` is given, because success is not verified. Code that treats
  the result as a boolean should pass a `success_locator`.
- **Breaking:** `download_images` returns one result per input URL, in order.
  Inputs it cannot download, such as relative or `data:` URLs, are now reported
  with `success=False` instead of being left out.
- **Breaking:** `extract_form_fields` returns `options` of a `<select>` as a list
  of `{"value", "label"}` dictionaries (empty if there are none) instead of a
  comma-separated string of values.
- **Breaking:** the HTML use cases raise `ValueError` when neither `html` nor
  `url` is given. Passing `None` as `html` used to return an empty result.
- **Breaking:** `SeleniumClient.go_to`, and so every browser use case, raises
  `NavigationError` on HTTP 4xx/5xx responses and browser error pages. Pass a
  client created with `raise_on_http_error=False` to keep working with HTTP
  error pages. Network failures raise `NavigationError`, a subclass of
  `WebDriverException`.

### Fixed

- `parsio` can be imported on Python 3.12 and newer. `undetected-chromedriver`
  needs `distutils`, which Python 3.12 removed, so `setuptools` is now installed
  on those versions to provide it.
- `HTMLFetcher` no longer advertises brotli support when no brotli decoder is
  installed. Servers that honoured the header caused `fetch()` to silently return
  compressed binary data instead of HTML.
- `HTMLFetcher` no longer decodes UTF-8 pages as Latin-1 when the `Content-Type`
  header has no charset. The byte order mark and the charset declared in the
  document are now honoured; if nothing is declared, UTF-8 is tried first and
  Windows-1252 is the fallback.
- `HTMLFetcher.fetch()` no longer raises `RuntimeError` for XHTML responses
  without a charset, or `LookupError` for unrecognised charset names.
- Missing optional fields and end-of-list checks in browser use cases no longer
  block for 10 seconds each, and `submit_form` no longer overruns its `timeout`
  while waiting for `success_locator`.
- `scrape_load_more_listing` no longer loses a slow-loading batch when the
  button is removed while it loads.
- `scrape_paginated_listing` no longer stops after the first page when
  pagination re-renders results without changing the URL, or collects a page
  twice when the URL changes before the content does.
- Passing only `binary_location` to `SeleniumClient` now reads the version from
  that executable and no longer requires a standard Chrome installation.
- Chrome detection on Windows works: it looks for Chrome Canary and then regular
  Chrome in the standard install folders, and reads the version from the files
  beside `chrome.exe`. The previous path contained a literal `%USERNAME%`.
- `("class", "a b")` locators match elements having both classes instead of
  raising `InvalidSelectorException`.
- `extract_form_fields` reports `<button>` types as `submit`, `button` or
  `reset` instead of always `button`.
- If `driver.quit()` fails, `SeleniumClient.close()` now kills the chromedriver
  and browser of that client without needing `psutil`. The previous fallback
  required the undeclared `psutil` package and, with it installed, could kill
  the browsers of other clients.
- `extract_metadata()` now returns the canonical URL; `canonical` was always
  `None`.
- `SeleniumClient.go_to` no longer retries bad arguments (unsupported `wait_by`,
  invalid selector or URL) or unknown hosts. Other network errors are retried
  without refreshing or restarting the browser.
- `SeleniumClient.go_to` now completes the call that triggered a browser restart;
  retries after the restart were skipped if the previously loaded URL failed.
- Browser navigation no longer returns the content of 404, certificate error or
  redirect loop pages as if it had succeeded.

## [0.0.2] - 2026-08-14

### Added

- `navigate_to_page` browser use case to open a page and optionally wait for an
  element.
- `click_page_element` browser use case to open a page and click a single element.

## [0.0.1] - 2026-04-14

### Added

- Static HTML tools: fetching (`HTMLFetcher`), downloading, and parsing use cases.
- Selenium-based browser client, retry decorator, and browser use cases.
- MIT license.

[Unreleased]: https://github.com/okanyenigun/parsio/compare/v0.0.10...HEAD
[0.0.10]: https://github.com/okanyenigun/parsio/compare/v0.0.9...v0.0.10
[0.0.9]: https://github.com/okanyenigun/parsio/compare/v0.0.8...v0.0.9
[0.0.8]: https://github.com/okanyenigun/parsio/compare/v0.0.7...v0.0.8
[0.0.7]: https://github.com/okanyenigun/parsio/compare/v0.0.6...v0.0.7
[0.0.6]: https://github.com/okanyenigun/parsio/compare/v0.0.5...v0.0.6
[0.0.5]: https://github.com/okanyenigun/parsio/compare/v0.0.4...v0.0.5
[0.0.4]: https://github.com/okanyenigun/parsio/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/okanyenigun/parsio/compare/465ba46...v0.0.3
[0.0.2]: https://github.com/okanyenigun/parsio/compare/664a667...465ba46
[0.0.1]: https://github.com/okanyenigun/parsio/commit/664a667
