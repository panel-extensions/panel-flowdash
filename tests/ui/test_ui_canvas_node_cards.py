"""UI tests: every node card on the canvas renders its content after a burst of edits or palette drops."""

import panel as pn
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash.agent import DashboardOps
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.node_card import CardBridge
from panel_flowdash.ui.status_bar import CanvasShortcuts
from tests._helpers.ui.palette import _editor, _item, _search
from tests._helpers.ui.view_header import COMPONENTS

from .util import serve_component

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]


def test_canvas_handlers_are_removed_on_unmount(page):
    actions, keys = [], []
    holder = pn.Column()
    toggle = pn.widgets.Button(label="Toggle handlers")

    def mount(event):
        holder[:] = (
            []
            if holder.objects
            else [CardBridge(on_action=actions.append), CanvasShortcuts(on_key=keys.append)]
        )

    toggle.on_click(mount)
    node = pn.pane.HTML(
        '<div class="react-flow__node" data-id="a"><button data-fd-action="edit">Edit</button></div>'
    )
    serve_component(page, pn.Column(toggle, holder, node))
    page.evaluate("""() => {
      const tracked = ['pointerdown', 'mousedown', 'dblclick', 'click', 'keydown']
      window.handlers = new Map()
      const add = window.addEventListener, remove = window.removeEventListener
      window.addEventListener = function(type, fn, ...args) {
        if (tracked.includes(type)) handlers.set(type, fn)
        return add.call(this, type, fn, ...args)
      }
      window.removeEventListener = function(type, fn, ...args) {
        if (handlers.get(type) === fn) handlers.delete(type)
        return remove.call(this, type, fn, ...args)
      }
    }""")
    button = page.get_by_role("button", name="Toggle handlers")
    for _ in range(2):
        button.click()
        page.wait_for_function("handlers.size === 5", timeout=5000)
        button.click()
        page.wait_for_function("handlers.size === 0", timeout=5000)
    button.click()
    page.wait_for_function("handlers.size === 5", timeout=5000)
    page.get_by_role("button", name="Edit").click()
    page.keyboard.press("p")
    wait_until(lambda: bool(actions and keys), page)
    assert keys == ["p"]
    assert [a["action"] for a in actions] == ["edit"]


def _node_heights(page):
    return {
        node.get_attribute("data-id"): node.bounding_box()["height"]
        for node in page.locator(".react-flow__node").all()
    }


@pytest.mark.parametrize("run", range(20))
def test_every_node_card_has_its_content_after_quick_edits(page, run):
    editor = FlowDash(COMPONENTS, notifications=False, mode="wiring")
    editor.new_dashboard("Burst")
    ops = DashboardOps(editor)
    serve_component(page, editor)

    ops.add_node("Test/picker", name="picker")
    for i in range(3):
        ops.add_node("Test/chart", name=f"chart{i}")
        ops.connect("picker.picked", f"chart{i}.unit")

    def filled():
        heights = _node_heights(page)
        return len(heights) == 4 and all(height > 20 for height in heights.values())

    wait_until(filled, page, timeout=10000)


@pytest.mark.parametrize("run", range(10))
def test_dropped_node_card_renders(page, run):
    editor = _editor()
    ops = DashboardOps(editor)
    serve_component(page, editor)
    ops.add_node("Test/prices", name="prices")
    ops.add_node("Test/chart", name="chart")
    wait_until(lambda: len(_node_heights(page)) == 2, page, timeout=10000)

    for x in (80, 300):
        _search(page).fill("chart")
        wait_until(lambda: editor._palette_panel.query == "chart", page=page, timeout=8000)
        _item(page, "Price Chart").drag_to(
            page.locator(".react-flow__pane"), target_position={"x": x, "y": 300}
        )

    wait_until(
        lambda: (
            len(heights := _node_heights(page)) == 4
            and all(height > 20 for height in heights.values())
        ),
        page,
        timeout=10000,
    )
    heights = _node_heights(page)
    assert all(height > 20 for height in heights.values()), heights
