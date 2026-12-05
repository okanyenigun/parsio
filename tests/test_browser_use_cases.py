"""Browser use cases in a real browser, against pages served locally."""

import time

import pytest
from selenium.common.exceptions import NoSuchElementException
from selenium.webdriver.common.by import By

from parsio.core.browser import use_cases as uc

pytestmark = pytest.mark.browser


def doc(body: str, js: str = "") -> str:
    return f"<!DOCTYPE html><html><body>{body}<script>{js}</script></body></html>"


def card(text, extra: str = "") -> str:
    return f'<div class="card"><h2>{text}</h2>{extra}</div>'


def later(js: str, ms: int) -> str:
    return f"setTimeout(() => {{ {js} }}, {ms});"


def append(html: str) -> str:
    return f"document.body.insertAdjacentHTML('beforeend', {html!r});"


def in_place_pages(end: str = "", button: str = '<button id="n">Next</button>', render: str = "draw()") -> str:
    """Three pages of two cards each, swapped in place.  *end* runs on page 3."""
    js = f"""
    let p = 1; const l = document.getElementById('l'), n = document.getElementById('n');
    const html = k => ['a', 'b'].map(s => '<div class="card"><h2>A' + k + '-' + s + '</h2></div>').join('');
    function draw() {{ l.innerHTML = html(p); if (p == 3) {{ {end} }} }}
    draw();
    n.onclick = e => {{ e.preventDefault(); if (p < 3) {{ p++; {render} }} }};
    """
    return doc('<div id="l"></div>' + button, js)


def linked(text: str, next_path=None) -> str:
    link = f'<a id="n" href="{next_path}">Next</a>' if next_path else ""
    return doc(card(text) + link)


LOCATORS = """<nav><a href="/in">Continue reading</a></nav><a href="/out">Other</a>
<div class="card product md:flex" id="c1" name="n1"><h2>One</h2></div>
<div class="card"><h2>Two</h2></div>
<table><tr><th>a</th></tr><tr><td>first</td></tr></table>
<table class="data prices" id="t2"><tr><th>a</th></tr><tr><td>second</td></tr></table>
<button id="b" onclick="this.textContent='done'; return false">Go now</button>"""

LOGIN = """<input id="p" type="password"><button id="s">go</button>
<script>s.onclick = () => document.body.insertAdjacentHTML('beforeend',
  p.value == 'good' ? '<p id=ok>in</p>' : '<p id=err>no</p>')</script>"""

PAGES = {
    "/locators": doc(LOCATORS),
    "/login": doc(LOGIN),
    "/cards": doc("".join(card(f"T{i}", '<span class="sale">s</span>' if i == 0 else "") for i in range(5))),
    "/late-cards": doc("", later(append(card("T0") + card("T1")), 2000)),
    "/late-button": doc("", later(append('<button id="b">ok</button>'), 1500)),
    "/late-form": doc(
        "",
        later(append(
            '<input id="u"><select id="c"></select><button id="s" onclick="document.body'
            ".insertAdjacentHTML('beforeend', '<p id=ok>' + u.value + c.value + '</p>')\">go</button>"
        ), 1500)
        + later("c.innerHTML = '<option value=a>Alpha</option><option value=b>Beta</option>'", 3000),
    ),
    "/more": doc(
        '<div id="l">' + card("T0") + '</div><button id="m">more</button>',
        "let n = 0; m.onclick = () => { n++; l.insertAdjacentHTML('beforeend',"
        " '<div class=card><h2>T' + n + '</h2></div>'); if (n == 2) m.remove() }",
    ),
    "/more-slow": doc(
        '<div id="l">' + card("T0") + '</div><button id="m">more</button>',
        "let n = 0; const b = m; b.onclick = () => { b.remove(); setTimeout(() => { n++;"
        " l.insertAdjacentHTML('beforeend', '<div class=card><h2>T' + n + '</h2></div>');"
        " if (n < 2) document.body.appendChild(b) }, 2000) }",
    ),
    "/modal": doc(
        '<button id="t">open</button>',
        "t.onclick = () => { document.body.insertAdjacentHTML('beforeend', '<div id=d></div>');"
        " setTimeout(() => d.innerHTML = '<h2>Hi</h2>', 1500) }",
    ),
    "/search": doc(
        '<input id="q">',
        "q.onkeydown = e => { if (e.key == 'Enter') setTimeout(() => {" + append(card("T7")) + "}, 2000) }",
    ),
    "/scroll": doc('<div style="height:10px"></div>',
                   later(append('<div style="height:4000px">' + card("T0") + "</div>"), 2000)),
    # pagination
    "/gone": in_place_pages("n.remove()"),
    "/disabled": in_place_pages("n.disabled = true"),
    "/aria": in_place_pages("n.setAttribute('aria-disabled', 'true')"),
    "/noop": in_place_pages(),
    "/skeleton": in_place_pages(
        "n.remove()",
        render="l.innerHTML = '<div class=\"card\" style=\"height:9px\"></div>'; setTimeout(draw, 2000)",
    ),
    "/u1": linked("U1", "/u2"), "/u2": linked("U2", "/u3"), "/u3": linked("U3"),
    "/same1": linked("same", "/same2"), "/same2": linked("same", "/same3"), "/same3": linked("same"),
}

