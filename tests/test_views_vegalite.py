"""Tests for Queryable push-down, Views/VegaLite, chart design hooks, KPI & Markdown over Queryables."""

from __future__ import annotations

import json
import math
import typing as t
from collections.abc import Sequence
from decimal import Decimal

import duckdb
import narwhals as nw
import numpy as np
import pandas as pd
import panel as pn
import polars as pl
import pyarrow as pa
import pytest

import panel_flowdash as fd
from panel_flowdash import (
    FlowDash,
    NarwhalsQueryable,
    Predicate,
    Queryable,
    Selection,
    VegaLite,
    as_queryable,
    chart_notes,
    check_vegalite,
    derived_title,
    drawn_chart,
    optional_extension_views,
    queryable_aggregate,
    queryable_frame,
    register_chart_design_hook,
    register_optional_view,
    responsive_spec,
    themed_spec,
    vega_lite_default,
)
from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.export.build import ExportContext, _inline_frames, table_block
from panel_flowdash.export.document import Chart
from panel_flowdash.text_components import Markdown, check_text, fill_template
from panel_flowdash.views.chart_design import (
    OTHER,
    TOP_CATEGORIES,
    bars_drawn,
    is_month_number,
    is_year,
    unregister_chart_design_hook,
)
from panel_flowdash.views.vegalite import (
    VEGALITE_ID,
    is_compound_vegalite,
    selection_warnings,
    vegalite_fields,
)
from panel_flowdash.widgets import KPI
from tests._helpers.view_sources import source_of
from tests._helpers.views import SpyQueryable


class MinimalQueryable:
    """Minimal 4-method Queryable with no select() and no columns kwarg on to_frame()."""

    def __init__(self, frame: pd.DataFrame) -> None:
        self._inner = NarwhalsQueryable(frame)

    def schema(self):
        return self._inner.schema()

    def distinct_values(self, col: str, limit: int = 200) -> list[t.Any]:
        return self._inner.distinct_values(col, limit=limit)

    def apply_filters(self, predicates: Sequence[Predicate]):
        q, unapplied = self._inner.apply_filters(predicates)
        return MinimalQueryable(q.to_frame().to_pandas()), unapplied

    def to_frame(self, *, limit: int | None = None) -> nw.DataFrame[t.Any]:
        return self._inner.to_frame(limit=limit)


def _sample_pandas() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "state": ["TX", "TX", "CA", "CA", "NY"],
            "year": [2020, 2021, 2020, 2021, 2021],
            "capacity": [100.0, 150.0, 80.0, 120.0, 50.0],
            "unused_a": ["a", "b", "c", "d", "e"],
            "unused_b": [1, 2, 3, 4, 5],
        }
    )


class TestQueryablePushdown:
    def test_narwhals_select_and_to_frame_across_backends(self):
        pdf = _sample_pandas()
        pl_df = pl.from_pandas(pdf)
        pl_lf = pl_df.lazy()
        pa_tbl = pa.Table.from_pandas(pdf)
        con = duckdb.connect(":memory:")
        con.register("src", pdf)
        duck_rel = con.sql("SELECT * FROM src")

        for native in (pdf, pl_df, pl_lf, pa_tbl, duck_rel):
            q = as_queryable(native)
            assert isinstance(q, NarwhalsQueryable)
            projected = q.select(["state", "capacity"])
            assert list(projected.schema()) == ["state", "capacity"]
            out = q.to_frame(columns=["state", "capacity"], limit=3)
            assert isinstance(out, nw.DataFrame)
            assert list(out.columns) == ["state", "capacity"]
            assert len(out) == 3

    def test_queryable_frame_pushes_select_and_limit_or_falls_back(self):
        spy = SpyQueryable(nw.from_native(_sample_pandas()))
        df = queryable_frame(spy, columns=["state", "capacity"], limit=2)
        assert list(df.columns) == ["state", "capacity"]
        assert len(df) == 2
        assert ("select", ("state", "capacity")) in spy.log
        assert ("to_frame", 2) in spy.log

        minimal = MinimalQueryable(_sample_pandas())
        assert isinstance(minimal, Queryable)
        df2 = queryable_frame(minimal, columns=["state", "capacity"], limit=2)
        assert list(df2.columns) == ["state", "capacity"]
        assert len(df2) == 2

    def test_queryable_aggregate_across_backends(self):
        pdf = _sample_pandas()
        pl_lf = pl.from_pandas(pdf).lazy()
        con = duckdb.connect(":memory:")
        con.register("src", pdf)
        duck_rel = con.sql("SELECT * FROM src")

        for native in (pdf, pl_lf, duck_rel):
            q = as_queryable(native)
            assert queryable_aggregate(q, "capacity", "first") == 100.0
            assert queryable_aggregate(q, "capacity", "last") == 50.0
            assert queryable_aggregate(q, "capacity", "sum") == 500.0
            assert queryable_aggregate(q, "capacity", "mean") == 100.0
            assert queryable_aggregate(q, "capacity", "min") == 50.0
            assert queryable_aggregate(q, "capacity", "max") == 150.0
            assert queryable_aggregate(q, "capacity", "count") == 5
            assert queryable_aggregate(q, "state", "nunique") == 3

    def test_queryable_aggregate_first_pushes_limit_one(self):
        spy = SpyQueryable(nw.from_native(_sample_pandas()))
        val = queryable_aggregate(spy, "capacity", "first")
        assert val == 100.0
        assert ("select", ("capacity",)) in spy.log
        assert ("to_frame", 1) in spy.log

    def test_xarray_queryable_projection(self):
        xr = pytest.importorskip("xarray")
        ds = xr.Dataset(
            {
                "temp": (["x", "y"], [[1.0, 2.0], [3.0, 4.0]]),
                "rain": (["x", "y"], [[0.1, 0.2], [0.3, 0.4]]),
            },
            coords={"x": [0, 1], "y": [10, 20]},
        )
        q = as_queryable(ds)
        projected = q.select(["x", "y", "temp"])
        assert "temp" in projected.to_dataset().data_vars
        assert "rain" not in projected.to_dataset().data_vars
        df = queryable_frame(q, columns=["x", "temp"], limit=2)
        assert list(df.columns) == ["x", "temp"]
        assert len(df) == 2


class TestVegaLiteValidationAndDesign:
    def test_check_vegalite_accepts_valid_and_normalizes_comma_format(self):
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"field": "capacity", "type": "quantitative", "axis": {"format": ","}},
            },
        }
        checked = check_vegalite(spec, ["state", "capacity"])
        assert checked["encoding"]["y"]["axis"]["format"] == ",~r"
        assert vegalite_fields(checked) == {"state", "capacity"}

    def test_check_vegalite_rejects_urls_inline_data_and_unknown_columns(self):
        with pytest.raises(ValueError, match="remove `data`"):
            check_vegalite({"mark": "bar", "data": {"values": [{"x": 1}]}}, ["x"])
        with pytest.raises(ValueError, match="URLs"):
            check_vegalite({"mark": "bar", "encoding": {"href": {"value": "https://x"}}}, ["x"])
        with pytest.raises(ValueError, match="does not have"):
            check_vegalite(
                {"mark": "bar", "encoding": {"x": {"field": "missing", "type": "nominal"}}},
                ["state"],
            )

    def test_selection_warnings_and_compound(self):
        spec = {
            "mark": "bar",
            "params": [{"name": "p", "select": {"type": "point"}}],
            "encoding": {"x": {"field": "state", "type": "nominal"}},
        }
        warns = selection_warnings(spec)
        assert any("position" in w for w in warns)
        assert is_compound_vegalite({"hconcat": [{"mark": "bar"}]}) is True
        assert responsive_spec({"mark": "bar"})["width"] == "container"
        assert "width" not in responsive_spec({"hconcat": [{"mark": "bar"}]})
        themed = themed_spec({"mark": "bar"}, "viridis")
        assert themed["config"]["background"] == "transparent"
        assert themed["config"]["range"]["category"] == {"scheme": "viridis"}

    def test_vega_lite_default_from_queryable_schema(self):
        q = as_queryable(_sample_pandas())
        spec = vega_lite_default(q.schema())
        assert spec is not None
        assert spec["mark"] == "line"
        assert spec["encoding"]["x"]["field"] == "year"
        assert spec["title"] == "Capacity by year"

    def test_chart_design_drawn_on_polars_and_pandas(self):
        pl_df = pl.DataFrame(
            {
                "category": [f"C{i}" for i in range(25)],
                "amount": [float(i + 1) * 100 for i in range(25)],
                "year": [2020 + (i % 5) for i in range(25)],
                "month": [(i % 12) + 1 for i in range(25)],
            }
        )
        bar_spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "category", "type": "nominal"},
                "y": {"field": "amount", "type": "quantitative"},
            },
        }
        assert derived_title(bar_spec) == "Amount by category"
        assert bars_drawn(bar_spec, pl_df) == TOP_CATEGORIES
        d_spec, d_df = drawn_chart(bar_spec, nw.from_native(pl_df))
        assert d_spec["mark"]["tooltip"] is True
        assert d_spec["config"]["numberFormat"] == ",.2~f"
        assert OTHER in d_df["category"].to_list()
        assert len(d_df) == TOP_CATEGORIES
        notes = chart_notes(bar_spec, pl_df)
        assert any(OTHER in n for n in notes)

        # Year on line chart -> temporal year axis (no 2,020 comma)
        line_spec = {
            "mark": "line",
            "encoding": {
                "x": {"field": "year", "type": "quantitative"},
                "y": {"field": "amount", "type": "quantitative"},
            },
        }
        l_spec, _ = drawn_chart(line_spec, nw.from_native(pl_df))
        assert l_spec["encoding"]["x"]["type"] == "temporal"
        assert l_spec["encoding"]["x"]["timeUnit"] == "year"

        # Month numbers 1..12 -> ordinal with Jan..Dec labelExpr
        m_spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "month", "type": "quantitative"},
                "y": {"field": "amount", "type": "quantitative"},
            },
        }
        m_drawn, _ = drawn_chart(m_spec, nw.from_native(pl_df))
        assert m_drawn["encoding"]["x"]["type"] == "ordinal"
        assert "Jan" in m_drawn["encoding"]["x"]["axis"]["labelExpr"]

    def test_custom_chart_design_hook(self):
        def add_subtitle(spec, frame):
            spec["description"] = f"{len(frame)} rows"
            return spec, frame

        register_chart_design_hook(add_subtitle)
        try:
            spec, _ = drawn_chart(
                {"mark": "point", "encoding": {"x": {"field": "year", "type": "quantitative"}}},
                nw.from_native(_sample_pandas()),
            )
            assert spec["description"] == "5 rows"
        finally:
            unregister_chart_design_hook(add_subtitle)


