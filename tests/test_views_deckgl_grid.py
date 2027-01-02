"""Unit tests for built-in Views/DeckGL and Views/Grid over Narwhals, Queryable, and xarray."""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock

import duckdb
import narwhals as nw
import numpy as np
import pandas as pd
import panel as pn
import polars as pl
import pyarrow as pa
import pytest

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
from panel_flowdash.export.document import Chart, Placeholder
from panel_flowdash.projection import EmbedAndProject
from panel_flowdash.views import _resident
from panel_flowdash.views.deckgl import (
    BASEMAPS,
    DECKGL_ID,
    WebGLGuard,
    deckgl_fields,
    fit_view_state,
    map_summary,
)
from panel_flowdash.views.grid import GRID_ID, grid_fields
from tests._helpers.collect import collect_garbage
from tests._helpers.view_sources import source_of
from tests._helpers.views import SpyQueryable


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
            (source,) = view._pane.get_root().data_sources
            assert len(source.data["lon"]) == 4
            assert set(source.data) == {"lon", "lat", "capacity"}
            assert view._pane.object["mapStyle"] in BASEMAPS.values()

        spy = SpyQueryable(nw.from_native(pdf))
        view = DeckGL(data=spy, spec=spec, row_limit=2)
        assert ("select", ("lon", "lat", "capacity")) in spy.log
        assert ("to_frame", 3) in spy.log
        assert len(view._pane.get_root().data_sources[0].data["lon"]) == 2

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
        assert len(view._pane.get_root().data_sources[0].data["lon"]) == 5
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

    def test_map_layers_share_one_source_across_theme_changes(self):
        layer = {"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}
        view = DeckGL(data=_geo_points_df(), spec={"layers": [layer, dict(layer, id="second")]})
        model = view._pane.get_root()
        (source,) = model.data_sources
        assert [layer["data"] for layer in model.layers] == [0, 0]
        np.testing.assert_array_equal(source.data["lon"], _geo_points_df().lon)
        data = source.data
        view._follow_theme(not view._drawn_dark)
        assert source.data is data
        assert model.data_sources == [source]
        assert [layer["data"] for layer in model.layers] == [0, 0]

    def test_map_reuses_source_when_layers_are_cleared_and_restored(self):
        layer = {"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}
        pane = DeckGL(data=_geo_points_df(), spec={"layers": [layer]})._pane
        spec = pane.object
        model = pane.get_root()
        (source,) = model.data_sources
        pane.object = None
        assert not model.layers
        pane._columns = {"lon": [1.0], "lat": [2.0]}
        pane.object = spec
        assert model.data_sources == [source]
        assert source.data == pane._columns

    def test_deckgl_global_filters_and_selection(self):
        spy = SpyQueryable(nw.from_native(_geo_points_df()))

        SpyMapSource = source_of(spy, "Spy Map Source")

        editor = FlowDash({"Test/MapSrc": SpyMapSource}, notifications=False)
        ops = DashboardOps(editor)
        spec = {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}]}
        ops.add_node("Test/MapSrc", {}, name="src")
        ops.add_node(DECKGL_ID, {"spec": spec}, name="map")
        ops.connect("src.data", "map.data")
        map_inst = editor._component_instances[ops._instance("map")]

        editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
        assert len(map_inst._pane.get_root().data_sources[0].data["lon"]) == 2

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
        assert len(pane.get_root().data_sources[0].data["lon"]) == 2
        predicate = Predicate("capacity", "ge", 150).to_dict()
        assert pane.tags == [predicate]
        map_inst.filter_selections = True
        assert pane.tags == [dict(predicate, filter=True)]
        editor.dispose()


