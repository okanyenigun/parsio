from .use_cases import (
    create_client,
    close_client,
    scrape_page_text,
    scrape_page_html,
    scrape_links_from_page,
    scrape_table_from_page,
    scrape_cards_from_listing_page,
    scrape_infinite_scroll_html,
    scrape_infinite_scroll_attributes,
)

__all__ = [
    "create_client",
    "close_client",
    "scrape_page_text",
    "scrape_page_html",
    "scrape_links_from_page",
    "scrape_table_from_page",
    "scrape_cards_from_listing_page",
    "scrape_infinite_scroll_html",
    "scrape_infinite_scroll_attributes",
]
