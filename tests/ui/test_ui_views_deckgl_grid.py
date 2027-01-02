"""Playwright UI tests for built-in Views/DeckGL and Views/Grid over Queryables."""

from __future__ import annotations

import os
import re
from io import BytesIO
from pathlib import Path

import numpy as np
import panel as pn
import param
import polars as pl
import pytest
from panel.viewable import Viewer

from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.editor import FlowDash
from panel_flowdash.registry import register
from panel_flowdash.views.deckgl import BASEMAPS, DECKGL_ID, DeckGL, WebGLGuard
from panel_flowdash.views.grid import GRID_ID
from tests._helpers.view_sources import source_of

from .util import serve_component, stable_box, wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _check_lasso_toggle(page, check, filtered=False):
    page.locator(".vega-embed canvas, .vega-embed svg.marks").first.wait_for(timeout=15000)

    def check_chart(active):
        wait_until(lambda: page.evaluate(check, [active, filtered]), page, timeout=10000)

    check_chart(False)
    for active in (True, False):
        page.get_by_text("Lasso", exact=True).click()
        check_chart(active)


@pytest.mark.parametrize("filtered", [False, True])
@pytest.mark.parametrize(
    "projected,geometry",
    [
        (False, {"type": "poly", "x": [-1, -1, 6], "y": [-1, 6, -1]}),
        (True, {"type": "poly", "x": [-1, -1, 6], "y": [-1, 6, -1]}),
        (False, {"type": "poly", "x": [0, 3, 1.5, 1.5], "y": [1.5, 1.5, 3, 0]}),
    ],
    ids=["resident", "projected", "figure-eight"],
)
def test_lasso_updates_resident_charts_and_clears_in_place(page, projected, geometry, filtered):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("holoviews")
    from panel_flowdash import Predicate, Selection, from_geometry
    from panel_flowdash.views import Grid, VegaLite

    points = pl.DataFrame({"x": list(range(5)), "y": list(range(5))})
    chart = VegaLite(
        data=points,
        spec={
            "mark": "point",
            "encoding": {
                axis: {"field": axis, "type": "quantitative"}
                for axis in (("x",) if projected else ("x", "y"))
            },
        },
    )
    deck = DeckGL(
        data=points,
        spec={
            "mapStyle": None,
            "layers": [
                {"@@type": "ScatterplotLayer", "getPosition": "@@=[x, y]", "getRadius": 10000}
            ],
        },
    )
    grid = Grid(
        data=xr.Dataset(
            {"z": (("y", "x"), np.arange(25).reshape(5, 5))},
            coords={"x": np.arange(5), "y": np.arange(5)},
        )
    )
    for view in (chart, deck, grid):
        view.filter_selections = filtered
    button = pn.widgets.Toggle(label="Lasso")

    def brush(event):
        lasso = from_geometry(geometry, "x", "y", source="map")
        other = Selection((Predicate("x", "gt", 0),), source="other")
        for view in (chart, deck, grid):
            assert not view.__flowdash_apply_selections__([lasso, other] if event.new else [])

    button.param.watch(brush, "value")
    serve_component(
        page, pn.Column(button, pn.Row(chart, deck, grid, height=350, sizing_mode="stretch_width"))
    )
    check = """async ([active, filtered]) => {
      const models = [...Bokeh.documents[0].all_models]
      const map = models.find(m => m.type.endsWith('DeckGLPlot'))
      const mask = models.find(m => m.type === 'ColumnDataSource' && m.data.left)
      const model = models.find(m => m.type.endsWith('VegaPlot'))
      const view = Bokeh.index.find_one_by_id(model.id)?.vega_view
      if (!view || !map || !mask) return false
      window.chartView ??= view
      const svg = new DOMParser().parseFromString(await view.toSVG(), 'image/svg+xml')
      const marks = [...svg.querySelectorAll('.role-mark [aria-label]')]
      const count = marks.filter(m => +(m.getAttribute('opacity') ?? 1) > 0.25).length
      if (active && filtered) {
        return view === window.chartView && marks.length === 2 && count === 2 &&
          map.layers.length === 1 && map.layers[0].data.length === 2 &&
          mask.data.alpha.length > 0 && mask.data.alpha.every(a => a === 1)
      }
      return view === window.chartView && marks.length === 5 && map.layers[0].data.length === 5 &&
        (active ? count === 2 && mask.data.left.length > 0 && map.layers[1]?.data.length === 2
                : count === 5 && mask.data.left.length === 0 && map.layers.length === 1)
    }"""
    _check_lasso_toggle(page, check, filtered)


