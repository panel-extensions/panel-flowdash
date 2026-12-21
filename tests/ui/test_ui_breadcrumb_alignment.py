"""UI tests for the alignment of the breadcrumb: its separators, its menu arrow and its place in the top bar."""

import sys

import pytest

from panel_flowdash import AssetItem, MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from tests._helpers.ui.breadcrumb import _serve as _serve_trail, _store
from tests._helpers.ui.view_header import COMPONENTS

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, stable_box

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


# Where an element's text sits on the page: its left and right edges, its
# middle and its baseline (the bottom of a zero-size inline block placed on it).
_TEXT_LINE = """
(el) => {
  const range = document.createRange()
  range.selectNodeContents(el)
  const box = range.getBoundingClientRect()
  const probe = document.createElement('span')
  probe.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline'
  el.appendChild(probe)
  const baseline = probe.getBoundingClientRect().bottom
  probe.remove()
  return {left: box.left, right: box.right, middle: (box.top + box.bottom) / 2, baseline}
}
"""

# Where the toolbar's content starts, inside its padding.
_CONTENT_START = """
(el) => el.getBoundingClientRect().left + parseFloat(getComputedStyle(el).paddingLeft)
"""


# Windows' Chromium renders the 14 px trail's text a pixel higher in its line
# box than Linux and macOS do, so there the baselines measure 1.4 px apart.
_BASELINE_TOLERANCE = 1.5 if sys.platform == "win32" else 1


def _serve_route(page, route, width, scheme):
    page.emulate_media(color_scheme=scheme)
    store, (dash, _other) = _store("Plant overview", "Second")
    store, (report, _r2) = _store("Q3 Review", "Board deck", kind=REPORT_KIND, start=store)
    suffix = {
        "dashboards": "/dashboards",
        "dashboard": f"/asset/{dash}",
        "report": f"/asset/{report}",
    }
    _serve_trail(page, store, suffix[route], width=width)
    trail = page.locator("nav.MuiBreadcrumbs-root")
    expect(trail.locator(".nb-segment").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    stable_box(trail, page)
    return trail


def _bar(page):
    return page.locator(".header .MuiToolbar-root")


def _bar_middle(page):
    box = stable_box(_bar(page), page)
    return box["y"] + box["height"] / 2


def _first_label(trail):
    return trail.locator(".nb-label").filter(visible=True).first.evaluate(_TEXT_LINE)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(
    ("route", "width"), [("dashboards", 1120), ("dashboard", 1920), ("report", 1920)]
)
def test_the_app_name_and_the_trail_share_a_baseline_on_the_bars_centre_line(
    page, route, width, scheme
):
    trail = _serve_route(page, route, width, scheme)
    site = page.locator(".header .site")
    expect(site).to_be_visible()

    middle = _bar_middle(page)
    name = site.evaluate(_TEXT_LINE)
    first = _first_label(trail)
    assert abs(first["baseline"] - name["baseline"]) <= _BASELINE_TOLERANCE
    assert abs(name["middle"] - middle) <= 1
    assert abs(first["middle"] - middle) <= 1
    if route != "dashboards":
        for button in ("About this dashboard", "Edit"):
            target = page.get_by_role("button", name=button, exact=True)
            assert abs(_box_middle(target, page) - middle) <= 1
        chip = page.get_by_role("button", name="up to date").first
        assert abs(_box_middle(chip, page) - middle) <= 1
    # A modest gap, not a column of empty space, between the name and the trail.
    assert 12 <= first["left"] - name["right"] <= 16


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(("route", "width"), [("dashboard", 1120), ("report", 1440)])
def test_without_the_app_name_the_trail_keeps_the_same_room_and_centre_line(
    page, route, width, scheme
):
    trail = _serve_route(page, route, width, scheme)
    expect(page.locator(".header .site")).to_be_hidden()

    first = _first_label(trail)
    start = _bar(page).evaluate(_CONTENT_START)
    assert 12 <= first["left"] - start <= 16
    assert abs(first["middle"] - _bar_middle(page)) <= 1


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_edit_mode_save_caption_and_the_trail_sit_on_the_bars_centre_line(page, scheme):
    trail = _serve_route(page, "dashboard", 1920, scheme)
    page.get_by_role("button", name="Edit", exact=True).click()
    caption = page.get_by_text("All changes saved")
    expect(caption).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    middle = _bar_middle(page)
    assert abs(_text_middle(caption) - middle) <= 0.5
    assert abs(_first_label(trail)["middle"] - middle) <= 1
