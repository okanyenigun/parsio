# parsio

Web scraping helpers for static HTML and for pages that need a real browser.

## Install

```bash
pip install parsio
```

Requires Python 3.11 or newer. The browser tools also need Google Chrome.

## Usage

Static pages, fetched with `requests` and parsed with BeautifulSoup:

```python
from parsio.core import extract_items, extract_links

links = extract_links(url="https://books.toscrape.com/")
books = extract_items(
    url="https://books.toscrape.com/",
    item_selector="article.product_pod",
    fields={"title": "h3 a", "price": ".price_color"},
)
```

Every `extract_*` function also accepts HTML you already have: `extract_links(html)`.

Pages rendered with JavaScript, using headless Chrome:

```python
from parsio.core import create_client, scrape_cards_from_listing_page

client = create_client()
try:
    cards = scrape_cards_from_listing_page(
        "https://books.toscrape.com/",
        card_locator=("css", "article.product_pod"),
        fields={"title": ("css", "h3 a")},
        driver=client,
    )
finally:
    client.close()
```

See [CHANGELOG.md](https://github.com/okanyenigun/parsio/blob/master/CHANGELOG.md) for changes. Licensed under MIT.
