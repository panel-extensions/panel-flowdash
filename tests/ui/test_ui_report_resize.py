"""UI tests of a report block's height: resizing a chart block by its handle, and content taller than the block."""

import struct
import zlib

import panel as pn
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, stable_box

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Sales chart")
def chart(config):
    return pn.pane.Markdown("sales chart", sizing_mode="stretch_both")


def _png(width, height):
    """Return a plain grey PNG of *width* by *height* pixels."""

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


@register(page=False, component=True, title="Tall figure")
def figure(config):
    # A figure that keeps its aspect at the block's width, whatever height it is given.
    return pn.Column(
        pn.pane.PNG(_png(100, 200), sizing_mode="scale_width"), sizing_mode="stretch_both"
    )


@register(page=False, component=True, title="Tall KPI figure", tags=["kpi"])
def kpi_figure(config):
    return figure(config)


def _serve(page, component="Test/chart", block=None):
    """Serve a report showing *component* with *block*'s settings, open it and return the session's apps."""
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Sales", kind=REPORT_KIND)
    model.items = [AssetItem(instance_id="sales", component_id=component)]
    model.report = {
        "title": "Sales review",
        "blocks": [{"heading": "Sales"}, {"node": "sales", **(block or {})}],
    }
    store.save_asset(model)
    apps = []

    def factory():
        app = FlowDashApp(
            registry=normalize_components(
                {"Test/chart": chart, "Test/figure": figure, "Test/kpi_figure": kpi_figure}
            ),
            store=store,
            notifications=False,
        )
        apps.append(app)
        return app

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    _open_report(page)
    return apps


def _open_report(page):
    expect(page.locator(".fd-report-title")).to_have_text(
        "Sales review", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(page.locator(".flowdash-report").locator("img, .fd-report-sized").first).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )


def _sized(page):
    return page.locator(".flowdash-report .fd-report-sized").first


def _height(page):
    """The shown height of the sized block, or None while it re-renders."""
    box = _sized(page).bounding_box()
    return None if box is None else round(box["height"])


def _stored(apps):
    return apps[-1].editor.report["blocks"][1].get("height")


def _handle(page):
    return page.locator(".fd-report-resize button")


def _edit(page):
    """Enter edit mode, unless the page opened in it."""
    edit = page.get_by_role("button", name="Edit", exact=True)
    if edit.is_visible():
        edit.click()
    expect(_handle(page)).to_have_count(1, timeout=10000)
    _handle(page).scroll_into_view_if_needed()


def test_drag_a_chart_block_taller_then_reload_and_undo(page):
    apps = _serve(page)
    assert _height(page) == 320
    _edit(page)
    handle = stable_box(_handle(page), page)
    x, y = handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 60, steps=6)
    # The block grows as it is dragged, before the report changes.
    wait_until(lambda: _height(page) == 380, page)
    assert _stored(apps) is None
    page.mouse.move(x, y + 100, steps=4)
    page.mouse.up()
    wait_until(lambda: _stored(apps) == 420, page, timeout=10000)
    wait_until(
        lambda: "420 pixels high" in (_handle(page).get_attribute("aria-label") or ""), page
    )
    assert _height(page) == 420
    editor = apps[-1].editor
    assert editor.edit_history.undo_label.endswith("Resized a block in the report")

    page.get_by_role("button", name="Save", exact=True).click()
    wait_until(lambda: not editor.dirty, page, timeout=10000)
    page.reload()
    wait_until(lambda: len(apps) == 2, page, timeout=DASHBOARD_LOAD_TIMEOUT)
    _open_report(page)
    wait_until(lambda: _height(page) == 420, page, timeout=10000)

    _edit(page)
    _handle(page).focus()
    page.keyboard.press("ControlOrMeta+z")
    wait_until(lambda: _stored(apps) is None, page, timeout=10000)
    wait_until(lambda: _height(page) == 320, page)


def test_keyboard_resize_and_double_click_reset(page):
    apps = _serve(page)
    _edit(page)
    handle = _handle(page)
    handle.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    wait_until(lambda: _stored(apps) == 340, page, timeout=10000)
    expect(handle).to_be_focused()
    for _ in range(30):
        page.keyboard.press("ArrowUp")
    wait_until(lambda: _stored(apps) == 120, page, timeout=10000)
    wait_until(lambda: _height(page) == 120, page)
    handle.dblclick()
    wait_until(lambda: _stored(apps) is None, page, timeout=10000)
    wait_until(lambda: _height(page) == 320, page)


# The part of an element's box left visible by the ancestors that clip it, across shadow roots.
_VISIBLE_BOX = """
(el) => {
  let {top, bottom} = el.getBoundingClientRect();
  for (let node = el; node; ) {
    node = node.parentElement || node.getRootNode().host;
    if (node && getComputedStyle(node).overflowY !== "visible") {
      const box = node.getBoundingClientRect();
      top = Math.max(top, box.top);
      bottom = Math.min(bottom, box.bottom);
    }
  }
  return {top, bottom};
}
"""


@pytest.mark.parametrize("component", ["Test/figure", "Test/kpi_figure"])
def test_a_view_taller_than_its_block_stays_above_the_caption(page, component):
    caption = "Sales by region"
    _serve(page, component, {"height": 300, "caption": caption})
    image = page.locator(".flowdash-report img")
    expect(image).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    text = page.locator(".flowdash-report").get_by_text(caption)
    expect(text).to_be_visible()
    # The image, scaled to the block's width, is far taller than the block.
    wait_until(lambda: image.bounding_box()["height"] > 600, page)

    shown = image.evaluate(_VISIBLE_BOX)
    caption_top = text.bounding_box()["y"]
    assert shown["bottom"] <= caption_top