def test_lasso_alone_dims_the_full_line_behind_the_selected_segment(page):
    from panel_flowdash import from_geometry
    from panel_flowdash.views import VegaLite

    chart = VegaLite(
        data=pl.DataFrame({"x": range(5), "y": range(5)}),
        spec={
            "mark": "line",
            "encoding": {axis: {"field": axis, "type": "quantitative"} for axis in ("x", "y")},
        },
    )
    lasso = from_geometry({"type": "poly", "x": [-1, -1, 6], "y": [-1, 6, -1]}, "x", "y")
    button = pn.widgets.Toggle(label="Lasso")

    def brush(event):
        chart.__flowdash_apply_selections__([lasso] if event.new else [])

    button.param.watch(brush, "value")
    serve_component(page, pn.Column(button, chart))
    check = """async ([active]) => {
      const model = [...Bokeh.documents[0].all_models].find(m => m.type.endsWith('VegaPlot'))
      const view = Bokeh.index.find_one_by_id(model.id)?.vega_view
      if (!view) return false
      const svg = new DOMParser().parseFromString(await view.toSVG(), 'image/svg+xml')
      const [base, selected] = svg.querySelectorAll('.role-mark path')
      return +base.getAttribute('opacity') === (active ? 0.25 : 0) &&
        base.getAttribute('d').split('L').length === 5 &&
        selected.getAttribute('d').split('L').length === (active ? 3 : 5)
    }"""
    _check_lasso_toggle(page, check)


@pytest.mark.parametrize("kind", ["image", "quadmesh", "line"])
def test_vega_pick_filters_grid_by_cell_value(page, kind):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("holoviews")
    from panel_flowdash.views import Grid, VegaLite

    chart = VegaLite(
        data=pl.DataFrame({"z": [2, 5]}),
        spec={
            "mark": "bar",
            "params": [{"name": "pick", "select": {"type": "point", "fields": ["z"]}}],
            "encoding": {"x": {"field": "z", "type": "ordinal"}},
        },
    )
    chart._node_id = "pick"
    ds = xr.Dataset(
        {"z": (("y", "x"), np.arange(6, dtype=float).reshape(2, 3))},
        coords={"x": [2, 1, 0], "y": [0, 1]},
    )
    grid = Grid(data=ds, spec={"kind": kind, "x": "x", "y": "y"}, filter_selections=True)
    chart.param.watch(lambda e: grid.__flowdash_apply_selections__([e.new]), "selection")
    serve_component(page, pn.ui.Row(chart, grid, height=350, width=900))
    page.locator(".vega-embed svg .mark-rect.role-mark path").first.click()
    wait_until(lambda: not chart.selection.empty, page)
    page.wait_for_function("""() => {
      const plot = [...Bokeh.documents[0].all_models].find(m => m.type.endsWith('Figure'))
      return plot?.x_range.start === -0.5 && plot.x_range.end === 0.5
    }""")


@pytest.mark.parametrize("filtered", [False, True])
def test_brush_updates_resident_map_and_grid_without_resending_data(page, filtered):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("holoviews")
    from panel_flowdash.views import Grid, VegaLite

    points = pl.DataFrame({"x": list(range(10)), "y": list(range(10))})
    source = VegaLite(
        data=points,
        spec={
            "mark": "point",
            "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
            "encoding": {
                "x": {"field": "x", "type": "quantitative"},
                "y": {"field": "y", "type": "quantitative"},
            },
        },
    )
    source._node_id = "points"
    deck = DeckGL(
        filter_selections=filtered,
        data=points,
        spec={
            "mapStyle": None,
            "layers": [
                {"@@type": "ScatterplotLayer", "getPosition": "@@=[x, y]", "getRadius": 10000}
            ],
        },
    )
    grid = Grid(
        filter_selections=filtered,
        data=xr.Dataset(
            {"z": (("y", "x"), np.arange(100).reshape(10, 10))},
            coords={"x": np.arange(10), "y": np.arange(10)},
        ),
    )

    def brush(event):
        for chart in (deck, grid):
            chart.__flowdash_apply_selections__([event.new])

    requests = []
    page.on("request", lambda request: requests.append(request.url))
    source.param.watch(brush, "selection")
    serve_component(page, pn.Row(source, deck, grid, height=350, sizing_mode="stretch_width"))
    canvas = page.locator(".vega-embed canvas, .vega-embed svg.marks").first
    canvas.wait_for(state="visible", timeout=15000)
    box = stable_box(canvas, page)
    y = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + box["width"] * 0.3, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.7, y, steps=6)
    page.mouse.up()
    page.wait_for_function(
        """filtered => {
      const models = [...Bokeh.documents[0].all_models]
      const map = models.find(m => m.type.endsWith('DeckGLPlot'))
      const mask = models.find(m => m.type === 'ColumnDataSource' && m.data.left)
      if (filtered) {
        const plot = models.find(m => m.type.endsWith('Figure'))
        const count = map.layers[0].data.length
        return map.layers.length === 1 && count > 0 && count < 10 &&
          mask.data.alpha.length && mask.data.alpha.every(a => a === 1) &&
          plot.x_range.end - plot.x_range.start === count
      }
      return map.layers.length === 2 && map.layers[0].data.length === 10 &&
        map.layers[1].data.length > 0 && map.layers[1].data.length < 10 && mask.data.left.length > 0
    }""",
        arg=filtered,
        timeout=10000,
    )
    assert len(deck._pane.object["layers"]) == 1
    (mask,) = grid._masks
    assert not len(mask.data["left"])
    page.mouse.click(box["x"] + box["width"] * 0.85, y)
    page.wait_for_function(
        """() => {
      const models = [...Bokeh.documents[0].all_models]
      const map = models.find(m => m.type.endsWith('DeckGLPlot'))
      const plot = models.find(m => m.type.endsWith('Figure'))
      const mask = models.find(m => m.type === 'ColumnDataSource' && m.data.left)
      return map.layers.length === 1 && map.layers[0].data.length === 10 &&
        !mask.data.left.length && plot.x_range.end - plot.x_range.start === 10
    }""",
        timeout=10000,
    )
    bundles = [url for url in requests if "/panel-flowdash/Selection.bundle.js?v=" in url]
    assert len(bundles) == 1
    (update,) = mask.js_property_callbacks["change:tags"]
    assert bundles[0].endswith(update.args["url"])


