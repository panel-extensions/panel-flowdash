"""UI tests: switching between Dataflow and Layout keeps the canvas and the tile grid mounted."""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from tests._helpers.ui.tile_fill import CHART, SLACK, ContainerChart

from .util import center, serve_component, stable_box

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TIMEOUT = 10000


@register(component=True, page=False, title="Note", default_size={"width": 300, "height": 200})
def note(config):
    return pn.ui.Markdown("A note", sizing_mode="stretch_both")


# The chart's Vega view, tagged the first time it is seen, with its drawn size and its tile's.
CHART_VIEW = """() => {
  for (const model of Bokeh.documents[0].all_models) {
    if (!model.type.endsWith("VegaPlot")) continue
    const view = Bokeh.index.find_one_by_id(model.id)
    if (!view || !view.vega_view || !view.el.isConnected) continue
    let tile = view.el
    while (tile && !(tile.classList && tile.classList.contains("muuri-grid-item"))) {
      tile = tile.parentNode || tile.host
    }
    if (!tile) continue
    view.vega_view.__fd_tag ??= Math.random()
    return {
      tag: view.vega_view.__fd_tag,
      height: view.vega_view.height(),
      box: view.el.offsetHeight,
      tile: tile.offsetHeight,
      shown: tile.offsetParent !== null,
    }
  }
  return null
}"""

VIEWPORT = """() => {
  const all = (root, out = []) => {
    root.querySelectorAll("*").forEach((el) => {
      if (el.classList.contains("react-flow__viewport")) out.push(el)
      if (el.shadowRoot) all(el.shadowRoot, out)
    })
    return out
  }
  const [viewport] = all(document)
  return viewport ? viewport.style.transform : null
}"""


def _editor(**params):
    editor = FlowDash(
        {CHART: ContainerChart, "Demo/note": note},
        notifications=False,
        include_builtin_components=False,
        history_coalesce=0,
        **params,
    )
    editor.add_component(CHART, instance_id="chart")
    editor.add_component("Demo/note", instance_id="note")
    return editor


def _fills(chart):
    return (
        chart is not None
        and chart["shown"]
        and chart["height"] > 100
        and chart["tile"] - SLACK < chart["box"] <= chart["tile"]
    )


def _settled_camera(page):
    """The canvas's transform once the zoom animation has ended."""
    seen = [page.evaluate(VIEWPORT)]

    def settled():
        seen.append(page.evaluate(VIEWPORT))
        return seen[-1] == seen[-2]

    wait_until(settled, page, timeout=TIMEOUT, interval=200)
    return seen[-1]


def _tab(page, editor, tab, mode):
    page.get_by_role("button", name=tab, exact=True).click()
    wait_until(lambda: editor.mode == mode, page, timeout=TIMEOUT)


def test_charts_and_the_camera_survive_switching_between_dataflow_and_layout(page):
    page.set_viewport_size({"width": 1400, "height": 900})
    editor = _editor()
    serve_component(page, editor)

    _tab(page, editor, "Layout", "dashboard")
    wait_until(lambda: _fills(page.evaluate(CHART_VIEW)), page, timeout=TIMEOUT)
    tag = page.evaluate(CHART_VIEW)["tag"]

    _tab(page, editor, "Dataflow", "wiring")
    canvas = page.locator(".react-flow__pane").first
    expect(canvas).to_be_visible()
    box = stable_box(canvas, page)
    page.mouse.move(*center(box))
    page.mouse.wheel(0, 300)
    wait_until(lambda: editor._flow.viewport is not None, page, timeout=TIMEOUT)
    camera = _settled_camera(page)
    # A resize while the grid is hidden has the chart measure an empty container.
    page.set_viewport_size({"width": 1200, "height": 800})

    _tab(page, editor, "Layout", "dashboard")
    # The same Vega view, redrawn at its tile's size rather than embedded again.
    wait_until(lambda: _fills(page.evaluate(CHART_VIEW)), page, timeout=TIMEOUT)
    assert page.evaluate(CHART_VIEW)["tag"] == tag

    _tab(page, editor, "Dataflow", "wiring")
    expect(canvas).to_be_visible()
    assert page.evaluate(VIEWPORT) == camera


def _tile(page, text):
    return page.locator(".muuri-grid-item").filter(has_text=text)


def test_tiles_drag_in_layout_after_entering_edit_mode_from_the_dashboard(page):
    page.set_viewport_size({"width": 1400, "height": 900})
    editor = _editor(editable=False)
    serve_component(page, editor)
    expect(_tile(page, "A note")).to_be_visible()

    editor.editable = True
    wait_until(lambda: editor.mode == "wiring", page, timeout=TIMEOUT)
    _tab(page, editor, "Layout", "dashboard")
    _tab(page, editor, "Dataflow", "wiring")
    _tab(page, editor, "Layout", "dashboard")

    before = {e["instance_id"]: e for e in editor.layout}["note"]
    tile = _tile(page, "A note")
    tile.hover()
    handle = tile.locator(".muuri-handle.resize")
    start = center(stable_box(handle, page))
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(start[0] + 200, start[1] + 150, steps=10)
    page.mouse.up()

    def resized():
        after = {e["instance_id"]: e for e in editor.layout}["note"]
        return (after.get("width"), after.get("height")) != (
            before.get("width"),
            before.get("height"),
        )

    wait_until(resized, page, timeout=TIMEOUT)


def test_nodes_added_moved_and_removed_in_layout_show_on_the_canvas(page):
    page.set_viewport_size({"width": 1400, "height": 900})
    editor = _editor()
    serve_component(page, editor)
    node = page.locator(".react-flow__node[data-id='note']")
    expect(node).to_be_visible()
    before = stable_box(node, page)

    _tab(page, editor, "Layout", "dashboard")
    editor.add_component("Demo/note", instance_id="added")
    editor.remove_component("chart")
    position = next(n for n in editor._flow.nodes if n["id"] == "note")["position"]
    editor._flow.patch_node_props(
        "note", {"position": {"x": position["x"] + 200, "y": position["y"] + 100}}
    )

    _tab(page, editor, "Dataflow", "wiring")
    expect(page.locator(".react-flow__node[data-id='added']")).to_be_visible()
    expect(page.locator(".react-flow__node[data-id='chart']")).to_have_count(0)
    expect(node).to_be_visible()
    after = stable_box(node, page)
    assert (after["x"], after["y"]) != (before["x"], before["y"])