CARD = ("css", ".card")
TITLE = {"title": ("css", "h2")}


@pytest.fixture(scope="module")
def site(make_site):
    return make_site(PAGES)


def titles(records):
    return [record["title"] for record in records]


# --- locator strategies ------------------------------------------------------------


@pytest.mark.parametrize(
    ("locator", "expected"),
    [
        (("css", "#c1 h2"), "One"),
        (("css_selector", "#c1 h2"), "One"),
        (("CSS", "#c1 h2"), "One"),
        ((By.CSS_SELECTOR, "#c1 h2"), "One"),
        (("id", "c1"), "One"),
        (("name", "n1"), "One"),
        (("xpath", "//h2"), "One"),
        (("tag", "h2"), "One"),
        (("tag_name", "h2"), "One"),
        (("class", "card"), "One"),
        (("class_name", "card"), "One"),
        (("class", "  product   card "), "One"),
        (("class", "md:flex card"), "One"),
        (("class", "card missing"), None),
        (("link", "Continue reading"), "Continue reading"),
        (("link_text", "Continue reading"), "Continue reading"),
        (("partial_link_text", "Continue"), "Continue reading"),
    ],
)
def test_locator_strategies(client, site, locator, expected):
    result = uc.monitor_page_for_change(site.url("/locators"), locator, driver=client)
    assert result["current_value"] == expected


def test_unknown_strategy_raises(client, site):
    with pytest.raises(ValueError):
        uc.monitor_page_for_change(site.url("/locators"), ("bogus", "x"), driver=client)


@pytest.mark.parametrize(
    ("locator", "expected"),
    [
        (("css", "#t2"), "second"),
        (("id", "t2"), "second"),
        (("class", "prices"), "second"),
        (("class", "data prices"), "second"),
        (("xpath", "//table[2]"), "first"),
    ],
)
def test_scrape_table_from_page(client, site, locator, expected):
    assert uc.scrape_table_from_page(site.url("/locators"), locator, driver=client)[0]["a"] == expected


@pytest.mark.parametrize(
    ("locator", "expected"),
    [(("tag", "a"), ["in", "out"]), (("css", "nav"), ["in"]), (("css_selector", "nav"), ["in"])],
)
def test_scrape_links_from_page(client, site, locator, expected):
    links = uc.scrape_links_from_page(site.url("/locators"), locator, driver=client)
    assert [link.rsplit("/", 1)[1] for link in links] == expected


def test_client_methods_accept_strategy_names(client, site):
    client.go_to(site.url("/locators"))
    assert client.find_element("css", "nav a").text == "Continue reading"
    assert client.find_element("link_text", "Continue reading").text == "Continue reading"
    assert len(client.find_elements("class", "card product")) == 1
    client.click("#b", "css")
    assert client.find_element("id", "b").text == "done"
    with pytest.raises(ValueError):
        client.find_element("bogus", "x")


# --- waiting for content -----------------------------------------------------------


def test_cards_with_optional_field(client, site):
    records = uc.scrape_cards_from_listing_page(site.url("/cards"), CARD, {"sale": ("css", ".sale")}, driver=client)
    assert [record["sale"] for record in records] == ["s", None, None, None, None]


def test_cards_rendered_late(client, site):
    assert titles(uc.scrape_cards_from_listing_page(site.url("/late-cards"), CARD, TITLE, driver=client)) == ["T0", "T1"]


def test_click_element_rendered_late(client, site):
    assert uc.click_page_element(site.url("/late-button"), ("id", "b"), driver=client) is True


def test_monitor_element_rendered_late(client, site):
    assert uc.monitor_page_for_change(site.url("/late-button"), ("id", "b"), driver=client)["current_value"] == "ok"


def test_modal_content_rendered_late(client, site):
    result = uc.extract_from_modal_workflow(
        site.url("/modal"), ("id", "t"), ("id", "d"), {"h": ("css", "h2"), "x": ("css", ".x")}, driver=client
    )
    assert result == {"h": "Hi", "x": None}


def test_search_results_rendered_late(client, site):
    records = uc.search_site_and_extract_results(site.url("/search"), "a", ("id", "q"), CARD, TITLE, driver=client)
    assert titles(records) == ["T7"]


def test_infinite_scroll_waits_for_the_anchor(client, site):
    html = uc.scrape_infinite_scroll_html(site.url("/scroll"), scroll_anchor_locator=CARD, driver=client)
    assert 'class="card"><h2>T0' in html


@pytest.mark.parametrize("path", ["/more", "/more-slow"])
def test_load_more(client, site, path):
    records = uc.scrape_load_more_listing(site.url(path), ("id", "m"), CARD, TITLE, driver=client, timeout=6)
    assert titles(records) == ["T0", "T1", "T2"]


def test_filters_on_a_form_rendered_late(client, site):
    actions = [
        {"action": "type", "locator": ("id", "u"), "value": "x"},
        {"action": "select", "locator": ("id", "c"), "value": "b"},
        {"action": "click", "locator": ("id", "s")},
    ]
    assert uc.apply_filters_and_scrape_results(site.url("/late-form"), actions, ("id", "ok"), {}, driver=client) == [{}]