@pytest.mark.skipif(
    not os.environ.get("FLOWDASH_DATASHADER_BUNDLE"),
    reason="requires the datashader-js deck.gl build",
)
@pytest.mark.parametrize("mode", ["resident", "server"])
def test_datashaded_map_brush_and_legend(page, mode):
    from PIL import Image

    rng = np.random.default_rng(42)
    n = 4000
    points = pl.DataFrame(
        {
            "lon": np.repeat([-10, 10], n) + rng.normal(size=2 * n),
            "lat": rng.normal(size=2 * n),
            "kind": ["Cargo"] * n + ["Tanker"] * n,
        }
    )
    deck = DeckGL(
        data=points,
        spec={
            "mapStyle": None,
            "initialViewState": {"longitude": 0, "latitude": 0, "zoom": 3},
            "layers": [
                {
                    "@@type": "DatashaderLayer",
                    "getPosition": "@@=[lon, lat]",
                    "key": "kind",
                    "category": "kind",
                    "mode": mode,
                }
            ],
        },
    )
    assert not deck._error
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    serve_component(page, pn.ui.Column(deck, width=800, height=440))
    wait_until(lambda: deck._points.ready, page, timeout=10000)
    canvas = page.locator("canvas[data-selection-tool]").first
    box = stable_box(canvas, page)
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    def cloud_strengths():
        rgb = np.asarray(Image.open(BytesIO(canvas.screenshot())).convert("RGB"))
        return [np.ptp(half, axis=2).sum() for half in np.array_split(rgb[50:-50], 2, axis=1)]

    wait_until(lambda: all(cloud_strengths()), page)
    unbrushed = cloud_strengths()

    def highlighted(side):
        # Compare each cloud with itself since the two hues differ in chroma.
        strength = cloud_strengths()
        other = 1 - side
        return (
            strength[side] >= 0.8 * unbrushed[side]
            and 0 < strength[other] < 0.7 * unbrushed[other]
        )

    page.get_by_text("Cargo", exact=True).click()
    wait_until(lambda: highlighted(0), page)
    assert deck.selection.fields == ["kind"]
    assert deck._points.data.mask.count() == n
    page.get_by_text("Box", exact=True).click()
    expect(canvas).to_have_attribute("data-selection-tool", "box")
    page.mouse.move(x, y - 90)
    page.mouse.down()
    page.mouse.move(x + 210, y + 90, steps=8)
    page.mouse.up()
    wait_until(lambda: highlighted(1), page)
    assert deck.selection.fields == ["lon", "lat"]
    assert deck._points.data.mask.count() == n
    page.get_by_text("Lasso", exact=True).click()
    expect(canvas).to_have_attribute("data-selection-tool", "lasso")
    page.mouse.move(x - 200, y - 80)
    page.mouse.down()
    for dx, dy in [(-20, -80), (-20, 80), (-200, 80), (-200, -80)]:
        page.mouse.move(x + dx, y + dy, steps=6)
    page.mouse.up()
    wait_until(lambda: highlighted(0), page)
    assert deck.selection.predicates[0].op == "within"
    assert deck._points.data.mask.count() == n
    page.get_by_text("Clear", exact=True).click()
    wait_until(lambda: deck.selection.empty, page)
    page.get_by_text("Pan", exact=True).click()
    expect(canvas).to_have_attribute("data-selection-tool", "pan")
    page.mouse.click(x + 112, y)
    wait_until(lambda: deck.selection.fields == ["kind"], page)
    assert deck.selection.predicates[0].values == ("Tanker",)
    assert not errors


