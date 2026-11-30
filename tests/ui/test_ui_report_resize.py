"""UI tests of resizing a chart block of the report by the handle on its bottom edge."""

import panel as pn
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import DashboardItem, MemoryDashboardStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, stable_box

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Sales chart")
def chart(config):
    return pn.pane.Markdown("sales chart", sizing_mode="stretch_both")


def _serve(page):
    """Serve a dashboard whose report shows a chart, open the report and return the session's apps."""
    store = MemoryDashboardStore()
    model = store.create_dashboard(resolve_identity().user, "Sales")
    model.items = [DashboardItem(instance_id="sales", component_id="Test/chart")]
    model.report = {"title": "Sales review", "blocks": [{"heading": "Sales"}, {"node": "sales"}]}
    store.save_dashboard(model)
    apps = []

    def factory():
        app = FlowDashApp(
            registry=normalize_components({"Test/chart": chart}),
            store=store,
            notifications=False,
        )
        apps.append(app)
        return app

    serve_component(
        page, {"/": factory, "/dash/[^/]+": factory}, suffix=f"/dash/{model.dashboard_id}"
    )
    _open_report(page)
    return apps


def _open_report(page):
    page.get_by_role("button", name="Report", exact=True).click(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".fd-report-title")).to_have_text("Sales review")
    expect(_sized(page)).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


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