class TestDatashaderLayer:
    @pytest.fixture(autouse=True)
    def points(self):
        pytest.importorskip("datashader_rs")
        pytest.importorskip("panel_deckgl")

    layer: ClassVar = {
        "@@type": "DatashaderLayer",
        "getPosition": "@@=[lon, lat]",
        "category": "state",
        "key": "unused_col",
        "selectionFields": ["capacity"],
    }

    @pytest.mark.parametrize(
        "extra",
        [
            {"mode": "unknown"},
            {"coordinates": "unknown"},
            {"key": "id"},
            {"category": "missing"},
            {"category": "lon"},
            {"getPosition": "@@=[lon, lon]"},
            {"getPosition": "@@=[lon, lat + 1]"},
            {"selectionFields": "state"},
            {"aggregateSource": "https://example.org"},
            {"layer_modules": {"x": "file"}},
        ],
    )
    def test_validate_point_spec(self, extra):
        with pytest.raises(ValueError):
            check_deckgl({"layers": [{**self.layer, **extra}]}, list(_geo_points_df()))

    @pytest.mark.parametrize(
        "options",
        [
            {"mapStyle": BASEMAPS["dark"]},
            {"views": [{"@@type": "MapView"}]},
            {"initialViewState": {"zoom": 2}},
        ],
    )
    def test_cartesian_points_reject_geographic_settings(self, options):
        layer = dict(self.layer, coordinates="cartesian")
        with pytest.raises(ValueError, match="Cartesian points"):
            check_deckgl({"layers": [layer], **options}, list(_geo_points_df()))

    def test_projection_takes_precedence_over_lon_lat(self, point_spec):
        rows = EmbedAndProject(
            data=_geo_points_df(), method="pca", row_key="unused_col"
        ).projected()
        spec = deckgl_default(rows.schema())
        layer = spec["layers"][0]
        assert layer["coordinates"] == "cartesian"
        assert layer["getPosition"] == "@@=[x, y]"
        layer["key"] = "state"
        view = DeckGL(data=rows, spec=spec)
        assert "row key 'unused_col'" in view._error

    def test_no_other_layers_or_row_tooltips(self):
        for spec in (
            {"layers": [self.layer, self.layer]},
            {"layers": [self.layer], "tooltip": True},
        ):
            with pytest.raises(ValueError, match="single DatashaderLayer without a row tooltip"):
                check_deckgl(spec, list(_geo_points_df()))

    @pytest.mark.parametrize("fields", [None, "state", [None, {}, "lat"]])
    def test_fields_while_editing_a_peer(self, fields):
        layer = dict(self.layer, selectionFields=fields, category=None, key=[])
        assert deckgl_fields({"layers": [layer]}) == {"lon", "lat"}

    def test_point_module_transfers_the_bundle_directly(self, monkeypatch, tmp_path):
        bundle = tmp_path / "layer.mjs"
        bundle.write_text("export const Selection = {};", encoding="utf-8")
        monkeypatch.setenv("FLOWDASH_DATASHADER_BUNDLE", str(bundle))
        view = DeckGL(data=_geo_points_df(), spec={"layers": [self.layer]})
        url = view._pane.layer_modules["points"]
        assert base64.b64decode(url.split(",", 1)[1]) == bundle.read_bytes()

    def test_view_scripts_are_read_once(self, monkeypatch, point_spec):
        reads = []
        read_text = Path.read_text

        def track(path, *args, **kwargs):
            if path.name in ("Selection.bundle.js", "_points_pane.js"):
                reads.append(path.name)
            return read_text(path, *args, **kwargs)

        _resident._script.cache_clear()
        monkeypatch.setattr(Path, "read_text", track)
        with pn.config.set(autoreload=False, inline=True):
            for spec in (
                point_spec,
                {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}]},
            ):
                view = DeckGL(data=_geo_points_df(), spec=spec)
                view._pane.get_root()
                view._pane.get_root()
        assert sorted(reads) == ["Selection.bundle.js", "_points_pane.js"]

    def test_fit_includes_points_between_strides(self, point_spec):
        rows = pd.concat([_geo_points_df()] * 2500, ignore_index=True)
        rows["lon"] = np.tile([0.0, 60.0], 5000)
        view = DeckGL(data=rows, spec=point_spec)
        assert view._pane.object["initialViewState"]["longitude"] == 30

    def test_missing_bundle_hides_host_path(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FLOWDASH_DATASHADER_BUNDLE", str(tmp_path / "missing.mjs"))
        view = DeckGL(data=_geo_points_df(), spec={"layers": [self.layer]})
        assert "FLOWDASH_DATASHADER_BUNDLE could not be read" in view._error
        assert str(tmp_path) not in view._error

    @pytest.fixture
    def point_spec(self, monkeypatch):
        from panel_flowdash.views import _points

        monkeypatch.setattr(_points, "_layer_module", lambda _: "data:text/javascript,")
        return {"layers": [dict(self.layer, mode="server")]}

    @pytest.mark.parametrize("mode", ["resident", "server"])
    def test_empty_points(self, point_spec, mode):
        point_spec["layers"][0]["mode"] = mode
        view = DeckGL(data=_geo_points_df().iloc[:0], spec=point_spec)
        assert not view._error
        data = view._points.data
        assert not data.categories
        assert data.click(-97, 30, 4, "map").empty

    def test_toolbar_is_a_view_heading_with_centred_controls_and_colour_dots(self, point_spec):
        from panel_flowdash.ui.tile import VIEW_HEADING_CLASS
        from panel_flowdash.views._points import _COLORS

        view = DeckGL(data=_geo_points_df(), spec=point_spec)
        toolbar = view._points.layout.objects[0]
        assert isinstance(toolbar, pn.ui.FlexBox)
        assert toolbar.gap
        assert VIEW_HEADING_CLASS in toolbar.css_classes
        controls = toolbar.objects
        assert [c.label for c in controls[1:]] == ["Clear", "CA", "NY", "TX"]
        # panel-material-ui's FlexBox aligns each child by its own align, not align_items.
        assert {c.align for c in controls} == {"center"}
        assert {c.margin for c in controls} == {0}
        for chip, color in zip(controls[2:], _COLORS, strict=False):
            assert chip.icon == "circle"
            assert chip.sx["& .MuiChip-icon"]["color"] == color

    def test_position_requires_columns(self, point_spec):
        view = DeckGL(data=pd.DataFrame(), spec=point_spec)
        assert "longitude and latitude" in view._error

    def test_narrow_selection_columns_fit_budget(self, monkeypatch, point_spec):
        from panel_flowdash.views import _points

        frame = _geo_points_df()[["lon", "lat", "capacity"]].astype({"capacity": "float32"})
        point_spec["layers"][0].pop("key")
        point_spec["layers"][0].pop("category")
        monkeypatch.setattr(_points, "_COLUMN_BYTES", 4 * (8 + 8 + 4))
        view = DeckGL(data=pl.from_pandas(frame), spec=point_spec)
        assert not view._error
        assert len(view._last_frame) == 4

    @pytest.mark.parametrize("mode", ["resident", "server"])
    def test_float32_coordinates_stay_float32_on_the_server(self, monkeypatch, point_spec, mode):
        from panel_flowdash.views import _points

        frame = _geo_points_df()[["lon", "lat", "state"]].astype(
            {"lon": "float32", "lat": "float32", "state": "category"}
        )
        point_spec["layers"][0].update(mode=mode)
        point_spec["layers"][0].pop("key")
        point_spec["layers"][0]["selectionFields"] = []
        # Four rows of float32 coordinates and category codes fit; float64 coordinates would not.
        monkeypatch.setattr(_points, "_COLUMN_BYTES", 64)
        view = DeckGL(data=pl.from_pandas(frame), spec=point_spec)
        assert not view._error
        data = view._points.data
        assert data.columns["lon"].dtype == data.columns["lat"].dtype == np.float32
        if mode == "server":
            assert data.service.x.dtype == np.float32
            x, y = _points._mercator(frame.lon.to_numpy(), frame.lat.to_numpy(), chunk=3)
            np.testing.assert_allclose(
                np.stack([x, y]),
                np.stack(
                    _points._mercator(frame.lon.to_numpy("float64"), frame.lat.to_numpy("float64"))
                ),
                rtol=1e-6,
            )
        else:
            assert data.attributes["x"].dtype == np.float64
        box = Selection(
            (Predicate("lon", "range", (-98, -96)), Predicate("lat", "range", (30, 33))), "b"
        )
        assert not data.highlight([box])
        assert data.mask.to_indices().tolist() == [0, 1]

    @pytest.mark.parametrize("mode", ["resident", "server"])
    @pytest.mark.parametrize("lat_dtype", ["float64", "int64"])
    def test_mixed_coordinate_dtypes_share_float64(self, monkeypatch, point_spec, mode, lat_dtype):
        from panel_flowdash.views import _points

        frame = _geo_points_df()[["lon", "lat", "state"]].astype(
            {"lon": "float32", "state": "category"}
        )
        frame["lat"] = frame["lat"].round().astype(lat_dtype)
        point_spec["layers"][0].update(mode=mode, selectionFields=[])
        point_spec["layers"][0].pop("key")
        # Both coordinates count as float64: 4 rows * (8 + 8 + 4) bytes fit, one byte less doesn't.
        monkeypatch.setattr(_points, "_COLUMN_BYTES", 80)
        view = DeckGL(data=pl.from_pandas(frame), spec=point_spec)
        assert not view._error
        data = view._points.data
        assert data.columns["lon"].dtype == data.columns["lat"].dtype == np.float64
        monkeypatch.setattr(_points, "_COLUMN_BYTES", 79)
        assert "memory cap" in DeckGL(data=pl.from_pandas(frame), spec=point_spec)._error

    def test_category_codes_treat_nan_and_null_dictionary_entries_as_missing(self):
        import pyarrow as pa

        from panel_flowdash.views._points import _category_codes

        numbers = pa.table({"v": pa.array([1.0, float("nan"), 2.0, None])})
        labels, codes = _category_codes(nw.from_native(numbers)["v"])
        assert labels.tolist() == [1.0, 2.0]
        assert codes.tolist() == [0, -1, 1, -1]
        strings = pa.DictionaryArray.from_arrays(
            pa.array([0, 1, 2, 1], pa.int32()), pa.array(["b", None, "a"])
        )
        labels, codes = _category_codes(nw.from_native(pa.table({"v": strings}))["v"])
        assert labels.tolist() == ["a", "b"]
        assert codes.tolist() == [1, -1, 0, -1]

    def test_category_codes_without_arrow_keep_the_declared_order(self, monkeypatch):
        from panel_flowdash.views._points import _category_codes

        series = nw.from_native(pd.Series(["Tanker", None, "Cargo", "Tug"]), series_only=True)
        monkeypatch.setattr(type(series), "to_arrow", Mock(side_effect=NotImplementedError))
        labels, codes = _category_codes(series, ["Tug", "Cargo", "Tanker"])
        assert labels.tolist() == ["Tug", "Cargo", "Tanker"]
        assert codes.tolist() == [2, -1, 1, 0]

    @pytest.mark.parametrize("backend", ["pandas", "polars", "arrow_chunks", "arrow_dictionaries"])
    def test_category_codes_match_pandas_categorical(self, backend):
        import pyarrow as pa

        from panel_flowdash.views._points import _category_codes

        values = ["Tug", None, "Cargo", "Tanker", "Cargo", None, "Tug"]
        if backend == "pandas":
            native = pd.DataFrame({"v": values})
        elif backend == "polars":
            native = pl.DataFrame({"v": values})
        elif backend == "arrow_chunks":
            native = pa.table({"v": pa.chunked_array([values[:3], values[3:]])})
        else:
            # Chunks with their own dictionaries, one holding a value no row uses.
            chunks = [
                pa.DictionaryArray.from_arrays(
                    pa.array([2, None, 0], pa.int32()), pa.array(["Cargo", "Unused", "Tug"])
                ),
                pa.array(values[3:]).dictionary_encode(),
            ]
            native = pa.table({"v": pa.chunked_array(chunks)})
        labels, codes = _category_codes(nw.from_native(native)["v"])
        expected = pd.Categorical(values)
        assert labels.tolist() == expected.categories.tolist() == ["Cargo", "Tanker", "Tug"]
        assert codes.dtype == np.int32
        assert codes.tolist() == expected.codes.tolist()

    def test_enum_categories_keep_their_declared_order(self, point_spec):
        from panel_flowdash.views._points import _category_codes

        dtype = pl.Enum(["Tug", "Cargo", "Unused", "Tanker"])
        values = pl.Series("v", ["Tanker", None, "Cargo", "Tug"], dtype=dtype)
        labels, codes = _category_codes(nw.from_native(values, series_only=True))
        assert labels.tolist() == ["Tug", "Cargo", "Tanker"]
        assert codes.tolist() == [2, -1, 1, 0]
        con = duckdb.connect()
        relation = con.sql(
            "SELECT lon, lat, v::ENUM('Tug', 'Cargo', 'Tanker') AS v "
            "FROM (VALUES (-97.7, 30.3, 'Tanker'), (-74.0, 40.7, 'Tug')) t(lon, lat, v)"
        )
        point_spec["layers"][0].update(category="v", selectionFields=[])
        point_spec["layers"][0].pop("key")
        view = DeckGL(data=relation, spec=point_spec)
        assert not view._error
        # Arrow drops the ENUM's order when DuckDB collects it; the lazy schema still has it.
        assert view._points.data.categories == ("Tug", "Tanker")

    def test_point_data_releases_the_collected_frame(self):
        import weakref

        import pyarrow as pa

        from panel_flowdash.views._points import PointData

        df = _geo_points_df().assign(day=pd.to_datetime(["2025-01-01"] * 4).date)
        table = pa.Table.from_pandas(df, preserve_index=False)
        alive = weakref.ref(table)
        data = PointData(nw.from_native(table), ("lon", "lat"), {"key": "state"})
        del table
        collect_garbage()
        assert alive() is None
        assert len(data.frame) == data.length == 4
        assert data.key_values([2, 0]) == ["CA", "TX"]
        assert data.click(-118.2, 34.1, 4, "map").predicates[0].values == ("CA",)
        day = Selection((Predicate("day", "range", (None, pd.Timestamp("2025-01-02"))),), "days")
        assert not data.highlight([day])
        assert data.mask.to_indices().tolist() == [0, 1, 2, 3]

    def test_lazy_points_are_counted_then_read_without_a_limit(self, monkeypatch, point_spec):
        from panel_flowdash.views import _points

        limits = []
        collect = _points.queryable_frame
        monkeypatch.setattr(
            _points,
            "queryable_frame",
            lambda q, **kw: limits.append(kw["limit"]) or collect(q, **kw),
        )
        relation = duckdb.connect().from_df(_geo_points_df())
        view = DeckGL(data=relation, spec=point_spec)
        assert not view._error
        assert limits == [None] and view._points.data.length == 4
        # Four rows of float64 coordinates, codes and capacity don't fit 50 bytes.
        monkeypatch.setattr(_points, "_COLUMN_BYTES", 50)
        limits.clear()
        view = DeckGL(data=duckdb.connect().from_df(_geo_points_df()), spec=point_spec)
        assert "memory cap" in view._error
        assert limits == []

    def test_host_raises_the_memory_cap(self, monkeypatch, point_spec):
        from panel_flowdash.views import _points

        monkeypatch.setattr(_points, "_COLUMN_BYTES", 50)
        assert "memory cap" in DeckGL(data=_geo_points_df(), spec=point_spec)._error
        monkeypatch.setenv("FLOWDASH_DATASHADER_MAX_BYTES", "1e3")
        assert not DeckGL(data=_geo_points_df(), spec=point_spec)._error
        for value in ("lots", "inf", "-inf", "1e309", "nan", "0", "-100", "0.5"):
            monkeypatch.setenv("FLOWDASH_DATASHADER_MAX_BYTES", value)
            error = DeckGL(data=_geo_points_df(), spec=point_spec)._error
            assert "positive number of bytes" in error, value

    @pytest.mark.parametrize("mode", ["resident", "server"])
    def test_intersect_cached_masks_without_refetching(self, monkeypatch, point_spec, mode):
        import datashader_rs as ds

        point_spec["layers"][0]["mode"] = mode
        spy = SpyQueryable(nw.from_native(_geo_points_df().assign(ignored=42)))
        view = DeckGL(data=spy, spec=point_spec, row_limit=1)
        assert not view._error
        pane = view._pane
        assert pane.object["mapStyle"] == BASEMAPS["dark"]
        assert spy.log[0] == ("select", tuple(_geo_points_df().columns))
        assert view.truncation_note is None
        data = view._points.data
        assert len(data.frame) == 4
        assert ("data" in pane.object["layers"][0]) == (mode == "resident")
        spy.log.clear()
        messages = []
        monkeypatch.setattr(pane, "send_layer_msg", lambda *args: messages.append(args))
        view._points.ready = True
        own = Selection((Predicate("state", "in", ("TX",)),), "map")
        peer = Selection((Predicate("capacity", "range", (100, 200), "left"),), "speed")
        view.__flowdash_apply_selections__([own])
        cached = data.cache[own]
        view.__flowdash_apply_selections__([own, peer])
        assert data.cache[own] is cached
        assert data.mask.to_indices().tolist() == [0]
        if mode == "resident":
            (wire,) = messages[-1][2]
            assert ds.Selection.decode(wire, 4).to_indices().tolist() == [0]
        else:
            assert not messages[-1][2]
            for size in (32, 64):
                request = dict(
                    id=size, width=size, height=size, x_range=(-2e7, 2e7), y_range=(-1e7, 1e7)
                )
                total, base_info = ds.decode_aggregate(data.aggregate(request, False))
                overlay, overlay_info = ds.decode_aggregate(data.aggregate(request, True))
                assert base_info["reduction"] == overlay_info["reduction"] == "predominance"
                assert total[0].sum() == 4 and overlay[0].sum() == 1
                assert data.cache[own] is cached
        view.__flowdash_apply_selections__([peer])
        assert data.mask.to_indices().tolist() == [0, 2]
        assert own not in data.cache
        view.__flowdash_apply_selections__([])
        assert data.mask is None and not messages[-1][1]["active"]
        assert not spy.log and pane is view._pane
        view.data = None
        assert view._points is view._pane is None

    @pytest.mark.parametrize("key", [None, "id"])
    def test_cartesian_server_uses_source_units_for_counts_and_clicks(self, key):
        import datashader_rs as ds

        from panel_flowdash.views._points import PointData

        rows = pl.DataFrame({"x": [1, 2], "y": [3, 4], "id": [10, 20]})
        layer = dict(coordinates="cartesian", mode="server", key=key)
        data = PointData(nw.from_native(rows), ("x", "y"), layer)
        request = dict(id=1, width=8, height=8, x_range=(0, 3), y_range=(2, 5))
        counts, _ = ds.decode_aggregate(data.aggregate(request, False))
        assert counts.sum() == 2
        click = data.click(1, 3, 2, "map")
        if key:
            assert click == Selection((Predicate("id", "in", (10,)),), "map")
        else:
            assert click.predicates == (
                Predicate("x", "range", (0.875, 1.125), "left"),
                Predicate("y", "range", (2.875, 3.125), "left"),
            )

    @pytest.mark.parametrize("overlay", [False, True])
    @pytest.mark.parametrize(
        "width,height",
        [(2800, 1600), (1600, 2800), (5000, 5000), (100_000, 10), (16385, 1), (10**12, 10**12)],
    )
    def test_over_budget_categorical_aggregate_is_downscaled(self, overlay, width, height):
        import datashader_rs as ds

        from panel_flowdash.views._points import _AGGREGATE_CELLS, _AGGREGATE_SIDE, PointData

        n = 600
        rows = pd.DataFrame(
            {
                "lon": np.linspace(-100, 100, n),
                "lat": np.linspace(-60, 60, n),
                "kind": [f"k{i % 6}" for i in range(n)],
            }
        )
        layer = dict(mode="server", category="kind")
        data = PointData(nw.from_native(rows), ("lon", "lat"), layer)
        assert len(data.categories) == 6
        if overlay:
            data.highlight([Selection((Predicate("kind", "in", ("k0",)),), "peer")])
        request = dict(id=7, width=width, height=height, x_range=(-2e7, 2e7), y_range=(-1e7, 1e7))
        counts, _ = ds.decode_aggregate(data.aggregate(request, overlay))
        h, w = counts.shape[-2:]
        assert w * h * 6 <= _AGGREGATE_CELLS
        assert 1 <= w <= _AGGREGATE_SIDE and 1 <= h <= _AGGREGATE_SIDE
        if max(width, height) / min(width, height) < 100:
            assert w * h * 6 > 0.99 * _AGGREGATE_CELLS
            assert w / h == pytest.approx(width / height, rel=0.01)
        assert counts[0].sum() == (n // 6 if overlay else n)

    def test_in_budget_aggregate_keeps_requested_size(self):
        import datashader_rs as ds

        from panel_flowdash.views._points import PointData

        rows = pd.DataFrame({"lon": [0.0, 1.0], "lat": [0.0, 1.0], "kind": ["a", "b"]})
        data = PointData(
            nw.from_native(rows), ("lon", "lat"), dict(mode="server", category="kind")
        )
        request = dict(id=1, width=2048, height=1024, x_range=(-2e7, 2e7), y_range=(-1e7, 1e7))
        counts, _ = ds.decode_aggregate(data.aggregate(request, False))
        assert counts.shape[-2:] == (1024, 2048)

    @pytest.mark.parametrize("width,height", [(0, 10), (10, 0), (-5, 10)])
    def test_empty_aggregate_size_is_refused(self, point_spec, width, height):
        view = DeckGL(data=_geo_points_df(), spec=point_spec)
        request = dict(id=1, width=width, height=height, x_range=(0, 1), y_range=(0, 1))
        msg = dict(kind="aggregate", request=request, overlay=False, token=1)
        reply = Mock()
        view._points._message(SimpleNamespace(msg=msg, reply=reply))
        assert "positive width and height" in reply.call_args.args[0]["error"]

    def test_layer_caps_its_request_by_the_budget(self, point_spec):
        from panel_flowdash.views._points import _AGGREGATE_CELLS

        view = DeckGL(data=_geo_points_df(), spec=point_spec)
        (layer,) = view._pane.object["layers"]
        assert layer["maxPixels"] * len(view._points.data.categories) <= _AGGREGATE_CELLS

    def test_overlay_arriving_after_clear(self, point_spec):
        view = DeckGL(data=_geo_points_df(), spec=point_spec)
        points = view._points
        points._legend("TX")
        points._publish(Selection())
        request = dict(id=1, width=8, height=8, x_range=(-2e7, 2e7), y_range=(-1e7, 1e7))
        msg = dict(kind="aggregate", request=request, overlay=True, token=1)
        reply = Mock()
        points._message(SimpleNamespace(msg=msg, reply=reply))
        reply.assert_called_once_with(
            {"kind": "aggregate", "token": 1, "error": "No active selection for overlay."}
        )

    def test_malformed_click_does_not_replace_selection(self, point_spec):
        view = DeckGL(data=_geo_points_df(), spec=point_spec)
        points = view._points
        points._click(SimpleNamespace(coordinate=[-97.7, 30.3, 0]))
        selected = view.selection
        assert selected.predicates == (Predicate("unused_col", "in", ("u1",)),)
        for coordinate in (
            None,
            {},
            [1],
            [True, 1],
            [np.nan, 0],
            [1, np.inf],
            [1, "2"],
            [10**400, 0],
        ):
            points._click(SimpleNamespace(coordinate=coordinate))
            assert view.selection is selected
        point_spec["layers"][0].pop("key")
        view = DeckGL(data=_geo_points_df(), spec=point_spec)
        view.selection = selected
        points = view._points
        for zoom in (None, "2", False, np.inf, np.nan, 10000, -10000):
            points.pane.view_state = {"zoom": zoom}
            points._click(SimpleNamespace(coordinate=[-74, 40.7]))
            assert view.selection is selected

    def test_invalid_messages_do_not_publish_predicates(self, point_spec):
        view = DeckGL(data=_geo_points_df(), spec=point_spec)
        for msg in [None, [], {}, {"kind": "geometry"}, {"kind": "aggregate"}]:
            view._points._message(SimpleNamespace(msg=msg))
        reply = Mock()
        view._points._message(SimpleNamespace(msg={"kind": "aggregate", "token": 1}, reply=reply))
        assert "error" in reply.call_args.args[0]

    @pytest.mark.parametrize(
        "geometry,width",
        [
            ([], 100),
            ({"type": "unknown"}, 100),
            ({"type": "box", "x_range": [1], "y_range": [0, 1]}, 100),
            ({"type": "box", "x_range": [np.nan, 1], "y_range": [0, 1]}, 100),
            ({"type": "polygon", "polygon": [[0, 1], [1, 0]]}, 100),
            ({"type": "polygon", "polygon": [[0, 1], [1, 0], [1, 1]]}, 0),
        ],
    )
    def test_degenerate_geometry(self, point_spec, geometry, width):
        view = DeckGL(data=_geo_points_df(), spec=point_spec)
        msg = dict(kind="geometry", geometry=geometry, bounds=[0, 0, 2, 2], size=[width, 100])
        view._points._message(SimpleNamespace(msg=msg))
        assert view.selection.empty

    def test_discover_vegalite_fields_and_report_missing_columns(self, point_spec):
        del point_spec["layers"][0]["selectionFields"]
        editor = FlowDash({}, notifications=False)
        ops = DashboardOps(editor)
        try:
            spec = {
                "mark": "point",
                "encoding": {
                    "x": {"field": "capacity", "type": "quantitative"},
                    "y": {"field": "revenue", "type": "quantitative"},
                },
            }
            ops.add_node("Views/VegaLite", {"spec": spec}, name="chart")
            peer = editor._component_instances[ops._instance("chart")]
            peer.data = _geo_points_df().assign(revenue=42)
            ops.add_node(DECKGL_ID, {"spec": point_spec}, name="map")
            view = editor._component_instances[ops._instance("map")]
            view.data = _geo_points_df()
            peer.selection = Selection((Predicate("capacity", "ge", 150),), peer.node_id())
            assert view._points.data.mask.to_indices().tolist() == [1, 2]
            peer.selection = Selection((Predicate("revenue", "ge", 10),), peer.node_id())
            assert view._points.data.mask is None
            assert view._highlight_errors == {"revenue": "its data has no column 'revenue'"}
        finally:
            editor.dispose()

    def test_linked_point_maps_keep_both_brushes(self, point_spec):
        editor = FlowDash({}, notifications=False)
        ops = DashboardOps(editor)
        try:
            for name in ("first", "second"):
                ops.add_node(DECKGL_ID, {"spec": point_spec}, name=name)
                editor._component_instances[ops._instance(name)].data = _geo_points_df()
            first, second = [
                editor._component_instances[ops._instance(n)] for n in ("first", "second")
            ]
            first._points._legend("TX")
            second.selection = Selection(
                (Predicate("capacity", "range", (150, 300)),), second.node_id()
            )
            for chart in (first, second):
                assert chart._points.data.mask.to_indices().tolist() == [1]
                assert len(chart._last_frame) == 4
            first._points._publish(Selection())
            assert second._points.data.mask.to_indices().tolist() == [1, 2]
        finally:
            editor.dispose()

    @pytest.mark.parametrize(
        "key,null", [("unused_col", None), ("capacity", np.nan), ("capacity", np.inf)]
    )
    def test_click_without_entity(self, point_spec, key, null):
        frame = _geo_points_df()
        frame.loc[0, key] = null
        point_spec["layers"][0]["key"] = key
        view = DeckGL(data=frame, spec=point_spec)
        assert view._points.data.click(-97.7, 30.3, 4, "map") == Selection(source="map")

    def test_geometry_and_nearest_key(self):
        from panel_flowdash.views._points import PointData

        data = PointData(nw.from_native(_geo_points_df()), ("lon", "lat"), self.layer)
        click = data.click(-97.6, 30.2, 4, "map")
        assert click == Selection((Predicate("unused_col", "in", ("u1",)),), "map")
        box = data.geometry(
            {"geometry": {"type": "box", "x_range": [-95, -99], "y_range": [34, 30]}}, "map"
        )
        assert box.fields == ["lon", "lat"]
        assert not data.highlight([box])
        assert data.mask.to_indices().tolist() == [0, 1]
        lasso = data.geometry(
            {
                "geometry": {
                    "type": "polygon",
                    "polygon": [[-99, 30], [-95, 30], [-95, 34], [-99, 34]],
                },
                "bounds": [-120, 20, -60, 50],
                "size": [600, 300],
            },
            "map",
        )
        assert lasso.predicates[0].op == "within"
        assert not data.highlight([lasso])
        assert data.mask.to_indices().tolist() == [0, 1]
        layer = {k: v for k, v in self.layer.items() if k != "key"}
        data = PointData(nw.from_native(_geo_points_df()), ("lon", "lat"), layer)
        assert all(p.closed == "left" for p in data.click(-97.6, 30.2, 4, "map").predicates)

    @pytest.mark.parametrize("backend", ["datetime", "pandas_date", "polars_date"])
    def test_temporal_and_fractional_brush_intersection(self, backend):
        from panel_flowdash.views._points import PointData

        times = pd.to_datetime([None, "2025-01-02", "2025-01-03", "2025-01-04"])
        df = _geo_points_df().assign(time=times if backend == "datetime" else times.date)
        frame = nw.from_native(pl.from_pandas(df) if backend == "polars_date" else df)
        data = PointData(frame, ("lon", "lat"), {})
        date = Selection((Predicate("time", "range", (None, times[2])),), "dates")
        positions = Selection((Predicate("lon", "in", (-97.7, -96.8, -74.0)),), "positions")
        assert not data.highlight([date, positions])
        assert data.mask.to_indices().tolist() == [1]

    def test_client_budget_and_missing_field(self, monkeypatch):
        from panel_flowdash.views import _points

        frame = nw.from_native(_geo_points_df())
        monkeypatch.setattr(_points, "_CLIENT_BYTES", 16)
        data = _points.PointData(
            frame, ("lon", "lat"), {}, schema_columns={*frame.columns, "speed"}
        )
        assert data.server
        missing = Selection((Predicate("speed", "range", (0, 10)),), "histogram")
        assert "selectionFields" in data.highlight([missing])["speed"]
        with pytest.raises(ValueError, match="memory cap"):
            _points.PointData(frame, ("lon", "lat"), {"mode": "resident"})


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
        with pytest.raises(ValueError, match=r"clim.*finite"):
            check_grid({"clim": [0, 10**400]}, ["temp"])

    def test_grid_renders_2d_image_quadmesh_1d_curve_and_exports(self):
        hv = pytest.importorskip("holoviews")
        ds = _sample_dataset()

        view = Grid(data=ds, spec={"variable": "temp", "x": "x", "y": "y", "slices": {"time": 1}})
        assert view._error == ""
        plot, _slider = view._rendered.objects
        assert isinstance(plot, pn.ui.HoloViews)
        assert isinstance(view._hv_obj, hv.Image)

        # Export via matplotlib produces Chart block
        block = view.__export__(ExportContext(format="html", node="grid"))
        assert isinstance(block, Chart)

        view_qm = Grid(data=ds, spec={"variable": "temp", "x": "x", "y": "y", "kind": "quadmesh"})
        assert isinstance(view_qm._hv_obj, hv.QuadMesh)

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

    def test_grid_export_uses_format_dpi(self, monkeypatch):
        plt = pytest.importorskip("matplotlib.pyplot")
        pytest.importorskip("holoviews")
        seen: list[int | None] = []
        orig_savefig = plt.Figure.savefig

        def spy(self, *args, **kwargs):
            seen.append(kwargs.get("dpi"))
            return orig_savefig(self, *args, **kwargs)

        monkeypatch.setattr(plt.Figure, "savefig", spy)
        view = Grid(data=_sample_dataset(), spec={"variable": "temp", "x": "x", "y": "y"})
        block = view.__export__(ExportContext(format="pdf", node="grid"))
        assert block is not None and seen == [200]

    @pytest.mark.parametrize("value", [[1, 2], float("nan"), float("inf"), True, None])
    def test_check_grid_rejects_bad_slice_values(self, value):
        with pytest.raises(ValueError, match="slices"):
            check_grid({"slices": {"time": value}}, [])

    def test_grid_highlights_the_intersection_and_keeps_the_brush(self):
        hv = pytest.importorskip("holoviews")
        view = Grid(data=_sample_dataset(), spec={"variable": "temp", "x": "x", "y": "y"})
        stream = next(s for s in view._dmap._streams if isinstance(s, hv.streams.BoundsXY))
        element, dmap = view._hv_obj, view._dmap
        root = view._rendered.get_root()
        stream.event(bounds=(1.0, 2.0, 5.0, 12.0))
        peer = Selection((Predicate("x", "ge", 3.0),), source="map")
        view.__flowdash_apply_selections__([view.selection, peer])
        assert not view._error
        assert view._hv_obj is element and stream.source is dmap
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

    @pytest.mark.parametrize("kind", ["image", "quadmesh", "line"])
    def test_grid_mask_reads_the_glyph_source(self, kind):
        hv = pytest.importorskip("holoviews")
        view = Grid(
            data=_sample_dataset(), spec={"variable": "temp", "kind": kind, "x": "x", "y": "y"}
        )
        plot = hv.renderer("bokeh").get_plot(view._hv_obj)
        (mask,) = view._masks
        (update,) = mask.js_property_callbacks["change:tags"]
        assert update.args["source"] is plot.handles["source"]
        assert "values" not in update.args

    @pytest.mark.parametrize("kind", ["image", "line"])
    def test_grid_plot_has_no_fill_of_its_own(self, kind):
        hv = pytest.importorskip("holoviews")
        view = Grid(
            data=_sample_dataset(), spec={"variable": "temp", "kind": kind, "x": "x", "y": "y"}
        )
        fig = hv.render(view._hv_obj, backend="bokeh")
        assert fig.background_fill_color is None
        assert fig.border_fill_color is None
        (mask,) = view._masks.intersection(fig.references())
        (quad,) = [r for r in fig.renderers if r.data_source is mask]
        assert quad.glyph.fill_color == "#ffffff"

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
        stream = next(s for s in view._dmap._streams if isinstance(s, hv.streams.BoundsXY))
        stream.event(bounds=(1.0, 2.0, 5.0, 12.0))
        fields = {p.field for p in view.selection.predicates}
        assert fields == {"x", "y"}

    def test_grid_pushes_coordinate_filters_through_xarray_queryable_with_opt_out(self):
        pytest.importorskip("holoviews")
        ds = _sample_dataset()

        GridSource = source_of(ds, "Grid Source", type="Dataset")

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

        # x in [0, 4] keeps 3 of the 6 cells; the opted-out view keeps all 6.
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


def _fit_by_rows(lons, lats):
    import math

    from panel_flowdash.queryable import _unwrap_scalar
    from panel_flowdash.value_text import is_finite_number

    pairs = [
        (float(x), float(y))
        for x, y in zip(map(_unwrap_scalar, lons), map(_unwrap_scalar, lats), strict=True)
        if is_finite_number(x) and is_finite_number(y) and -180 <= x <= 180 and -90 <= y <= 90
    ]
    if not pairs:
        return None
    west, east = np.quantile([p[0] for p in pairs], [0.01, 0.99])
    south, north = np.quantile([p[1] for p in pairs], [0.01, 0.99])
    span = max(float(east - west), float(north - south) * 1.5, 1e-3)
    return {
        "longitude": round(float(west + east) / 2, 4),
        "latitude": round(float(south + north) / 2, 4),
        "zoom": round(min(max(math.log2(400 / span), 0), 15), 1),
        "pitch": 0,
        "bearing": 0,
    }


_LONS = [-97.5, None, 200.0, float("nan"), -80.25, float("inf"), -122.0, 10.0]
_LATS = [35.0, 30.0, 40.0, 41.0, None, 33.0, 37.5, -95.0]


@pytest.mark.parametrize(
    "frame",
    [
        pd.DataFrame({"lon": _LONS, "lat": _LATS}),
        pd.DataFrame({"lon": pd.array(_LONS, dtype="Float64"), "lat": _LATS}),
        pd.DataFrame({"lon": [-97, 181, -80, -122], "lat": [35.5, 30.0, 33.0, 37.5]}),
        pd.DataFrame({"lon": pd.array([-97, None, -80], dtype="Int64"), "lat": [35, 30, 33]}),
        pd.DataFrame({"lon": [-97.5, "x", -80.0], "lat": [35.0, 30.0, 33.0]}, dtype=object),
        pl.DataFrame({"lon": _LONS, "lat": _LATS}, strict=False),
        pl.DataFrame(
            {"lon": [-97, 300, -80], "lat": [35, 30, 33]},
            schema={"lon": pl.Int16, "lat": pl.UInt8},
        ),
        pl.DataFrame({"lon": [-97.5, -80.25], "lat": [35.0, 33.0]}).cast(pl.Decimal(10, 2)),
        pd.DataFrame({"lon": [None, 500.0], "lat": [1.0, 2.0]}),
        pa.table({"lon": [-90, 2**60 + 1, 10], "lat": [40, 2, 45]}),
        pd.DataFrame(
            {
                "lon": pd.array([-90, 2**60 + 1, None, 10], dtype="int64[pyarrow]"),
                "lat": [40.0, 2.0, 3.0, 45.0],
            }
        ),
        pa.table(
            {
                "lon": pa.array(np.array([-90, 200, 10], dtype=np.float16)),
                "lat": pa.array(np.array([40, 2, 45], dtype=np.float16)),
            }
        ),
    ],
)
def test_fit_view_state_matches_the_per_row_fit(frame):
    spec = {"layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}]}
    nw_frame = nw.from_native(frame)
    expected = _fit_by_rows(nw_frame["lon"].to_list(), nw_frame["lat"].to_list())
    assert fit_view_state(spec, frame) == expected


def _lazy_dataset(values, dims, coords, reads, attrs=None):
    """Wrap *values* in xarray's lazy indexing, recording each read's indexer in *reads*."""
    xr = pytest.importorskip("xarray")
    from xarray.backends import BackendArray
    from xarray.core import indexing

    class Recorded(BackendArray):
        def __init__(self, array):
            self.array, self.shape, self.dtype = array, array.shape, array.dtype

        def __getitem__(self, key):
            return indexing.explicit_indexing_adapter(
                key, self.shape, indexing.IndexingSupport.OUTER, self._read
            )

        def _read(self, key):
            reads.append(key)
            out = self.array
            for axis in reversed(range(len(key))):
                out = out[(slice(None),) * axis + (key[axis],)]
            return out

    variable = xr.Variable(dims, indexing.LazilyIndexedArray(Recorded(values)), attrs or {})
    return xr.Dataset({"temp": variable}, coords=coords)


def _weather(times=4, levels=3, ny=5, nx=6):
    xr = pytest.importorskip("xarray")
    values = np.arange(times * levels * ny * nx, dtype=float).reshape(times, levels, ny, nx)
    return xr.Dataset(
        {"temp": (("time", "level", "y", "x"), values, {"units": "K"})},
        coords={
            "time": pd.date_range("2020-01-01", periods=times, freq="D"),
            "level": ("level", [1000, 850, 500][:levels], {"units": "hPa"}),
            "y": np.linspace(0.0, 4.0, ny),
            "x": np.linspace(0.0, 5.0, nx),
        },
    )


def _sliders(view):
    return {s.label: s for s in view._rendered.objects[1].objects}


def _move(slider, index):
    import param

    slider.value = index
    with param.edit_constant(slider):
        slider.value_throttled = index


class TestGridSlices:
    SPEC: ClassVar[dict] = {"variable": "temp", "x": "x", "y": "y"}

    def test_a_slider_per_unplotted_dimension_names_the_current_value(self):
        pytest.importorskip("holoviews")
        view = Grid(data=_weather(), spec=dict(self.SPEC, slices={"level": 850}))
        sliders = _sliders(view)
        assert list(sliders) == ["time", "level"]
        assert list(sliders["time"].options) == [
            "2020-01-01",
            "2020-01-02",
            "2020-01-03",
            "2020-01-04",
        ]
        assert list(sliders["level"].options) == ["1000 hPa", "850 hPa", "500 hPa"]
        assert sliders["level"].value == 1
        assert view.shown_slice() == "time 2020-01-01, level 850 hPa"
        assert view.__flowdash_preview__().endswith("at time 2020-01-01, level 850 hPa")

    def test_moving_a_slider_redraws_in_place_and_is_not_an_edit(self):
        pytest.importorskip("holoviews")
        spec = dict(self.SPEC)
        view = Grid(data=_weather(), spec=spec)
        rendered, dmap, stream = view._rendered, view._dmap, view._stream
        _move(_sliders(view)["time"], 2)
        assert view._rendered is rendered and view._dmap is dmap
        assert view._stream is stream and stream.source is dmap
        assert view.spec == spec and "slices" not in view.spec
        expected = _weather().temp.isel(time=2, level=0).values
        np.testing.assert_array_equal(view._hv_obj.dimension_values(2, flat=False), expected)
        assert dmap.last is view._hv_obj
        assert view.shown_slice() == "time 2020-01-03, level 1000 hPa"

    def test_masks_are_recomputed_for_each_step(self):
        hv = pytest.importorskip("holoviews")
        view = Grid(data=_weather(), spec=dict(self.SPEC))
        plot = hv.renderer("bokeh").get_plot(view._dmap)
        (mask,) = view._masks
        (update,) = mask.js_property_callbacks["change:tags"]
        assert plot.handles["source"].js_property_callbacks["change:data"] == [update]
        still = Grid(data=_weather(times=1, levels=1), spec=dict(self.SPEC))
        plot = hv.renderer("bokeh").get_plot(still._dmap)
        assert "change:data" not in plot.handles["source"].js_property_callbacks

    def test_a_step_reads_only_its_slice(self):
        pytest.importorskip("holoviews")
        base = _weather(times=20)
        reads = []
        ds = _lazy_dataset(base.temp.values, ("time", "level", "y", "x"), base.coords, reads)
        view = Grid(data=ds, spec=dict(self.SPEC, max_cells=30))
        assert not view._error
        (first, sample) = reads
        assert first == (0, 0, slice(None), slice(None))
        # The shared range reads at most max_cells values, spread over the steps.
        counts = [_count(k, n) for k, n in zip(sample, (20, 3, 5, 6), strict=True)]
        assert counts[:2] == [8, 3] and np.prod(counts) <= 30
        reads.clear()
        _move(_sliders(view)["time"], 7)
        assert reads == [(7, 0, slice(None), slice(None))]

    def test_one_color_range_across_steps_unless_clim_is_set(self):
        pytest.importorskip("holoviews")
        view = Grid(data=_weather(), spec=dict(self.SPEC))
        values = _weather().temp.values
        clim = view._hv_obj.opts["clim"]
        # Every step is sampled, as there are fewer than RANGE_STEPS of them.
        assert clim == (values.min(), values.max())
        _move(_sliders(view)["time"], 3)
        assert view._hv_obj.opts["clim"] == clim
        view.spec = dict(self.SPEC, clim=[0, 10])
        assert view._hv_obj.opts["clim"] == (0, 10)
        _move(_sliders(view)["time"], 1)
        assert view._hv_obj.opts["clim"] == (0, 10)

    def test_cf_actual_range_is_used_without_reading(self):
        pytest.importorskip("holoviews")
        base = _weather()
        reads = []
        ds = _lazy_dataset(
            base.temp.values,
            ("time", "level", "y", "x"),
            base.coords,
            reads,
            attrs={"actual_range": [-5.0, 500.0]},
        )
        view = Grid(data=ds, spec=dict(self.SPEC))
        assert view._hv_obj.opts["clim"] == (-5.0, 500.0)
        assert len(reads) == 1

    def test_cf_valid_range_is_not_a_color_range(self):
        pytest.importorskip("holoviews")
        ds = _weather()
        ds.temp.attrs["valid_range"] = [-32767.0, 32767.0]
        view = Grid(data=ds, spec=dict(self.SPEC))
        values = ds.temp.values
        assert view._hv_obj.opts["clim"] == (values.min(), values.max())

    @pytest.mark.parametrize(
        "shape,max_cells",
        [
            ((20, 2, 10_000), 800),
            ((20, 1, 1_000_000), 250_000),
            ((8, 8, 8, 8, 8, 8, 4, 4), 1_000),
            ((30, 30, 3, 3), 5),
        ],
        ids=["skinny", "one-row", "many-sliced", "tiny-budget"],
    )
    def test_shared_range_reads_at_most_max_cells(self, shape, max_cells):
        from panel_flowdash.views.grid import shared_range

        dims = [f"d{i}" for i in range(len(shape))]
        reads = []
        values = np.broadcast_to(np.arange(shape[-1], dtype=float), shape)
        ds = _lazy_dataset(values, tuple(dims), {}, reads)
        low, _high = shared_range(ds.temp, dims[:-2], dims[-2:], max_cells)
        (key,) = reads
        assert np.prod([_count(k, n) for k, n in zip(key, shape, strict=True)]) <= max_cells
        assert low == 0

    def test_line_keeps_one_value_axis_across_steps(self):
        pytest.importorskip("holoviews")
        view = Grid(data=_weather(), spec={"variable": "temp", "x": "x", "kind": "line"})
        assert list(_sliders(view)) == ["time", "level", "y"]
        ylim = view._hv_obj.opts["ylim"]
        _move(_sliders(view)["y"], 4)
        assert view._hv_obj.opts["ylim"] == ylim
        values = _weather().temp.values
        assert ylim[0] < values.min() and ylim[1] > values.max()

    def test_position_survives_a_refresh_and_a_filter_moves_it_to_the_nearest_value(self):
        pytest.importorskip("holoviews")
        ds = _weather(times=6)
        view = Grid(data=ds, spec=dict(self.SPEC))
        _move(_sliders(view)["time"], 2)
        view.spec = dict(self.SPEC, cmap="magma")
        assert _sliders(view)["time"].value == 2
        view.data = ds.isel(time=[0, 1, 5])
        slider = _sliders(view)["time"]
        assert list(slider.options) == ["2020-01-01", "2020-01-02", "2020-01-06"]
        # 2020-01-03 is gone; 2020-01-02 is nearer than 2020-01-06.
        assert slider.value == 1
        assert view.shown_slice().startswith("time 2020-01-02")
        view.spec = dict(self.SPEC, slices={"time": "2020-01-06"})
        assert _sliders(view)["time"].value == 2

    def test_global_time_filter_limits_the_slider(self):
        pytest.importorskip("holoviews")
        GridSource = source_of(_weather(times=10), "Grid Source", type="Dataset")
        editor = FlowDash({"Test/GridSrc": GridSource}, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("Test/GridSrc", {}, name="src")
        ops.add_node(GRID_ID, {"spec": dict(self.SPEC)}, name="grid")
        ops.connect("src.data", "grid.data")
        view = editor._component_instances[ops._instance("grid")]
        _move(_sliders(view)["time"], 8)
        editor.set_filters(
            [{"column": "time", "label": "Time", "value": ["2020-01-02", "2020-01-05"]}]
        )
        slider = _sliders(view)["time"]
        assert list(slider.options) == ["2020-01-02", "2020-01-03", "2020-01-04", "2020-01-05"]
        assert slider.value == 3
        editor.dispose()

    def test_skipped_cells_are_named_in_the_view_summary_and_export(self):
        xr = pytest.importorskip("xarray")
        pytest.importorskip("holoviews")
        big = xr.Dataset(
            {"z": (("y", "x"), np.zeros((100, 100)))},
            coords={"y": np.arange(100), "x": np.arange(100)},
        )
        view = Grid(data=big, spec={"variable": "z", "x": "x", "y": "y", "max_cells": 400})
        note = "Showing every 5th row and column (400 of 10,000 cells)"
        _plot, caption = view._rendered.objects
        assert caption.object == note
        assert view.__flowdash_preview__().endswith(
            "; showing every 5th row and column (400 of 10,000 cells)"
        )
        block = view.__export__(ExportContext(format="html", node="grid"))
        assert block.caption == f"{note}."
        shown = view._hv_obj.dimension_values(2)
        assert set(shown) <= set(big.z.values.ravel())

        line = Grid(data=big.isel(y=0), spec={"variable": "z", "x": "x", "max_cells": 30})
        assert line._skipped == "Showing every 4th point (25 of 100 points)"

        full = Grid(data=big, spec={"variable": "z", "x": "x", "y": "y"})
        assert full._skipped is None
        assert isinstance(full._rendered, pn.ui.HoloViews)
        assert full.__export__(ExportContext(format="html", node="grid")).caption == ""

    def test_export_names_the_slice(self):
        pytest.importorskip("holoviews")
        view = Grid(data=_weather(), spec=dict(self.SPEC))
        _move(_sliders(view)["level"], 2)
        block = view.__export__(ExportContext(format="html", node="grid"))
        assert block.caption == "At time 2020-01-01, level 500 hPa."

    @pytest.mark.parametrize(
        "coord,labels,target,index",
        [
            ([0.0, 0.5, 3.0, 10.0], ["0", "0.5", "3", "10"], 2.9, 2),
            ([30.0, 20.0, 10.0, 0.0], ["30", "20", "10", "0"], 11.0, 2),
            ([2.0, 0.0, 3.0, 1.0], ["2", "0", "3", "1"], 2.8, 2),
            (["a", "b", "c", "d"], ["a", "b", "c", "d"], "c", 2),
            (None, ["index 0", "index 1", "index 2", "index 3"], 2, 2),
            (
                pd.date_range("2020-01-01 06:00", periods=4, freq="6h"),
                ["2020-01-01 06:00", "2020-01-01 12:00", "2020-01-01 18:00", "2020-01-02 00:00"],
                "2020-01-01T17:00",
                2,
            ),
        ],
        ids=["irregular", "descending", "unsorted", "string", "no-coordinate", "datetime"],
    )
    def test_coordinate_kinds(self, coord, labels, target, index):
        xr = pytest.importorskip("xarray")
        pytest.importorskip("holoviews")
        values = np.arange(4 * 2 * 3, dtype=float).reshape(4, 2, 3)
        coords = {"y": [0, 1], "x": [0, 1, 2]}
        if coord is not None:
            coords["step"] = coord
        ds = xr.Dataset({"temp": (("step", "y", "x"), values)}, coords=coords)
        view = Grid(data=ds, spec=dict(self.SPEC, slices={"step": target}))
        assert not view._error, view._error
        slider = _sliders(view)["step"]
        assert list(slider.options) == labels
        assert slider.value == index
        _move(slider, 3)
        np.testing.assert_array_equal(view._hv_obj.dimension_values(2, flat=False), values[3])

    def test_nearest_index_skips_missing_values_and_parses_cftime_strings(self):
        from panel_flowdash.views.grid import _nearest_index

        assert _nearest_index(pd.Index([np.nan, 10.0, 2.0, 5.0]), 2.1) == 2
        assert _nearest_index(pd.Index([np.nan, np.nan]), 2.1) is None
        xr = pytest.importorskip("xarray")
        pytest.importorskip("cftime")
        times = xr.date_range("2000-02-27", periods=3, calendar="noleap", use_cftime=True)
        index = xr.CFTimeIndex(times)
        assert _nearest_index(index, "2000-02-28 11:00") == 1
        assert _nearest_index(index, "2000-02-28T13:00:00") == 2
        assert _nearest_index(index, "not a date") is None

    @pytest.mark.parametrize("value", ["bad", float("nan"), float("inf")])
    def test_a_bad_slice_on_a_dimension_without_coordinates_starts_at_zero(self, value):
        from panel_flowdash.views.grid import _start_index

        xr = pytest.importorskip("xarray")
        da = xr.DataArray(np.zeros((4, 2, 3)), dims=("step", "y", "x"))
        assert _start_index(da, "step", value) == 0

    def test_duplicate_labels_keep_every_option(self):
        xr = pytest.importorskip("xarray")
        pytest.importorskip("holoviews")
        ds = xr.Dataset(
            {"temp": (("step", "y", "x"), np.zeros((3, 2, 3)))},
            coords={"step": ["a (3)", "a", "a"], "y": [0, 1], "x": [0, 1, 2]},
        )
        view = Grid(data=ds, spec=dict(self.SPEC))
        slider = _sliders(view)["step"]
        assert sorted(slider.options.values()) == [0, 1, 2]

    def test_cftime_coordinates(self):
        xr = pytest.importorskip("xarray")
        pytest.importorskip("cftime")
        pytest.importorskip("holoviews")
        times = xr.date_range("2000-02-27", periods=3, calendar="noleap", use_cftime=True)
        ds = xr.Dataset(
            {"temp": (("time", "y", "x"), np.arange(18.0).reshape(3, 2, 3))},
            coords={"time": times, "y": [0, 1], "x": [0, 1, 2]},
        )
        view = Grid(data=ds, spec=dict(self.SPEC, slices={"time": "2000-02-28"}))
        assert not view._error, view._error
        slider = _sliders(view)["time"]
        # A no-leap calendar has no 29 February.
        assert list(slider.options) == ["2000-02-27", "2000-02-28", "2000-03-01"]
        assert slider.value == 1
        _move(slider, 2)
        assert view.shown_slice() == "time 2000-03-01"

    def test_single_valued_dimensions_are_named_without_a_slider(self):
        pytest.importorskip("holoviews")
        view = Grid(data=_weather(times=1), spec=dict(self.SPEC))
        _plot, sliders, caption = view._rendered.objects
        assert [s.label for s in sliders.objects] == ["level"]
        assert caption.object == "time 2020-01-01"
        only = Grid(data=_weather(times=1, levels=1), spec=dict(self.SPEC))
        _plot, caption = only._rendered.objects
        assert caption.object == "time 2020-01-01, level 1000 hPa"
        assert only.__export__(ExportContext(format="html", node="g")).caption == (
            "At time 2020-01-01, level 1000 hPa."
        )


def _count(key, n):
    if isinstance(key, slice):
        return len(range(n)[key])
    if isinstance(key, (int, np.integer)):
        return 1
    return len(key)