@pytest.mark.skipif(
    not os.environ.get("FLOWDASH_DATASHADER_BUNDLE"),
    reason="requires the datashader-js deck.gl build",
)
def test_large_categorical_server_map_draws_at_device_scale_2(new_cached_context):
    """A maximised six-category map on a Retina screen draws inside the aggregate budget."""
    from PIL import Image

    from panel_flowdash.views._points import _AGGREGATE_CELLS

    rng = np.random.default_rng(7)
    n = 6000
    points = pl.DataFrame(
        {
            "lon": rng.uniform(-60, 60, n),
            "lat": rng.uniform(-40, 40, n),
            "kind": [f"Kind {i % 6}" for i in range(n)],
        }
    )
    deck = DeckGL(
        data=points,
        spec={
            "mapStyle": None,
            "initialViewState": {"longitude": 0, "latitude": 0, "zoom": 1.5},
            "layers": [
                {
                    "@@type": "DatashaderLayer",
                    "getPosition": "@@=[lon, lat]",
                    "category": "kind",
                    "mode": "server",
                }
            ],
        },
    )
    assert not deck._error
    data = deck._points.data
    assert len(data.categories) == 6
    sizes, refused, aggregate = [], [], data.aggregate

    def spy(request, overlay):
        sizes.append((request["width"], request["height"]))
        try:
            return aggregate(request, overlay)
        except ValueError as exc:
            refused.append(str(exc))
            raise

    data.aggregate = spy
    context = new_cached_context(viewport={"width": 1500, "height": 900}, device_scale_factor=2)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    serve_component(page, pn.ui.Column(deck, width=1440, height=840))
    wait_until(lambda: deck._points.ready, page, timeout=10000)
    canvas = page.locator("canvas[data-selection-tool]").first
    box = stable_box(canvas, page)
    # The device-pixel viewport alone would exceed the budget.
    assert box["width"] * box["height"] * 4 * 6 > _AGGREGATE_CELLS

    def chroma():
        rgb = np.asarray(Image.open(BytesIO(canvas.screenshot())).convert("RGB"))
        return np.ptp(rgb, axis=2).sum()

    wait_until(lambda: len(sizes) and chroma() > 0, page)
    assert not refused
    assert all(w * h * 6 <= _AGGREGATE_CELLS for w, h in sizes)
    w, h = sizes[-1]
    assert w / h == pytest.approx(box["width"] / box["height"], rel=0.02)
    assert not errors


@pytest.mark.skipif(
    not os.environ.get("FLOWDASH_DATASHADER_BUNDLE"),
    reason="requires the datashader-js deck.gl build",
)
@pytest.mark.parametrize("mode", ["resident", "server"])
def test_lasso_projected_climate_records(page, mode):
    """The Cartesian map draws station years and filters a KPI by their original IDs."""
    from PIL import Image

    data = Path(__file__).parents[2] / "examples/climate/_data/annual.parquet"
    records = pl.read_parquet(data).with_row_index("record")

    @register(component=True, page=False, provides=[{"key": "data", "type": "Queryable"}])
    class Climate(Viewer):
        data = param.Parameter(default=records)

        def __panel__(self):
            return pn.ui.Markdown("Climate")

    editor = FlowDash({"Test/Climate": Climate}, notifications=False)
    ops = DashboardOps(editor)
    try:
        ops.add_node("Test/Climate", {}, name="climate")
        ops.add_node(
            "Data/EmbedAndProject",
            {
                "row_key": "record",
                "columns": ["hot_days", "frost_days", "warm_nights"],
                "method": "pca",
            },
            name="projection",
        )
        ops.connect("climate.data", "projection.data")
        layer = {
            "@@type": "DatashaderLayer",
            "coordinates": "cartesian",
            "getPosition": "@@=[x, y]",
            "category": "region",
            "mode": mode,
        }
        ops.add_node(DECKGL_ID, {"spec": {"layers": [layer]}}, name="map")
        ops.connect("projection.projected", "map.data")
        ops.add_node(
            "Widgets/KPI",
            {"column": "year", "aggregation": "count", "label": "Station years"},
            name="count",
        )
        ops.connect("climate.data", "count.data")
        deck = editor._component_instances[ops._instance("map")]
        count = editor._component_instances[ops._instance("count")]
        assert not deck._error
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        serve_component(
            page,
            pn.ui.Column(
                count,
                deck,
                width=770,
                height=530,
            ),
        )
        expect(page.get_by_text("Exploratory", exact=False)).to_be_visible()
        number = page.locator(".fd-kpi-value")
        expect(number).to_have_text(f"{len(records):,}")
        canvas = page.locator("canvas[data-selection-tool]").first
        box = stable_box(canvas, page)
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

        def chroma():
            rgb = np.asarray(Image.open(BytesIO(canvas.screenshot())).convert("RGB"))
            return np.ptp(rgb, axis=2).sum()

        wait_until(lambda: chroma() > 0, page)
        before = chroma()
        page.get_by_text("Lasso", exact=True).click()
        expect(canvas).to_have_attribute("data-selection-tool", "lasso")
        page.mouse.move(x, y - 135)
        page.mouse.down()
        for dx, dy in [(-210, -135), (-210, 135), (0, 135), (0, -135)]:
            page.mouse.move(x + dx, y + dy, steps=6)
        page.mouse.up()
        wait_until(lambda: deck.selection.fields == ["record"], page)
        selected = len(deck.selection.predicates[0].values)
        assert 0 < selected < len(records)
        expect(number).to_have_text(f"{selected:,}")
        wait_until(lambda: 0 < chroma() < before * 0.95, page)
        page.get_by_text("Clear", exact=True).click()
        expect(number).to_have_text(f"{len(records):,}")
        page.get_by_text("Pan", exact=True).click()
        expect(canvas).to_have_attribute("data-selection-tool", "pan")
        zoom = deck._pane.object["initialViewState"]["zoom"]
        page.mouse.move(x, y)
        page.mouse.wheel(0, -200)
        wait_until(lambda: deck._pane.view_state.get("zoom", zoom) > zoom, page)
        assert not errors
    finally:
        editor.dispose()