def _render_marks(spec):
    vl = pytest.importorskip("vl_convert")
    chart = {**spec, "width": 300, "height": 200}
    scene = vl.vegalite_to_scenegraph(chart)
    groups = scene["scenegraph"]["items"][0]["items"]
    return [group["items"] for group in groups if group["role"] == "mark"]


def _chart_spec(view):
    # vl-convert takes records, whereas the browser gets the named data source.
    data = view._pane.get_root().data_sources["data"].data
    return {**view._pane.object, "data": {"values": pd.DataFrame(data).to_dict("records")}}


def _render_linked_marks(view):
    datasets = {
        "__flowdash_brushes": pd.DataFrame(view._pane.brushes).to_dict("records"),
        "__flowdash_filters": pd.DataFrame(view._pane.filters).to_dict("records"),
    }
    return _render_marks({**_chart_spec(view), "datasets": datasets})


class TestVegaLiteView:
    def test_chart_sources_preserve_column_values_without_inline_records(self):
        data = pd.DataFrame(
            {
                "time": pd.to_datetime(["2024-01-02 12:34:56.789123", None, None]),
                "amount": [Decimal("1.25"), Decimal("2"), None],
                "kind": pd.Categorical(["low", None, "high"]),
                "v": [1.5, np.inf, np.nan],
            }
        )
        spec = {
            "mark": "point",
            "encoding": {
                "x": {"field": "time", "type": "temporal"},
                "y": {"field": "amount", "type": "quantitative"},
                "color": {"field": "kind", "type": "nominal"},
                "size": {"field": "v", "type": "quantitative"},
            },
        }
        view = VegaLite(data=data, spec=spec)
        assert view._pane.object["data"] == {"name": "data"}
        columns = view._pane.get_root().data_sources["data"].data
        assert list(columns["time"]) == ["2024-01-02T12:34:56.789", None, None]
        assert list(columns["amount"]) == [1.25, 2, None]
        assert list(columns["kind"]) == ["low", None, "high"]
        assert list(columns["v"]) == [1.5, None, None]

    def test_renders_across_backends_and_pushes_projection_and_limit(self):
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"field": "capacity", "aggregate": "sum", "type": "quantitative"},
            },
        }
        pdf = _sample_pandas()
        pl_lf = pl.from_pandas(pdf).lazy()
        con = duckdb.connect(":memory:")
        con.register("src", pdf)
        duck_rel = con.sql("SELECT * FROM src")

        for native in (pdf, pl_lf, duck_rel):
            view = VegaLite(data=native, spec=spec)
            assert view._error == ""
            assert isinstance(view._rendered, pn.pane.Vega)
            data = view._pane.get_root().data_sources["data"].data
            assert list(zip(data["state"], data["__total"], strict=True)) == [
                ("CA", 200),
                ("NY", 50),
                ("TX", 250),
            ]

        spy = SpyQueryable(nw.from_native(pdf))
        view = VegaLite(data=spy, spec=spec, row_limit=3)
        assert ("select", ("state", "capacity")) in spy.log
        assert ("to_frame", 4) in spy.log
        assert len(view._pane.get_root().data_sources["data"].data["state"]) == 3

    def test_shared_upstream_queryable_global_filters_opt_out_and_unapplied_hint(self):
        pdf = _sample_pandas()
        spy = SpyQueryable(nw.from_native(pdf), reject_columns={"year"})

        SpySource = source_of(spy, "Spy Source")

        editor = FlowDash({"Test/SpySource": SpySource}, notifications=False)
        ops = DashboardOps(editor)
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"field": "capacity", "aggregate": "sum", "type": "quantitative"},
            },
        }
        ops.add_node("Test/SpySource", {}, name="src")
        ops.add_node(VEGALITE_ID, {"spec": spec}, name="filtered_chart")
        ops.add_node(VEGALITE_ID, {"spec": spec}, name="opted_out_chart")
        ops.connect("src.data", "filtered_chart.data")
        ops.connect("src.data", "opted_out_chart.data")

        f_iid = ops._instance("filtered_chart")
        o_iid = ops._instance("opted_out_chart")
        f_view = editor._component_instances[f_iid]
        o_view = editor._component_instances[o_iid]

        editor.set_filters(
            [
                {"column": "state", "label": "State", "value": ["TX"]},
                {"column": "year", "label": "Year", "value": [2020, 2021]},
            ]
        )
        editor.exclude_from_filter("state", o_iid)

        # Filtered chart sees only TX rows; opted-out chart still sees all 5 rows; upstream unchanged.
        assert list(f_view._pane.get_root().data_sources["data"].data["state"]) == ["TX", "TX"]
        assert len(o_view._pane.get_root().data_sources["data"].data["state"]) == 5
        assert len(spy.to_frame()) == 5

        # UnappliedFilter on `year` surfaces in tile notes!
        _, f_hint, f_detail = editor._global_filters.notes(f_iid)
        assert "Year" in f_hint
        assert "rejected by backend" in f_detail

        _, o_hint, o_detail = editor._global_filters.notes(o_iid)
        assert "State" in o_hint
        assert "opts out" in o_detail
        editor.dispose()

    def test_discovering_columns_with_an_unset_filter_fetches_the_chart_once(self):
        spy = SpyQueryable(nw.from_native(_sample_pandas()))
        editor = FlowDash({"Test/Source": source_of(spy, "Source")}, notifications=False)
        try:
            ops = DashboardOps(editor)
            ops.add_node("Test/Source", {}, name="src")
            spec = {"mark": "point", "encoding": {"x": {"field": "state", "type": "nominal"}}}
            ops.add_node(VEGALITE_ID, {"spec": spec}, name="chart")
            editor.set_filters([{"column": "state"}])
            ops.connect("src.data", "chart.data")
            chart = editor.node_component(ops._instance("chart"))
            assert len(chart._last_frame) == 5
            assert [op for op, _ in spy.log].count("to_frame") == 1
            assert fd.request_filters(chart)
            assert [op for op, _ in spy.log].count("to_frame") == 2
            editor.set_filter_value("state", ["TX"])
            assert len(chart._last_frame) == 2
        finally:
            editor.dispose()

    @pytest.mark.parametrize("rejected", [False, True])
    def test_schema_change_with_active_filters_fetches_the_chart_once(self, rejected):
        editor = FlowDash(
            {"Test/Source": source_of(_sample_pandas(), "Source")}, notifications=False
        )
        try:
            ops = DashboardOps(editor)
            ops.add_node("Test/Source", {}, name="src")
            spec = {"mark": "point", "encoding": {"x": {"field": "state", "type": "nominal"}}}
            ops.add_node(VEGALITE_ID, {"spec": spec}, name="chart")
            ops.connect("src.data", "chart.data")
            iid = ops._instance("chart")
            chart = editor.node_component(iid)
            editor.set_filters([{"column": "state", "value": ["TX"]}])

            spy = SpyQueryable(
                nw.from_native(_sample_pandas().assign(extra=1)),
                reject_columns={"state"} if rejected else None,
            )
            chart.data = spy
            editor._global_filters.inputs_changed(iid, ["data"])
            assert "extra" in editor._global_filters.columns(iid)
            assert len(chart._last_frame) == (5 if rejected else 2)
            assert ("rejected by backend" in editor._global_filters.notes(iid)[2]) == rejected
            assert [op for op, _ in spy.log].count("to_frame") == 1

            spy.log.clear()
            now_rejected = not rejected
            spy._reject = {"state"} if now_rejected else set()
            assert fd.request_filters(chart)
            assert [op for op, _ in spy.log].count("to_frame") == 1
            assert len(chart._last_frame) == (5 if now_rejected else 2)
            assert ("rejected by backend" in editor._global_filters.notes(iid)[2]) == now_rejected
        finally:
            editor.dispose()

    def test_filter_handover_detects_in_place_changes(self):
        spec = {"mark": "point", "encoding": {"x": {"field": "state", "type": "nominal"}}}
        chart = VegaLite(data=_sample_pandas(), spec=spec)
        filters = {"state": Predicate("state", "eq", "TX")}
        chart._global_filters.update(filters)
        chart.__flowdash_apply_filters__(filters)
        assert chart._last_frame["state"].to_list() == ["TX", "TX"]

    def test_updating_shapes_preserves_rows_for_new_models(self):
        spec = {"mark": "point", "encoding": {"x": {"field": "state", "type": "nominal"}}}
        rows = _sample_pandas()
        pane = VegaLite(data=rows, spec=spec)._pane
        model = pane.get_root()
        shapes = {"unit": [0], "mask": [rows.state.eq("TX").tolist()], "filterMask": [None]}
        pane.update_dataset("__flowdash_shapes", shapes)
        assert model.data_sources["__flowdash_shapes"].data == shapes
        assert list(pane.get_root().data_sources["data"].data["state"]) == rows.state.tolist()

    def test_dashboard_chart_fetches_only_encoded_columns(self):
        spy = SpyQueryable(nw.from_native(_sample_pandas()))
        editor = FlowDash({}, notifications=False)
        with fd.using_dashboard(editor):
            chart = VegaLite(
                data=spy,
                spec={
                    "mark": "point",
                    "encoding": {
                        "x": {"field": "state", "type": "nominal"},
                        "y": {"field": "capacity", "type": "quantitative"},
                    },
                },
            )
        assert ("select", ("state", "capacity")) in spy.log
        assert set(chart._pane.get_root().data_sources["data"].data) == {"state", "capacity"}
        editor.dispose()

    def test_linked_brush_fetches_only_the_missing_field_once(self):
        spy = SpyQueryable(nw.from_native(_sample_pandas()))
        spec = {"mark": "point", "encoding": {"x": {"field": "state", "type": "nominal"}}}
        view = VegaLite(data=spy, spec=spec)
        spy.log.clear()
        for year in (2020, 2021):
            brush = Selection((Predicate("year", "eq", year),))
            assert not view.__flowdash_apply_selections__([brush])
            assert view._pane.brushes["values"] == [[[year]]]
            assert set(view._pane.get_root().data_sources["data"].data) == {"state", "year"}
            view.__flowdash_apply_selections__([])
        assert spy.log == [("select", ("state", "year")), ("to_frame", view.row_limit + 1)]

    @pytest.mark.parametrize("filtered", [False, True])
    def test_resident_brush_only_changes_the_predicate_dataset(self, filtered):
        spy = SpyQueryable(nw.from_native(_sample_pandas()))
        spec = {"mark": "point", "encoding": {"x": {"field": "state", "type": "nominal"}}}
        view = VegaLite(data=spy, spec=spec, filter_selections=filtered)
        pane = view._pane
        model = pane.get_root()
        rows = model.data_sources["data"].data
        spy.log.clear()
        peer = Selection((Predicate("state", "in", ["TX"]),), source="map")
        view.__flowdash_apply_selections__([peer])
        assert spy.log == []
        assert view._pane is pane
        assert model.data_sources["data"].data is rows
        dataset = "__flowdash_filters" if filtered else "__flowdash_brushes"
        assert model.data_sources[dataset].data["values"] == [[["TX"]]]
        assert "vlSelectionTest" in pane.object["encoding"]["opacity"]["condition"]["test"]

    @pytest.mark.parametrize(
        ("values", "width"),
        [
            ([0, 255], 1),
            ([-128, 127], 1),
            ([-1, 255], 2),
            ([0, 65535], 2),
            ([-32768, 32767], 2),
            ([-32769, 65536], 4),
            ([1, 2**40], 8),
            ([1.5, 2.5], 8),
        ],
    )
    def test_chart_integer_buffers_follow_the_range_of_each_dataset(self, values, width):
        spec = {"mark": "point", "encoding": {"x": {"field": "x", "type": "quantitative"}}}
        view = VegaLite(data=pd.DataFrame({"x": values}), spec=spec)
        source = view._pane.get_root().data_sources["data"]
        assert source.data["x"].tolist() == values
        assert source.data["x"].itemsize <= width
        assert view._pane.object["data"] == {"name": "data"}

        for new, size in [([1, 70000], 4), ([-10, 0], 1)]:
            view._update_data(nw.from_native(pd.DataFrame({"x": new})))
            assert source.data["x"].tolist() == new
            assert source.data["x"].itemsize <= size

    def test_standalone_view_highlights_its_own_sourceless_brush(self):
        spec = {
            "mark": "point",
            "encoding": {"x": {"field": "capacity", "type": "quantitative"}},
            "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
        }
        view = VegaLite(data=_sample_pandas(), spec=spec, filter_selections=True)
        view._pane.selection.brush = {"capacity": [80, 120]}
        view.__flowdash_apply_selections__([view.selection])
        assert view._pane.brushes["values"] == [[[80, 120]]]
        assert not view._pane.filters["active"][0]

    def test_temporal_brush_matches_vega_epoch_milliseconds(self):
        dates = pd.date_range("2026-02-01", periods=3)
        spec = {"mark": "point", "encoding": {"x": {"field": "date", "type": "temporal"}}}
        view = VegaLite(data=pd.DataFrame({"date": dates}), spec=spec)
        view.__flowdash_apply_selections__([Selection((Predicate("date", "range", dates[1:]),))])
        assert view._pane.brushes["values"] == [[[d.timestamp() * 1000 for d in dates[1:]]]]

    def test_rebuilt_pane_starts_with_the_previous_brush(self):
        spec = {
            "mark": "point",
            "encoding": {"x": {"field": "capacity", "type": "quantitative"}},
            "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
        }
        view = VegaLite(data=_sample_pandas(), spec=spec)
        view._pane.selection.brush = {"capacity": [80, 120]}
        view.spec = {**spec, "title": "Capacity"}
        view.data = _sample_pandas().head(4)
        assert view._pane.object["params"][0]["value"] == {"x": [80, 120]}
        assert view.selection.predicates == (Predicate("capacity", "range", (80, 120)),)
        assert "value" not in spec["params"][0]

    @pytest.mark.parametrize(
        "projection", [{"fields": ["state", "year"]}, {"encodings": ["x", "y"]}]
    )
    def test_rebuilt_pane_restores_complete_point_tuples(self, projection):
        spec = {
            "mark": "point",
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"field": "year", "type": "ordinal"},
            },
            "params": [{"name": "pick", "select": {"type": "point", **projection}}],
        }
        view = VegaLite(data=_sample_pandas(), spec=spec)
        view._pane.selection.pick = [
            {"state": "TX"},
            {"year": 2020},
            {"state": "CA"},
            {"year": 2021},
        ]
        view.spec = {**spec, "title": "Year"}
        assert view._pane.object["params"][0]["value"] == [
            {"state": "TX", "year": 2020},
            {"state": "CA", "year": 2021},
        ]
        view._pane.selection.pick = [{"state": "CA"}]
        view.spec = spec
        assert "value" not in view._pane.object["params"][0]
        assert view.selection.empty

    @pytest.mark.parametrize(
        ("x", "y"),
        [
            (
                {"field": "speed", "bin": {"maxbins": 3}, "type": "quantitative"},
                {"aggregate": "count"},
            ),
            (
                {"field": "speed", "bin": {"step": 1}, "type": "quantitative"},
                {"aggregate": "count"},
            ),
            (
                {"field": "speed", "bin": {"step": 0.1}, "type": "quantitative"},
                {"aggregate": "count"},
            ),
            (
                {"field": "offset", "bin": {"step": 0.1}, "type": "quantitative"},
                {"aggregate": "count"},
            ),
            (
                {"field": "speed", "bin": {"step": 0.2}, "type": "quantitative"},
                {"aggregate": "count"},
            ),
            (
                {"field": "speed", "bin": {"step": 2.5, "anchor": 0.3}, "type": "quantitative"},
                {"aggregate": "count"},
            ),
            ({"field": "kind", "type": "nominal", "sort": "-y"}, {"aggregate": "count"}),
            (
                {
                    "field": "kind",
                    "type": "nominal",
                    "sort": {"op": "sum", "field": "amount", "order": "descending"},
                },
                {"aggregate": "sum", "field": "amount"},
            ),
        ],
        ids=[
            "histogram",
            "fixed-step",
            "tenths",
            "offset",
            "fifths",
            "anchored",
            "sorted-count",
            "sum",
        ],
    )
    @pytest.mark.parametrize("brushed", [False, True])
    @pytest.mark.parametrize("backend", ["pandas", "duckdb"])
    def test_pushed_bars_match_vega_lite(self, x, y, brushed, backend):
        """Both layers should match Vega-Lite's bin edges, counts, sorting and scale."""
        if "bin" in x:
            data = pd.DataFrame(
                {
                    "speed": [i / 10 for i in range(31)] + [0.1],
                    "offset": [i / 10 for i in range(17, 48)] + [1.8],
                    "keep": [True] * 31 + [False],
                }
            )
        else:
            data = pd.DataFrame(
                {
                    "kind": list("CCCBBA"),
                    "amount": [1, 3, 4, 2, 1, 1],
                    "keep": [True, True, True, True, False, True],
                }
            )
        spec = {"mark": "bar", "encoding": {"x": x, "y": {**y, "title": "Vessels"}}}
        view = VegaLite(data=duckdb.from_df(data) if backend == "duckdb" else data, spec=spec)
        if brushed:
            view.__flowdash_apply_selections__([Selection((Predicate("keep", "eq", True),))])
        rendered = _chart_spec(view)
        for layer in rendered["layer"]:
            assert layer["encoding"]["y"]["type"] == "quantitative"

        def bars(chart):
            return [
                sorted(
                    (bar["x"], bar["y"], bar["y2"], bar["description"].split("Vessels: ")[-1])
                    for bar in layer
                )
                for layer in _render_marks(chart)
            ]

        # Keep the tallest bar intact so the reference charts share the same scale.
        total, selected = bars(rendered)
        for actual, rows in ((total, data), (selected, data[data.keep] if brushed else data)):
            (expected,) = bars({**spec, "data": {"values": rows.to_dict("records")}})
            for bar, reference in zip(actual, expected, strict=True):
                assert bar == pytest.approx(reference, abs=1e-10)
                assert bar[2] == 200

    @pytest.mark.parametrize(
        ("axis", "sort", "measure", "time_unit"),
        [
            ("x", "-y", {"aggregate": "count"}, None),
            ("x", {"op": "count", "order": "descending"}, {"aggregate": "count"}, None),
            ("y", "x", {"aggregate": "sum", "field": "amount"}, None),
            ("y", "-x", {"aggregate": "sum", "field": "amount"}, None),
            ("y", {"encoding": "x", "order": "descending"}, {"aggregate": "count"}, None),
            ("x", {"op": "sum", "field": "amount"}, {"aggregate": "count"}, None),
            ("x", "-y", {"aggregate": "count"}, "month"),
            ("x", "-y", {"aggregate": "count"}, {"unit": "month"}),
        ],
    )
    @pytest.mark.parametrize("brushed", [False, True])
    def test_client_bar_order_matches_unbrushed_vega_lite(
        self, axis, sort, measure, time_unit, brushed
    ):
        """Both layers should rank whole groups by their totals before and after brushing."""
        if time_unit:
            # February has more rows, but January has the busiest day.
            data = pd.DataFrame(
                {
                    "date": [
                        "2024-03-10",
                        "2024-02-10",
                        "2024-02-11",
                        "2024-02-12",
                        "2024-01-10",
                        "2024-01-10",
                    ],
                    "keep": [True, True, False, False, True, True],
                }
            )
            group = {"field": "date", "type": "ordinal", "timeUnit": time_unit, "title": "Month"}
        else:
            data = pd.DataFrame(
                {
                    "kind": list("BBBBCCCDDA"),
                    "amount": [4, 4, 4, 1, 3, 3, 3, 2, 2, 1],
                    "keep": [False, False, False, True, True, True, True, False, True, True],
                }
            )
            group = {"field": "kind", "type": "nominal"}
        spec = {
            "mark": "bar",
            "encoding": {
                axis: {**group, "sort": sort},
                "y" if axis == "x" else "x": {**measure, "type": "quantitative"},
            },
        }
        if not time_unit:
            spec["encoding"]["tooltip"] = [group]  # Keep the aggregation in the browser.
        if sort == "-x":
            # The chart's own filter changes the order before the linked brush applies.
            spec["transform"] = [{"filter": "datum.amount < 4"}]
        view = VegaLite(data=data, spec=spec)
        (plain,) = _render_marks({**spec, "data": {"values": data.to_dict("records")}})

        def ordered_values(marks):
            bars = sorted(marks, key=lambda bar: bar[axis])
            if time_unit:
                # vl_convert labels every ordinal month as "undefined".
                return [int(bar["description"].split("Count of Records: ")[1]) for bar in bars]
            return [bar["description"].split("kind: ")[1].split(";")[0] for bar in bars]

        if brushed:
            view.__flowdash_apply_selections__([Selection((Predicate("keep", "eq", True),))])
        assert view._pane.brushes["active"] == [brushed]
        background, foreground = _render_linked_marks(view)
        if time_unit:
            assert ordered_values(background) == ordered_values(plain) == [3, 2, 1]
            assert ordered_values(foreground) == ([1, 2, 1] if brushed else [3, 2, 1])
        else:
            assert (
                ordered_values(background) == ordered_values(foreground) == ordered_values(plain)
            )
        if brushed:
            size = "height" if axis == "x" else "width"
            assert sum(bar[size] for bar in foreground) < sum(bar[size] for bar in background)

            # A lasso mask indexes the original rows, even when the chart filters them.
            datasets = {
                "__flowdash_filters": [{"unit": 0, "active": False}],
                "__flowdash_brushes": [{"unit": 0, "active": False}],
                "__flowdash_shapes": [{"unit": 0, "mask": data.keep.tolist()}],
            }
            _, masked = _render_marks({**_chart_spec(view), "datasets": datasets})
            assert ordered_values(masked) == ordered_values(foreground)
            assert [bar[size] for bar in masked] == [bar[size] for bar in foreground]

    def test_client_bars_rank_by_peer_filtered_totals(self):
        """The peer filter reverses the order of the bars, but the chart's own brush must not."""
        data = pd.DataFrame({"kind": list("AAABB"), "value": [1, 2, 3, 1, 1]})
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "kind", "type": "nominal", "sort": "-y"},
                "y": {"aggregate": "count", "type": "quantitative"},
                "tooltip": [{"field": "kind", "type": "nominal"}],
            },
        }
        view = VegaLite(data=data, spec=spec, filter_selections=True)
        peer = Selection((Predicate("value", "eq", 1),), source="map")
        own = Selection((Predicate("kind", "eq", "A"),), source=view.node_id())
        view.__flowdash_apply_selections__([peer, own])
        background, foreground = _render_linked_marks(view)
        left, right = sorted(background, key=lambda bar: bar["x"])
        assert left["height"] == 2 * right["height"]
        assert [bar["x"] for bar in foreground] == [right["x"]]

    @pytest.mark.parametrize("binning", [True, {}])
    def test_sorted_client_bins_report_highlight_fallback(self, binning):
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "year", "type": "ordinal", "bin": binning, "sort": "-y"},
                "y": {"field": "capacity", "aggregate": "mean", "type": "quantitative"},
            },
        }
        view = VegaLite(data=_sample_pandas(), spec=spec)
        assert "bin" in view.highlight_fallback
        assert "layer" not in view._pane.object

    @pytest.mark.parametrize("derived", ["kind", "amount"])
    def test_sorted_bars_with_derived_fields_report_highlight_fallback(self, derived):
        spec = {
            "mark": "bar",
            "transform": [{"calculate": "datum.capacity", "as": derived}],
            "encoding": {
                "x": {"field": "kind", "type": "nominal", "sort": "-y"},
                "y": {"field": "amount", "type": "quantitative", "aggregate": "sum"},
            },
        }
        data = _sample_pandas().assign(kind="A", amount=1).drop(columns=derived)
        view = VegaLite(data=data, spec=spec)
        assert "sort" in view.highlight_fallback
        assert "layer" not in view._pane.object

    @pytest.mark.parametrize(
        ("mark", "opacity"),
        [
            ("bar", {"value": 0.6}),
            ("bar", {"field": "year", "type": "ordinal"}),
            ("bar", {"condition": {"param": "pick", "value": 1}, "value": 0.2}),
            ("point", None),
            ("point", {"condition": {"test": "datum.capacity > 100", "value": 0.9}}),
        ],
    )
    def test_unbrushed_opacity_matches_vega_lite(self, mark, opacity):
        data = _sample_pandas()
        spec = {
            "mark": {"type": mark, "opacity": 0.6},
            "params": [{"name": "pick", "select": {"type": "point", "fields": ["state"]}}],
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"aggregate": "count", "stack": None}
                if mark == "bar"
                else {"field": "capacity", "type": "quantitative"},
            },
        }
        if opacity:
            spec["encoding"]["opacity"] = opacity
        view = VegaLite(data=data, spec=spec)
        *background, foreground = _render_linked_marks(view)
        (expected,) = _render_marks({**spec, "data": {"values": data.to_dict("records")}})
        assert all(m["opacity"] == 0 for layer in background for m in layer)
        assert sorted((m["y"], m["opacity"]) for m in foreground) == sorted(
            (m["y"], m["opacity"]) for m in expected
        )

    def test_aggregate_highlights_overlay_selected_rows_on_totals(self):
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"aggregate": "count", "type": "quantitative"},
            },
        }
        view = VegaLite(data=duckdb.from_df(_sample_pandas()), spec=spec)
        view.__flowdash_apply_selections__([Selection((Predicate("year", "eq", 2020),))])
        assert view._last_queryable.is_lazy
        assert view._last_frame["__total"].to_list() == [2, 1, 2]
        assert view._last_frame["__selected"].to_list() == [1, 0, 1]
        base, selected = view._rendered.object["layer"]
        assert 0.2 <= base["encoding"]["opacity"]["value"] <= 0.3
        assert selected["encoding"]["y"]["field"] == "__selected"
        assert "layer" not in spec

    @pytest.mark.parametrize("native", [pd.DataFrame, pa.Table.from_pandas, pl.from_pandas])
    @pytest.mark.parametrize(
        ("measure", "expected"), [("count", [1, 0, 1]), ("sum", [80, 0, 100])]
    )
    def test_eager_aggregates_count_only_matching_rows(self, native, measure, expected):
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"aggregate": measure, "field": "capacity", "type": "quantitative"},
            },
        }
        view = VegaLite(data=native(_sample_pandas()), spec=spec)
        view.__flowdash_apply_selections__([Selection((Predicate("year", "eq", 2020),))])
        assert view._last_frame["__selected"].to_list() == expected

    @pytest.mark.parametrize("native", [duckdb.from_df, pd.DataFrame, pl.LazyFrame])
    def test_lasso_bins_include_all_rows_and_highlight_intersection(self, native):
        data = _sample_pandas()
        view = VegaLite(
            data=native(data),
            spec={
                "mark": "bar",
                "encoding": {
                    "x": {"field": "state", "type": "nominal"},
                    "y": {"aggregate": "count", "type": "quantitative"},
                },
            },
        )
        shape = fd.Polygon([(2019, 70), (2022, 70), (2019, 200)])
        pane = view._pane
        lasso = Selection((Predicate("year", "within", shape, y="capacity"),), source="map")
        own = Selection((Predicate("capacity", "gt", 85),), source=view.node_id())
        assert not view.__flowdash_apply_selections__([lasso, own])
        assert view._last_frame["__total"].to_list() == [2, 1, 2]
        assert view._last_frame["__selected"].to_list() == [0, 0, 1]

        view.filter_selections = True
        assert view._last_frame["state"].to_list() == ["CA", "TX"]
        assert view._last_frame["__total"].to_list() == [1, 1]
        assert view._last_frame["__selected"].to_list() == [0, 1]
        assert view._pane is pane

    def test_projected_lasso_fetches_only_bounded_flag(self, monkeypatch):
        view = VegaLite(
            data=duckdb.from_df(_sample_pandas()),
            row_limit=3,
            spec={
                "mark": "point",
                "encoding": {"x": {"field": "year", "type": "quantitative"}},
            },
        )
        pane = view._pane
        assert set(view._last_frame.columns) == {"year"}
        collect = nw.LazyFrame.collect
        reads = []

        def track(frame, *args, **kwargs):
            rows = collect(frame, *args, **kwargs)
            reads.append((rows.columns, len(rows)))
            return rows

        monkeypatch.setattr(nw.LazyFrame, "collect", track)
        brush = Selection(
            (Predicate("year", "within", fd.Box(2019, 90, 2021, 120), y="capacity"),)
        )
        assert not view.__flowdash_apply_selections__([brush])
        assert pane.shapes == [{"op": "mask", "values": [True, False, False]}]
        assert not view.__flowdash_apply_selections__([])
        assert not pane.shapes
        assert view._pane is pane
        assert reads == [(["__selected"], 3)]

    def test_projected_lassos_filter_peers_and_highlight_own_rows_together(self):
        view = VegaLite(
            data=duckdb.from_df(_sample_pandas()),
            spec={"mark": "point", "encoding": {"x": {"field": "state", "type": "nominal"}}},
            filter_selections=True,
        )
        view._node_id = "points"
        own = Predicate("year", "within", fd.Box(2019, 90, 2021, 120), y="capacity")
        peer = Predicate("year", "within", fd.Box(2020, 70, 2020, 140), y="capacity")
        assert not view.__flowdash_apply_selections__(
            [Selection((own,), source="points"), Selection((peer,), source="map")]
        )
        assert view._pane.shapes == [
            {"op": "mask", "values": [True, False, False, True, False]},
            {"op": "mask", "values": [True, False, True, False, False], "filter": True},
        ]

    def test_projected_lasso_refuses_unordered_duckdb_rows(self):
        with duckdb.connect() as con:
            con.execute("SET preserve_insertion_order = false")
            view = VegaLite(
                data=con.from_df(_sample_pandas()),
                spec={
                    "mark": "point",
                    "encoding": {"x": {"field": "year", "type": "quantitative"}},
                },
            )
            lasso = Selection(
                (Predicate("year", "within", fd.Box(2019, 90, 2021, 120), y="capacity"),),
                source="map",
            )
            refusal = {"map": "this source cannot supply a selection flag"}
            assert view.__flowdash_apply_selections__([lasso]) == refusal
            assert not view._pane.shapes

            con.execute("SET preserve_insertion_order = true")
            view._refresh()
            assert view._pane.shapes == [
                {"op": "mask", "values": [True, False, False, True, False]}
            ]
            con.execute("SET preserve_insertion_order = false")
            view._refresh()
            assert view.__flowdash_apply_selections__([lasso]) == refusal
            assert not view._pane.shapes

    def test_projected_lasso_reports_unsupported_brush_before_query_returns(self, monkeypatch):
        view = VegaLite(
            data=duckdb.from_df(_sample_pandas()),
            spec={"mark": "point", "encoding": {"x": {"field": "state", "type": "nominal"}}},
        )
        pending = []
        monkeypatch.setattr(
            view, "_query", lambda source, fetch, apply: pending.append((fetch, apply))
        )
        lasso = Selection(
            (Predicate("year", "within", fd.Box(2019, 90, 2021, 120), y="capacity"),),
            source="map",
        )
        peer = Selection((Predicate("state", "contains", "T"),), source="peer")
        assert view.__flowdash_apply_selections__([lasso, peer]) == {
            "peer": "cannot highlight a 'contains' predicate"
        }
        ((fetch, apply),) = pending
        apply(fetch())
        assert view._pane.shapes == [{"op": "mask", "values": [True, False, False, True, False]}]

    def test_decimal_histogram_counts_all_rows_in_duckdb(self):
        """DECIMAL prices must be binned before the row limit applies."""
        data = duckdb.sql("SELECT ((i % 300) / 10)::DECIMAL(10,2) AS price FROM range(3000) t(i)")
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "price", "bin": True, "type": "quantitative"},
                "y": {"aggregate": "count"},
            },
        }
        view = VegaLite(data=data, spec=spec, row_limit=8)
        assert view._last_frame["price"].to_list() == [0, 5, 10, 15, 20, 25]
        assert view._last_frame["__total"].to_list() == [500] * 6

    def test_histogram_only_collects_bins_and_tests_rows_before_binning(self, monkeypatch):
        data = duckdb.sql("SELECT i % 20 AS speed FROM range(10000) t(i)")
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "speed", "bin": {"step": 5}, "type": "quantitative"},
                "y": {"aggregate": "count", "type": "quantitative"},
            },
        }
        collected = []
        collect = nw.LazyFrame.collect

        def track(frame, *args, **kwargs):
            rows = collect(frame, *args, **kwargs)
            collected.append(len(rows))
            return rows

        monkeypatch.setattr(nw.LazyFrame, "collect", track)
        view = VegaLite(data=data, spec=spec, row_limit=8)
        pane = view._pane
        view.__flowdash_apply_selections__([Selection((Predicate("speed", "range", (3, 5)),))])
        assert view._last_frame["__selected"].to_list() == [1000, 500, 0, 0]
        assert view._last_frame["__total"].to_list() == [2500] * 4
        # One extent query at construction, then just the four bins on each draw.
        assert collected == [1, 4, 4]
        assert view._pane is pane and not view.truncation_note

    def test_filter_selections_pushes_peer_filters_below_histogram(self):
        data = duckdb.sql("SELECT i % 20 AS speed, i % 2 AS kind FROM range(10000) t(i)")
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "speed", "bin": {"step": 5}, "type": "quantitative"},
                "y": {"aggregate": "count", "type": "quantitative"},
            },
        }
        view = VegaLite(data=data, spec=spec, row_limit=8, filter_selections=True)
        view._node_id = "speed"
        peer = Selection((Predicate("speed", "range", (6, 12)),), source="map")
        own = Selection((Predicate("speed", "range", (8, 10)),), source="speed")
        view.__flowdash_apply_selections__([peer, own])
        assert view._last_frame["speed"].to_list() == [5, 10]
        assert view._last_frame["__total"].to_list() == [2000, 1500]
        assert view._last_frame["__selected"].to_list() == [1000, 500]
        view.__flowdash_apply_selections__(
            [peer, Selection((Predicate("kind", "eq", 2),), "other")]
        )
        assert not len(view._last_frame)
        assert view._pane is None
        view.__flowdash_apply_selections__([own])
        assert view._last_frame["__total"].to_list() == [2500] * 4
        assert isinstance(view._rendered, pn.pane.Vega)

    def test_vegalite_export_and_narwhals_inline_frames(self):
        pytest.importorskip("vl_convert")
        pl_df = pl.DataFrame({"state": ["TX", "CA"], "capacity": [100.0, 80.0]})
        spec = {
            "mark": "bar",
            "title": "State Capacity",
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"field": "capacity", "type": "quantitative"},
            },
        }
        view = VegaLite(data=pl_df.lazy(), spec=spec)
        ctx = ExportContext(format="html", node="chart")
        block = view.__export__(ctx)
        assert isinstance(block, Chart) and block.title == "State Capacity"
        assert block.svg.startswith("<svg")

        # _inline_frames handles Polars LazyFrame & Queryable directly without pandas
        inlined = _inline_frames({"data": {"values": pl_df.lazy()}})
        assert inlined["data"]["values"] == [
            {"state": "TX", "capacity": 100.0},
            {"state": "CA", "capacity": 80.0},
        ]

        # table_block handles Polars LazyFrame & Queryable directly
        tbl = table_block(pl_df.lazy(), max_rows=1)
        assert tbl.columns == ["state", "capacity"]
        assert len(tbl.rows) == 1

    def test_vegalite_saved_model_roundtrip_stays_v4(self):
        from panel_flowdash.agent.yaml_format import dashboard_from_yaml, dashboard_to_yaml

        editor = FlowDash({}, notifications=False)
        spec = {
            "mark": "bar",
            "encoding": {
                "x": {"field": "state", "type": "nominal"},
                "y": {"field": "capacity", "type": "quantitative"},
            },
        }
        editor.add_component(VEGALITE_ID, config={"spec": spec})
        model = editor.to_model("Vega Roundtrip")
        assert model.version == 4
        yaml_text = dashboard_to_yaml(model)
        assert "flowdash: 1" in yaml_text
        raw = dashboard_from_yaml(yaml_text, base=model)
        assert raw["version"] == 4
        loaded = fd.AssetModel.from_dict(
            {"asset_id": model.asset_id, "user_id": model.user_id, **raw}
        )
        editor.load_model(loaded)
        loaded_inst = next(
            inst for inst in editor._component_instances.values() if isinstance(inst, VegaLite)
        )
        assert loaded_inst.spec == spec
        editor.dispose()

    def test_optional_extension_registry_is_lazy(self):
        called = []
        register_optional_view(
            "Views/FakeMissingExt",
            "definitely_not_installed_panel_ext_xyz",
            lambda: called.append(True),
        )
        views = optional_extension_views()
        assert "Views/FakeMissingExt" not in views
        assert called == []


