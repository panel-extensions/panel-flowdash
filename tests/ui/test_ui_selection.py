"""UI tests for a chart's selection output: brushing, debouncing a drag and clearing."""

import io
import itertools
import time

import duckdb
import numpy as np
import pandas as pd
import panel as pn
import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer
from PIL import Image

from panel_flowdash import SELECTION_TYPE, FlowDash, Selection, VegaLite, link_selection, register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.selection import EMPTY

from .util import serve_component, stable_box

pytest.importorskip("playwright")

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

FRAME = pd.DataFrame({"category": list("ABCDEF"), "price": [5, 15, 25, 35, 45, 55]})

SPEC = {
    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
    "width": 300,
    "height": 200,
    "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
    "mark": "bar",
    "data": {"values": FRAME.to_dict("records")},
    "encoding": {
        "x": {"field": "category", "type": "nominal"},
        "y": {"field": "price", "type": "quantitative"},
    },
}

SCATTER_FRAME = pd.DataFrame(
    {"x": np.linspace(0, 100, 200), "y": np.sin(np.linspace(0, 10, 200)) * 50 + 50}
)

SCATTER = {
    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
    "width": 300,
    "height": 200,
    "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x", "y"]}}],
    "mark": "point",
    "data": {"values": SCATTER_FRAME.to_dict("records")},
    "encoding": {
        "x": {"field": "x", "type": "quantitative"},
        "y": {"field": "y", "type": "quantitative"},
    },
}

MONTHS = pd.DataFrame({"date": pd.date_range("2025-01-01", "2025-12-31", freq="D"), "value": 1})

MONTHLY = {
    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
    "width": 300,
    "height": 200,
    "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
    "mark": "bar",
    "data": {
        "values": MONTHS.assign(
            date=(MONTHS.date - pd.Timestamp(0)) // pd.Timedelta(milliseconds=1)
        ).to_dict("records")
    },
    "encoding": {
        "x": {"field": "date", "timeUnit": "yearmonth", "type": "temporal"},
        "y": {"aggregate": "sum", "field": "value", "type": "quantitative"},
    },
}

CHART, SINK = "UITest/SelectionChart", "UITest/SelectionSink"


@register(
    component=True,
    page=False,
    title="Selection chart",
    provides=[{"key": "selection", "type": SELECTION_TYPE}],
    default_size={"width": 420, "height": 300},
)
class SelectionChart(Viewer):
    selection = param.ClassSelector(class_=Selection, default=EMPTY)

    spec = SPEC

    debounce = 150

    def __init__(self, **params):
        super().__init__(**params)
        self.pane = pn.pane.Vega(self.spec)
        self.link = link_selection(self, self.pane, debounce=self.debounce)

    def __panel__(self):
        return self.pane


@register(
    component=True,
    page=False,
    title="Selection sink",
    requires=[{"key": "selection", "type": SELECTION_TYPE, "required": False}],
)
class SelectionSink(Viewer):
    selection = param.ClassSelector(class_=Selection, default=None, allow_None=True)

    delay = 0

    def __init__(self, **params):
        super().__init__(**params)
        self.received = []
        self.param.watch(self._receive, "selection")

    def _receive(self, event):
        self.received.append((time.monotonic(), event.new))
        if self.delay:
            time.sleep(self.delay)

    def __panel__(self):
        return pn.pane.Str(self.param.selection)


def _open(page, chart=SelectionChart, sink=SelectionSink):
    editor = FlowDash(
        {CHART: chart, SINK: sink},
        include_builtin_components=False,
        notifications=False,
        editable=False,
    )
    chart_id = editor.add_component(CHART)
    sink_id = editor.add_component(SINK)
    assert editor.connect(chart_id, "selection", sink_id, "selection") is True
    page.set_viewport_size({"width": 1400, "height": 900})
    serve_component(page, editor)
    canvas = page.locator(".vega-embed canvas, .vega-embed svg").first
    canvas.wait_for(state="visible", timeout=15000)
    page.wait_for_timeout(500)
    plot = canvas.bounding_box()
    return (
        editor,
        editor._component_instances[chart_id],
        editor._component_instances[sink_id],
        chart_id,
        plot,
    )