def test_filters_with_a_missing_element_raise(client, site):
    with pytest.raises(NoSuchElementException):
        uc.apply_filters_and_scrape_results(
            site.url("/cards"), [{"action": "click", "locator": ("id", "zz")}], CARD, TITLE, driver=client
        )


# --- forms ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("password", "verify", "expected"),
    [("bad", False, None), ("good", False, None), ("bad", True, False), ("good", True, True)],
)
def test_submit_form_result(client, site, password, verify, expected):
    extra = {"success_locator": ("id", "ok")} if verify else {}
    result = uc.submit_form(
        site.url("/login"), {"p": password}, {"p": ("id", "p")}, ("id", "s"), timeout=2, driver=client, **extra
    )
    assert result is expected


def test_submit_form_on_a_form_rendered_late(client, site):
    result = uc.submit_form(
        site.url("/late-form"),
        {"u": "x", "c": "Beta"},
        {"u": ("id", "u"), "c": ("id", "c")},
        ("id", "s"),
        success_locator=("xpath", "//p[@id='ok' and .='xb']"),
        timeout=3,
        driver=client,
    )
    assert result is True


# --- pagination ----------------------------------------------------------------------

ALL = [f"A{page}-{side}" for page in (1, 2, 3) for side in "ab"]


def paginate(client, site, path, **kwargs):
    kwargs.setdefault("timeout", 5)
    records = uc.scrape_paginated_listing(site.url(path), CARD, TITLE, ("id", "n"), driver=client, **kwargs)
    return titles(records)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/gone", ALL),
        ("/disabled", ALL),
        ("/aria", ALL),
        ("/noop", ALL),
        ("/skeleton", ALL),
        ("/u1", ["U1", "U2", "U3"]),
        ("/same1", ["same"] * 3),
    ],
    ids=["button removed", "button disabled", "aria-disabled", "no-op at the end",
         "placeholder while loading", "linked pages", "linked pages, same text"],
)
def test_pagination(client, site, path, expected):
    assert paginate(client, site, path) == expected


def test_pagination_max_pages_stops_without_waiting(client, site):
    started = time.monotonic()
    assert paginate(client, site, "/noop", max_pages=1) == ALL[:2]
    assert time.monotonic() - started < 4


def test_pagination_limit(client, site):
    assert paginate(client, site, "/gone", limit=3) == ALL[:3]


# --- scrolling a fixed number of screens ----------------------------------------------

# Heights are set from the window height, so the tests work at any window size.
TALL = doc("", "document.body.style.height = (window.innerHeight * 20) + 'px';")
SCROLL_PAGES = {
    "/tall": TALL,
    "/smooth": TALL.replace("<body>", "<body><style>html { scroll-behavior: smooth }</style>"),
    "/short": doc("", "document.body.style.height = (window.innerHeight * 2) + 'px';"),
    # Like the infinite scroll pages in the bug report: more content near the bottom.
    "/lazy": doc(
        '<div id="feed"></div>',
        "const add = () => { const d = document.createElement('div');"
        " d.style.height = (window.innerHeight * 2) + 'px'; d.className = 'batch';"
        " feed.appendChild(d); };"
        " add(); window.addEventListener('scroll', () => {"
        " if (window.innerHeight + window.scrollY > document.body.scrollHeight - 50) add(); });",
    ),
}


@pytest.fixture(scope="module")
def scroll_site(make_site):
    return make_site(SCROLL_PAGES)


def scroll_position(client):
    return client.execute_script("return [window.scrollY, window.innerHeight];")


@pytest.mark.parametrize("path", ["/tall", "/smooth"])
def test_scrolled_page_moves_one_screen_per_scroll(client, scroll_site, path):
    started = time.monotonic()
    uc.scrape_scrolled_page_html(scroll_site.url(path), scrolls=2, pause_seconds=0.5, driver=client)
    elapsed = time.monotonic() - started
    y, screen = scroll_position(client)
    assert y == 2 * screen
    assert elapsed < 1.0 + 5  # two pauses, plus page load


def test_scrolled_page_with_no_scrolls(client, scroll_site):
    uc.scrape_scrolled_page_html(scroll_site.url("/tall"), scrolls=0, driver=client)
    assert scroll_position(client)[0] == 0


def test_scrolled_page_stops_at_the_bottom(client, scroll_site):
    started = time.monotonic()
    uc.scrape_scrolled_page_html(scroll_site.url("/short"), scrolls=50, pause_seconds=0.5, driver=client)
    y = scroll_position(client)[0]
    bottom = client.execute_script(
        "return document.documentElement.scrollHeight - window.innerHeight;"
    )
    assert y == bottom
    assert time.monotonic() - started < 25 * 0.5


def test_scrolled_page_returns_content_loaded_by_scrolling(client, scroll_site):
    html = uc.scrape_scrolled_page_html(scroll_site.url("/lazy"), scrolls=3, pause_seconds=0.3, driver=client)
    assert html.count('class="batch"') > 1