class TestKPIAndMarkdownQueryable:
    def test_kpi_reads_polars_duckdb_and_pushes_global_filters(self):
        pdf = _sample_pandas()
        pl_lf = pl.from_pandas(pdf).lazy()
        con = duckdb.connect(":memory:")
        con.register("src", pdf)
        duck_rel = con.sql("SELECT * FROM src")

        kpi_pl = KPI(label="Total MW", data=pl_lf, column="capacity", aggregation="sum")
        assert "500" in kpi_pl._pane.object

        kpi_duck = KPI(label="Max MW", data=duck_rel, column="capacity", aggregation="max")
        assert "150" in kpi_duck._pane.object

        # Global filter push-down on KPI wired to Queryable
        PolarsSource = source_of(pl_lf, "Polars Source")

        editor = FlowDash({"Test/Polars": PolarsSource}, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("Test/Polars", {}, name="src")
        ops.add_node(
            "Widgets/KPI",
            {"label": "Total", "column": "capacity", "aggregation": "sum"},
            name="total",
        )
        ops.connect("src.data", "total.data")
        kpi_iid = ops._instance("total")
        kpi_inst = editor._component_instances[kpi_iid]
        assert "500" in kpi_inst._pane.object

        editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
        assert "250" in kpi_inst._pane.object
        assert editor._global_filters.notes(kpi_iid)[1] == ""

        editor.exclude_from_filter("state", kpi_iid)
        assert "500" in kpi_inst._pane.object
        assert "State" in editor._global_filters.notes(kpi_iid)[1]
        editor.dispose()

    def test_markdown_pushes_projection_and_limit_on_queryable(self):
        spy = SpyQueryable(nw.from_native(_sample_pandas()))
        rendered = fill_template(
            "Top state: {{ table.state }} ({{ table.capacity:,.0f }})", None, table=spy
        )
        assert rendered == "Top state: TX (100)"
        assert ("select", ("state",)) in spy.log
        assert ("select", ("capacity",)) in spy.log
        assert ("to_frame", 1) in spy.log

        spy2 = SpyQueryable(nw.from_native(_sample_pandas()))
        each_text = fill_template(
            "{{#each table limit=2}}- {{ .state }}: {{ .capacity:,.0f }}\n{{/each}}",
            None,
            table=spy2,
        )
        assert each_text == "- TX: 100\n- TX: 150\n"
        assert ("select", ("state", "capacity")) in spy2.log
        assert ("to_frame", 2) in spy2.log

        # Missing column check uses schema() without fetching rows
        spy3 = SpyQueryable(nw.from_native(_sample_pandas()))
        problems = check_text({"text": "{{ table.bogus }}"}, {"table": spy3})
        assert len(problems) == 1
        assert not any(op == "to_frame" for op, _ in spy3.log)

        # Markdown component wired to Polars LazyFrame + global filter push-down
        pl_lf = pl.from_pandas(_sample_pandas()).lazy()
        md = Markdown(text="State: {{ table.state }}", table=pl_lf)
        assert "TX" in md._editor.html
        assert md.__export__(ExportContext()).markdown == "State: TX"


def _bar_sum_spec() -> dict[str, t.Any]:
    return {
        "mark": "bar",
        "encoding": {
            "x": {"field": "g", "type": "nominal"},
            "y": {"field": "v", "type": "quantitative", "aggregate": "sum"},
        },
    }


class TestTruncationAndProjection:
    def test_truncated_aggregate_filters_before_the_row_limit(self):
        pdf = pd.DataFrame({"g": list("aabbc"), "v": range(5), "keep": [False] * 4 + [True]})
        spec = {**_bar_sum_spec(), "transform": [{"filter": "datum.v > 0"}]}
        view = VegaLite(data=pdf, spec=spec, row_limit=2, filter_selections=True)
        pane = view._pane
        model = pane.get_root()
        peer = Selection((Predicate("keep", "eq", True),), source="map")
        view.__flowdash_apply_selections__([peer])
        assert list(model.data_sources["data"].data["g"]) == ["c"]
        assert not view.truncation_note
        view.__flowdash_apply_selections__([])
        assert list(model.data_sources["data"].data["g"]) == ["a", "a"]
        assert view.truncation_note and view._pane is pane

    def test_a_chart_over_more_rows_than_the_limit_says_so(self):
        pdf = pd.DataFrame({"g": ["a", "b"] * 75, "v": 1})
        spec = {**_bar_sum_spec(), "transform": [{"filter": "datum.v > 0"}]}
        view = VegaLite(data=pdf, spec=spec, row_limit=100)
        assert "row limit" in view.highlight_fallback
        assert len(view._pane.get_root().data_sources["data"].data["v"]) == 100
        note = view.truncation_note
        assert note is not None and "first 100 rows" in note
        assert view.__flowdash_preview__()["caption"] == "First 100 rows"
        titled = VegaLite(data=pdf, spec={**spec, "title": "Sales"}, row_limit=100)
        assert titled.__flowdash_preview__()["caption"] == "Sales · first 100 rows"
        assert any(isinstance(o, pn.pane.Alert) for o in view._container.objects)

    def test_a_chart_within_the_limit_reports_nothing(self):
        pdf = pd.DataFrame({"g": ["a", "b"] * 5, "v": 1})
        view = VegaLite(data=pdf, spec=_bar_sum_spec(), row_limit=10)
        assert view.truncation_note is None
        assert len(view._container.objects) == 1

    @pytest.mark.parametrize(
        ("transform", "x", "y"),
        [
            ([{"calculate": "datum.a / datum.b", "as": "ratio"}], "c", "ratio"),
            ([{"calculate": "datum['a'] + datum[\"b\"]", "as": "ratio"}], "c", "ratio"),
            ([{"filter": "datum.a > 1"}], "c", "b"),
            (
                [{"filter": {"and": ["datum.a > 1", {"field": "c", "equal": "y"}]}}],
                "c",
                "b",
            ),
            ([{"filter": {"not": "datum.a > 1"}}], "c", "b"),
        ],
    )
    def test_columns_read_only_by_expressions_are_kept(self, transform, x, y):
        pdf = pd.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6], "c": ["x", "y", "z"], "d": [0, 0, 0]})
        spec = {
            "mark": "point",
            "transform": transform,
            "encoding": {
                "x": {"field": x, "type": "nominal"},
                "y": {"field": y, "type": "quantitative"},
            },
        }
        view = VegaLite(data=pdf, spec=spec)
        assert view._error == ""
        columns = set(view._pane.get_root().data_sources["data"].data)
        assert {"a", "b", "c"} <= columns
        assert "d" not in columns

    def test_an_expression_using_bare_datum_keeps_every_column(self):
        pdf = pd.DataFrame({"a": [1, 2], "b": [3, 4], "c": ["x", "y"]})
        spec = {
            "mark": "point",
            "transform": [{"calculate": "datum[var]", "as": "v"}],
            "encoding": {"x": {"field": "c", "type": "nominal"}},
        }
        view = VegaLite(data=pdf, spec=spec)
        assert set(view._pane.get_root().data_sources["data"].data) == {"a", "b", "c"}

    @pytest.mark.parametrize(
        ("transform", "fields"),
        [
            ([{"density": "a"}], ("value", "density")),
            ([{"fold": ["a", "b"]}], ("key", "value")),
            ([{"quantile": "a"}], ("prob", "value")),
        ],
    )
    def test_transform_outputs_with_default_names_are_known(self, transform, fields):
        spec = {
            "mark": "area",
            "transform": transform,
            "encoding": {
                "x": {"field": fields[0], "type": "quantitative"},
                "y": {"field": fields[1], "type": "quantitative"},
            },
        }
        assert check_vegalite(spec, ["a", "b"])

    def test_a_pivot_skips_the_unknown_field_check_and_the_projection(self):
        pdf = pd.DataFrame({"k": ["p", "q"], "val": [1, 2], "z": [0, 0]})
        spec = {
            "mark": "bar",
            "transform": [{"pivot": "k", "value": "val"}],
            "encoding": {"x": {"field": "p", "type": "quantitative"}},
        }
        assert check_vegalite(spec, list(pdf.columns))
        view = VegaLite(data=pdf, spec=spec)
        assert set(view._pane.get_root().data_sources["data"].data) == {"k", "val", "z"}


