"""Vega-Lite means computed by the source draw the same chart as Vega's own."""

from __future__ import annotations

import json
import math
import re

import duckdb
import numpy as np
import pandas as pd
import polars as pl
import pytest

from panel_flowdash.queryable import Predicate
from panel_flowdash.views import vegalite
from panel_flowdash.views.vegalite import VegaLite

vl = pytest.importorskip("vl_convert")


def _polars(n=600, seed=0):
    rng = np.random.default_rng(seed)
    k = rng.choice(np.array(["a", "b", "c", "d"], dtype=object), n)
    frame = pl.DataFrame(
        {
            "k": k.tolist(),
            "g": rng.integers(0, 6, n),
            "month": rng.integers(1, 13, n),
            "v": rng.normal(size=n) * 3,
            "small": rng.integers(0, 4, n).astype(np.int32),
        }
    )
    # Vega skips null and NaN alike; group "d" has no valid value at all.
    return frame.with_columns(
        pl.when(pl.col("k") == "d")
        .then(None)
        .when(pl.int_range(pl.len()) % 7 == 0)
        .then(float("nan"))
        .when(pl.int_range(pl.len()) % 11 == 0)
        .then(None)
        .otherwise(pl.col("v"))
        .alias("v"),
    )


def _backends(frame):
    yield "pandas", frame.to_pandas()
    yield "nullable", frame.to_pandas().convert_dtypes()
    yield "polars", frame
    yield "polars-lazy", frame.lazy()
    yield "duckdb", duckdb.connect().from_arrow(frame.to_arrow())


# DuckDB relations have no row order to keep the groups in, so they keep the raw rows.
BACKENDS = ["pandas", "nullable", "polars", "polars-lazy"]


def _source(backend, frame=None):
    return dict(_backends(_polars() if frame is None else frame))[backend]


def _enc(x, y, **more):
    return {"x": x, "y": y, **more}


def _key(field, type="ordinal", **more):
    return {"field": field, "type": type, **more}


def _mean(field="v", **more):
    return {"field": field, "aggregate": "mean", "type": "quantitative", **more}


def _bar(key=None, **more):
    return {"mark": "bar", "encoding": _enc(key or _key("g"), _mean(), **more)}


def _rect(x=None, y=None, **more):
    return {
        "mark": "rect",
        "encoding": _enc(x or _key("g"), y or _key("k", "nominal"), color=_mean(), **more),
    }


# The City Climate example's annual bars and monthly heatmap.
YEARS = {
    "title": {"text": "Annual temperature", "subtitle": "°C", "anchor": "start"},
    "mark": {"type": "bar", "tooltip": True},
    "encoding": {
        "x": _key("g", axis={"title": None, "labelAngle": 0, "ticks": False}),
        "y": _mean(title="°C"),
        "color": _mean(
            scale={
                "domain": [-2, 0, 2],
                "range": ["#22649D", "#B4C7CC", "#D43C4F"],
                "clamp": True,
            },
            legend=None,
        ),
        "tooltip": [_key("g", title="Year"), _mean(format="+.2f", title="Change (°C)")],
    },
}
MONTHS = {
    "title": {"text": "Which months stand out?", "anchor": "start"},
    "mark": "rect",
    "encoding": {
        "x": _key("g", axis={"title": None}),
        "y": _key(
            "month",
            axis={
                "title": None,
                "labelExpr": "timeFormat(datetime(2000, datum.value - 1, 1), '%b')",
            },
        ),
        "color": _mean(legend={"title": "°C", "orient": "bottom"}),
        "tooltip": [_key("g"), _key("month"), _mean(format="+.2f")],
    },
}

SPECS = {
    "years": YEARS,
    "months": MONTHS,
    "bar": _bar(),
    "horizontal bar": {
        "mark": {"type": "bar", "cornerRadiusEnd": 3},
        "encoding": {"y": _key("k", "nominal", sort="descending"), "x": _mean()},
    },
    "integer mean": {"mark": "bar", "encoding": _enc(_key("k", "nominal"), _mean("small"))},
    "heatmap": _rect(tooltip=[_key("g"), _key("k", "nominal"), _mean(format=".3f")]),
}


@pytest.fixture
def unreachable(monkeypatch):
    """Views outside an editor, which no selection can reach."""
    monkeypatch.setattr(VegaLite, "_selectable", lambda self, spec: False)


def _view(data, spec, *, pushdown=True, monkeypatch=None, filters=None):
    if pushdown:
        view = VegaLite(data=data, spec=spec)
        if filters:
            view.__flowdash_apply_filters__(filters)
        return view
    with monkeypatch.context() as patch:
        patch.setattr(vegalite, "plan_aggregate", lambda *a, **k: None)
        return _view(data, spec, filters=filters)


