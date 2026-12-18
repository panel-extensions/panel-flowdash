"""Unit tests for built-in Views/DeckGL and Views/Grid over Narwhals, Queryable, and xarray."""

from __future__ import annotations

import duckdb
import narwhals as nw
import numpy as np
import pandas as pd
import panel as pn
import param
import polars as pl
import pytest
from panel.viewable import Viewer

from panel_flowdash import (
    GRID_SETTINGS,
    DeckGL,
    FlowDash,
    Grid,
    Predicate,
    Selection,
    as_queryable,
    check_deckgl,
    check_grid,
    deckgl_default,
    grid_default,
)
from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.export.build import FAILED_TEXT, ExportContext
from panel_flowdash.export.document import Placeholder
from panel_flowdash.registry import register
from panel_flowdash.views.deckgl import (
    BASEMAPS,
    DECKGL_ID,
    WebGLGuard,
    deckgl_fields,
    fit_view_state,
    map_summary,
)
from panel_flowdash.views.grid import GRID_ID, grid_fields

from .test_views_vegalite import SpyQueryable


def _geo_points_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "state": ["TX", "TX", "CA", "NY"],
            "lon": [-97.7, -96.8, -118.2, -74.0],
            "lat": [30.3, 32.8, 34.1, 40.7],
            "capacity": [100.0, 200.0, 150.0, 80.0],
            "unused_col": ["u1", "u2", "u3", "u4"],
        }
    )


def _sample_dataset():
    xr = pytest.importorskip("xarray")
    x = np.linspace(0.0, 10.0, 6)
    y = np.linspace(0.0, 20.0, 5)
    t = np.array([0, 1, 2])
    temp = np.arange(3 * 5 * 6, dtype=float).reshape(3, 5, 6)
    return xr.Dataset(
        {"temp": (["time", "y", "x"], temp, {"long_name": "Surface Temperature"})},
        coords={"time": t, "y": y, "x": x},
    )


# ---------------------------------------------------------------------------
# DeckGL validation, defaults, projection, and rendering
# ---------------------------------------------------------------------------