def _drag(page, plot, start, end, steps=30, pause=0, y0=0.5, y1=0.5, times=None):
    # The plot area is the 300x200 chart, right of the y axis; positions are fractions of it.
    # *times* collects when each mouse move was sent, to bound what a slow runner may report.
    left = plot["x"] + plot["width"] - 300 - 5
    top = plot["y"] + 5
    page.mouse.move(left + 300 * start, top + 200 * y0)
    page.mouse.down()
    for i in range(1, steps + 1):
        page.mouse.move(
            left + 300 * (start + (end - start) * i / steps),
            top + 200 * (y0 + (y1 - y0) * i / steps),
        )
        if times is not None:
            times.append(time.monotonic())
        if pause:
            page.wait_for_timeout(pause)
    page.mouse.up()
    return left, top + 200 * y1


def _reports(sink):
    return [s for _, s in sink.received if s is not None and not s.empty]


def test_brushing_reports_the_brushed_values_once_per_drag(page):
    _editor, _chart, sink, chart_id, plot = _open(page)

    _drag(page, plot, 0.05, 0.45)
    wait_until(lambda: sink.selection is not None and not sink.selection.empty, page, timeout=8000)
    page.wait_for_timeout(600)

    (predicate,) = sink.selection.predicates
    assert (predicate.field, predicate.op) == ("category", "in")
    assert predicate.values[0] == "A" and len(predicate.values) >= 2
    assert sink.selection.source == chart_id
    reports = _reports(sink)
    assert len(reports) == 1, reports


def test_clicking_outside_the_brush_clears_the_selection(page):
    _editor, _chart, sink, _chart_id, plot = _open(page)

    left, y = _drag(page, plot, 0.05, 0.45)
    wait_until(lambda: sink.selection is not None and not sink.selection.empty, page, timeout=8000)

    page.mouse.click(left + 300 * 0.9, y)
    wait_until(lambda: sink.selection.empty, page, timeout=8000)


class ScatterChart(SelectionChart):
    spec = SCATTER


@pytest.mark.parametrize("pause", [25, 60])
def test_a_slow_drag_on_a_continuous_chart_reports_about_once(page, pause):
    _editor, chart, sink, _chart_id, plot = _open(page, ScatterChart)
    moves, sent = [], []
    chart.pane.selection.param.watch(lambda e: moves.append(e.new), "brush")

    _drag(page, plot, 0.1, 0.6, steps=30, pause=pause, y0=0.1, y1=0.8, times=sent)
    wait_until(lambda: len(_reports(sink)) >= 1, page, timeout=8000)
    page.wait_for_timeout(600)

    # The chart reports once the drag pauses for the debounce, so a drag reports once
    # plus once per pause between moves that a slow runner stretched to the debounce.
    gaps = [b - a for a, b in itertools.pairwise(sent)]
    stalls = sum(gap > 0.8 * ScatterChart.debounce / 1000 for gap in gaps)
    assert 1 <= len(moves) <= 1 + stalls, (len(moves), stalls, [round(g, 3) for g in gaps])
    reports = _reports(sink)
    assert reports[-1] == chart.link.value
    assert reports[-1].fields == ["x", "y"]


class FastScatterChart(SelectionChart):
    spec = SCATTER
    debounce = 20


class SlowSink(SelectionSink):
    delay = 0.4


def test_selections_made_while_one_is_reported_are_coalesced(page):
    _editor, chart, sink, _chart_id, plot = _open(page, FastScatterChart, SlowSink)
    moves, sent = [], []
    chart.pane.selection.param.watch(lambda e: moves.append(time.monotonic()), "brush")

    _drag(page, plot, 0.1, 0.6, steps=30, pause=60, y0=0.1, y1=0.8, times=sent)
    wait_until(
        lambda: bool(_reports(sink)) and _reports(sink)[-1] == chart.link.value,
        page,
        timeout=15000,
    )
    page.wait_for_timeout(1000)

    reports = _reports(sink)
    reported = [t for t, s in sink.received if s is not None and not s.empty]
    # Reporting one selection takes the sink's delay, and selections that arrive meanwhile
    # replace each other, so there are at most about as many reports as the delay fits
    # into the drag, however many selections the drag sent, and the last report follows
    # the end of the drag by about one delay rather than by a backlog of them.
    span = sent[-1] - sent[0]
    detail = (
        len(reports),
        len(moves),
        round(span, 2),
        [round(t - sent[0], 2) for t in moves],
        [round(t - sent[0], 2) for t in reported],
    )
    assert len(reports) <= 2 + span / SlowSink.delay, detail
    assert reported[-1] - sent[-1] < 2 * SlowSink.delay + 0.5, detail
    assert reports[-1] == chart.link.value


class MonthlyChart(SelectionChart):
    spec = MONTHLY


