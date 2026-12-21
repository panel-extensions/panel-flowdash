"""UI tests that a chart sized to its container fills a tile the layout gave no height."""

import panel as pn
import param
import pytest
from bokeh.plotting import figure
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.tile_layout import update_tile
from tests._helpers.ui.tile_fill import CHART, SPEC, ContainerChart

from .util import serve_component, stable_box

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

METHOD_CHART = "Demo/method_chart"


@register(component=True, page=False, title="Method chart")
class MethodChart(Viewer):
    """A chart a method renders once it has data, as Lumen's view nodes do."""

    ready = param.Boolean(default=False)

    @param.depends("ready")
    def _render(self):
        if not self.ready:
            return pn.pane.Markdown("Waiting for data")
        return pn.pane.Vega({**SPEC, "width": "container", "height": "container"})

    def __panel__(self):
        return pn.panel(self._render)


# What the chart drew at and the size of the grid item holding it, for the
# charts on the tile grid.
DRAWN = """() => {
  function item(el) {
    for (let node = el; node; node = node.parentNode || node.host) {
      if (node.classList && node.classList.contains("muuri-grid-item")) return node
    }
    return null
  }
  const out = []
  for (const model of Bokeh.documents[0].all_models) {
    if (!model.type.endsWith("VegaPlot")) continue
    const view = Bokeh.index.find_one_by_id(model.id)
    if (!view || !view.vega_view || !view.el.isConnected) continue
    const tile = item(view.el)
    if (!tile) continue
    out.push({
      height: view.vega_view.height(),
      box: view.el.offsetHeight,
      tile: tile.offsetHeight,
    })
  }
  return out
}"""

# The space a tile keeps around its view, as in test_ui_tile_fill.
SLACK = 120


def _fills(page):
    charts = page.evaluate(DRAWN)
    if len(charts) != 1:
        return False
    chart = charts[0]
    return chart["height"] > 100 and chart["tile"] - SLACK < chart["box"] <= chart["tile"]


def _editor(component=CHART):
    editor = FlowDash(
        {CHART: ContainerChart, METHOD_CHART: MethodChart},
        notifications=False,
        include_builtin_components=False,
    )
    editor.add_component(component)
    return editor


def _show(page, editor, tab, mode):
    if tab == "Split":
        if editor.mode != "dashboard":
            page.get_by_role("button", name="Layout", exact=True).click()
            wait_until(lambda: editor.mode == "dashboard", page, timeout=8000)
        if not editor.split:
            page.get_by_role("button", name="Show the dataflow beside").click()
        wait_until(lambda: editor._is_split, page, timeout=8000)
        return
    if tab == "Layout" and editor.split:
        page.get_by_role("button", name="Show the dataflow beside").click()
        wait_until(lambda: editor.mode == "dashboard" and not editor.split, page, timeout=8000)
        return
    page.get_by_role("button", name=tab, exact=True).click()
    wait_until(lambda: editor.mode == mode, page, timeout=8000)


@register(component=True, page=False, title="Points")
def points(config):
    plot = figure(
        x_range=(0, 1),
        y_range=(0, 1),
        sizing_mode="stretch_both",
        toolbar_location=None,
        tooltips=[("Site", "@site")],
    )
    plot.axis.visible = False
    plot.scatter(x="x", y="y", size=30, source={"x": [0.75], "y": [0.5], "site": ["Market"]})
    return pn.pane.Bokeh(plot)


def test_scaled_split_chart_uses_the_desktop_canvas_and_hover_coordinates(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    editor = FlowDash(
        {"Demo/points": points}, notifications=False, include_builtin_components=False
    )
    instance_id = editor.add_component("Demo/points")
    update_tile(editor, instance_id, width=100, height=360)
    serve_component(page, editor)
    _show(page, editor, "Split", "split")
    events = page.locator(".muuri-grid .bk-events").first
    box = stable_box(events, page)
    assert box["width"] < 600
    assert events.evaluate("el => el.clientWidth") > 1000
    page.mouse.move(box["x"] + box["width"] * 0.75, box["y"] + box["height"] / 2)
    expect(page.get_by_text("Market", exact=True)).to_be_visible()


def test_a_container_sized_chart_fills_its_tile_in_the_split(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    editor = _editor()
    editor.param.update(mode="dashboard", split=True)
    serve_component(page, editor)
    expect(page.locator(".gutter")).to_be_visible()

    wait_until(lambda: _fills(page), page, timeout=10000)


def test_a_container_sized_chart_fills_its_tile_after_switching_to_the_split(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    editor = _editor()
    serve_component(page, editor)

    _show(page, editor, "Layout", "dashboard")
    wait_until(lambda: _fills(page), page, timeout=10000)
    _show(page, editor, "Split", "split")
    expect(page.locator(".gutter")).to_be_visible()
    wait_until(lambda: _fills(page), page, timeout=10000)
    _show(page, editor, "Layout", "dashboard")
    _show(page, editor, "Split", "split")
    wait_until(lambda: _fills(page), page, timeout=10000)


def test_a_chart_a_method_renders_later_fills_its_tile(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    editor = _editor(METHOD_CHART)
    editor.param.update(mode="dashboard", split=True)
    serve_component(page, editor)
    expect(page.get_by_text("Waiting for data")).to_be_visible()

    (chart,) = editor._component_instances.values()
    chart.ready = True
    wait_until(lambda: _fills(page), page, timeout=10000)
    _show(page, editor, "Layout", "dashboard")
    _show(page, editor, "Split", "split")
    wait_until(lambda: _fills(page), page, timeout=10000)
