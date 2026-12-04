"""HTML extraction use cases."""

import inspect

import pytest

from conftest import Page
from parsio.core import FetchError, InvalidURLError
from parsio.core.html import use_cases

PAGE = """<!DOCTYPE html><html><head><title>T</title>
<meta name="description" content="Desc"><meta property="og:title" content="OG">
<link rel="canonical" href="https://x.example/c"></head><body>
<h1>Head</h1><h3>Sub</h3><nav><a href="in.html">in</a></nav><a href="/root">root</a>
<a href="#top">top</a><a href="mailto:a@b.c">mail</a>
<img src="i.png" alt="a"><img data-src="lazy.png">
<table class="t"><tr><th>k</th><th>k</th></tr><tr><td>v</td><td>w</td></tr></table>
<div class="card"><h2>One</h2><p>p</p></div><form><input name="q"></form>
<script>var hidden = 1;</script></body></html>"""

# Arguments the functions need besides html/url.
REQUIRED = {
    "extract_links_in_scope": {"container_selector": "nav"},
    "extract_elements_by_selector": {"selector": "h2"},
    "extract_attributes": {"tag": "img", "attribute": "src"},
    "extract_structured_blocks": {"container_selector": ".card"},
    "extract_items": {"item_selector": ".card", "fields": {"t": "h2"}},
}
FUNCTIONS = sorted(
    name
    for name, obj in vars(use_cases).items()
    if name.startswith("extract_") and inspect.isfunction(obj)
)


def test_all_use_cases_are_covered():
    assert len(FUNCTIONS) == 13


@pytest.fixture(scope="module")
def site(make_site):
    return make_site(
        {
            "/p/page.html": PAGE,
            "/docs": Page(status=301, headers={"Location": "/docs/"}),
            "/docs/": PAGE,
            "/missing": Page(PAGE, status=404),
        }
    )


@pytest.fixture
def requests_made(site):
    site.requests.clear()
    return site.requests


# --- html or url --------------------------------------------------------------


@pytest.mark.parametrize("name", FUNCTIONS)
class TestHtmlOrUrl:
    def test_html_only_fetches_nothing(self, name, requests_made):
        assert getattr(use_cases, name)(PAGE, **REQUIRED.get(name, {}))
        assert not requests_made

    def test_url_gives_the_same_result(self, name, site, requests_made):
        function, kwargs = getattr(use_cases, name), REQUIRED.get(name, {})
        url = site.url("/p/page.html")
        if "base_url" in inspect.signature(function).parameters:
            expected = function(PAGE, base_url=url, **kwargs)
        else:
            expected = function(PAGE, **kwargs)
        assert function(url=url, **kwargs) == expected
        assert [path for path, _ in requests_made] == ["/p/page.html"]

    def test_html_wins_over_url(self, name, site, requests_made):
        function, kwargs = getattr(use_cases, name), REQUIRED.get(name, {})
        function(PAGE, url=site.url("/p/page.html"), **kwargs)
        function("", url=site.url("/p/page.html"), **kwargs)
        assert not requests_made

    def test_neither_raises(self, name):
        with pytest.raises(ValueError, match="Either html or url"):
            getattr(use_cases, name)(**REQUIRED.get(name, {}))

    def test_fetch_errors_propagate(self, name, site):
        function, kwargs = getattr(use_cases, name), REQUIRED.get(name, {})
        with pytest.raises(FetchError):
            function(url=site.url("/missing"), max_retries=0, **kwargs)
        with pytest.raises(InvalidURLError):
            function(url="", **kwargs)

    def test_missing_required_arguments_raise_before_fetching(
        self, name, site, requests_made
    ):
        kwargs = REQUIRED.get(name, {})
        for left_out in kwargs:
            partial = {k: v for k, v in kwargs.items() if k != left_out}
            with pytest.raises(TypeError, match=left_out):
                getattr(use_cases, name)(url=site.url("/p/page.html"), **partial)
        assert not requests_made

    def test_url_is_keyword_only(self, name):
        parameters = inspect.signature(getattr(use_cases, name)).parameters
        assert parameters["url"].kind is inspect.Parameter.KEYWORD_ONLY

    def test_fetcher_options_are_used(self, name, site, requests_made):
        getattr(use_cases, name)(
            url=site.url("/p/page.html"),
            user_agent="UA-" + name,
            default_headers={"X-Test": "1"},
            **REQUIRED.get(name, {}),
        )
        headers = requests_made[0][1]
        assert headers["User-Agent"] == "UA-" + name
        assert headers["X-Test"] == "1"

    def test_unknown_keyword_arguments_raise(self, name, site):
        function, kwargs = getattr(use_cases, name), REQUIRED.get(name, {})
        with pytest.raises(TypeError, match="bogus"):
            function(PAGE, bogus=1, **kwargs)
        with pytest.raises(TypeError, match="bogus"):
            function(url=site.url("/p/page.html"), bogus=1, **kwargs)


def test_links_resolve_against_the_url_after_redirects(site):
    assert use_cases.extract_links(url=site.url("/docs")) == [
        site.url("/docs/in.html"),
        site.url("/root"),
    ]
    assert use_cases.extract_links_in_scope(url=site.url("/docs"), container_selector="nav") == [
        site.url("/docs/in.html")
    ]


