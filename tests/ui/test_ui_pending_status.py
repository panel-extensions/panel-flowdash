"""UI tests: a node whose async output is computing shows as updating on its card and tile."""

import asyncio
import threading

import panel as pn
import param
import pytest
from panel.viewable import Viewer

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.editor import FlowDash

from .util import serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Counter", tags=["widget"])
class Counter(Viewer):
    n = param.Integer(default=0)

    @param.output(param.Integer)
    @param.depends("n")
    def value(self):
        return self.n

    def __panel__(self):
        button = pn.ui.Button(label="Bump")
        button.on_click(lambda _event: setattr(self, "n", self.n + 1))
        return button


# Held until the test has seen every place that shows the update: a fixed delay
# can end before a busy runner gets through the checks.
RELEASE = threading.Event()


class SlowDouble(Viewer):
    n = param.Integer(default=0)

    @param.output(param.Integer)
    @param.depends("n")
    async def doubled(self):
        n = self.n
        if n:
            while not RELEASE.is_set():
                await asyncio.sleep(0.05)
        return n * 2

    def __panel__(self):
        return pn.pane.Markdown(pn.bind(lambda n: f"Doubled input {n}", self.param.n))


class Echo(Viewer):
    n = param.Integer(default=0)

    def __panel__(self):
        return pn.pane.Markdown(pn.bind(lambda n: f"Echo {n}", self.param.n))


COMPONENTS = {"Test/counter": Counter, "Test/slow": SlowDouble, "Test/echo": Echo}


def test_a_computing_node_shows_updating_on_its_card_and_tile(page):
    editor = FlowDash(
        COMPONENTS,
        notifications=False,
        include_builtin_components=False,
        mode="dashboard",
        split=True,
    )
    editor.new_dashboard("Pending")
    ops = DashboardOps(editor)
    ops.add_node("Test/counter", name="counter")
    ops.add_node("Test/slow", name="slow")
    ops.add_node("Test/echo", name="echo")
    ops.connect("counter.value", "slow.n")
    ops.connect("slow.doubled", "echo.n")
    RELEASE.clear()
    serve_component(page, editor)

    echo_card = page.locator(f'.react-flow__node[data-id="{ops.instance_id("echo")}"] .fd-card')
    echo_tile = page.locator(".flowdash-tile").filter(has_text="Echo 0")
    expect(echo_card).to_have_class("fd-card fd-ok")
    expect(echo_tile.locator(".flowdash-tile-status")).to_be_hidden()

    page.get_by_role("button", name="Bump").click()

    try:
        expect(echo_card).to_have_class("fd-card fd-pending")
        expect(echo_tile.locator(".flowdash-tile-status")).to_have_text("Updating")
        expect(page.get_by_role("button", name="Updating 2 components")).to_be_visible()
    finally:
        RELEASE.set()
    expect(page.locator(".flowdash-tile").filter(has_text="Echo 2")).to_be_visible()
    expect(echo_card).to_have_class("fd-card fd-ok")
    expect(page.get_by_role("button", name="All outputs up to date")).to_be_visible()
    expect(
        page.locator(".flowdash-tile").filter(has_text="Echo 2").locator(".flowdash-tile-status")
    ).to_be_hidden()
