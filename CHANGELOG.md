# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- `HTMLFetcher` no longer advertises brotli support when no brotli decoder is
  installed. Servers that honoured the header caused `fetch()` to silently return
  compressed binary data instead of HTML.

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

[Unreleased]: https://github.com/okanyenigun/parsio/compare/465ba46...HEAD
[0.0.2]: https://github.com/okanyenigun/parsio/compare/664a667...465ba46
[0.0.1]: https://github.com/okanyenigun/parsio/commit/664a667