class TestDeckGLView:
    def test_check_deckgl_valid_and_unsafe_rejection(self):
        spec = {
            "layers": [
                {
                    "@@type": "ScatterplotLayer",
                    "getPosition": "@@=[lon, lat]",
                    "getRadius": "@@=capacity * 10",
                    "radiusUnits": "pixels",
                }
            ],
            "tooltip": {"text": "{state}: {capacity}"},
        }
        checked = check_deckgl(spec, ["state", "lon", "lat", "capacity"])
        assert checked == spec
        assert deckgl_fields(checked) == {"lon", "lat", "capacity", "state"}

        with pytest.raises(ValueError, match="mapStyle"):
            check_deckgl(
                {"map_style": "dark", "layers": spec["layers"]}, ["lon", "lat", "capacity"]
            )
        with pytest.raises(ValueError, match="@@function"):
            check_deckgl(
                {"layers": [{"@@type": "ScatterplotLayer", "getRadius": {"@@function": "x"}}]},
                ["lon"],
            )
        with pytest.raises(ValueError, match="calls a function"):
            check_deckgl(
                {"layers": [{"@@type": "ScatterplotLayer", "getRadius": "@@=Math.abs(capacity)"}]},
                ["capacity"],
            )
        with pytest.raises(ValueError, match="remove its `data`"):
            check_deckgl(
                {"layers": [{"@@type": "ScatterplotLayer", "data": []}]},
                ["lon"],
            )
        with pytest.raises(ValueError, match="does not have"):
            check_deckgl(
                {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, bogus]"}]},
                ["lon", "lat"],
            )

    def test_deckgl_default_and_fit_view_state(self):
        pdf = _geo_points_df()
        q = as_queryable(pl.from_pandas(pdf).lazy())
        default = deckgl_default(q.schema())
        assert default is not None
        assert default["layers"][0]["@@type"] == "ScatterplotLayer"
        assert default["layers"][0]["getPosition"] == "@@=[lon, lat]"

        fitted = fit_view_state(default, nw.from_native(pl.from_pandas(pdf)))
        assert fitted is not None
        assert -120 <= fitted["longitude"] <= -70
        assert 30 <= fitted["latitude"] <= 41
        assert "Scatterplot map" in map_summary(default, nw.from_native(pdf))

    def test_deckgl_renders_across_backends_pushes_projection_and_has_webgl_guard(self):
        spec = {
            "layers": [
                {
                    "@@type": "ScatterplotLayer",
                    "getPosition": "@@=[lon, lat]",
                    "getRadius": "@@=capacity",
                }
            ]
        }
        pdf = _geo_points_df()
        pl_lf = pl.from_pandas(pdf).lazy()
        con = duckdb.connect(":memory:")
        con.register("pts", pdf)
        duck_rel = con.sql("SELECT * FROM pts")

        for native in (pdf, pl_lf, duck_rel):
            view = DeckGL(data=native, spec=spec)
            assert view._error == ""
            assert isinstance(view._pane, pn.pane.DeckGL)
            assert any(isinstance(obj, WebGLGuard) for obj in view._rendered.objects)
            rows = view._pane.object["layers"][0]["data"]
            assert len(rows) == 4
            assert set(rows[0]) == {"lon", "lat", "capacity"}
            assert view._pane.object["mapStyle"] in BASEMAPS.values()

        spy = SpyQueryable(nw.from_native(pdf))
        view = DeckGL(data=spy, spec=spec, row_limit=2)
        assert ("select", ("lon", "lat", "capacity")) in spy.log
        assert ("to_frame", 3) in spy.log
        assert len(view._pane.object["layers"][0]["data"]) == 2

    def test_deckgl_geojson_layer_without_geometry_errors_cleanly(self):
        spec = {
            "layers": [
                {
                    "@@type": "GeoJsonLayer",
                    "getLineWidth": "@@=properties.capacity",
                }
            ]
        }
        view = DeckGL(data=_geo_points_df(), spec=spec)
        assert "needs geometry" in view._error

    def test_deckgl_summary_and_warning_when_rows_exceed_row_limit(self):
        spec = {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}]}
        pdf = pd.concat([_geo_points_df()] * 3, ignore_index=True)
        view = DeckGL(data=pdf, spec=spec, row_limit=5)
        assert len(view._pane.object["layers"][0]["data"]) == 5
        assert view.truncation_note is not None
        assert (
            view.__flowdash_preview__()
            == "Scatterplot map of lon and lat, first 5 rows (more not shown)"
        )
        view.row_limit = 12
        assert view.truncation_note is None
        assert "more not shown" not in view.__flowdash_preview__()

    def test_deckgl_explicit_basemap_is_kept_and_unset_follows_theme(self):
        spec = {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}]}
        explicit = DeckGL(data=_geo_points_df(), spec={**spec, "mapStyle": BASEMAPS["light"]})
        explicit._follow_theme(True)
        assert explicit._pane.object["mapStyle"] == BASEMAPS["light"]
        auto = DeckGL(data=_geo_points_df(), spec=spec)
        auto._follow_theme(True)
        assert auto._pane.object["mapStyle"] == BASEMAPS["dark"]

    def test_geojson_tooltip_reads_properties(self):
        layer = {"@@type": "GeoJsonLayer", "getFillColor": "@@=properties.capacity"}
        cols = ["name", "capacity"]
        spec = {"layers": [layer], "tooltip": {"text": "{properties.name}"}}
        assert check_deckgl(spec, cols)
        assert deckgl_fields(spec) == {"name", "capacity"}
        with pytest.raises(ValueError, match=r"\{properties\.name\}"):
            check_deckgl({"layers": [layer], "tooltip": {"text": "{name}"}}, cols)
        with pytest.raises(ValueError, match="does not have"):
            check_deckgl({"layers": [layer], "tooltip": {"text": "{properties.nope}"}}, cols)
        scatter = {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}]}
        assert check_deckgl({**scatter, "tooltip": {"text": "{state}"}}, ["state", "lon", "lat"])

    def test_deckgl_geodataframe_draws_geojson(self):
        gpd = pytest.importorskip("geopandas")
        shapely = pytest.importorskip("shapely")
        gdf = gpd.GeoDataFrame(
            {"name": ["a", "b"], "frame": [1, 2], "unused": [0, 0]},
            geometry=[shapely.Point(0, 0).buffer(1), shapely.Point(5, 5).buffer(1)],
        )
        spec = {
            "layers": [{"@@type": "GeoJsonLayer", "getFillColor": "@@=properties.frame"}],
            "tooltip": {"text": "{properties.name}"},
        }
        view = DeckGL(data=gdf, spec=spec)
        assert view._error == ""
        data = view._pane.object["layers"][0]["data"]
        assert data["type"] == "FeatureCollection" and len(data["features"]) == 2
        assert "unused" not in data["features"][0]["properties"]

    def test_deckgl_global_filters_and_selection(self):
        spy = SpyQueryable(nw.from_native(_geo_points_df()))

        @register(
            page=False,
            component=True,
            title="Spy Map Source",
            provides=[{"key": "data", "type": "Queryable"}],
        )
        class SpyMapSource(Viewer):
            @param.output("data", param.Parameter)
            def data_out(self):
                return spy

            def __panel__(self):
                return pn.pane.Str("map")

        editor = FlowDash({"Test/MapSrc": SpyMapSource}, notifications=False)
        ops = DashboardOps(editor)
        spec = {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}]}
        ops.add_node("Test/MapSrc", {}, name="src")
        ops.add_node(DECKGL_ID, {"spec": spec}, name="map")
        ops.connect("src.data", "map.data")
        map_inst = editor._component_instances[ops._instance("map")]

        editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
        assert len(map_inst._pane.object["layers"][0]["data"]) == 2

        assert map_inst._last_frame.columns == ["lon", "lat"]
        map_inst.__flowdash_apply_selections__(
            [Selection(predicates=(Predicate("capacity", "ge", 100),))]
        )
        assert map_inst._last_frame.columns == ["lon", "lat", "capacity"]
        pane = map_inst._pane
        spy.log.clear()
        map_inst.__flowdash_apply_selections__(
            [Selection(predicates=(Predicate("capacity", "ge", 150),))]
        )
        assert map_inst._pane is pane
        assert not spy.log
        assert len(pane.object["layers"][0]["data"]) == 2
        predicate = Predicate("capacity", "ge", 150).to_dict()
        assert pane.tags == [predicate]
        map_inst.filter_selections = True
        assert pane.tags == [dict(predicate, filter=True)]
        editor.dispose()