class TestPerspectiveSpec:
    def test_the_perspective_view_refuses_keys_outside_its_allow_list(self, monkeypatch):
        import sys
        import types

        from panel_flowdash.views import extensions as ext

        class Perspective(pn.pane.HTML):
            seen: t.ClassVar[list[dict]] = []

            def __init__(self, obj=None, **kw):
                Perspective.seen.append(kw)
                super().__init__("perspective", sizing_mode=kw.get("sizing_mode"))

        stub = types.ModuleType("panel_perspective")
        stub.Perspective = Perspective
        monkeypatch.setitem(sys.modules, "panel_perspective", stub)
        view_cls = ext._build_perspective_view()
        with pytest.raises(ValueError, match="stylesheets"):
            view_cls.check_spec({"stylesheets": ["@import url(x)"]}, [])
        assert view_cls.check_spec({"group_by": ["a"]}, []) == {"group_by": ["a"]}

        pdf = pd.DataFrame({"a": [1, 2]})
        bad = view_cls(data=pdf, spec={"group_by": ["a"], "stylesheets": ["@import url(x)"]})
        assert "stylesheets" in bad._error
        assert not any("stylesheets" in kw for kw in Perspective.seen)

    def test_an_optional_view_registered_after_import_reaches_the_builtins(self):
        from panel_flowdash.views import VIEW_COMPONENTS, extensions as ext
        from panel_flowdash.widgets import BUILTIN_COMPONENTS

        sentinel = type("LateView", (), {})
        try:
            register_optional_view("Views/LateTest", "pandas", lambda: sentinel)
            assert BUILTIN_COMPONENTS["Views/LateTest"] is sentinel
            assert VIEW_COMPONENTS["Views/LateTest"] is sentinel
        finally:
            BUILTIN_COMPONENTS.pop("Views/LateTest", None)
            VIEW_COMPONENTS.pop("Views/LateTest", None)
            ext._OPTIONAL_VIEWS[:] = [
                s for s in ext._OPTIONAL_VIEWS if s.component_id != "Views/LateTest"
            ]

    def test_a_failing_optional_view_factory_is_logged(self, caplog):
        from panel_flowdash.views import extensions as ext

        def broken():
            raise RuntimeError("boom")

        try:
            register_optional_view("Views/BrokenTest", "pandas", broken)
            with caplog.at_level("WARNING", logger="panel_flowdash"):
                assert "Views/BrokenTest" not in optional_extension_views()
            assert "Views/BrokenTest" in caplog.text
        finally:
            ext._OPTIONAL_VIEWS[:] = [
                s for s in ext._OPTIONAL_VIEWS if s.component_id != "Views/BrokenTest"
            ]