@pytest.mark.parametrize(
    "supported,attempts,available",
    [
        ("webgl2", ["webgl2"], True),
        ("webgl", ["webgl2", "webgl"], True),
        (None, ["webgl2", "webgl"], False),
        ("throw", ["webgl2"], False),
    ],
)
def test_deckgl_guards_share_and_release_the_probe_context(page, supported, attempts, available):
    """Map guards share one capability check without keeping a WebGL context alive."""
    result = page.evaluate(
        """async ([source, supported]) => {
            const {render} = await import('data:text/javascript,' + encodeURIComponent(source))
            const attempts = []
            let live = 0
            HTMLCanvasElement.prototype.getContext = function(kind) {
                attempts.push(kind)
                if (supported === 'throw') throw new Error('WebGL disabled')
                if (kind !== supported) return null
                live++
                return {getExtension: name => name === 'WEBGL_lose_context'
                    ? {loseContext: () => live--} : null}
            }
            const guards = Array.from({length: 3}, () => {
                const model = {}
                const el = render({model})
                return [model.available, el.style.display]
            })
            return {attempts, live, guards}
        }""",
        [WebGLGuard._esm.read_text(encoding="utf-8"), supported],
    )
    assert result["live"] == 0
    assert result["attempts"] == attempts
    assert result["guards"] == [[available, "none" if available else "block"]] * 3


def test_point_map_loads_the_host_module_and_initializes_the_layer(page, monkeypatch, tmp_path):
    pytest.importorskip("datashader_rs")
    pytest.importorskip("panel_deckgl")
    bundle = tmp_path / "points.mjs"
    bundle.write_text(
        "export const createDatashaderLayer = ({ScatterplotLayer}) => ScatterplotLayer;",
        encoding="utf-8",
    )
    monkeypatch.setenv("FLOWDASH_DATASHADER_BUNDLE", str(bundle))
    layer = {"@@type": "DatashaderLayer", "getPosition": "@@=[x, y]"}
    view = DeckGL(
        data=pl.DataFrame({"x": [1], "y": [2]}), spec={"mapStyle": None, "layers": [layer]}
    )
    serve_component(page, pn.ui.Column(view, width=500, height=400))
    wait_until(lambda: view._points.ready, page, timeout=15000)


@pytest.mark.parametrize("coordinates", ["cartesian", "lnglat"])
def test_point_map_without_webgl2(page, monkeypatch, coordinates):
    """A WebGL 1 browser gets a message instead of a failed deck.gl device."""
    monkeypatch.setattr(
        "panel_flowdash.views._points._layer_module", lambda _: "data:text/javascript,"
    )
    page.add_init_script("""
        const getContext = HTMLCanvasElement.prototype.getContext
        HTMLCanvasElement.prototype.getContext = function(kind, ...args) {
            return kind === 'webgl2' ? null : getContext.call(this, kind, ...args)
        }
    """)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    layer = {"@@type": "DatashaderLayer", "coordinates": coordinates, "getPosition": "@@=[x, y]"}
    view = DeckGL(data=pl.DataFrame({"x": [1], "y": [2]}), spec={"layers": [layer]})
    serve_component(page, pn.ui.Column(view, width=500, height=400))
    expect(page.get_by_text("Point maps require WebGL 2.")).to_be_visible()
    assert not errors


def test_geographic_point_map_without_webgl(page, monkeypatch):
    """Without any WebGL only the tile's WebGL guard reports the requirement."""
    monkeypatch.setattr(
        "panel_flowdash.views._points._layer_module", lambda _: "data:text/javascript,"
    )
    page.add_init_script("""
        const getContext = HTMLCanvasElement.prototype.getContext
        HTMLCanvasElement.prototype.getContext = function(kind, ...args) {
            return kind.startsWith('webgl') ? null : getContext.call(this, kind, ...args)
        }
    """)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    layer = {"@@type": "DatashaderLayer", "coordinates": "lnglat", "getPosition": "@@=[x, y]"}
    view = DeckGL(data=pl.DataFrame({"x": [1], "y": [2]}), spec={"layers": [layer]})
    serve_component(page, pn.ui.Column(view, width=500, height=400))
    expect(page.get_by_text("deck.gl maps require WebGL.", exact=False)).to_be_visible()
    expect(page.get_by_text("Point maps require WebGL 2.")).to_have_count(0)
    assert not errors