def test_local_time_units_are_cut_in_the_browsers_timezone(browser):
    context = browser.new_context(timezone_id="America/New_York")
    page = context.new_page()
    try:
        _editor, _chart, sink, _chart_id, plot = _open(page, MonthlyChart)
        _drag(page, plot, 0.2, 0.55)
        wait_until(lambda: bool(_reports(sink)), page, timeout=8000)

        (predicate,) = _reports(sink)[-1].predicates
        start, end = predicate.values
        assert predicate.closed == "left"
        # New York midnight on the first of a month, in UTC.
        assert (start.day, start.hour) in ((1, 4), (1, 5)), start
        assert (end.day, end.hour) in ((1, 4), (1, 5)), end
    finally:
        context.close()


ROWS = "UITest/SelectionRows"


@register(
    component=True, page=False, title="Rows", provides=[{"key": "data", "type": "DataFrame"}]
)
class SelectionRows(Viewer):
    data = param.DataFrame(default=FRAME)

    def __panel__(self):
        return pn.pane.Str("rows")


_HIGHLIGHTS = """async ([count, brushes, priceRows]) => {
  const charts = {}
  for (const model of Bokeh.documents[0].all_models) {
    if (!model.type.endsWith("VegaPlot")) continue
    const view = Bokeh.index.find_one_by_id(model.id)?.vega_view
    if (!view) return false
    const svg = new DOMParser().parseFromString(await view.toSVG(), 'image/svg+xml')
    const marks = [...svg.querySelectorAll('.role-mark [aria-label]')]
    const name = model.data.title
    if (name === 'Prices' && marks.length !== priceRows) return false
    if (name === 'Layered' && marks.length !== count) return false
    charts[name] = marks.filter(m => +(m.getAttribute('opacity') ?? 1) > 0.25).length
    if (brushes.includes(name)) {
      const brush = svg.querySelector('.brush_brush path')
      if (!brush || !/h[1-9]/.test(brush.getAttribute('d'))) return false
    }
  }
  return charts.Revenue === count && charts.Prices === count &&
    ('Trend' in charts || 'Layered' in charts)
}"""


def _wait_for_highlights(page, count, price_rows, *brushes):
    wait_until(
        lambda: page.evaluate(_HIGHLIGHTS, [count, brushes, price_rows]), page, timeout=8000
    )


@pytest.mark.parametrize("brush_second, filtered", [(False, False), (True, False), (True, True)])
def test_brushing_and_clearing_two_charts_independently(page, brush_second, filtered):
    editor = FlowDash({ROWS: SelectionRows}, notifications=False, editable=False)
    ops = DashboardOps(editor)
    ops.add_node(ROWS, {}, name="sales")
    ops.place_tile("sales", visible=False)
    for name, mark in (("Revenue", "bar"), ("Trend", "line"), ("Prices", "point")):
        spec = {
            "mark": mark,
            "title": name,
            "params": SPEC["params"],
            "encoding": SPEC["encoding"],
        }
        if filtered and name == "Trend":
            spec = {"title": "Layered", "layer": [{"mark": "point", "encoding": SPEC["encoding"]}]}
        config = {"spec": spec, "filter_selections": filtered and name != "Revenue"}
        ops.add_node("Views/VegaLite", config, name=name)
        ops.connect("sales.data", f"{name}.data")
        ops.place_tile(name, width=33, height=320)
    ops.add_node("Views/Table", {}, name="Matching")
    ops.connect("sales.data", "Matching.data")
    ops.place_tile("Matching", width=100, height=275)
    page.set_viewport_size({"width": 1700, "height": 800})
    serve_component(page, editor)
    plots = page.locator(".vega-embed canvas, .vega-embed svg.marks")
    plots.nth(2).wait_for(state="visible", timeout=15000)
    chart, trend, prices, table = [
        editor._component_instances[n] for n in ("Revenue", "Trend", "Prices", "Matching")
    ]
    pane = chart._pane
    original = plots.first.element_handle()
    plot = stable_box(plots.first, page)
    y = plot["y"] + plot["height"] / 2
    page.mouse.move(plot["x"] + plot["width"] * 0.12, y)
    page.mouse.down()
    page.mouse.move(plot["x"] + plot["width"] * 0.65, y, steps=10)
    page.mouse.up()
    wait_until(lambda: not chart.selection.empty, page, timeout=8000)
    page.mouse.move(10, 10)
    selected = list(chart.selection.predicates[0].values)
    assert 0 < len(selected) < len(FRAME)
    wait_until(lambda: len(table._last_frame) == len(selected), page)
    visible = len(selected) if filtered else len(FRAME)
    _wait_for_highlights(page, len(selected), visible, "Revenue")
    assert all(len(v._last_frame) == len(FRAME) for v in (chart, trend, prices))
    if brush_second:
        second_chart = prices if filtered else trend
        second = stable_box(plots.nth(2 if filtered else 1), page)
        y = second["y"] + second["height"] / 2
        page.mouse.move(second["x"] + second["width"] * 0.45, y)
        page.mouse.down()
        page.mouse.move(second["x"] + second["width"] * 0.95, y, steps=10)
        page.mouse.up()
        wait_until(lambda: not second_chart.selection.empty, page, timeout=8000)
        subset = second_chart.selection.predicates[0].values
        overlap = set(selected).intersection(subset)
        assert 0 < len(overlap) < len(selected)
        _wait_for_highlights(
            page, len(overlap), visible, "Revenue", "Prices" if filtered else "Trend"
        )
        assert set(table._last_frame["category"].to_list()) == overlap
        assert chart._pane is pane and original.is_visible()
        page.mouse.click(second["x"] + second["width"] * 0.25, y)
        wait_until(lambda: second_chart.selection.empty, page)
        _wait_for_highlights(page, len(selected), visible, "Revenue")
    page.mouse.click(plot["x"] + plot["width"] * 0.9, plot["y"] + plot["height"] / 2)
    wait_until(lambda: chart.selection.empty and len(table._last_frame) == len(FRAME), page)
    _wait_for_highlights(page, len(FRAME), len(FRAME))


