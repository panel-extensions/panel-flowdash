"""Vega-Lite aggregates computed by the source draw the same chart as Vega's own."""

from __future__ import annotations

import datetime as dt
import json
import math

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
    k[rng.random(n) < 0.05] = None
    v = rng.normal(size=n) * 3
    frame = pl.DataFrame(
        {
            "k": k.tolist(),
            "g": rng.integers(0, 6, n),
            "small": rng.integers(0, 4, n).astype(np.int32),
            "v": v,
            "tiny": rng.random(n) / 10,
            "day": [
                dt.date(2024, 1, 1) + dt.timedelta(days=int(d)) for d in rng.integers(0, 5, n)
            ],
            "s": rng.choice(np.array(["x", "y", "z", ""], dtype=object), n).tolist(),
        }
    )
    # Vega skips null and NaN alike; group "d" has no valid value at all.
    frame = frame.with_columns(
        pl.when(pl.col("k") == "d")
        .then(None)
        .when(pl.int_range(pl.len()) % 7 == 0)
        .then(float("nan"))
        .when(pl.int_range(pl.len()) % 11 == 0)
        .then(None)
        .otherwise(pl.col("v"))
        .alias("v"),
        pl.when(pl.int_range(pl.len()) % 13 == 0).then(None).otherwise(pl.col("s")).alias("s"),
    )
    return frame


def _backends(frame):
    yield "pandas", frame.to_pandas()
    yield "polars", frame
    yield "polars-lazy", frame.lazy()
    yield "duckdb", duckdb.connect().from_arrow(frame.to_arrow())


BACKENDS = ["pandas", "polars", "polars-lazy", "duckdb"]


def _source(backend, frame=None):
    return dict(_backends(_polars() if frame is None else frame))[backend]


def _enc(x, y, **more):
    return {"x": x, "y": y, **more}


SPECS = {
    **{
        op: {
            "mark": "point",
            "encoding": _enc(
                {"field": "g", "type": "ordinal"},
                {"field": "v", "aggregate": op, "type": "quantitative"},
                color={"field": "v", "aggregate": op, "type": "quantitative"},
            ),
        }
        for op in ("mean", "median", "min", "max", "sum")
    },
    **{
        f"empty group {op}": {
            "mark": "point",
            "encoding": _enc(
                {"field": "k", "type": "nominal"},
                {"field": "v", "aggregate": op, "type": "quantitative"},
                size={"field": "v", "aggregate": op},
            ),
        }
        for op in ("sum", "mean", "min")
    },
    "nullable key": {
        "mark": "bar",
        "encoding": _enc(
            {"field": "k", "type": "nominal"},
            {"field": "v", "aggregate": "mean", "type": "quantitative"},
        ),
    },
    "count": {
        "mark": "point",
        "encoding": _enc(
            {"field": "k", "type": "nominal"},
            {"aggregate": "count", "type": "quantitative"},
            color={"aggregate": "count"},
        ),
    },
    "distinct": {
        "mark": "point",
        "encoding": _enc(
            {"field": "g", "type": "ordinal"},
            {"field": "s", "aggregate": "distinct", "type": "quantitative"},
        ),
    },
    # Without a type, FlowDash's number format ignores the channel.
    "untyped distinct": {
        "mark": "bar",
        "encoding": _enc(
            {"field": "k", "type": "nominal"}, {"field": "g", "aggregate": "distinct"}
        ),
    },
    "heatmap": {
        "mark": "rect",
        "encoding": _enc(
            {"field": "g", "type": "ordinal"},
            {"field": "k", "type": "nominal"},
            color={"field": "v", "aggregate": "mean", "type": "quantitative"},
            tooltip=[
                {"field": "g", "type": "ordinal"},
                {"field": "k", "type": "nominal"},
                {"field": "v", "aggregate": "mean", "type": "quantitative", "format": ".3f"},
                {"aggregate": "count"},
            ],
        ),
    },
    "stacked": {
        "mark": "bar",
        "encoding": _enc(
            {"field": "g", "type": "ordinal"},
            {"field": "tiny", "aggregate": "sum", "type": "quantitative"},
            color={"field": "k", "type": "nominal"},
        ),
    },
    "dates": {
        "mark": {"type": "line", "point": True},
        "encoding": _enc(
            {"field": "day", "type": "temporal"},
            {"field": "v", "aggregate": "median", "type": "quantitative"},
        ),
    },
    "arc": {
        "mark": "arc",
        "encoding": {"theta": {"aggregate": "count"}, "color": {"field": "k", "type": "nominal"}},
    },
    "int32 sum": {
        "mark": "bar",
        "encoding": _enc(
            {"field": "g", "type": "ordinal"},
            {"field": "small", "aggregate": "sum"},
            color={"field": "k", "type": "nominal"},
        ),
    },
    "small values": {
        "mark": "bar",
        "encoding": _enc(
            {"field": "g", "type": "ordinal"},
            {"field": "tiny", "aggregate": "mean", "type": "quantitative"},
        ),
    },
}


