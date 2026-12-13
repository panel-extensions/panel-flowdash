"""UI tests for the inspector's height: its header and tabs stay put while the shown tab scrolls."""

import pandas as pd
import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from tests.test_code_panel import make_editor
from tests.ui.util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TIMEOUT = 15000

ROWS = pd.DataFrame({"name": [f"Row {i}" for i in range(40)], "value": range(40)})


@register(
    page=False,
    component=True,
    title="Tall",
    provides=[{"key": "table", "type": "dataframe"}],
)
class Tall(Viewer):
    """A component whose settings and data are taller than the inspector."""

    first = param.String(default="a")
    second = param.String(default="b")
    third = param.String(default="c")
    fourth = param.String(default="d")
    fifth = param.String(default="e")
    sixth = param.String(default="f")
    seventh = param.String(default="g")
    eighth = param.String(default="h")
    ninth = param.String(default="i")
    tenth = param.String(default="j")
    eleventh = param.String(default="k")
    twelfth = param.String(default="l")

    @param.output(param.DataFrame)
    def table(self):
        return ROWS

    def __panel__(self):
        return "tall"


# Scroll the shown tab's page to its end and report what scrolled.
_SCROLL_TO_END = """(el) => {
  el.scrollTop = el.scrollHeight;
  return {top: el.scrollTop, overflow: el.scrollHeight - el.clientHeight};
}"""

# How far the page, and every scrolling element of the sidecar outside the tab's page, are scrolled.
_OUTER_SCROLL = """(page) => {
  let scrolled = window.scrollY + document.scrollingElement.scrollTop;
  let el = page.parentElement || page.getRootNode().host;
  while (el) {
    scrolled += el.scrollTop;
    if (el.classList.contains('fd-sidecar')) break;
    el = el.parentElement || (el.getRootNode() && el.getRootNode().host);
  }
  return scrolled;
}"""


def _tab(page, name):
    return page.locator(".fd-sidecar").get_by_role("tab", name=name, exact=True)


def _tab_page(page):
    return page.locator(".fd-sidecar .fd-tab-page").filter(visible=True)


def _select(page, editor, node):
    page.locator(f".react-flow__node[data-id='{node}']").click()
    wait_until(lambda: editor._flow.selection.get("nodes") == [node], page, timeout=TIMEOUT)


@pytest.mark.parametrize("width", [1440, 900], ids=["wide", "narrow"])
def test_a_tab_scrolls_inside_itself_under_the_header_and_tabs(page, width):
    editor = FlowDash({"T/tall": Tall}, notifications=False, include_builtin_components=False)
    node = editor.add_component("T/tall", position=(0, 0))
    page.set_viewport_size({"width": width, "height": 700})
    serve_component(page, editor)
    _select(page, editor, node)
    sidecar = page.locator(".fd-sidecar")
    title = sidecar.get_by_text(editor.node_name(node), exact=True).first
    tab_bar = sidecar.get_by_role("tablist")
    expect(title).to_be_visible(timeout=TIMEOUT)
    title_box, bar_box = title.bounding_box(), tab_bar.bounding_box()

    overflowed = []
    for name in ("Settings", "Data", "Tile"):
        _tab(page, name).click()
        expect(_tab(page, name)).to_have_attribute("aria-selected", "true")
        body = _tab_page(page)
        expect(body).to_have_count(1)
        if name == "Data":
            expect(body.locator(".fd-data-table")).to_be_visible(timeout=TIMEOUT)
        scrolled = body.evaluate(_SCROLL_TO_END)
        if scrolled["overflow"] > 0:
            wait_until(lambda body=body: body.evaluate("el => el.scrollTop") > 0, page)
            overflowed.append(name)
        assert body.evaluate(_OUTER_SCROLL) == 0
        assert title.bounding_box() == title_box
        assert tab_bar.bounding_box() == bar_box
        # The tab's page ends inside the window, so its end can be scrolled to.
        assert body.bounding_box()["y"] + body.bounding_box()["height"] <= 700
    assert {"Settings", "Data"} <= set(overflowed)


def test_the_spec_tab_fills_the_inspector_with_its_footer_above_the_result(page):
    editor, query = make_editor()
    page.set_viewport_size({"width": 1440, "height": 700})
    serve_component(page, editor)
    _select(page, editor, query)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    _tab(page, "Spec").click(timeout=TIMEOUT)
    panel = page.locator(".fd-spec-tab .fd-code-panel")
    expect(panel).to_be_visible(timeout=TIMEOUT)
    footer = panel.locator(".fd-code-footer-bar")
    result = panel.locator(".fd-code-panel-result")
    expect(footer).to_be_visible(timeout=TIMEOUT)

    body = _tab_page(page)
    # The code panel fits the tab, which has nothing to scroll.
    assert body.evaluate("el => el.scrollHeight - el.clientHeight") <= 1
    page_box, panel_box = body.bounding_box(), panel.bounding_box()
    assert abs(panel_box["height"] - page_box["height"]) <= 1
    assert page_box["y"] + page_box["height"] <= 700
    # The editor ends at its footer, which ends above the result.
    footer_box = footer.bounding_box()
    editor_box = panel.locator(".fd-code-panel-editor").bounding_box()
    assert abs(editor_box["y"] + editor_box["height"] - footer_box["y"]) <= 1
    assert footer_box["y"] + footer_box["height"] <= result.bounding_box()["y"]