@pytest.mark.parametrize(
    "projection", [{"fields": ["category", "price"]}, {"encodings": ["x", "y"]}]
)
def test_rebuilding_a_chart_keeps_both_fields_of_a_clicked_point(page, projection):
    chart = VegaLite(
        data=FRAME,
        spec={
            "mark": "bar",
            "encoding": SPEC["encoding"],
            "params": [{"name": "pick", "select": {"type": "point", **projection}}],
        },
    )
    rebuild = pn.widgets.Button(label="Rebuild")
    rebuild.on_click(lambda _: chart.param.update(spec={**chart.spec, "title": "Prices"}))
    serve_component(page, pn.Column(rebuild, chart, width=600, height=400))
    plots = page.locator(".vega-embed canvas, .vega-embed svg.marks")
    plot = stable_box(plots.first, page)
    page.mouse.click(plot["x"] + plot["width"] * 0.75, plot["y"] + plot["height"] * 0.5)
    wait_until(lambda: not chart.selection.empty, page)
    values = [p.values[0] for p in chart.selection.predicates]
    assert len(values) == 2
    page.get_by_role("button", name="Rebuild").click()
    page.wait_for_function(
        """values => {
      for (const model of Bokeh.documents[0].all_models) {
        if (!model.type.endsWith('VegaPlot') || model.data.title !== 'Prices') continue
        const view = Bokeh.index.find_one_by_id(model.id)?.vega_view
        if (!view) return false
        const points = view.data('pick_store')
        return points.length === 1 && values.every((v, i) => points[0].values[i] === v)
      }
      return false
    }""",
        arg=values,
        timeout=8000,
    )