def test_explicit_base_url_wins(site):
    links = use_cases.extract_links(url=site.url("/docs"), base_url="https://o.example/a/")
    assert links == ["https://o.example/a/in.html", "https://o.example/root"]


def test_positional_arguments_still_work():
    assert use_cases.extract_links(PAGE, "https://o.example/")[0] == "https://o.example/in.html"
    assert use_cases.extract_items(PAGE, ".card", {"t": "h2"}) == [{"t": "One"}]
    assert use_cases.extract_attributes(PAGE, "img", "src") == ["i.png"]
    assert use_cases.extract_table_as_records(PAGE, ".t") == [{"k": "v", "k_1": "w"}]


# --- extraction results ----------------------------------------------------------


def test_extract_text_content_skips_scripts():
    text = use_cases.extract_text_content(PAGE)
    assert "Head" in text and "One" in text
    assert "hidden" not in text and "T " not in text


def test_extract_links_skips_fragments_and_mail_links():
    assert use_cases.extract_links(PAGE) == ["in.html", "/root"]


def test_extract_images_uses_lazy_load_attributes():
    assert [image["src"] for image in use_cases.extract_images(PAGE)] == ["i.png", "lazy.png"]


def test_extract_headings():
    assert use_cases.extract_headings(PAGE) == {"h1": ["Head"], "h2": ["One"], "h3": ["Sub"]}


def test_extract_metadata():
    metadata = use_cases.extract_metadata(PAGE)
    assert metadata["title"] == "T"
    assert metadata["description"] == "Desc"
    assert metadata["og:title"] == "OG"
    assert metadata["canonical"] == "https://x.example/c"


def test_extract_structured_blocks():
    assert use_cases.extract_structured_blocks(PAGE, ".card") == [
        {"_text": "One p", "h2": "One", "p": "p"}
    ]


def test_extract_table_data():
    assert use_cases.extract_table_data(PAGE) == [[["k", "k"], ["v", "w"]]]


@pytest.mark.parametrize(
    "call",
    [
        lambda: use_cases.extract_items(PAGE, "", {}),
        lambda: use_cases.extract_elements_by_selector(PAGE, "[[invalid"),
        lambda: use_cases.extract_links_in_scope(PAGE, "   "),
    ],
    ids=["empty selector", "invalid selector", "blank container"],
)
def test_unusable_selectors_return_nothing(call):
    assert call() == []


CANONICAL = "https://shop.example/home"


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (f'<link rel="canonical" href="{CANONICAL}">', CANONICAL),
        (f'<link rel="alternate canonical" href="{CANONICAL}">', CANONICAL),
        (f'<link REL="Canonical" href="{CANONICAL}">', CANONICAL),
        (f'<link rel="canonical" href="  {CANONICAL} ">', CANONICAL),
        (f'<link rel="stylesheet" href="a.css"><link rel="canonical" href="{CANONICAL}">', CANONICAL),
        ('<link rel="stylesheet" href="a.css">', None),
        (f'<link rel="canonical-x" href="{CANONICAL}">', None),
        ('<link rel="canonical">', None),
    ],
    ids=["plain", "several rel values", "mixed case", "padded", "after other links",
         "none", "similar name", "no href"],
)
def test_canonical_link(head, expected):
    html = f"<html><head><title>t</title>{head}</head><body></body></html>"
    assert use_cases.extract_metadata(html)["canonical"] == expected


# --- form fields -----------------------------------------------------------------


def first_field(markup: str) -> dict:
    return use_cases.extract_form_fields(f"<html><body><form>{markup}</form></body></html>")[0]


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ('<button type="submit">Go</button>', "submit"),
        ("<button>Go</button>", "submit"),
        ('<button type="button">x</button>', "button"),
        ('<button type=" RESET ">x</button>', "reset"),
        ('<button type="bogus">x</button>', "submit"),
        ('<input name="a">', "text"),
        ("<textarea></textarea>", "textarea"),
        ("<select></select>", "select"),
    ],
)
def test_form_field_types(markup, expected):
    assert first_field(markup)["type"] == expected


def option(value, label):
    return {"value": value, "label": label}


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ('<option value="us">United States</option><option value="de">Germany</option>',
         [option("us", "United States"), option("de", "Germany")]),
        ('<option value="a,b">A, B</option>', [option("a,b", "A, B")]),
        ("<option>  New\n   York </option>", [option("New York", "New York")]),
        ('<option value="">Choose...</option>', [option("", "Choose...")]),
        ('<option value="1" label="One">ignored</option>', [option("1", "One")]),
        ('<optgroup label="g"><option value="1">a</option></optgroup><option value="2">b</option>',
         [option("1", "a"), option("2", "b")]),
        ('<option value="a">A<option value="b">B<option>C',
         [option("a", "A"), option("b", "B"), option("C", "C")]),
        ("<option>A<!-- note --></option>", [option("A", "A")]),
        ("", []),
    ],
    ids=["values and labels", "comma in value", "text as value", "empty value",
         "label attribute", "optgroup", "unclosed tags", "comment", "no options"],
)
def test_select_options(markup, expected):
    assert first_field(f"<select>{markup}</select>")["options"] == expected


def test_only_selects_have_options():
    assert "options" not in first_field('<input name="a">')