_EMPTY_FRAME = pd.DataFrame({"t": [], "a": [], "b": []}, dtype="float64")
_ENCODING = {
    "x": {"field": "t", "type": "quantitative"},
    "y": {"field": "a", "type": "quantitative"},
}
_RESHAPED = {
    "fold": {"fold": ["a", "b"], "as": ["key", "a"]},
    "pivot": {"pivot": "t", "value": "a"},
    "flatten": {"flatten": ["a"]},
}


@pytest.mark.parametrize("mark", ["line", "area", "point", "bar"])
@pytest.mark.parametrize("reshape", [None, "fold", "pivot", "flatten"])
def test_a_chart_without_rows_shows_a_placeholder_until_rows_arrive(mark, reshape):
    """No rows leave Vega without extents, so the view shows a message and draws once rows arrive."""
    spec = {"mark": mark, "encoding": _ENCODING}
    if reshape:
        spec["transform"] = [_RESHAPED[reshape]]
    view = VegaLite(data=_EMPTY_FRAME, spec=spec)
    assert view._error == ""
    assert view._pane is None
    assert not isinstance(view._rendered, pn.pane.Vega)
    assert "No rows to chart" in repr(view._rendered.objects[0].object)
    view.data = pd.DataFrame({"t": [1.0, 2.0], "a": [1.0, 2.0], "b": [3.0, 4.0]})
    assert isinstance(view._rendered, pn.pane.Vega)