@pytest.fixture
def unreachable(monkeypatch):
    """Views outside an editor, which no selection can reach."""
    monkeypatch.setattr(VegaLite, "_selectable", lambda self, spec: False)


def _view(data, spec, *, pushdown=True, monkeypatch=None, filters=None):
    if not pushdown:
        monkeypatch.setattr(vegalite, "plan_aggregate", lambda *a, **k: None)
    view = VegaLite(data=data, spec=spec)
    if filters:
        view.__flowdash_apply_filters__(filters)
    if not pushdown:
        monkeypatch.undo()
    return view


def _scene(view):
    data = view._pane.get_root().data_sources["data"].data
    records = pd.DataFrame(data).astype(object)
    records = records.where(records.notna(), None).to_dict("records")
    spec = {**view._pane.object, "width": 300, "height": 200, "data": {"values": records}}
    return vl.vegalite_to_scenegraph(spec)["scenegraph"]


def _rounded(node):
    if isinstance(node, float):
        return round(node, 6)
    if isinstance(node, dict):
        return {k: _rounded(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_rounded(v) for v in node]
    return node


def _ordered(node):
    """Sort each mark's items: Vega emits groups in row order, the source by key.

    Only charts whose groups never overlap are pushed down, so the order of
    their items does not change what is drawn.
    """
    if isinstance(node, dict):
        node = {k: _ordered(v) for k, v in node.items()}
        if "marktype" in node and isinstance(node.get("items"), list):
            node["items"] = sorted(
                node["items"],
                key=lambda item: json.dumps(_rounded(item), sort_keys=True, default=str),
            )
        return node
    if isinstance(node, list):
        return [_ordered(v) for v in node]
    return node


def _same(a, b, path="scene"):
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


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("name", list(SPECS))
def test_pushed_down_aggregates_draw_the_same_chart(name, backend, monkeypatch, unreachable):
    spec = SPECS[name]
    pushed = _view(_source(backend), spec)
    raw = _view(_source(backend), spec, pushdown=False, monkeypatch=monkeypatch)
    assert raw._aggregate is None
    if name == "dates" and backend == "pandas":
        # pandas holds dates as datetimes, whose milliseconds Vega's keys drop.
        assert pushed._aggregate is None
    else:
        assert pushed._aggregate is not None
        assert _rows_shipped(pushed) < _rows_shipped(raw) == 600
    assert pushed._pane.object.get("config") == raw._pane.object.get("config")
    _same(_ordered(_scene(pushed)), _ordered(_scene(raw)))


@pytest.mark.parametrize("backend", BACKENDS)
def test_global_filters_aggregate_only_the_rows_they_keep(backend, monkeypatch, unreachable):
    spec = SPECS["heatmap"]
    filters = {"g": Predicate("g", "range", (1, 3)), "k": Predicate("k", "in", ("a", "d"))}
    pushed = _view(_source(backend), spec, filters=filters)
    raw = _view(_source(backend), spec, pushdown=False, monkeypatch=monkeypatch, filters=filters)
    assert pushed._aggregate is not None
    _same(_ordered(_scene(pushed)), _ordered(_scene(raw)))


@pytest.mark.parametrize(
    "spec",
    [
        # Vega groups 1 and "1" together in an object column.
        {"mark": "bar", "encoding": _enc({"field": "mixed"}, {"field": "v", "aggregate": "mean"})},
        # Float keys hold NaN and -0, which Vega's string keys merge.
        {
            "mark": "bar",
            "encoding": _enc({"field": "v", "type": "ordinal"}, {"aggregate": "count"}),
        },
        {
            "mark": "bar",
            "transform": [{"calculate": "datum.v * 2", "as": "w"}],
            "encoding": _enc({"field": "g"}, {"field": "w", "aggregate": "mean"}),
        },
        # Points of several colors can overlap, drawn in row order.
        {
            "mark": "point",
            "encoding": _enc(
                {"field": "g"}, {"field": "v", "aggregate": "mean"}, color={"field": "k"}
            ),
        },
        {
            "mark": "bar",
            "encoding": _enc({"field": "g", "sort": "-y"}, {"field": "v", "aggregate": "mean"}),
        },
        {
            "mark": "bar",
            "encoding": _enc(
                {"field": "g"},
                {"field": "v", "aggregate": "mean"},
                tooltip={"field": "v", "aggregate": "max"},
            ),
        },
        {"mark": "bar", "encoding": _enc({"field": "g"}, {"field": "v", "aggregate": "q1"})},
        {
            "mark": "bar",
            "encoding": _enc({"field": "g", "timeUnit": "year"}, {"aggregate": "count"}),
        },
        {"mark": "boxplot", "encoding": _enc({"field": "g"}, {"field": "v", "aggregate": "mean"})},
        {
            "mark": "bar",
            "params": [{"name": "brush", "select": "interval"}],
            "encoding": _enc({"field": "g"}, {"field": "v", "aggregate": "mean"}),
        },
    ],
)
def test_charts_vega_could_group_differently_keep_the_raw_rows(spec, unreachable):
    frame = _polars().to_pandas()
    frame["mixed"] = pd.Series([1, "1"] * 300, dtype=object)
    view = VegaLite(data=frame, spec=spec)
    assert view._aggregate is None


def test_keys_vega_would_merge_keep_the_raw_rows(unreachable):
    # Vega's group key is String(value): the text "null" and a null collide.
    frame = pd.DataFrame(
        {"k": pd.array(["null", None, "a"], dtype="string"), "v": [1.0, 2.0, 3.0]}
    )
    view = VegaLite(data=frame, spec=SPECS["nullable key"])
    assert view._aggregate is None
    assert _rows_shipped(view) == 3


def test_standalone_charts_keep_the_raw_rows():
    # Anything may apply selections to a view outside an editor.
    assert VegaLite(data=_polars(), spec=SPECS["heatmap"])._aggregate is None


_BY_STATE = {
    "mark": "bar",
    "encoding": _enc({"field": "state"}, {"field": "mw", "aggregate": "mean"}),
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


@pytest.mark.parametrize("backend", ["pandas", "polars-lazy", "duckdb"])
def test_aggregates_cover_every_row_beyond_the_row_limit(backend, monkeypatch, unreachable):
    n = 150_000
    rng = np.random.default_rng(1)
    frame = pl.DataFrame({"g": rng.integers(0, 50, n), "v": rng.normal(size=n)})
    spec = {
        "mark": "bar",
        "encoding": _enc({"field": "g", "type": "ordinal"}, {"field": "v", "aggregate": "mean"}),
    }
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