@pytest.mark.parametrize("filtered", [False, True])
def test_brushing_duckdb_histogram_updates_bins_table_and_kpi_in_place(page, filtered):
    rows = duckdb.sql(
        "SELECT i % 30 + 0.5::DOUBLE AS speed, i % 7 AS kind FROM range(3000) t(i) "
        "WHERE i < 1500 OR i % 2 = 0"
    )

    @register(component=True, page=False, provides=[{"key": "data", "type": "Queryable"}])
    class Ships(Viewer):
        @param.output("data", param.Parameter)
        def data_out(self):
            return rows

        def __panel__(self):
            return pn.pane.Str("ships")

    editor = FlowDash({"Test/Ships": Ships}, notifications=False, editable=False)
    ops = DashboardOps(editor)
    ops.add_node("Test/Ships", {}, name="ships")
    ops.place_tile("ships", visible=False)
    for name, x in (
        ("Speed", {"field": "speed", "bin": {"step": 1}, "type": "quantitative"}),
        ("Kind", {"field": "kind", "type": "nominal"}),
    ):
        spec = {
            "mark": {"type": "bar", "color": "#0066ff"},
            "title": name,
            "params": SPEC["params"],
            "encoding": {"x": x, "y": {"aggregate": "count", "title": "Vessels"}},
        }
        ops.add_node("Views/VegaLite", {"spec": spec, "filter_selections": filtered}, name=name)
        ops.place_tile(name, width=50, height=300)
    ops.add_node("Views/Table", {"spec": {"page_size": 5}}, name="Matching")
    ops.add_node("Widgets/KPI", {"column": "speed", "aggregation": "count"}, name="Count")
    for name in ("Speed", "Kind", "Matching", "Count"):
        ops.connect("ships.data", f"{name}.data")
    serve_component(page, editor)
    plots = page.locator(".vega-embed canvas, .vega-embed svg.marks")
    plots.nth(1).wait_for(state="visible", timeout=15000)
    original = plots.first.element_handle()
    box = stable_box(plots.first, page)

    def tall_blue_bars():
        # Every other bin is full height. A categorical count axis draws floating boxes.
        image = Image.open(io.BytesIO(plots.first.screenshot())).convert("RGB")
        pixels = np.asarray(image, dtype=int)
        blue = pixels[:, :, 2] - pixels[:, :, 0] > 150
        return np.mean(blue.sum(axis=0) > image.height * 0.6)

    before = tall_blue_bars()
    assert before > 0.3
    y = box["y"] + box["height"] * 0.5
    page.mouse.move(box["x"] + box["width"] * 0.3, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.7, y, steps=6)
    page.mouse.up()
    speed, kind, table, count = [
        editor._component_instances[n] for n in ("Speed", "Kind", "Matching", "Count")
    ]
    wait_until(lambda: not speed.selection.empty, page, timeout=8000)
    (predicate,) = speed.selection.predicates
    lo, hi = predicate.values
    expected = sum(100 if i % 2 == 0 else 50 for i in range(int(lo), int(hi)))
    assert 0 < expected < 2250
    wait_until(lambda: table._rendered.count == expected, page)
    wait_until(lambda: f"{expected:,}" in count._pane.object, page)
    for chart in (speed, kind):
        wait_until(
            lambda chart=chart: sum(chart._last_frame["__selected"].to_list()) == expected, page
        )
        total = expected if filtered and chart is kind else 2250
        assert sum(chart._last_frame["__total"].to_list()) == total
    assert original.is_visible()
    page.mouse.move(10, 10)
    wait_until(lambda: 0.25 * before < tall_blue_bars() < 0.6 * before, page)
    page.mouse.click(box["x"] + box["width"] * 0.85, y)
    wait_until(lambda: speed.selection.empty and table._rendered.count == 2250, page)
    wait_until(lambda: sum(kind._last_frame["__total"].to_list()) == 2250, page)


def test_brushing_filters_a_kpi_and_clearing_restores_it(page):
    editor = FlowDash(
        {CHART: SelectionChart, ROWS: SelectionRows},
        notifications=False,
        editable=False,
    )
    chart_id = editor.add_component(CHART)
    rows_id = editor.add_component(ROWS)
    filter_id = editor.add_component("Data/FilterBySelection")
    kpi_id = editor.add_component("Widgets/KPI", config={"label": "Revenue"})
    assert editor.connect(rows_id, "data", filter_id, "data") is True
    assert editor.connect(chart_id, "selection", filter_id, "selection") is True
    steps = [{"op": "column", "column": "price"}, {"op": "aggregate", "how": "sum"}]
    assert editor.connect(filter_id, "filtered", kpi_id, "value", steps) is True
    kpi = editor._component_instances[kpi_id]
    chart = editor._component_instances[chart_id]
    assert kpi.value == FRAME.price.sum()

    page.set_viewport_size({"width": 1400, "height": 900})
    serve_component(page, editor)
    canvas = page.locator(".vega-embed canvas, .vega-embed svg").first
    canvas.wait_for(state="visible", timeout=15000)
    page.wait_for_timeout(500)
    plot = canvas.bounding_box()

    left, y = _drag(page, plot, 0.05, 0.45)
    wait_until(lambda: not chart.selection.empty, page, timeout=8000)
    selected = FRAME[FRAME.category.isin(chart.selection.predicates[0].values)]
    assert 0 < len(selected) < len(FRAME)
    wait_until(lambda: kpi.value == selected.price.sum(), page, timeout=8000)
    page.get_by_text(f"{int(selected.price.sum()):,}").first.wait_for(timeout=8000)
    page.get_by_text(f"{len(selected)} of {len(FRAME)} rows").wait_for(timeout=8000)
    assert len(chart.pane.object["data"]["values"]) == len(FRAME)

    page.mouse.click(left + 300 * 0.9, y)
    wait_until(lambda: kpi.value == FRAME.price.sum(), page, timeout=8000)
    page.get_by_text(f"All {len(FRAME)} rows").wait_for(timeout=8000)