def test_a_chart_that_loses_its_rows_drops_its_brush():
    spec = {"mark": "line", "encoding": _ENCODING}
    view = VegaLite(data=pd.DataFrame({"t": [1.0, 2.0], "a": [1.0, 2.0]}), spec=spec)
    assert isinstance(view._rendered, pn.pane.Vega)
    view._link.push(Selection((Predicate("t", "range", [1.0, 2.0]),), source=view.node_id))
    assert not view.selection.empty
    view.data = pd.DataFrame({"t": [], "a": []}, dtype="float64")
    assert view._pane is None
    assert view.selection.empty


def test_a_chart_emptied_by_peer_filters_shows_the_placeholder():
    spec = {"mark": "line", "encoding": _ENCODING}
    view = VegaLite(data=pd.DataFrame({"t": [1.0, 2.0], "a": [1.0, 2.0]}), spec=spec)
    view._update_data(nw.from_native(_EMPTY_FRAME))
    assert view._pane is None
    assert not isinstance(view._rendered, pn.pane.Vega)


def test_a_chart_without_rows_previews_as_a_summary():
    view = VegaLite(data=_EMPTY_FRAME, spec={"mark": "line", "encoding": _ENCODING})
    assert not isinstance(view.__flowdash_preview__(), dict)


@pytest.mark.parametrize(
    "spec",
    [
        {"mark": "bar", "selection": {"brush": {"fields": ["t"]}}, "encoding": _ENCODING},
        {
            "hconcat": [
                {
                    "mark": "bar",
                    "selection": {"brush": {"type": "interval"}},
                    "encoding": _ENCODING,
                }
            ]
        },
    ],
)
def test_v4_selections_are_rejected(spec):
    with pytest.raises(ValueError, match="params"):
        check_vegalite(spec, ["t", "a"])