def _tooltips(spec):
    """Show each mark's evaluated tooltip in its description, which vl-convert's scenegraph keeps."""

    def adapt(node):
        for mark in node.get("marks", []):
            adapt(mark)
            update = mark.get("encode", {}).get("update", {})
            if "tooltip" not in update:
                continue
            tip = update["tooltip"]
            expr = tip.get("signal", json.dumps(tip.get("value")))
            if expr.startswith("{"):
                keys = list(dict.fromkeys(re.findall(r'(?:^\{|, )("(?:[^"\\]|\\.)*"):\s', expr)))
                expr = "[" + ",".join(f"[{k},({expr})[{k}]]" for k in keys) + "]"
            aria = update.get("description", {}).get("signal", "null")
            update["description"] = {"signal": f"[{aria}, {expr}]"}

    adapt(spec)
    return spec


def _scene(view):
    data = view._pane.get_root().data_sources["data"].data
    records = pd.DataFrame(data).astype(object)
    records = records.where(records.notna(), None).to_dict("records")
    spec = {**view._pane.object, "width": 300, "height": 200, "data": {"values": records}}
    return vl.vega_to_scenegraph(_tooltips(vl.vegalite_to_vega(spec)))["scenegraph"]


def _same(a, b, path="scene"):
    """Compare scenes in paint order, numbers up to floating-point rounding."""
    if isinstance(a, float) or isinstance(b, float):
        assert math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9), path
    elif isinstance(a, dict) and isinstance(b, dict):
        assert a.keys() == b.keys(), path
        for key in a:
            _same(a[key], b[key], f"{path}.{key}")
    elif isinstance(a, list) and isinstance(b, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _same(x, y, f"{path}[{i}]")
    else:
        assert a == b, path


def _rows_shipped(view):
    data = view._pane.get_root().data_sources["data"].data
    return len(next(iter(data.values())))


def _compare(data, spec, monkeypatch, pushed_down=True, filters=None):
    pushed = _view(data, spec, filters=filters)
    raw = _view(data, spec, pushdown=False, monkeypatch=monkeypatch, filters=filters)
    assert raw._aggregate is None
    assert (pushed._aggregate is not None) is pushed_down
    assert pushed._pane.object == raw._pane.object
    _same(_scene(pushed), _scene(raw))
    return pushed, raw


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("name", list(SPECS))
def test_pushed_down_means_draw_the_same_chart(name, backend, monkeypatch, unreachable):
    pushed, raw = _compare(_source(backend), SPECS[name], monkeypatch)
    assert _rows_shipped(pushed) < _rows_shipped(raw) == 600


def test_tooltips_are_compared_evaluated(monkeypatch, unreachable):
    pushed, _ = _compare(_source("polars"), SPECS["heatmap"], monkeypatch)
    assert '["Mean of v", "' in json.dumps(_scene(pushed))


@pytest.mark.parametrize("backend", BACKENDS)
def test_global_filters_average_only_the_rows_they_keep(backend, monkeypatch, unreachable):
    filters = {"g": Predicate("g", "range", (1, 3)), "k": Predicate("k", "in", ("a", "d"))}
    _compare(_source(backend), SPECS["heatmap"], monkeypatch, filters=filters)


def test_duckdb_keeps_the_raw_rows(unreachable):
    view = VegaLite(data=_source("duckdb"), spec=SPECS["heatmap"])
    assert view._aggregate is None
    assert _rows_shipped(view) == 600


def test_standalone_charts_keep_the_raw_rows():
    # Anything may apply selections to a view outside an editor.
    assert VegaLite(data=_polars(), spec=SPECS["heatmap"])._aggregate is None


def _frame(**columns):
    return pl.DataFrame(columns, strict=False)


# Shapes outside the allow-list, most reduced from charts that drew differently
# from their raw rows: they keep the raw rows.
OUTSIDE = {
    "text": (
        {"mark": "text", "encoding": {"y": _key("g"), "text": _mean()}},
        _frame(g=[1, 1, 2], v=[1.0, 2.0, 3.0]),
    ),
    "unsafe integer keys": (
        {"mark": "bar", "encoding": _enc(_key("g"), _mean())},
        _frame(g=[2**53, 2**53, 2**53 + 1], v=[1.0, 1.0, 7.0]),
    ),
    "temporal key": (
        {"mark": "bar", "encoding": _enc(_key("k", "temporal"), _mean())},
        _frame(k=["2024-01-01", "2024-01-01", "2024-01-01T00:00:00Z"], v=[1.0, 2.0, 3.0]),
    ),
    "quantitative key": (
        {"mark": "bar", "encoding": _enc(_key("k", "quantitative"), _mean())},
        _frame(k=["1", "1", "01"], v=[1.0, 2.0, 3.0]),
    ),
    "null keys": (
        _rect(_key("k", "nominal"), _key("g")),
        _frame(k=[None, "null"], g=[1, 2], v=[1.0, 2.0]),
    ),
    "rect over a quantitative axis": (
        _rect(_key("k", "nominal"), _key("g", "quantitative")),
        _frame(k=["a", "a"], g=[2, 1], v=[1.0, 2.0]),
    ),
    "line": (
        {"mark": "line", "encoding": _enc(_mean(), _key("g", "quantitative"))},
        _frame(g=[2, 1, 3], v=[1.0, 1.0, 2.0]),
    ),
    "sort array": (
        _bar(_key("k", "nominal", sort=["a"])),
        _frame(k=["c", "b", "a"], v=[1.0, 2.0, 3.0]),
    ),
    "sort by measure": (_bar(_key("k", "nominal", sort="-y")), _frame(k=["c", "a"], v=[1.0, 2.0])),
    "distinct": (
        {
            "mark": "bar",
            "encoding": _enc(
                _key("k", "nominal"),
                {"field": "s", "aggregate": "distinct", "type": "quantitative"},
            ),
        },
        _frame(k=[f"k{i}" for i in range(21)], s=["a"] * 21),
    ),
    "median": (
        {"mark": "bar", "encoding": _enc(_key("g"), {**_mean(), "aggregate": "median"})},
        _frame(g=[1, 1, 2], v=[1.0, 2.0, 3.0]),
    ),
    "stacked": (
        _bar(color=_key("k", "nominal")),
        _frame(g=[1, 1, 2], k=["a", "b", "a"], v=[1.0, 2.0, 3.0]),
    ),
    "another measure on color": (
        _bar(color=_mean("w")),
        _frame(g=[1, 1, 2], v=[1.0, 2.0, 3.0], w=[1.0, 2.0, 3.0]),
    ),
    "tooltip of another field": (
        _bar(tooltip=[_key("g"), _key("k", "nominal")]),
        _frame(g=[1, 1, 2], k=["a", "b", "a"], v=[1.0, 2.0, 3.0]),
    ),
    "inherited data tooltip": (
        {**_bar(), "config": {"mark": {"tooltip": {"content": "data"}}}},
        _frame(g=[1, 1], v=[1.0, 2.0]),
    ),
    "mark tooltip content": (
        {**_bar(), "mark": {"type": "bar", "tooltip": {"content": "data"}}},
        _frame(g=[1, 1], v=[1.0, 2.0]),
    ),
    "position scale": (
        {"mark": "bar", "encoding": _enc(_key("g"), _mean(scale={"type": "log"}))},
        _frame(g=[1, 1], v=[1.0, 2.0]),
    ),
    "transform": (
        {**_bar(), "transform": [{"filter": "datum.v > 1"}]},
        _frame(g=[1, 1], v=[1.0, 2.0]),
    ),
    "params": (
        {**_bar(), "params": [{"name": "pick", "select": "point"}]},
        _frame(g=[1, 1], v=[1.0, 2.0]),
    ),
    "signal option": (
        {**_bar(), "width": {"signal": "containerSize()[0]"}},
        _frame(g=[1, 1], v=[1.0, 2.0]),
    ),
    # Values that cancel lose precision in a sum, differently in each.
    "cancelling sum": (_bar(), _frame(g=[1, 1, 1, 1], v=[1e16, 1.0, 1.0, -1e16])),
    "boolean key": (_bar(_key("b", "nominal")), _frame(b=[True, False], v=[1.0, 2.0])),
    "float key": (_bar(_key("f")), _frame(f=[0.5, 0.0, -0.0], v=[1.0, 2.0, 3.0])),
    "date key": (
        _bar(_key("d")),
        _frame(d=[pd.Timestamp("2024-01-01").date()] * 2, v=[1.0, 2.0]),
    ),
}


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("name", list(OUTSIDE))
def test_charts_outside_the_allow_list_keep_the_raw_rows(name, backend, unreachable):
    spec, frame = OUTSIDE[name]
    view = VegaLite(data=_source(backend, frame), spec=spec)
    assert view._aggregate is None
    assert view._pane is not None
    assert _rows_shipped(view) == len(frame)


@pytest.mark.parametrize("backend", BACKENDS)
def test_groups_keep_the_order_of_their_first_row(backend, monkeypatch, unreachable):
    # Adjacent cells share antialiased edge pixels, so Vega's paint order matters.
    frame = _frame(g=[2, 1, 1, 2], k=["b", "b", "a", "a"], v=[1.0, 2.0, 3.0, 4.0])
    pushed, _ = _compare(_source(backend, frame), _rect(), monkeypatch)
    data = pushed._pane.get_root().data_sources["data"].data
    assert list(zip(list(data["g"]), list(data["k"]), strict=True)) == [
        (2, "b"),
        (1, "b"),
        (1, "a"),
        (2, "a"),
    ]


@pytest.mark.parametrize("backend", BACKENDS)
def test_month_names_keep_their_first_rows_order(backend, monkeypatch, unreachable):
    frame = _frame(k=["jan", "Jan", "Feb", "jan"], v=[1.0, 2.0, 3.0, 4.0])
    _compare(_source(backend, frame), _bar(_key("k", "nominal")), monkeypatch)


_BY_STATE = {
    "mark": "bar",
    "encoding": _enc(
        {"field": "state", "type": "nominal"},
        {"field": "mw", "aggregate": "mean", "type": "quantitative"},
    ),
}


@pytest.fixture
def fleet_ops():
    from panel_flowdash import FlowDash
    from panel_flowdash.agent.ops import DashboardOps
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


def test_charts_a_brush_can_reach_keep_the_raw_rows(fleet_ops):
    chart = _fleet_chart(fleet_ops, "chart", _BY_STATE)
    assert chart._aggregate is not None
    assert _rows_shipped(chart) == 4
    brushing = {
        **_BY_STATE,
        "params": [{"name": "pick", "select": {"type": "point", "fields": ["state"]}}],
    }
    _fleet_chart(fleet_ops, "brushing", brushing)
    chart.param.trigger("spec")
    assert chart._aggregate is None
    assert _rows_shipped(chart) == 5


@pytest.mark.parametrize("backend", ["pandas", "polars-lazy"])
def test_aggregates_cover_every_row_beyond_the_row_limit(backend, monkeypatch, unreachable):
    n = 150_000
    rng = np.random.default_rng(1)
    frame = pl.DataFrame({"g": rng.integers(0, 50, n), "v": rng.normal(size=n)})
    spec = _bar()
    pushed = _view(_source(backend, frame), spec)
    raw = _view(_source(backend, frame), spec, pushdown=False, monkeypatch=monkeypatch)
    assert raw._truncated == pushed.row_limit
    assert pushed._truncated is None
    data = pushed._pane.get_root().data_sources["data"].data
    drawn = dict(zip(data["g"].tolist(), data["v"].tolist(), strict=True))
    expected = frame.group_by("g").agg(pl.col("v").mean()).rows()
    assert len(drawn) == 50
    for g, mean in expected:
        assert drawn[g] == pytest.approx(mean, rel=1e-12)


@pytest.mark.parametrize("backend", BACKENDS)
def test_infinities_are_skipped_like_the_nulls_vega_receives(backend, monkeypatch, unreachable):
    # FlowDash ships non-finite floats as null; all finite values are below 1.
    frame = _frame(
        g=[0, 0, 0, 1, 1, 1, 2, 2], v=[0.25, 0.5, math.inf, -math.inf, 0.75, 0.5, -math.inf, None]
    )
    _compare(_source(backend, frame), SPECS["years"], monkeypatch)


@pytest.mark.parametrize("dtype", ["Int64", "Float64"])
def test_nullable_pandas_columns_with_an_empty_group(dtype, monkeypatch, unreachable):
    values = pd.array([1, 2, None, None, 3, None], dtype=dtype)
    frame = pd.DataFrame({"g": [0, 0, 1, 1, 2, 2], "v": values})
    _compare(frame, SPECS["years"], monkeypatch)


@pytest.mark.parametrize("values", [[-128, 5, 7], [-(2**63), 1, 2]], ids=["int8", "int64"])
def test_number_format_of_signed_integer_minimums(values, monkeypatch, unreachable):
    dtype = pl.Int8 if values[0] == -128 else pl.Int64
    frame = pl.DataFrame({"g": [0, 0, 1], "v": pl.Series(values, dtype=dtype)})
    _compare(frame, SPECS["bar"], monkeypatch)


def test_rounding_is_the_only_difference(monkeypatch, unreachable):
    # Vega and the source add in a different order: 0.875 may display as 0.87 or 0.88.
    frame = _frame(g=[1, 1, 1, 1], v=[-5.0, 1.5, 1.0, 6.0])
    spec = _bar(tooltip=[_key("g"), _mean(format=".2f")])
    pushed = _view(frame, spec)
    raw = _view(frame, spec, pushdown=False, monkeypatch=monkeypatch)
    assert pushed._aggregate is not None
    drawn = list(pushed._pane.get_root().data_sources["data"].data["v"])
    assert drawn == [pytest.approx(0.875, rel=1e-15)]
    assert _rows_shipped(raw) == 4