# ---------------------------------------------------------------------------
# Grid view (xarray + HoloViews/Bokeh)
# ---------------------------------------------------------------------------


class TestGridView:
    def test_check_grid_and_default_from_xarray_schema(self):
        ds = _sample_dataset()
        q = as_queryable(ds)
        default = grid_default(q.schema())
        assert default == {
            "variable": "temp",
            "kind": "auto",
            "x": "x",
            "y": "y",
            "title": "Surface Temperature",
        }
        checked = check_grid(default, list(q.schema()))
        assert checked == default
        assert grid_fields(checked) == {"temp", "x", "y"}
        assert any(s.key == "variable" and s.of == "data" for s in GRID_SETTINGS)

        with pytest.raises(ValueError, match="Unknown grid option"):
            check_grid({"bogus": 1}, ["temp"])
        with pytest.raises(ValueError, match="unknown field"):
            check_grid({"variable": "missing"}, ["temp"])
        with pytest.raises(ValueError, match="clim"):
            check_grid({"clim": [10, 5]}, ["temp"])

    def test_grid_renders_2d_image_quadmesh_1d_curve_and_exports(self):
        hv = pytest.importorskip("holoviews")
        ds = _sample_dataset()

        # Regular 2D -> hv.Image
        view = Grid(data=ds, spec={"variable": "temp", "x": "x", "y": "y", "slices": {"time": 1}})
        assert view._error == ""
        assert isinstance(view._rendered, pn.pane.HoloViews)
        assert isinstance(view._hv_obj, hv.Image)

        # Export via matplotlib produces Chart block
        block = view.__export__(ExportContext(format="html", node="grid"))
        assert block is not None

        # Explicit quadmesh
        view_qm = Grid(data=ds, spec={"variable": "temp", "x": "x", "y": "y", "kind": "quadmesh"})
        assert isinstance(view_qm._hv_obj, hv.QuadMesh)

        # 1D slice -> hv.Curve
        ds_1d = ds.isel(time=0, y=0)
        view_1d = Grid(data=ds_1d, spec={"variable": "temp", "x": "x", "kind": "line"})
        assert isinstance(view_1d._hv_obj, hv.Curve)

    def test_grid_contourf_draws_filled_contours(self):
        hv = pytest.importorskip("holoviews")
        spec = {"variable": "temp", "x": "x", "y": "y", "kind": "contourf"}
        view = Grid(data=_sample_dataset(), spec=spec)
        assert view._error == ""
        assert isinstance(view._hv_obj, hv.Polygons)

    def test_grid_line_slices_the_other_dimensions(self):
        hv = pytest.importorskip("holoviews")
        ds = _sample_dataset()
        for spec in (
            {"variable": "temp", "x": "x", "y": "y", "kind": "line"},
            {"variable": "temp", "x": "x", "kind": "line", "slices": {"time": 1, "y": 10.0}},
        ):
            view = Grid(data=ds, spec=spec)
            assert view._error == ""
            assert isinstance(view._hv_obj, hv.Curve)

    def test_grid_export_follows_what_the_view_shows(self):
        ctx = ExportContext(format="html", node="grid")
        view = Grid(data=_sample_dataset(), spec={"variable": "temp", "x": "x", "y": "y"})
        assert view.__export__(ctx) is not None
        view.spec = {"variable": "nope"}
        assert view._error
        assert view.__export__(ctx) == Placeholder(FAILED_TEXT, node="grid")
        view.spec = {"variable": "temp", "x": "x", "y": "y"}
        assert view.__export__(ctx) is not None
        view.data = _sample_dataset().isel(x=slice(0, 0))
        assert view.__export__(ctx) is None

    def test_check_grid_rejects_bad_slice_values(self):
        with pytest.raises(ValueError, match="slices"):
            check_grid({"slices": {"time": [1, 2]}}, [])

    def test_grid_highlights_the_intersection_and_keeps_the_brush(self):
        hv = pytest.importorskip("holoviews")
        view = Grid(data=_sample_dataset(), spec={"variable": "temp", "x": "x", "y": "y"})
        stream = next(s for s in view._hv_obj._streams if isinstance(s, hv.streams.BoundsXY))
        element = view._hv_obj
        root = view._rendered.get_root()
        stream.event(bounds=(1.0, 2.0, 5.0, 12.0))
        peer = Selection((Predicate("x", "ge", 3.0),), source="map")
        view.__flowdash_apply_selections__([view.selection, peer])
        assert not view._error
        assert view._hv_obj is element and stream.source is element
        assert np.isfinite(element.dimension_values("temp")).sum() == 30
        assert view._region in root.references() and view._region.visible
        assert view._region.left == 1 and view._region.top == 12
        (mask,) = view._masks
        assert mask.tags == [p.to_dict() for p in (*view.selection.predicates, *peer.predicates)]
        view.filter_selections = True
        assert mask.tags == [
            *(p.to_dict() for p in view.selection.predicates),
            dict(peer.predicates[0].to_dict(), filter=True),
        ]
        stream.event(bounds=None)
        assert not view._region.visible
        assert view.selection.empty

    def test_grid_renders_do_not_share_range_callbacks(self):
        hv = pytest.importorskip("holoviews")
        view = Grid(data=_sample_dataset(), spec={"variable": "temp", "x": "x", "y": "y"})
        first = hv.render(view._hv_obj, backend="bokeh")
        second = hv.render(view._hv_obj, backend="bokeh")
        assert first.x_range not in second.references()
        assert second.x_range not in first.references()
        for fig in (first, second):
            (mask,) = view._masks.intersection(fig.references())
            (update,) = mask.js_property_callbacks["change:tags"]
            assert update.module is True
            assert update.args["xrange"] is fig.x_range
            assert update.args["yrange"] is fig.y_range

    def test_grid_box_selection_emits_selection(self):
        hv = pytest.importorskip("holoviews")
        view = Grid(
            data=_sample_dataset(), spec={"variable": "temp", "x": "x", "y": "y"}, debounce=0
        )
        stream = next(s for s in view._hv_obj._streams if isinstance(s, hv.streams.BoundsXY))
        stream.event(bounds=(1.0, 2.0, 5.0, 12.0))
        fields = {p.field for p in view.selection.predicates}
        assert fields == {"x", "y"}

    def test_grid_pushes_coordinate_filters_through_xarray_queryable_with_opt_out(self):
        pytest.importorskip("holoviews")
        ds = _sample_dataset()

        @register(
            page=False,
            component=True,
            title="Grid Source",
            provides=[{"key": "data", "type": "Dataset"}],
        )
        class GridSource(Viewer):
            @param.output("data", param.Parameter)
            def data_out(self):
                return ds

            def __panel__(self):
                return pn.pane.Str("grid")

        editor = FlowDash({"Test/GridSrc": GridSource}, notifications=False)
        ops = DashboardOps(editor)
        spec = {"variable": "temp", "x": "x", "y": "y"}
        ops.add_node("Test/GridSrc", {}, name="src")
        ops.add_node(GRID_ID, {"spec": spec}, name="filtered_grid")
        ops.add_node(GRID_ID, {"spec": spec}, name="all_grid")
        ops.connect("src.data", "filtered_grid.data")
        ops.connect("src.data", "all_grid.data")

        f_iid = ops._instance("filtered_grid")
        a_iid = ops._instance("all_grid")
        f_view = editor._component_instances[f_iid]
        a_view = editor._component_instances[a_iid]

        editor.set_filters([{"column": "x", "label": "X", "value": [0.0, 4.0]}])
        editor.exclude_from_filter("x", a_iid)

        # Filtered grid pruned x coordinate lazily to <= 4.0 (3 cells), opted-out kept all 6!
        assert f_view._last_dataset.sizes["x"] == 3
        assert a_view._last_dataset.sizes["x"] == 6
        assert ds.sizes["x"] == 6
        assert "X" in editor._global_filters.notes(a_iid)[1]
        editor.dispose()

    def test_grid_coarsens_large_array_under_max_cells(self):
        xr = pytest.importorskip("xarray")
        pytest.importorskip("holoviews")
        big = xr.Dataset(
            {"z": (["y", "x"], np.zeros((100, 100)))},
            coords={"y": np.arange(100), "x": np.arange(100)},
        )
        view = Grid(data=big, spec={"variable": "z", "x": "x", "y": "y", "max_cells": 400})
        assert view._error == ""
        arr = view._hv_obj.dimension_values(2, flat=False)
        assert arr.size <= 400