def test_a_chart_rebuilt_after_peer_filters_still_reports_skipped_predicates():
    data = duckdb.sql("SELECT chr(CAST(97 + i % 3 AS INTEGER)) AS k, i AS v FROM range(50) t(i)")
    spec = {
        "layer": [
            {"mark": "point", "encoding": {"x": {"field": "v", "type": "quantitative"}}},
            {"mark": "rule", "encoding": {"x": {"field": "v", "type": "quantitative"}}},
        ]
    }
    view = VegaLite(data=data, spec=spec, row_limit=8, filter_selections=True)
    skipped = Selection(
        (Predicate("k", "eq", "a"), Predicate("missing_col", "eq", 1)), source="other"
    )
    view.__flowdash_apply_selections__([skipped])
    direct = dict(view._highlight_errors)
    assert direct
    view.__flowdash_apply_selections__([Selection((Predicate("k", "eq", "zzz"),), "peer")])
    assert view._emptied
    view.__flowdash_apply_selections__([skipped])
    assert view._highlight_errors == direct
    view.__flowdash_apply_selections__([Selection((Predicate("k", "eq", "zzz"),), "peer")])
    view.__flowdash_apply_selections__([])
    assert not view._highlight_errors


_STATE_POINTS = {
    "mark": "point",
    "encoding": {
        "x": {"field": "state", "type": "nominal"},
        "y": {"field": "mw", "type": "quantitative"},
    },
}
_PICK = [{"name": "pick", "select": {"type": "point", "fields": ["state"]}}]


