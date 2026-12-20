"""The browser side of the URL opener and font loader accepts only the URLs they are for."""

import panel as pn
import pytest
from panel.tests.util import wait_until

import panel_flowdash.app  # noqa: F401  (ui.shell imports the app module, which imports ui.shell)
from panel_flowdash.admin.sections import FontLoader, font_href
from panel_flowdash.ui.shell import UrlOpener

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = pytest.mark.ui

RECORD_OPEN = "window.__opened = []; window.open = (url) => { window.__opened.push(String(url)) }"

URLS = {
    "javascript": "javascript:document.title='pwned'",
    "data": "data:text/html,<script>document.title='pwned'</script>",
    "relative": "/admin",
    "web": "https://example.test/page",
}


def test_url_opener_opens_only_web_urls(page):
    page.add_init_script(RECORD_OPEN)
    opener = UrlOpener()
    buttons = []
    for name, url in URLS.items():
        button = pn.ui.Button(label=f"open {name}")
        button.on_click(lambda _event, url=url: opener.open_url(url))
        buttons.append(button)
    serve_component(page, pn.ui.Column(*buttons, opener))
    for name in URLS:
        page.get_by_role("button", name=f"open {name}").click()
    wait_until(lambda: page.evaluate("window.__opened.length") >= 1, page)
    page.wait_for_timeout(300)
    assert page.evaluate("window.__opened") == [URLS["web"]]


def test_font_loader_adds_only_google_font_stylesheets(page):
    page.route("**/fonts.googleapis.com/**", lambda route: route.abort())
    page.route("**/evil.test/**", lambda route: route.abort())
    inter = font_href("Inter")
    loaders = [
        FontLoader(href="https://evil.test/font.css"),
        FontLoader(href='"],script[x="'),
        FontLoader(href="javascript:alert(1)"),
        FontLoader(href=inter),
        FontLoader(href=inter),
    ]
    serve_component(page, pn.ui.Column(*loaders))
    links = page.locator("head link[data-flowdash-font]")
    expect(links).to_have_count(1)
    assert links.get_attribute("href") == inter