def test_deckgl_and_grid_views_render_with_queryable_filters(page):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("holoviews")

    lazy_pts = pl.DataFrame(
        {
            "state": ["TX", "CA"],
            "lon": [-97.7, -118.2],
            "lat": [30.3, 34.1],
            "capacity": [150.0, 200.0],
        }
    ).lazy()
    ds = xr.Dataset(
        {
            "temp": (
                ["y", "x"],
                np.arange(20, dtype=float).reshape(4, 5),
                {"long_name": "Temperature"},
            )
        },
        coords={"y": np.linspace(0.0, 3.0, 4), "x": np.linspace(0.0, 4.0, 5)},
    )

    PointsSource = source_of(lazy_pts, "Points Source", label="pts")

    GridSource = source_of(ds, "Grid Source", label="grid", type="Dataset")

    editor = FlowDash(
        {"Test/Points": PointsSource, "Test/Grid": GridSource},
        notifications=False,
    )
    ops = DashboardOps(editor)
    ops.add_node("Test/Points", {}, name="pts")
    ops.add_node("Test/Grid", {}, name="grid_src")
    ops.add_node(
        DECKGL_ID,
        {
            "spec": {
                "mapStyle": None,
                "layers": [
                    {
                        "@@type": "ScatterplotLayer",
                        "getPosition": "@@=[lon, lat]",
                        "getRadius": 10000,
                    }
                ],
            }
        },
        name="map",
    )
    ops.add_node(
        DECKGL_ID,
        {"spec": {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}]}},
        name="themed_map",
    )
    ops.connect("pts.data", "themed_map.data")
    ops.add_node(
        GRID_ID,
        {"spec": {"variable": "temp", "x": "x", "y": "y", "title": "Temperature Field"}},
        name="grid_view",
    )
    ops.connect("pts.data", "map.data")
    ops.connect("grid_src.data", "grid_view.data")
    editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
    map_inst = editor._component_instances[ops._instance("map")]
    grid_inst = editor._component_instances[ops._instance("grid_view")]
    assert map_inst._error == "", f"map error: {map_inst._error}"
    assert grid_inst._error == "", f"grid error: {grid_inst._error}"
    page_errors: list[str] = []
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    themed_inst = editor._component_instances[ops._instance("themed_map")]
    editor.mode = "dashboard"
    serve_component(page, pn.ui.Page(main=[editor], theme_toggle=True, dark_theme=False))

    # Grid view renders Bokeh canvas and DeckGL mounts without error alert or page errors
    expect(page.locator(".bk-Canvas").first).to_be_visible(timeout=20000)
    assert page.locator(".flowdash-tile").count() >= 3
    deck_canvases = (
        "els => els.filter(c => c.getRootNode().host?.classList.contains("
        "'bk-panel-models-deckgl-DeckGLPlot')).length"
    )
    wait_until(
        lambda: page.locator("canvas").evaluate_all(deck_canvases) >= 2, page, timeout=20000
    )
    model, _ = next(iter(map_inst._pane._models.values()))
    assert len(model.data_sources[0].data["lon"]) == 1
    wait_until(lambda: themed_inst._pane.object["mapStyle"] == BASEMAPS["light"], page)
    page.get_by_role("button", name="Toggle theme").filter(visible=True).first.click()
    wait_until(lambda: themed_inst._pane.object["mapStyle"] == BASEMAPS["dark"], page)
    assert page.locator(".alert-danger").count() == 0
    assert not page_errors, f"Unexpected page errors: {page_errors}"
    # Grid has no 'state' column, so GlobalFilters reports State as unapplied
    expect(page.get_by_text("Not filtered by State")).to_be_visible(timeout=20000)


@register(page=False, component=True, title="Vessels")
def _vessels(config):
    layer = {"@@type": "DatashaderLayer", "getPosition": "@@=[lon, lat]", "category": "kind"}
    data = pl.DataFrame(
        {
            "lon": [-122.4, -122.3, -122.1, -121.9],
            "lat": [37.8, 37.8, 37.4, 37.3],
            "kind": ["Cargo", "Tanker", "Tug and tow", "Passenger"],
        }
    )
    return DeckGL(data=data, spec={"mapStyle": None, "layers": [layer]}).__panel__()


VESSELS_DOC = """\
flowdash: 1
title: Vessels
settings: {tile_titles: false}
nodes:
  vessels: {component: T/Vessels, position: [0, 0]}
layout:
  tiles:
  - {node: vessels, width: 100, height: 400, framed: true}
"""