@pytest.fixture
def fleet_ops():
    from tests._helpers.global_filters import COMPONENTS

    editor = FlowDash(COMPONENTS, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("T/Fleet", {}, name="fleet")
    yield ops
    editor.dispose()


def _fleet_chart(ops, name, spec):
    ops.add_node("Views/VegaLite", {"spec": spec}, name=name)
    ops.connect("fleet.data", f"{name}.data")
    return ops.editor._component_instances[name]


def _layered(chart) -> bool:
    sources = set(chart._pane.get_root().data_sources)
    layered = "__flowdash" in json.dumps(chart._pane.object, default=str)
    assert layered == (
        sources == {"data", "__flowdash_brushes", "__flowdash_filters", "__flowdash_shapes"}
    )
    return layered


def test_charts_no_selection_can_reach_skip_the_highlight_layers(fleet_ops):
    first = _fleet_chart(fleet_ops, "first", _STATE_POINTS)
    second = _fleet_chart(fleet_ops, "second", {**_STATE_POINTS, "mark": "line"})
    assert not _layered(first) and not _layered(second)
    assert "opacity" not in first._pane.object["encoding"]
    assert "layer" not in second._pane.object


def test_a_chart_a_peer_brush_can_reach_keeps_the_highlight_layers(fleet_ops):
    brushing = _fleet_chart(fleet_ops, "brushing", {**_STATE_POINTS, "params": _PICK})
    linked = _fleet_chart(fleet_ops, "linked", _STATE_POINTS)
    assert _layered(brushing) and _layered(linked)
    fleet_ops.editor.exclude_from_selections("linked")
    fleet_ops.editor._component_instances["linked"].param.trigger("spec")
    assert not _layered(linked)


def test_the_first_selection_adds_the_highlight_layers(fleet_ops):
    chart = _fleet_chart(fleet_ops, "chart", _STATE_POINTS)
    brushing = _fleet_chart(fleet_ops, "brushing", {**_STATE_POINTS, "params": _PICK})
    assert not _layered(chart)
    brushing.selection = Selection((Predicate("state", "in", ("TX",)),), source="brushing")
    assert _layered(chart)
    assert chart._pane.brushes["values"] == [[["TX"]]]
    pane = chart._pane
    brushing.selection = Selection()
    assert chart._pane is pane and _layered(chart)


def _whole_by_rows(values, lo, hi):
    from panel_flowdash.queryable import _unwrap_scalar

    vals = [_unwrap_scalar(v) for v in values]
    return all(v is not None and float(v).is_integer() and lo <= v <= hi for v in vals)


@pytest.mark.parametrize(
    "values",
    [
        [1990, 2000, 2024],
        [1990.0, 2000.0, float("nan"), None],
        [1990.5, 2000.0],
        [1799, 2000],
        [2000, 2101],
        [2000.0, float("inf")],
        [1, 2, 12],
        [0, 6],
        [3.0, 12.0, None],
        [12.0000001],
        [13],
    ],
)
@pytest.mark.parametrize("backend", ["pandas", "polars", "pyarrow", "decimal"])
def test_year_and_month_checks_match_the_per_row_check(values, backend):
    if backend == "decimal":
        if any(isinstance(v, float) and not math.isfinite(v) for v in values):
            pytest.skip("Decimals hold no NaN or infinity.")
        column = pl.Series(values, dtype=pl.Decimal(12, 7), strict=False)
    elif backend == "pandas":
        column = pd.Series(values)
    elif backend == "polars":
        column = pl.Series(values, strict=False)
    else:
        column = pa.chunked_array([pa.array(values, from_pandas=True)])
    series = nw.from_native(column, series_only=True)
    non_null = series.drop_nulls()
    if series.dtype.is_float():
        non_null = non_null.filter(~non_null.is_nan())
    present = non_null.to_list()
    assert is_year("year", column) == _whole_by_rows(present, 1800, 2100)
    assert is_month_number("month", column) == (bool(present) and _whole_by_rows(present, 1, 12))


@pytest.mark.parametrize(
    "broken",
    [{"layer": 123}, {"mark": "line", "params": 12}, {"mark": "line", "params": [{"select": 1}]}],
)
def test_a_broken_peer_does_not_stop_a_valid_chart_rendering(fleet_ops, broken):
    _fleet_chart(fleet_ops, "broken", broken)
    chart = _fleet_chart(fleet_ops, "chart", _STATE_POINTS)
    assert chart._error == "" and chart._rendered is not None
    assert _layered(chart)
    chart.param.trigger("spec")
    assert chart._error == "" and chart._rendered is not None


@pytest.mark.parametrize(
    "layers",
    [5, [], [5], [{"@@type": 5}]],
)
def test_a_broken_map_peer_keeps_the_highlight_layers(fleet_ops, layers):
    fleet_ops.add_node("Views/DeckGL", {"spec": {"layers": layers}}, name="map")
    fleet_ops.connect("fleet.data", "map.data")
    chart = _fleet_chart(fleet_ops, "chart", _STATE_POINTS)
    assert chart._error == "" and chart._rendered is not None
    assert _layered(chart)


@pytest.mark.parametrize(
    ("layer", "layered"),
    [
        ({"@@type": "ScatterplotLayer", "getPosition": "@@=[lon, lat]"}, False),
        ({"@@type": "DatashaderLayer", "getPosition": "@@=[lon, lat]"}, True),
    ],
)
def test_only_a_datashader_map_peer_keeps_the_highlight_layers(fleet_ops, layer, layered):
    fleet_ops.add_node("Views/DeckGL", {"spec": {"layers": [layer]}}, name="map")
    fleet_ops.connect("fleet.data", "map.data")
    chart = _fleet_chart(fleet_ops, "chart", _STATE_POINTS)
    assert _layered(chart) is layered


@pytest.mark.parametrize(
    ("values", "year", "month"),
    [
        ([1999, 2000], True, False),
        ([1999.5, 2000], False, False),
        ([1, 4, 10], False, True),
        ([1, 4.5, 10], False, False),
    ],
)
@pytest.mark.parametrize("dtype", [pa.float16(), pa.float32(), pa.float64(), pa.int16()])
def test_year_and_month_checks_take_explicit_arrow_dtypes(values, year, month, dtype):
    import numpy as np

    if pa.types.is_integer(dtype) and any(v != int(v) for v in values):
        pytest.skip("Integers hold no fractions.")
    if pa.types.is_float16(dtype):
        if any(float(np.float16(v)) != v for v in values):
            pytest.skip("Half floats round this value.")
        array = pa.array(np.array(values, dtype=np.float16), type=dtype)
    else:
        array = pa.array(values, type=dtype)
    column = pa.chunked_array([array])
    assert is_year("year", column) is year
    assert is_month_number("month", column) is month


def test_a_selects_hook_that_becomes_unavailable_keeps_the_highlight_layers():
    import param
    from panel.viewable import Viewer

    from panel_flowdash import register
    from panel_flowdash.views.vegalite import SELECTION_TYPE
    from tests._helpers.global_filters import COMPONENTS

    @register(
        component=True,
        page=False,
        tags=["view"],
        requires=[{"key": "data", "type": "DataFrame"}],
        provides=[{"key": "selection", "type": SELECTION_TYPE}],
    )
    class Picker(Viewer):
        data = param.DataFrame(default=None, allow_None=True)
        selection = param.ClassSelector(class_=Selection, default=Selection())
        available = True

        @property
        def __flowdash_selects__(self):
            if not self.available:
                raise RuntimeError("hint unavailable")
            return lambda: True

        def __panel__(self):
            return pn.ui.Str("picker")

    editor = FlowDash({**COMPONENTS, "T/Picker": Picker}, notifications=False)
    try:
        ops = DashboardOps(editor)
        ops.add_node("T/Fleet", {}, name="fleet")
        ops.add_node("T/Picker", {}, name="picker")
        ops.connect("fleet.data", "picker.data")
        Picker.available = False
        chart = _fleet_chart(ops, "chart", _STATE_POINTS)
        assert chart._error == "" and chart._rendered is not None
        assert _layered(chart)
        chart.param.trigger("spec")
        assert chart._error == "" and chart._rendered is not None
    finally:
        editor.dispose()


@pytest.mark.parametrize(
    ("values", "dtype"),
    [
        ([1, 6, 12], "int8"),
        ([0, 200], "uint8"),
        ([1961, 2025], "int16"),
        ([-1, 40_000], "int32"),
        ([0, 2**40], "int64"),
        ([1.0, float("nan"), -3.0, float("inf")], "float32"),
        ([0.237, 1.5], "float64"),
        ([2.0**25, 1.0], "float64"),
        ([True, False], "bool"),
        (["a", "b"], "<U1"),
    ],
)
def test_vega_columns_are_sent_in_the_smallest_exact_dtype(values, dtype):
    from panel_flowdash.views.vegalite import _compact_column

    original = np.asarray(values)
    compact = _compact_column(original)
    assert compact.dtype == np.dtype(dtype)
    np.testing.assert_array_equal(compact.astype(original.dtype), original)


def test_vega_data_sources_hold_compact_columns_after_updates():
    pdf = pd.DataFrame({"g": list("aabbc"), "v": range(5), "keep": [False] * 4 + [True]})
    spec = {**_bar_sum_spec(), "transform": [{"filter": "datum.v > 0"}]}
    view = VegaLite(data=pdf, spec=spec, filter_selections=True, row_limit=2)
    model = view._pane.get_root()
    assert model.data_sources["data"].data["v"].dtype == np.int8
    view.__flowdash_apply_selections__([Selection((Predicate("keep", "eq", True),), source="map")])
    assert model.data_sources["data"].data["v"].dtype == np.int8
    assert list(model.data_sources["data"].data["v"]) == [4]
