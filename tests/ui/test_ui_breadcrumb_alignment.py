"""UI tests for the vertical alignment of the breadcrumb's separators and menu arrow."""

import pytest

from panel_flowdash import AssetItem, MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .test_ui_view_header import COMPONENTS
from .util import serve_component, stable_box

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

LONG_TITLE = "Quarterly turbine availability and curtailment review for every plant in the fleet"

# The vertical extent of an element's own text, not of its padded box.
_TEXT_BOX = """
(el) => {
  const node = [...el.childNodes].find((n) => n.nodeType === 3 && n.textContent.trim())
  const range = document.createRange()
  range.selectNodeContents(node || el)
  const box = range.getBoundingClientRect()
  return {top: box.top, bottom: box.bottom}
}
"""


def _serve(page, title, width, scheme, header_layout):
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    store = MemoryAssetStore()
    # A second dashboard gives the current segment its sibling menu and arrow.
    other = store.create_asset(resolve_identity().user, "Sibling")
    other.items = [AssetItem(instance_id="chart", component_id="Test/chart")]
    store.save_asset(other)
    model = store.create_asset(resolve_identity().user, title)
    model.items = [AssetItem(instance_id="chart", component_id="Test/chart")]
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            header_layout=header_layout,
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    page.locator(".flowdash-tile").filter(visible=True).first.wait_for()


def _middle(top, bottom):
    return (top + bottom) / 2


def _text_middle(locator):
    box = locator.evaluate(_TEXT_BOX)
    return _middle(box["top"], box["bottom"])


def _box_middle(locator, page):
    box = stable_box(locator, page)
    return box["y"] + box["height"] / 2


@pytest.mark.parametrize("header_layout", ["compact", "full"])
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(("width", "title"), [(1440, "Data Quality"), (1024, LONG_TITLE)])
def test_separator_and_menu_arrow_are_centred_on_the_text(
    page, width, title, scheme, header_layout
):
    _serve(page, title, width, scheme, header_layout)

    trail = page.locator("nav.MuiBreadcrumbs-root")
    current = trail.get_by_role("button", name=title)
    expect(current).to_be_visible()
    label = current.locator(".nb-label")
    arrow = current.locator("svg")
    separators = trail.locator(".MuiBreadcrumbs-separator").filter(visible=True)

    text = _text_middle(label)
    assert abs(_box_middle(arrow, page) - text) <= 1.5
    for i in range(separators.count()):
        assert abs(_box_middle(separators.nth(i), page) - text) <= 1.5
    dashboards = trail.get_by_role("link", name="Dashboards", exact=True)
    if dashboards.is_visible():
        assert abs(_text_middle(dashboards.locator(".nb-label")) - text) <= 1.5

    if title == LONG_TITLE:
        # The current segment truncates last, its arrow kept inside it.
        truncated = label.evaluate(
            "(el) => el.scrollWidth > el.clientWidth"
            " && getComputedStyle(el).textOverflow === 'ellipsis'"
        )
        assert truncated
        arrow_box, current_box = stable_box(arrow, page), stable_box(current, page)
        assert arrow_box["x"] + arrow_box["width"] <= current_box["x"] + current_box["width"]