@pytest.mark.parametrize("width", [1200, 420])
def test_point_map_fills_its_tile_below_an_aligned_toolbar(page, monkeypatch, width):
    monkeypatch.setattr(
        "panel_flowdash.views._points._layer_module", lambda _: "data:text/javascript,"
    )
    editor = FlowDash({"T/Vessels": _vessels}, notifications=False, editable=False)
    editor.import_dashboard(VESSELS_DOC)
    page.set_viewport_size({"width": width, "height": 800})
    serve_component(page, pn.ui.Page(main=[editor]))
    tile = page.locator(".flowdash-tile")
    pane = tile.locator(".fd-point-map")
    expect(pane).to_be_visible(timeout=20000)
    expect(tile).to_have_class(re.compile(r"\bfd-flush-map\b"))
    stable_box(tile, page)

    def meets_edges():
        frame, map_box = tile.bounding_box(), pane.bounding_box()
        return map_box["x"] == pytest.approx(frame["x"] + 1, abs=1) and (
            map_box["x"] + map_box["width"],
            map_box["y"] + map_box["height"],
        ) == pytest.approx(
            (frame["x"] + frame["width"] - 1, frame["y"] + frame["height"] - 1), abs=1
        )

    wait_until(meets_edges, page)
    controls = [
        *(page.get_by_role("button", name=name, exact=True) for name in ("Pan", "Lasso", "Clear")),
        *(tile.locator(".MuiChip-root", has_text=kind) for kind in ("Cargo", "Tug and tow")),
    ]
    boxes = [control.bounding_box() for control in controls]
    # Controls on one row, wrapped or not, share its centre line.
    for a in boxes:
        for b in boxes:
            if a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"]:
                assert a["y"] + a["height"] / 2 == pytest.approx(b["y"] + b["height"] / 2, abs=1)
    if width >= 1200:
        centres = [b["y"] + b["height"] / 2 for b in boxes]
        assert max(centres) - min(centres) <= 1


def test_grid_slider_steps_keep_the_zoom_and_color_range(page):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("holoviews")
    import pandas as pd

    from panel_flowdash.views import Grid

    values = np.arange(4 * 3 * 5 * 6, dtype=float).reshape(4, 3, 5, 6)
    ds = xr.Dataset(
        {"temp": (("time", "level", "y", "x"), values)},
        coords={
            "time": pd.date_range("2020-01-01", periods=4),
            "level": ("level", [1000, 850, 500], {"units": "hPa"}),
            "y": np.arange(5.0),
            "x": np.arange(6.0),
        },
    )
    grid = Grid(data=ds, spec={"variable": "temp", "x": "x", "y": "y"})
    serve_component(page, pn.ui.Column(grid, height=420, width=600))
    time = page.get_by_role("slider", name="time")
    level = page.get_by_role("slider", name="level")
    expect(time).to_have_attribute("aria-valuetext", "2020-01-01")
    expect(level).to_have_attribute("aria-valuetext", "1000 hPa")
    image_sum = """() => {
      const models = [...Bokeh.documents[0].all_models]
      const source = models.find(m => m.type === 'ColumnDataSource' && m.data.image)
      return source.data.image[0].reduce((a, b) => a + b, 0)
    }"""
    wait_until(lambda: page.evaluate(image_sum) == values[0, 0].sum(), page)
    page.evaluate("""() => {
      const fig = [...Bokeh.documents[0].all_models].find(m => m.type.endsWith('Figure'))
      fig.x_range.setv({start: 1, end: 3})
    }""")
    mapper = """() => {
      const m = [...Bokeh.documents[0].all_models].find(m => m.type.endsWith('ColorMapper'))
      return [m.low, m.high]
    }"""
    color_range = page.evaluate(mapper)
    assert color_range == [values.min(), values.max()]

    time.focus()
    for _ in range(3):
        page.keyboard.press("ArrowRight")
    level.focus()
    page.keyboard.press("ArrowRight")
    expect(time).to_have_attribute("aria-valuetext", "2020-01-04")
    expect(level).to_have_attribute("aria-valuetext", "850 hPa")
    wait_until(lambda: page.evaluate(image_sum) == values[3, 1].sum(), page)
    assert page.evaluate("""() => {
      const fig = [...Bokeh.documents[0].all_models].find(m => m.type.endsWith('Figure'))
      return [fig.x_range.start, fig.x_range.end]
    }""") == [1, 3]
    assert page.evaluate(mapper) == color_range
    assert grid.shown_slice() == "time 2020-01-04, level 850 hPa"
    assert "slices" not in grid.spec


