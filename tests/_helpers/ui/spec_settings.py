import pandas as pd
import panel as pn
import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import SpecSetting, register
from panel_flowdash.editor import FlowDash
from tests.ui.util import serve_component, stable_box

expect = pytest.importorskip("playwright.sync_api").expect


SETTINGS = [
    SpecSetting(
        "mark",
        label="Mark",
        widget="radio",
        options={"Bar": "bar", "Line": "line", "Point": "point"},
        group="Chart",
    ),
    SpecSetting("encoding.x.field", label="X", widget="select", choices="columns", of="data"),
    SpecSetting("title", label="Title", group="Labels"),
    SpecSetting("encoding.x.title", label="X title", group="Labels"),
]


SPEC = {
    "mark": "bar",
    "encoding": {
        "x": {"field": "year", "type": "ordinal", "axis": {"labelAngle": -45}},
        "y": {"field": "capacity", "type": "quantitative"},
    },
    "transform": [{"filter": "datum.year >= 2015"}],
}


DATA = pd.DataFrame({"year": [2014, 2015, 2016, 2017], "capacity": [5.0, 8.6, 8.2, 7.1]})


@register(
    page=False, component=True, title="Rows", provides=[{"key": "data", "type": "DataFrame"}]
)
class Rows(Viewer):
    data = param.DataFrame(default=DATA)

    def __panel__(self):
        return pn.ui.Str("rows")


@register(page=False, component=True, title="Chart", config=["spec"], extensions=["vega"])
class Chart(Viewer):
    data = param.DataFrame(default=None, allow_None=True)

    spec = param.Dict(
        default=SPEC, metadata={"flowdash": {"widget": "spec", "settings": SETTINGS}}
    )

    def __panel__(self):
        def render(spec, data):
            values = [] if data is None else data.to_dict("records")
            full = {
                "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                "width": "container",
                "height": "container",
                **spec,
                "data": {"values": values},
            }
            return pn.ui.Vega(full, sizing_mode="stretch_both", min_height=200)

        return pn.panel(
            pn.bind(render, self.param.spec, self.param.data), sizing_mode="stretch_both"
        )


def _open(page):
    editor = FlowDash(
        {"T/rows": Rows, "T/chart": Chart}, notifications=False, include_builtin_components=False
    )
    rows = editor.add_component("T/rows", position=(0, 0))
    chart = editor.add_component("T/chart", position=(320, 0))
    editor.connect(rows, "data", chart, "data")
    page.set_viewport_size({"width": 1440, "height": 900})
    serve_component(page, editor)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=8000)
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor._is_split, page, timeout=8000)
    node = page.locator(f".react-flow__node[data-id='{chart}']")
    # The canvas moves into the split's pane and fits its view, so a click
    # made while it settles can miss the node.
    for _ in range(5):
        stable_box(node, page)
        node.click()
        try:
            wait_until(lambda: editor._flow.selection.get("nodes") == [chart], page, timeout=2000)
            break
        except TimeoutError:
            continue
    # The header action switches from Settings to Spec.
    expect(page.locator(".fd-edit-spec")).to_be_visible(timeout=10000)
    expect(page.locator(".fd-sidecar .fd-spec-form")).to_have_count(0)
    page.locator(".fd-edit-spec").click()
    expect(page.locator(".fd-code-panel .fd-spec-form")).to_be_visible(timeout=10000)
    return editor, chart


# The SVG the chart on the tile draws, which holds its title; Panel draws Vega on a canvas.
CHART_SVG = """async () => {
  const doc = Bokeh.documents[0]
  const out = []
  for (const model of doc.all_models) {
    if (!model.type.endsWith("VegaPlot")) continue
    const view = Bokeh.index.find_one_by_id(model.id)
    if (view && view.vega_view) out.push(await view.vega_view.toSVG())
  }
  return out.join("")
}"""


def _chart_shows(page, text):
    return text in page.evaluate(CHART_SVG)