@pytest.mark.parametrize("steps", [1, 2], ids=["note", "sliders-and-note"])
def test_grid_tile_leaves_room_for_the_sliders_and_the_note_on_first_load(page, steps):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("holoviews")

    ds = xr.Dataset(
        {"temp": (("time", "y", "x"), np.random.default_rng(0).random((steps, 300, 900)))},
        coords={"time": range(steps), "y": np.arange(300.0), "x": np.arange(900.0)},
    )
    editor = FlowDash({"Test/GridSrc": source_of(ds, "Grid Source", type="Dataset")})
    ops = DashboardOps(editor)
    ops.add_node("Test/GridSrc", {}, name="src")
    spec = {"variable": "temp", "x": "x", "y": "y", "max_cells": 30_000, "title": "Temperature"}
    ops.add_node(GRID_ID, {"spec": spec}, name="grid")
    ops.connect("src.data", "grid.data")
    editor.mode = "dashboard"
    editor.preview = True
    page.set_viewport_size({"width": 1440, "height": 1000})
    serve_component(page, pn.ui.Page(main=[editor]))
    expect(page.locator(".fd-grid-note")).to_contain_text("Showing every 3rd row and column")
    # The drawn canvas, not its container: a canvas laid out before the footer mounted
    # keeps its full height and spills under the footer.
    plot = stable_box(page.locator(".bk-Canvas canvas").first, page)
    bottom = plot["y"] + plot["height"]
    rows = [".fd-grid-note"] + ([".fd-grid-slices"] if steps > 1 else [])
    for row in rows:
        # A few pixels of slack for the canvas rounding up; a footer it doesn't leave room
        # for sits a whole line (20+ px) under the plot.
        assert bottom <= stable_box(page.locator(row), page)["y"] + 6, row


@pytest.mark.parametrize("width", [1440, 390])
def test_grid_footer_is_inset_on_the_tile_surface(page, width):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("holoviews")

    ds = xr.Dataset(
        {"temp": (("time", "y", "x"), np.random.default_rng(0).random((3, 300, 900)))},
        coords={"time": range(3), "y": np.arange(300.0), "x": np.arange(900.0)},
    )
    editor = FlowDash({"Test/GridSrc": source_of(ds, "Grid Source", type="Dataset")})
    ops = DashboardOps(editor)
    ops.add_node("Test/GridSrc", {}, name="src")
    spec = {"variable": "temp", "x": "x", "y": "y", "max_cells": 30_000, "title": "Temperature"}
    ops.add_node(GRID_ID, {"spec": spec}, name="grid")
    ops.connect("src.data", "grid.data")
    editor.mode = "dashboard"
    editor.preview = True
    page.set_viewport_size({"width": width, "height": 1000})
    serve_component(page, pn.ui.Page(main=[editor], dark_theme=True))
    expect(page.locator(".fd-grid-note")).to_contain_text("Showing every 3rd row and column")
    tile = stable_box(page.locator(".flowdash-tile").first, page)
    for row in (".fd-grid-slices", ".fd-grid-note"):
        box = stable_box(page.locator(row), page)
        assert box["x"] - tile["x"] >= 8, row
        assert tile["x"] + tile["width"] - (box["x"] + box["width"]) >= 8, row
    note = stable_box(page.locator(".fd-grid-note"), page)
    assert tile["y"] + tile["height"] - (note["y"] + note["height"]) >= 8
    # The tile's theme background shows through the plot, so plot and footer are one surface.
    assert page.evaluate("""() => {
      const fig = [...Bokeh.documents[0].all_models].find(m => m.type.endsWith('Figure'))
      return [fig.background_fill_color, fig.border_fill_color]
    }""") == [None, None]


def test_grid_value_selection_is_recomputed_after_a_slider_step(page):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("holoviews")
    from panel_flowdash import Predicate, Selection
    from panel_flowdash.views import Grid

    values = np.arange(4 * 5 * 6, dtype=float).reshape(4, 5, 6)
    ds = xr.Dataset(
        {"temp": (("time", "y", "x"), values)},
        coords={"time": [0, 1, 2, 3], "y": np.arange(5.0), "x": np.arange(6.0)},
    )
    grid = Grid(data=ds, spec={"variable": "temp", "x": "x", "y": "y"})
    layout = pn.ui.Column(grid, height=420, width=600)
    serve_component(page, layout)
    time = page.get_by_role("slider", name="time")
    expect(time).to_be_visible()
    # The first step has no value >= 100 and the last has ten below it.
    peer = Selection((Predicate("temp", "ge", 100.0),), source="other")
    doc = next(iter(layout._models.values()))[0].document
    doc.add_next_tick_callback(lambda: grid.__flowdash_apply_selections__([peer]))
    masked_area = """() => {
      const mask = [...Bokeh.documents[0].all_models].find(
        m => m.type === 'ColumnDataSource' && m.data.left)
      const {left, right, bottom, top, alpha} = mask.data
      let area = 0
      for (let i = 0; i < left.length; i++)
        if (alpha[i] > 0) area += (right[i] - left[i]) * (top[i] - bottom[i])
      return area
    }"""
    wait_until(lambda: page.evaluate(masked_area) == 30, page)
    time.focus()
    for _ in range(3):
        page.keyboard.press("ArrowRight")
    wait_until(lambda: page.evaluate(masked_area) == 10, page)
