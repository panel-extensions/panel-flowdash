"""Tests for panel_flowdash.queryable: protocol, NarwhalsQueryable, delivery, and global filters."""

from __future__ import annotations

import ast
import datetime as dt
import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import narwhals as nw
import numpy as np
import pandas as pd
import panel as pn
import param
import pyarrow as pa
import pytest
from panel.viewable import Viewer

from panel_flowdash import (
    Box,
    Circle,
    ColumnMeta,
    FlowDash,
    NarwhalsQueryable,
    Polygon,
    Predicate,
    Queryable,
    Selection,
    UnappliedFilter,
    as_queryable,
    columns_of,
    is_queryable,
    queryable as queryable_module,
    register,
    register_queryable_adapter,
)
from panel_flowdash.agent import DashboardOps
from panel_flowdash.global_filters import (
    FilterTarget,
    column_options,
    column_span,
    filter_frame,
    filter_frame_checked,
    skipped_filters,
)
from panel_flowdash.port_types import port_types_compatible, single_number
from panel_flowdash.queryable import (
    _ADAPTERS,
    _implements_queryable,
    _port_adapts_queryable,
    accepts_queryable_delivery,
    deliver_for_port,
    deliver_inputs,
    delivery_kind,
    is_table,
    pandas_table,
    queryable_dataset,
    queryable_span,
    to_pandas_frame,
    try_as_queryable,
)
from panel_flowdash.transforms import Column, Filter, Group, Head, Sort, apply_transform
from panel_flowdash.ui.global_filters import FilterBar
from tests._helpers.collect import collect_garbage

BASE_ROWS: dict[str, list[Any]] = {
    "state": ["TX", "OK", "TX", "CA", None],
    "year": [2001, 2005, 2010, 2020, 2021],
    "mw": [1.0, 2.5, 3.0, 4.5, 5.0],
    "active": [True, False, True, True, False],
    "day": [
        dt.date(2025, 1, 1),
        dt.date(2025, 1, 2),
        dt.date(2025, 1, 3),
        dt.date(2025, 1, 4),
        dt.date(2025, 1, 5),
    ],
    "ts": [
        dt.datetime(2025, 1, 1, 0, 0),
        dt.datetime(2025, 1, 2, 0, 0),
        dt.datetime(2025, 1, 3, 0, 0),
        dt.datetime(2025, 1, 4, 0, 0),
        dt.datetime(2025, 1, 5, 0, 0),
    ],
}


def _make_backend_frame(backend: str):
    if backend == "pandas":
        df = pd.DataFrame(BASE_ROWS)
        df["ts"] = pd.to_datetime(df["ts"])
        return df
    if backend == "polars_eager":
        pl = pytest.importorskip("polars")
        return pl.DataFrame(BASE_ROWS)
    if backend == "polars_lazy":
        pl = pytest.importorskip("polars")
        return pl.LazyFrame(BASE_ROWS)
    if backend == "pyarrow":
        pa = pytest.importorskip("pyarrow")
        return pa.table(BASE_ROWS)
    if backend == "duckdb":
        import warnings

        duckdb = pytest.importorskip("duckdb")
        pa = pytest.importorskip("pyarrow")
        rel = duckdb.from_arrow(pa.table(BASE_ROWS))
        # Narwhals < 2.15 imports duckdb.typing, which DuckDB 1.4+ deprecates.
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message=".*duckdb\\.typing.*", category=DeprecationWarning
            )
            nw.from_native(rel)
        return rel
    if backend == "narwhals_eager":
        df = pd.DataFrame(BASE_ROWS)
        df["ts"] = pd.to_datetime(df["ts"])
        return nw.from_native(df)
    if backend == "narwhals_lazy":
        pl = pytest.importorskip("polars")
        return nw.from_native(pl.LazyFrame(BASE_ROWS))
    raise AssertionError(f"Unknown backend: {backend}")


ALL_BACKENDS = [
    "pandas",
    "polars_eager",
    "polars_lazy",
    "pyarrow",
    "duckdb",
    "narwhals_eager",
    "narwhals_lazy",
]


@pytest.fixture(params=ALL_BACKENDS)
def backend_frame(request):
    return request.param, _make_backend_frame(request.param)


def _table_case(kind: str) -> Any:
    data = {"n": [1, 2]}
    if kind == "pandas":
        return pd.DataFrame(data)
    if kind == "pandas subclass":
        return type("Sub", (pd.DataFrame,), {})(data)
    if kind == "narwhals":
        return nw.from_native(pd.DataFrame(data))
    if kind == "narwhals lazy":
        return nw.from_native(pd.DataFrame(data)).lazy()
    if kind == "queryable":
        return NarwhalsQueryable(pd.DataFrame(data))
    if kind == "series":
        return pd.Series(data["n"])
    if kind in ("records", "none"):
        return [data] if kind == "records" else None
    module = pytest.importorskip(kind.split()[0])
    if kind == "pyarrow":
        return module.table(data)
    return module.LazyFrame(data) if kind == "polars lazy" else module.DataFrame(data)


@pytest.mark.parametrize(
    "kind, table",
    [
        ("pandas", True),
        ("pandas subclass", True),
        ("polars", True),
        ("pyarrow", True),
        ("narwhals", True),
        ("polars lazy", False),
        ("narwhals lazy", False),
        ("queryable", False),
        ("series", False),
        ("records", False),
        ("none", False),
    ],
)
def test_is_table_holds_for_in_memory_frames_only(kind, table):
    value = _table_case(kind)
    assert is_table(value) is table
    if table:
        frame = pandas_table(value)
        assert isinstance(frame, pd.DataFrame) and frame["n"].tolist() == [1, 2]
        assert frame is value or kind not in ("pandas", "pandas subclass")
    else:
        with pytest.raises(TypeError):
            pandas_table(value)


class TestProtocolAndTypes:
    def test_no_lumen_import_in_queryable(self):
        path = Path(__file__).parent.parent / "src" / "panel_flowdash" / "queryable.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith("lumen") for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("lumen")

    def test_minimal_custom_queryable_satisfies_protocol_without_to_dataset(self):
        class MinimalQueryable:
            def schema(self) -> dict[str, ColumnMeta]:
                return {"x": ColumnMeta("x", "int64", kind="integer")}

            def distinct_values(self, col: str, limit: int = 200) -> list[Any]:
                return [1, 2][:limit]

            def apply_filters(self, predicates: Sequence[Predicate]):
                return self, []

            def to_frame(self, *, limit: int | None = None) -> nw.DataFrame[Any]:
                return nw.from_native(pd.DataFrame({"x": [1, 2][:limit]}))

        q = MinimalQueryable()
        assert isinstance(q, Queryable)
        assert is_queryable(q)
        assert as_queryable(q) is q
        assert queryable_dataset(q) is None
        assert queryable_span(q, "x") == (1, 2)

    def test_as_queryable_refuses_unsupported_objects(self):
        assert not is_queryable(None)
        assert not is_queryable(42)
        assert not is_queryable("hello")
        assert not is_queryable({"a": [1, 2]})
        assert try_as_queryable([1, 2, 3]) is None
        with pytest.raises(TypeError, match="Cannot adapt"):
            as_queryable({"a": 1})

    def test_register_queryable_adapter(self, monkeypatch):
        monkeypatch.setattr("panel_flowdash.queryable._ADAPTERS", list(_ADAPTERS))

        class FakeGrid:
            def __init__(self, coords):
                self.coords = coords

        class FakeGridQueryable:
            def __init__(self, grid):
                self.grid = grid

            def schema(self):
                return {
                    "lat": ColumnMeta(
                        "lat",
                        "float64",
                        label="Latitude",
                        kind="number",
                        units="deg",
                        role="dimension",
                    )
                }

            def distinct_values(self, col, limit=200):
                return list(self.grid.coords)[:limit]

            def apply_filters(self, predicates):
                return self, []

            def to_frame(self, *, limit=None):
                return nw.from_native(pd.DataFrame({"lat": self.grid.coords[:limit]}))

            def to_dataset(self):
                return self.grid

        register_queryable_adapter(
            lambda obj: FakeGridQueryable(obj) if isinstance(obj, FakeGrid) else None
        )
        grid = FakeGrid([10.0, 20.0, 30.0])
        assert is_queryable(grid)
        q = as_queryable(grid)
        assert isinstance(q, FakeGridQueryable)
        assert q.schema()["lat"].role == "dimension"
        assert q.schema()["lat"].units == "deg"
        assert queryable_dataset(q) is grid

    def test_predicate_ops_and_round_trip(self):
        cases = [
            Predicate("x", "eq", 5),
            Predicate("x", "eq", (5,)),
            Predicate("x", "eq", 45.2, nearest=True),
            Predicate("x", "ne", "a"),
            Predicate("x", "lt", 10),
            Predicate("x", "le", 10),
            Predicate("x", "gt", 1),
            Predicate("x", "ge", 1),
            Predicate("x", "in", ("A", "B")),
            Predicate("x", "in", (10.0, 20.0), nearest=True),
            Predicate("x", "not_in", ("Z",)),
            Predicate("x", "range", (1, 10), closed="both"),
            Predicate("x", "range", (1, 10), closed="left"),
            Predicate("x", "range", (1, 10), closed="right"),
            Predicate("x", "range", (1, 10), closed="neither"),
            Predicate("x", "is_null"),
            Predicate("x", "is_not_null"),
            Predicate("x", "contains", "sub"),
        ]
        assert cases[0] == cases[1]
        assert cases[0].column == "x"
        assert cases[0].value == 5
        assert cases[2].nearest is True
        assert "(nearest)" in str(cases[2])
        assert cases[15].value is None
        assert str(cases[15]) == "x is null"
        assert str(cases[16]) == "x is not null"
        assert str(cases[17]) == "x contains sub"
        assert str(cases[13]) == "1 < x <= 10"
        assert str(cases[14]) == "1 < x < 10"

        for p in cases:
            payload = json.loads(json.dumps(p.to_dict()))
            assert Predicate.from_dict(payload) == p
            if not p.nearest:
                assert "nearest" not in payload

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"op": "bogus", "values": (1,)},
            {"op": "range", "values": (1, 2), "closed": "bad"},
            {"op": "range", "values": (1, 2), "nearest": True},
            {"op": "is_null", "values": (1,)},
            {"op": "eq", "values": (1, 2)},
            {"op": "in", "values": "TX"},
            {"op": "range", "values": (1,)},
        ],
    )
    def test_invalid_predicate_arguments_raise(self, kwargs):
        with pytest.raises(ValueError):
            Predicate("col", **kwargs)


@pytest.mark.parametrize(
    "shape, years",
    [
        (Box(2010, 3, 2001, 1), [2001, 2005, 2010]),
        (Circle(2005, 2.5, 5), [2001, 2005]),
        (Polygon([(2000, 0), (2000, 5), (2012, 0)]), [2001, 2005]),
        (
            Polygon([[(2000, 0), (2000, 3), (2003, 0)], [(2019, 4), (2022, 4), (2019, 7)]]),
            [2001, 2020],
        ),
    ],
)
def test_within_round_trip_and_push_down(backend_frame, shape, years):
    _, raw = backend_frame
    q = as_queryable(raw)
    assert "within" in q.predicate_ops()
    p = Predicate("year", "within", (shape,), y="mw")
    assert p.fields == ("year", "mw")
    assert "closed" not in p.to_dict()
    selection = Selection((p,))
    assert selection.fields == ["year", "mw"]
    restored = Selection.from_dict(json.loads(json.dumps(selection.to_dict())))
    assert hash(restored) == hash(selection)
    assert restored == selection
    filtered, skipped = q.apply_filters([*restored.predicates, Predicate("year", "ge", 2001)])
    assert not skipped
    assert filtered.is_lazy == q.is_lazy
    assert filtered.schema().keys() == q.schema().keys()
    assert filtered.to_frame()["year"].to_list() == years


@pytest.mark.parametrize("spatial", [False, True])
def test_duckdb_within_uses_loaded_extension_and_quotes_columns(spatial):
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as con:
        if spatial:
            if not con.sql(
                "SELECT installed FROM duckdb_extensions() WHERE extension_name='spatial'"
            ).fetchall()[0][0]:
                pytest.skip("DuckDB spatial not installed")
            con.load_extension("spatial")
        data = pd.DataFrame({'a"b': [0, 1, 2, 3, 1, None], "select": [0, 1, 2, 0, 0, 1]})
        q = as_queryable(con.from_df(data))
        p = Predicate('a"b', "within", Polygon([(0, 0), (4, 0), (0, 4)]), y="select")
        filtered, skipped = q.apply_filters([p])
        assert not skipped
        sql = filtered.to_native().sql_query().lower()
        assert ("st_contains" in sql) == spatial
        assert "between" in sql
        assert filtered.to_native().fetchall() == [(1.0, 1)]


def test_duckdb_portable_sql_handles_large_polygon():
    duckdb = pytest.importorskip("duckdb")
    angles = np.linspace(0, 2 * np.pi, 2000, endpoint=False)
    ring = np.column_stack((np.cos(angles), np.sin(angles)))
    with duckdb.connect() as con:
        q = as_queryable(con.sql("SELECT * FROM (VALUES (0, 0), (1, 0), (2, 0)) t(x, y)"))
        filtered, skipped = q.apply_filters([Predicate("x", "within", Polygon(ring), y="y")])
        assert not skipped
        assert filtered.to_native().fetchall() == [(0, 0)]


def test_polygon_limits_total_edges_across_rings():
    angles = np.linspace(0, 2 * np.pi, 1025, endpoint=False)
    ring = np.column_stack((np.cos(angles), np.sin(angles)))
    with pytest.raises(ValueError, match="2048"):
        Polygon([ring, ring + 3])


def test_duckdb_fractional_edges_do_not_overflow_integer_coordinates():
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as con:
        q = as_queryable(con.sql("SELECT 4000 AS x, 500 AS y"))
        polygon = Polygon(
            [
                (3750.134252221524, 250.9503286906808),
                (4250.789239847529, 250.86616487522),
                (4000.5, 750.1146473495951),
            ]
        )
        filtered, skipped = q.apply_filters([Predicate("x", "within", polygon, y="y")])
        assert not skipped
        assert filtered.to_native().fetchall() == [(4000, 500)]


def test_lazy_ibis_does_not_advertise_within(monkeypatch):
    pl = pytest.importorskip("polars")
    q = as_queryable(pl.LazyFrame({"x": [1], "y": [2]}))
    monkeypatch.setattr(nw.LazyFrame, "implementation", nw.Implementation.IBIS)
    assert "within" not in q.predicate_ops()
    filtered, skipped = q.apply_filters([Predicate("x", "within", Box(0, 0, 2, 2), y="y")])
    assert filtered is q
    assert skipped == [UnappliedFilter("x", "this source cannot test points within a shape")]


def test_within_refused_without_backend_opt_in():
    q = TrackingQueryable(pd.DataFrame(BASE_ROWS))
    p = Predicate("year", "within", (Box(2000, 0, 2010, 4),), y="mw")
    with pytest.raises(ValueError, match="cannot test points"):
        Selection((p,)).filter(q)
    other = Predicate("year", "gt", 2005)
    _, problems = filter_frame_checked(q, {"year": other}, selection_predicates=[p])
    assert "cannot test points" in problems["year"]
    assert [call for call in q.log if call[0] != "schema"] == [("apply_filters", [other])]


def test_within_mask_skips_nulls_edges_and_outside_bbox(monkeypatch):
    import shapely

    frame = pd.DataFrame({"x": [1, 2, 0, None, 100], "y": [1, 2, 0, 0, 1]}, index=[9, 8, 7, 6, 5])
    p = Predicate("x", "within", Polygon([(0, 0), (4, 0), (0, 4)]), y="y")
    contains = shapely.contains_xy

    def check(geometry, x, y):
        assert list(x) == [1, 2, 0]
        return contains(geometry, x, y)

    monkeypatch.setattr(shapely, "contains_xy", check)
    assert list(Selection((p,)).filter(frame).index) == [9]
    assert list(as_queryable(frame).apply_filters([p])[0].to_native().index) == [9]
    for y in ("absent", "label"):
        _, skipped = as_queryable(frame.assign(label="bad")).apply_filters(
            [Predicate("x", "within", p.values, y=y)]
        )
        assert skipped[0].column == y


@pytest.mark.parametrize("shape", [{"type": "Box"}, {"type": "Circle", "coordinates": None}])
def test_malformed_saved_shape_raises_value_error(shape):
    with pytest.raises(ValueError, match="Malformed selection shape"):
        Predicate.from_dict({"field": "x", "y": "y", "op": "within", "values": [shape]})


def test_within_rejects_malformed_shapes_and_fields():
    with pytest.raises(ValueError, match="second field"):
        Predicate("x", "within", Box(0, 0, 1, 1))
    with pytest.raises(ValueError, match="one Box"):
        Predicate("x", "within", "bad", y="y")
    with pytest.raises(ValueError, match="finite"):
        Polygon([(0, 0), (1, 1), (2, float("nan"))])
    with pytest.raises(ValueError, match="negative"):
        Circle(0, 0, -1)


@pytest.mark.parametrize(
    "value", ["9007199254740993", "+9.007199254740993e15", Decimal("9007199254740993")]
)
@pytest.mark.parametrize("op", ["eq", "in"])
def test_filter_exact_nullable_integer_id(value, op):
    frame = pd.DataFrame({"id": pd.array([2**53, 2**53 + 1, None], dtype="Int64")})
    filtered, skipped = as_queryable(frame).apply_filters([Predicate("id", op, (value,))])
    assert not skipped
    assert filtered.to_native().id.tolist() == [2**53 + 1]


@pytest.mark.parametrize(
    "value",
    [
        "NaN",
        "inf",
        float("inf"),
        float("nan"),
        np.float32("inf"),
        np.float32("nan"),
        pa.scalar(float("nan")),
        pa.scalar(float("inf")),
        pa.scalar(float("-inf")),
        Decimal("-Infinity"),
        True,
    ],
)
def test_invalid_numeric_filter_does_not_match_null_rows(value):
    q = as_queryable(pd.DataFrame({"x": [1.0, None]}))
    pred = Predicate("x", "eq", value)
    with pytest.raises(ValueError, match="holds numbers"):
        queryable_module.coerce_values(pred, "number")
    filtered, skipped = q.apply_filters([pred])
    assert [s.column for s in skipped] == ["x"]
    assert filtered is q


@pytest.mark.parametrize(
    "value",
    [
        "2025-01-01T00:00:00.000000001Z",
        "2025-01-01T00:00:00,000000001Z",
        np.datetime64("2025-01-01T00:00:00.000000001"),
        pd.Timestamp("2024-12-31T19:00:00.000000001-05:00"),
    ],
)
def test_filter_preserves_nanoseconds_through_predicate_round_trip(value):
    times = pd.date_range("2025-01-01", periods=2, freq="ns", tz="UTC")
    q = as_queryable(pd.DataFrame({"time": times}))
    pred = Predicate.from_dict(Predicate("time", "eq", value).to_dict())
    filtered, skipped = q.apply_filters([pred])
    assert not skipped
    assert filtered.to_native().time.tolist() == [times[1]]


@pytest.fixture(params=["pandas", "polars", "duckdb", "pyarrow"])
def native_frame(request):
    if request.param == "polars":
        return pytest.importorskip("polars").from_pandas
    if request.param == "duckdb":
        return pytest.importorskip("duckdb").from_df
    if request.param == "pyarrow":
        return pa.Table.from_pandas
    return lambda frame: frame


@pytest.mark.parametrize("value", ["1e100", "9999999999999999999999999999", "1.5", Decimal("1.5")])
@pytest.mark.parametrize("op", ["eq", "gt", "in", "range"])
def test_integer_filters_handle_extreme_and_fractional_values(native_frame, op, value):
    q = as_queryable(native_frame(pd.DataFrame({"id": [1, 2, 3]})))
    values = (value, 2) if op == "range" else (value,)
    filtered, skipped = q.apply_filters([Predicate("id", op, values)])
    if Decimal(value) > 2**63 - 1:
        assert skipped == [UnappliedFilter("id", "number outside the column's finite range")]
        assert filtered is q
    else:
        assert not skipped
        expected = {"eq": [], "gt": [2, 3], "in": [], "range": [2]}
        assert filtered.to_frame()["id"].to_list() == expected[op]


@pytest.mark.parametrize("value", ["1e100", "1e-100", "1000", "1.201", "1.2000"])
@pytest.mark.parametrize("backend", ["pyarrow", "polars"])
def test_decimal_filter_respects_precision_and_scale(backend, value):
    frame = pa.table({"price": pa.array([Decimal("1.20")], type=pa.decimal128(5, 2))})
    if backend == "polars":
        frame = pytest.importorskip("polars").from_arrow(frame)
    q = as_queryable(frame)
    filtered, skipped = q.apply_filters([Predicate("price", "eq", value)])
    if value == "1.2000":
        assert not skipped
        assert filtered.to_frame()["price"].to_list() == [Decimal("1.20")]
    else:
        assert skipped == [UnappliedFilter("price", "number outside the column's finite range")]
        assert filtered is q


@pytest.mark.parametrize(
    "predicate, expected",
    [
        (Predicate("n", "range", ("-1.5", "1.5"), closed="neither"), [-1, 0, 1]),
        (Predicate("n", "le", "-0.1"), [-2, -1]),
        (Predicate("n", "ge", "-0.1"), [0, 1, 2]),
        (Predicate("n", "lt", "1.0000000000000001"), [-2, -1, 0, 1]),
        (Predicate("n", "in", (1, "1.5", None)), [1, None]),
        (Predicate("n", "not_in", ("1.5",)), [-2, -1, 0, 1, 2]),
        (Predicate("n", "ne", "1.5"), [-2, -1, 0, 1, 2]),
    ],
)
def test_fractional_integer_filters_preserve_bounds_and_nulls(predicate, expected):
    q = as_queryable(pa.table({"n": [-2, -1, 0, 1, 2, None]}))
    filtered, skipped = q.apply_filters([predicate])
    assert not skipped
    assert filtered.to_frame()["n"].to_list() == expected


@pytest.mark.parametrize("dtype, value", [("int8", -129), ("uint8", -1), ("uint16", 65536)])
def test_integer_filter_checks_column_width_and_sign(dtype, value):
    q = as_queryable(pd.DataFrame({"id": np.array([1, 2], dtype=dtype)}))
    filtered, skipped = q.apply_filters([Predicate("id", "eq", value)])
    assert skipped == [UnappliedFilter("id", "number outside the column's finite range")]
    assert filtered is q


@pytest.mark.parametrize("op", ["eq", "in", "range", "not_in"])
def test_filter_nanosecond_rows_on_native_backends(native_frame, op):
    times = pd.date_range("2025-01-01", periods=3, freq="ns")
    frame = native_frame(pd.DataFrame({"time": [*times, pd.NaT], "id": [1, 2, 3, 4]}))
    values = (times[1],) * (2 if op == "range" else 1)
    filtered, skipped = as_queryable(frame).apply_filters([Predicate("time", op, values)])
    assert not skipped
    assert filtered.to_frame()["id"].to_list() == ([1, 3] if op == "not_in" else [2])


def test_coerce_values_preserves_decimals_and_timezone():
    from panel_flowdash import coerce_values

    assert coerce_values(Predicate("x", "range", ("-1.0000000000000001", None)), "number") == (
        Decimal("-1.0000000000000001"),
        None,
    )
    moment = "2025-01-01T00:00:00.000000001+02:00"
    (stamp,) = coerce_values(Predicate("time", "eq", moment), "datetime")
    assert stamp.isoformat() == moment


@pytest.mark.parametrize(
    ("pred", "expected"),
    [
        (Predicate("flag", "in", ("true",)), None),
        (Predicate("label", "range", ("a", "b")), [1, 2]),
        (Predicate("n", "gt", 2), [3, 4]),
    ],
)
def test_queryable_filter_target_matches_view_and_backend(pred, expected):
    from panel_flowdash import QueryableFilterTarget
    from panel_flowdash.views.table import Table

    data = pd.DataFrame(
        {"flag": [True, False, True, False], "label": list("abcd"), "n": [1, 2, 3, 4]}
    )
    q = as_queryable(data)

    class Target(QueryableFilterTarget):
        def _input_queryable(self):
            return q

    target = Target()
    view = Table(data=data)
    assert target.__flowdash_columns__() == list(data.columns)
    assert target.__flowdash_column_values__("n") == (1, 4)
    assert target.__flowdash_column_values__("label") == list("abcd")
    filters = {pred.column: pred}
    filtered, errors = q.apply_filters([pred])
    skipped = target.__flowdash_apply_filters__(filters)
    assert skipped == view.__flowdash_apply_filters__(filters)
    assert (skipped or {}) == {e.column: e.reason for e in errors}
    assert bool(skipped) == (expected is None)
    for frame in (filtered.to_frame(), target.filtered_queryable.to_frame(), view._last_frame):
        assert frame["n"].to_list() == (expected or [1, 2, 3, 4])
    target.__flowdash_apply_filters__({})
    assert target.filtered_queryable is q
    view.data = "invalid"
    assert view.filtered_queryable is None


class TestNarwhalsQueryableConformance:
    def test_schema_distinct_values_and_span(self, backend_frame):
        name, raw = backend_frame
        q = as_queryable(raw)
        assert isinstance(q, NarwhalsQueryable)
        assert isinstance(q, Queryable)
        assert q.to_dataset() is None

        schema = q.schema()
        assert list(schema) == ["state", "year", "mw", "active", "day", "ts"]
        assert schema["state"].kind == "string"
        assert schema["year"].kind == "integer"
        assert schema["mw"].kind == "number"
        assert schema["active"].kind == "boolean"
        assert schema["day"].kind == "date"
        assert schema["ts"].kind == "datetime"

        assert q.distinct_values("state") == ["CA", "OK", "TX"]
        assert len(q.distinct_values("year", limit=2)) == 2
        assert q.distinct_values("year", limit=0) == []
        with pytest.raises(KeyError):
            q.distinct_values("missing")

        assert q.column_span("year") == (2001, 2021)
        assert q.column_span("mw") == (1.0, 5.0)
        assert q.column_span("day") == (dt.date(2025, 1, 1), dt.date(2025, 1, 5))
        assert q.column_span("ts") == (dt.datetime(2025, 1, 1), dt.datetime(2025, 1, 5))
        assert q.column_span("state") is None
        assert q.column_span("active") is None

        if name in ("polars_lazy", "duckdb", "narwhals_lazy"):
            assert q.is_lazy

    def test_filter_operations_and_immutability(self, backend_frame):
        name, raw = backend_frame
        q = as_queryable(raw)

        def years(preds):
            fq, unapplied = q.apply_filters(preds)
            assert unapplied == []
            if name in ("polars_lazy", "duckdb", "narwhals_lazy"):
                assert fq.is_lazy
            return sorted(fq.to_frame()["year"].to_list())

        assert years([Predicate("state", "eq", "TX")]) == [2001, 2010]
        assert years([Predicate("state", "ne", "TX")]) == [2005, 2020]
        assert years([Predicate("state", "in", ("OK", "CA"))]) == [2005, 2020]
        assert years([Predicate("state", "in", ())]) == []
        assert years([Predicate("state", "not_in", ("TX", "OK"))]) == [2020]
        assert years([Predicate("state", "is_null")]) == [2021]
        assert years([Predicate("state", "is_not_null")]) == [2001, 2005, 2010, 2020]
        assert years([Predicate("state", "contains", "T")]) == [2001, 2010]
        assert years([Predicate("year", "lt", 2010)]) == [2001, 2005]
        assert years([Predicate("year", "le", 2010)]) == [2001, 2005, 2010]
        assert years([Predicate("year", "gt", 2010)]) == [2020, 2021]
        assert years([Predicate("year", "ge", 2010)]) == [2010, 2020, 2021]
        assert years([Predicate("year", "range", (2005, 2020), closed="both")]) == [
            2005,
            2010,
            2020,
        ]
        assert years([Predicate("year", "range", (2005, 2020), closed="left")]) == [2005, 2010]
        assert years([Predicate("year", "range", (2005, 2020), closed="right")]) == [2010, 2020]
        assert years([Predicate("year", "range", (2005, 2020), closed="neither")]) == [2010]
        assert years([Predicate("year", "range", (None, 2005))]) == [2001, 2005]
        assert years([Predicate("year", "range", (2020, None))]) == [2020, 2021]
        assert years([Predicate("active", "eq", True)]) == [2001, 2010, 2020]
        assert years([Predicate("day", "range", ("2025-01-02", "2025-01-04"))]) == [
            2005,
            2010,
            2020,
        ]
        assert years([Predicate("ts", "range", ("2025-01-02", "2025-01-04"))]) == [
            2005,
            2010,
            2020,
        ]
        assert years([Predicate("year", "range", ("2005", "2010"))]) == [2005, 2010]

        # Original queryable is never mutated.
        assert len(q.to_frame()) == 5
        limited = q.to_frame(limit=2)
        assert isinstance(limited, nw.DataFrame)
        assert len(limited) == 2
        with pytest.raises(ValueError, match="non-negative"):
            q.to_frame(limit=-1)

    def test_unapplied_filters_returned_without_failing(self, backend_frame):
        _, raw = backend_frame
        q = as_queryable(raw)
        filtered, unapplied = q.apply_filters(
            [
                Predicate("state", "in", ("TX",)),
                Predicate("missing_col", "eq", 1),
                Predicate("state", "range", (1, 10)),
                Predicate("year", "eq", 2001, nearest=True),
            ]
        )
        assert sorted(filtered.to_frame()["year"].to_list()) == [2001, 2010]
        assert [(u.column, u.reason) for u in unapplied] == [
            ("missing_col", "no column 'missing_col'"),
            ("state", "holds text, which a range of numbers or dates cannot compare"),
            ("year", "nearest matching is only supported on gridded coordinates"),
        ]

    def test_to_pandas_delivery_and_zero_copy_for_pandas(self, backend_frame):
        name, raw = backend_frame
        delivered = to_pandas_frame(raw)
        assert isinstance(delivered, pd.DataFrame)
        assert len(delivered) == 5
        if name == "pandas":
            assert delivered is raw
            assert NarwhalsQueryable(raw).to_frame().to_pandas() is raw

    def test_null_semantics_aligned_across_backends_and_predicate_mask(self, backend_frame):
        _, raw = backend_frame
        q = as_queryable(raw)
        pd_df = pd.DataFrame(BASE_ROWS)
        pd_df["ts"] = pd.to_datetime(pd_df["ts"])

        cases = [
            (Predicate("state", "ne", "TX"), [2005, 2020]),
            (Predicate("state", "ne", None), [2001, 2005, 2010, 2020]),
            (Predicate("state", "eq", None), [2021]),
            (Predicate("state", "not_in", ()), [2001, 2005, 2010, 2020, 2021]),
            (Predicate("state", "in", ("TX", None)), [2001, 2010, 2021]),
            (Predicate("state", "in", (None,)), [2021]),
            (Predicate("state", "not_in", ("TX", None)), [2005, 2020]),
            (Predicate("state", "not_in", (None,)), [2001, 2005, 2010, 2020]),
        ]
        for pred, expected in cases:
            fq, unapplied = q.apply_filters([pred])
            assert unapplied == [], f"Unexpected unapplied for {pred}"
            assert sorted(fq.to_frame()["year"].to_list()) == expected
            assert sorted(pd_df[pred.mask(pd_df)]["year"].tolist()) == expected
            assert sorted(Selection((pred,)).filter(pd_df)["year"].tolist()) == expected

    def test_ordering_predicate_with_none_rejected_without_warnings(self, backend_frame):
        import warnings

        _, raw = backend_frame
        q = as_queryable(raw)
        for op in ("lt", "le", "gt", "ge"):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                _, unapplied = q.apply_filters([Predicate("year", op, None)])
            assert len(unapplied) == 1
            assert unapplied[0].column == "year"
            assert not any(issubclass(w.category, UserWarning) for w in caught)

    def test_non_string_categorical_and_polars_categorical_contains(self):
        int_cat = pd.DataFrame({"c": pd.Categorical([1, 2, 3])})
        fq, unapplied = NarwhalsQueryable(int_cat).apply_filters([Predicate("c", "in", (1, 2))])
        assert unapplied == []
        assert fq.to_frame()["c"].to_list() == [1, 2]

        ord_int_cat = pd.DataFrame({"c": pd.Categorical([1, 2, 3], ordered=True)})
        fq_ord, unapplied_ord = NarwhalsQueryable(ord_int_cat).apply_filters(
            [Predicate("c", "in", (2, 3))]
        )
        assert unapplied_ord == []
        assert fq_ord.to_frame()["c"].to_list() == [2, 3]

        str_cat = pd.DataFrame({"c": pd.Categorical(["1", "2", "3"])})
        fq_str, unapplied_str = NarwhalsQueryable(str_cat).apply_filters(
            [Predicate("c", "in", (1, 2))]
        )
        assert unapplied_str == []
        assert fq_str.to_frame()["c"].to_list() == ["1", "2"]

        pl = pytest.importorskip("polars")
        pl_cat = pl.DataFrame({"c": pl.Series(["alpha", "beta", None], dtype=pl.Categorical)})
        fq_pl, unapplied_pl = NarwhalsQueryable(pl_cat).apply_filters(
            [Predicate("c", "contains", "al")]
        )
        assert unapplied_pl == []
        assert fq_pl.to_frame()["c"].to_list() == ["alpha"]

    def test_polars_float_nan_excluded_from_distinct_values(self):
        pl = pytest.importorskip("polars")
        df = pl.DataFrame({"x": [1.0, float("nan"), 2.0, None]})
        q = NarwhalsQueryable(df)
        assert q.distinct_values("x") == [1.0, 2.0]
        assert q.distinct_values("x", limit=2) == [1.0, 2.0]

    def test_fixed_offset_timezone_filtering(self):
        from panel_flowdash.queryable import _zone

        assert _zone("UTC+02:00") == dt.timezone(dt.timedelta(hours=2))
        assert _zone("+05:30") == dt.timezone(dt.timedelta(hours=5, minutes=30))
        assert _zone("-0400") == dt.timezone(dt.timedelta(hours=-4))

        tz = dt.timezone(dt.timedelta(hours=2))
        df = pd.DataFrame({"ts": pd.date_range("2025-01-01", periods=3, tz=tz), "v": [1, 2, 3]})
        q = NarwhalsQueryable(df)
        # Naive datetime bound is interpreted as UTC (2025-01-02 02:00+02:00), matching Predicate.mask.
        p_naive = Predicate("ts", "ge", dt.datetime(2025, 1, 2))
        fq_naive, unapplied_naive = q.apply_filters([p_naive])
        assert unapplied_naive == []
        assert fq_naive.to_frame()["v"].to_list() == [3]
        assert df[p_naive.mask(df)]["v"].tolist() == [3]

        p_aware = Predicate("ts", "ge", "2025-01-02T00:00:00+02:00")
        fq_aware, unapplied_aware = q.apply_filters([p_aware])
        assert unapplied_aware == []
        assert fq_aware.to_frame()["v"].to_list() == [2, 3]
        assert df[p_aware.mask(df)]["v"].tolist() == [2, 3]

    def test_apply_filters_fails_closed_on_non_type_errors_and_sanitizes_reasons(
        self, monkeypatch
    ):
        df = pd.DataFrame({"x": [1, 2, 3]})
        q = NarwhalsQueryable(df)

        def boom(*_a, **_kw):
            raise PermissionError("secret table 'salaries' denied")

        monkeypatch.setattr(q._frame, "filter", boom)
        with pytest.raises(PermissionError, match="salaries"):
            q.apply_filters([Predicate("x", "eq", 1)])

        def type_fail(*_a, **_kw):
            raise TypeError("internal secret detail")

        monkeypatch.setattr(q._frame, "filter", type_fail)
        _, unapplied = q.apply_filters([Predicate("x", "eq", 1)])
        assert len(unapplied) == 1
        assert "internal secret detail" not in unapplied[0].reason
        assert unapplied[0].reason == "holds values the filter cannot be compared with"


class TestPortDelivery:
    def test_port_types_compatible_between_queryable_and_dataframe(self):
        assert port_types_compatible("Queryable", "DataFrame")
        assert port_types_compatible("DataFrame", "Queryable")
        assert port_types_compatible("pl.DataFrame", "DataFrame")
        assert port_types_compatible("nw.DataFrame", "Queryable")
        assert port_types_compatible("DataFrameLike", "Queryable")
        assert port_types_compatible("duckdb.DuckDBPyRelation", "DataFrame")
        assert port_types_compatible("DuckDBPyRelation", "Queryable")
        assert port_types_compatible("ibis.Table", "Queryable")
        assert not port_types_compatible("Queryable", "Number")

    def test_deliver_for_port_respects_consumer_declaration_base(self):
        pd_df = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
        q = TrackingQueryable(pd_df)

        # param.DataFrame -> pandas; pandas input is zero-copy no-op
        assert isinstance(deliver_for_port(q, parameter=param.DataFrame()), pd.DataFrame)
        assert deliver_for_port(pd_df, parameter=param.DataFrame()) is pd_df

        # param.DataFrameLike (e.g. Tabulator) -> pandas
        tab_param = pn.widgets.Tabulator.param.value
        assert isinstance(deliver_for_port(q, parameter=tab_param), pd.DataFrame)
        assert deliver_for_port(pd_df, parameter=tab_param) is pd_df

        # Queryable / Narwhals consumers -> no pandas conversion
        assert deliver_for_port(q, parameter=param.Parameter(), port_type="Queryable") is q
        assert isinstance(
            deliver_for_port(pd_df, parameter=param.Parameter(), port_type="Queryable"),
            NarwhalsQueryable,
        )
        nw_out = deliver_for_port(q, parameter=param.Parameter(), port_type="nw.DataFrame")
        assert isinstance(nw_out, nw.DataFrame)
        nw_lazy = deliver_for_port(q, parameter=param.Parameter(), port_type="nw.LazyFrame")
        assert isinstance(nw_lazy, nw.LazyFrame)
        assert deliver_for_port(q, parameter=param.Parameter()) is q

        # Explicit pd.DataFrame annotation -> pandas
        assert isinstance(
            deliver_for_port(q, parameter=param.Parameter(), annotation=pd.DataFrame),
            pd.DataFrame,
        )

        # Built-in Markdown / Heading use param.Parameter with port_type="DataFrame"
        from panel_flowdash.text_components import Heading, Markdown

        assert isinstance(
            deliver_for_port(q, parameter=Markdown.param.table, port_type="DataFrame"),
            pd.DataFrame,
        )
        assert isinstance(
            deliver_for_port(q, parameter=Heading.param.table, port_type="DataFrame"),
            pd.DataFrame,
        )
        assert isinstance(
            deliver_for_port(q, parameter=param.Parameter(), port_type="DataFrameLike"),
            pd.DataFrame,
        )
        assert deliver_for_port(q, parameter=param.Parameter(), port_type="Parameter") is q
        assert deliver_for_port(q, parameter=param.Parameter(), port_type=None) is q

    def test_deliver_for_port_respects_consumer_declaration_polars(self):
        pl = pytest.importorskip("polars")
        from panel_flowdash.text_components import Markdown

        pl_df = pl.DataFrame({"a": [1, 2], "b": ["x", "y"]})
        pl_lf = pl_df.lazy()
        q = NarwhalsQueryable(pl_lf)

        assert isinstance(deliver_for_port(q, parameter=param.DataFrame()), pd.DataFrame)
        assert isinstance(deliver_for_port(pl_df, parameter=param.DataFrame()), pd.DataFrame)
        assert isinstance(deliver_for_port(pl_lf, parameter=param.DataFrame()), pd.DataFrame)
        assert isinstance(
            deliver_for_port(pl_df, parameter=Markdown.param.table, port_type="DataFrame"),
            pd.DataFrame,
        )
        # Explicit non-pandas ClassSelector wins over port_type="DataFrame"
        assert (
            deliver_for_port(
                pl_df, parameter=param.ClassSelector(class_=pl.DataFrame), port_type="DataFrame"
            )
            is pl_df
        )
        assert deliver_for_port(q, parameter=param.Parameter(), port_type="Queryable") is q
        assert isinstance(
            deliver_for_port(pl_df, parameter=param.Parameter(), port_type="Queryable"),
            NarwhalsQueryable,
        )
        nw_lazy = deliver_for_port(q, parameter=param.Parameter(), port_type="nw.LazyFrame")
        assert isinstance(nw_lazy, nw.LazyFrame)
        assert deliver_for_port(pl_lf, parameter=param.Parameter()) is pl_lf

    def test_single_number_and_columns_of_and_transforms_on_queryable(self):
        one = TrackingQueryable(pd.DataFrame({"total": [42]}))
        assert single_number(one) == 42
        assert ("to_frame", 2) in one.log
        assert ("to_frame", None) not in one.log

        # Multi-column Queryable rejected via schema() without calling to_frame().
        wide = TrackingQueryable(pd.DataFrame({"a": [1], "b": [2]}))
        with pytest.raises(ValueError, match="2 columns"):
            single_number(wide)
        assert not any(op == "to_frame" for op, _ in wide.log)

        # Multi-row Queryable only fetches limit=2, never the whole table.
        many = TrackingQueryable(pd.DataFrame({"total": [1, 2, 3, 4]}))
        with pytest.raises(ValueError, match="one row of one number"):
            single_number(many)
        assert ("to_frame", 2) in many.log
        assert ("to_frame", None) not in many.log

        q = TrackingQueryable(pd.DataFrame({"state": ["TX", "OK"], "mw": [1.0, 3.0]}))
        assert columns_of(q) == [("state", "string"), ("mw", "number")]
        assert columns_of(q, "Queryable") == [("state", "string"), ("mw", "number")]

        def run(step):
            return to_pandas_frame(apply_transform([step], q))

        assert list(apply_transform([Column(column="mw")], q)) == [1.0, 3.0]
        assert len(run(Head(n=1))) == 1
        filtered = apply_transform([Filter(column="state", comparison="==", value="TX")], q)
        assert isinstance(filtered, TrackingQueryable)
        assert list(to_pandas_frame(filtered)["mw"]) == [1.0]
        assert list(run(Sort(column="mw", ascending=False))["mw"]) == [3.0, 1.0]
        assert set(run(Group(by="state", column="mw", how="sum"))["state"]) == {"TX", "OK"}

    def test_preview_and_sample_value_limit_queryable(self):
        from panel_flowdash.agent.preview import sample_value

        q = TrackingQueryable(FLEET_PD)
        sampled = sample_value(q, rows=2)
        assert sampled["type"] == "TrackingQueryable"
        assert len(sampled["head"]) == 2
        assert list(sampled["columns"]) == ["state", "year", "mw"]
        assert ("to_frame", 2) in q.log
        assert ("to_frame", None) not in q.log


class TrackingQueryable:
    """Custom Queryable that records every protocol call and can report unapplied filters."""

    def __init__(
        self,
        df: pd.DataFrame,
        *,
        refuse: dict[str, str] | None = None,
        log: list[tuple[str, Any]] | None = None,
    ):
        self._df = df
        self._refuse = dict(refuse or {})
        self.log: list[tuple[str, Any]] = log if log is not None else []

    def schema(self) -> dict[str, ColumnMeta]:
        self.log.append(("schema", None))
        return NarwhalsQueryable(self._df).schema()

    def distinct_values(self, col: str, limit: int = 200) -> list[Any]:
        self.log.append(("distinct_values", (col, limit)))
        return NarwhalsQueryable(self._df).distinct_values(col, limit=limit)

    def column_span(self, col: str) -> tuple[Any, Any] | None:
        self.log.append(("column_span", col))
        return NarwhalsQueryable(self._df).column_span(col)

    def apply_filters(
        self, predicates: Sequence[Predicate]
    ) -> tuple[TrackingQueryable, list[UnappliedFilter]]:
        self.log.append(("apply_filters", list(predicates)))
        kept: list[Predicate] = []
        unapplied: list[UnappliedFilter] = []
        for p in predicates:
            if p.column in self._refuse:
                unapplied.append(UnappliedFilter(p.column, self._refuse[p.column]))
            else:
                kept.append(p)
        if not kept:
            return TrackingQueryable(self._df, refuse=self._refuse, log=self.log), unapplied
        filtered_nw, extra = NarwhalsQueryable(self._df).apply_filters(kept)
        unapplied.extend(extra)
        return (
            TrackingQueryable(
                filtered_nw.to_frame().to_pandas(), refuse=self._refuse, log=self.log
            ),
            unapplied,
        )

    def to_frame(self, *, limit: int | None = None) -> nw.DataFrame[Any]:
        self.log.append(("to_frame", limit))
        return NarwhalsQueryable(self._df).to_frame(limit=limit)

    def to_dataset(self) -> None:
        return None


FLEET_PD = pd.DataFrame(
    {
        "state": ["TX", "OK", "TX", "CA", "IA"],
        "year": [2001, 2005, 2010, 2020, 2021],
        "mw": [1.0, 2.0, 3.0, 4.0, 5.0],
    }
)


@register(component=True, page=False, provides=[{"key": "data", "type": "Queryable"}])
class QueryableSource(Viewer):
    data = param.Parameter(default=None, allow_None=True)

    def __panel__(self):
        return pn.pane.Str("source")


@register(
    component=True, page=False, tags=["view"], requires=[{"key": "table", "type": "DataFrame"}]
)
class PandasConsumer(Viewer):
    table = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return pn.pane.Str("pandas")


@register(
    component=True, page=False, tags=["view"], requires=[{"key": "data", "type": "Queryable"}]
)
class QueryableConsumer(Viewer):
    data = param.Parameter(default=None, allow_None=True)

    def __panel__(self):
        return pn.pane.Str("queryable")


@register(
    component=True, page=False, tags=["view"], requires=[{"key": "data", "type": "nw.DataFrame"}]
)
class NarwhalsConsumer(Viewer):
    data = param.Parameter(default=None, allow_None=True)

    def __panel__(self):
        return pn.pane.Str("narwhals")


@register(
    component=True, page=False, tags=["kpi"], requires=[{"key": "data", "type": "Queryable"}]
)
class QueryableKPI(Viewer):
    data = param.Parameter(default=None, allow_None=True)

    def __panel__(self):
        return pn.pane.Str("kpi")


Q_COMPONENTS = {
    "Q/Source": QueryableSource,
    "Q/Pandas": PandasConsumer,
    "Q/Queryable": QueryableConsumer,
    "Q/Narwhals": NarwhalsConsumer,
    "Q/KPI": QueryableKPI,
}


class TestFlowDashQueryableIntegration:
    def test_lazy_pushdown_shared_upstream_opt_out_and_unapplied_hint(self):
        editor = FlowDash(Q_COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        source_q = TrackingQueryable(
            FLEET_PD, refuse={"year": "cannot filter pre-aggregated year"}
        )
        ops.add_node("Q/Source", {}, name="src")
        ops.add_node("Q/Pandas", {}, name="pd_view")
        ops.add_node("Q/Queryable", {}, name="q_view")
        ops.add_node("Q/Narwhals", {}, name="nw_view")

        editor._component_instances[ops._instance("src")].data = source_q
        ops.connect("src.data", "pd_view.table")
        ops.connect("src.data", "q_view.data")
        ops.connect("src.data", "nw_view.data")

        # q_view received the Queryable directly without pandas conversion; pd_view got pandas.
        pd_view = editor._component_instances[ops._instance("pd_view")]
        q_view = editor._component_instances[ops._instance("q_view")]
        nw_view = editor._component_instances[ops._instance("nw_view")]
        assert isinstance(pd_view.table, pd.DataFrame)
        assert isinstance(q_view.data, TrackingQueryable)
        assert isinstance(nw_view.data, nw.DataFrame)

        # Global filter options & widget type read via distinct_values / schema, not to_frame.
        source_q.log.clear()
        filters = editor._global_filters
        assert filters.widget({"column": "state"}) == "select"
        assert filters.widget({"column": "year"}) == "range"
        assert filters.options("state") == ["CA", "IA", "OK", "TX"]
        assert filters.span("year") == (2001, 2021)
        assert any(op == "distinct_values" for op, _ in source_q.log)
        assert not any(op == "to_frame" for op, _ in source_q.log)

        # Apply filters: state succeeds, year returns UnappliedFilter; q_view opts out of state.
        editor.mode = "dashboard"
        editor.set_filters(
            [
                {"column": "state", "label": "State", "value": ["TX"]},
                {"column": "year", "label": "Year", "widget": "range", "value": [2005, 2020]},
            ]
        )
        editor.exclude_from_filter("state", ops._instance("q_view"))

        # pd_view got filtered pandas rows; q_view opted out of state; upstream untouched.
        assert pd_view.table["mw"].tolist() == [1.0, 3.0]
        assert nw_view.data["mw"].to_list() == [1.0, 3.0]
        assert q_view.data.to_frame()["mw"].to_list() == [1.0, 2.0, 3.0, 4.0, 5.0]
        assert len(source_q._df) == 5

        # UnappliedFilter renders as the existing "Not filtered by ..." tile hint with reason.
        _, hint, detail = filters.notes(ops._instance("pd_view"))
        assert hint == "Not filtered by Year"
        assert detail == "Year: cannot filter pre-aggregated year"
        tile = editor._inspect_tiles[ops._instance("pd_view")]
        assert [n["label"] for n in tile.notes] == ["Not filtered by Year"]

        _, q_hint, q_detail = filters.notes(ops._instance("q_view"))
        assert q_hint == "Not filtered by State, Year"
        assert "opts out" in q_detail
        assert "cannot filter pre-aggregated year" in q_detail

        # Clearing the unapplied filter removes the hint.
        editor.set_filter_value("year", None)
        assert filters.notes(ops._instance("pd_view"))[1] == ""
        assert not tile.notes
        editor.dispose()

    def test_polars_lazy_frame_flows_to_pandas_and_queryable_consumers(self):
        pl = pytest.importorskip("polars")
        editor = FlowDash(Q_COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        lazy = pl.LazyFrame(FLEET_PD.to_dict(orient="list"))

        ops.add_node("Q/Source", {}, name="src")
        ops.add_node("Q/Pandas", {}, name="pd_view")
        ops.add_node("Q/Queryable", {}, name="q_view")
        editor._component_instances[ops._instance("src")].data = lazy
        ops.connect("src.data", "pd_view.table")
        ops.connect("src.data", "q_view.data")

        pd_view = editor._component_instances[ops._instance("pd_view")]
        q_view = editor._component_instances[ops._instance("q_view")]
        assert isinstance(pd_view.table, pd.DataFrame)
        assert isinstance(q_view.data, NarwhalsQueryable)
        assert q_view.data.is_lazy

        bar = FilterBar(filters=editor._global_filters)
        editor.set_filters(
            [
                {"column": "state", "value": ["TX"]},
                {"column": "year", "widget": "range"},
            ]
        )
        bar.sync()
        assert bar.has_content
        assert pd_view.table["mw"].tolist() == [1.0, 3.0]
        assert q_view.data.is_lazy
        assert q_view.data.to_frame()["mw"].to_list() == [1.0, 3.0]
        editor.dispose()

    def test_selection_filter_and_global_filter_helpers_work_on_non_pandas_frames(self):
        pl = pytest.importorskip("polars")
        pl_df = pl.DataFrame(FLEET_PD.to_dict(orient="list"))
        selection = Selection(
            (Predicate("state", "in", ("TX",)), Predicate("year", "range", (2005, 2020)))
        )
        filtered = selection.filter(pl_df)
        assert isinstance(filtered, pl.DataFrame)
        assert filtered["mw"].to_list() == [3.0]

        q = NarwhalsQueryable(pl_df.lazy())
        q_filtered = selection.filter(q)
        assert isinstance(q_filtered, NarwhalsQueryable)
        assert q_filtered.to_frame()["mw"].to_list() == [3.0]

        assert column_options([pl_df], "state") == ["CA", "IA", "OK", "TX"]
        assert column_span([pl_df], "year") == (2001, 2021)
        out, problems = filter_frame_checked(pl_df, {"state": Predicate("state", "in", ("OK",))})
        assert isinstance(out, pl.DataFrame)
        assert problems == {}
        assert out["mw"].to_list() == [2.0]
        assert isinstance(
            filter_frame(pl_df, {"year": Predicate("year", "ge", 2020)}), pl.DataFrame
        )

    def test_unapplied_filter_hint_shows_in_controls_area_and_filter_bar(self):
        from panel_flowdash.ui import tile_layout

        editor = FlowDash(Q_COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        source_q = TrackingQueryable(FLEET_PD, refuse={"state": "pre-grouped by region"})
        ops.add_node("Q/Source", {}, name="src")
        ops.add_node("Q/KPI", {}, name="indicator")
        editor._component_instances[ops._instance("src")].data = source_q
        ops.connect("src.data", "indicator.data")

        editor.mode = "dashboard"
        iid = ops._instance("indicator")
        tile_layout.move_to_area(editor, iid, "top")
        bar = FilterBar(filters=editor._global_filters)
        editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
        bar.sync()
        assert bar.has_content

        _, note = editor._view_controls._provenance[iid]
        assert note.visible
        (hint,) = note.objects
        assert hint.label == "Not filtered by State"
        assert "pre-grouped by region" in hint.description
        editor.dispose()

    def test_filter_target_accepts_unapplied_filter_list(self):
        assert skipped_filters([UnappliedFilter("state", "too wide")], {"state"}) == {
            "state": "too wide"
        }

        class Target:
            def __flowdash_columns__(self):
                return ["state"]

            def __flowdash_apply_filters__(self, filters):
                return [UnappliedFilter("state", "pushed down failed")]

        assert isinstance(Target(), FilterTarget)

    def test_queryable_wired_to_builtin_markdown_renders_placeholders(self):
        from panel_flowdash.text_components import Markdown

        editor = FlowDash({**Q_COMPONENTS, "Text/Markdown": Markdown}, notifications=False)
        ops = DashboardOps(editor)
        source_q = TrackingQueryable(pd.DataFrame({"a": [99], "b": ["ok"]}))
        ops.add_node("Q/Source", {}, name="src")
        ops.add_node("Text/Markdown", {"text": "Value: {{ table.a }}"}, name="md")
        editor._component_instances[ops._instance("src")].data = source_q
        ops.connect("src.data", "md.table")

        md = editor._component_instances[ops._instance("md")]
        assert md.table is source_q
        assert "Value: 99" in md._editor.html
        editor.dispose()

    def test_failing_queryable_delivery_is_isolated_and_disposes_cleanly(self):
        class FailingQueryable:
            def __init__(self, exc: Exception):
                self._exc = exc

            def schema(self) -> dict[str, ColumnMeta]:
                return {"state": ColumnMeta("state", "str", kind="string")}

            def distinct_values(self, col: str, limit: int = 200) -> list[Any]:
                return ["TX", "OK"][:limit]

            def apply_filters(self, predicates: Sequence[Predicate]):
                return self, []

            def to_frame(self, *, limit: int | None = None) -> nw.DataFrame[Any]:
                raise self._exc

        editor = FlowDash(Q_COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        failing_q = FailingQueryable(RuntimeError("database timeout"))
        ops.add_node("Q/Source", {}, name="src")
        ops.add_node("Q/Pandas", {}, name="pd_view")
        ops.add_node("Q/Queryable", {}, name="q_view")
        editor._component_instances[ops._instance("src")].data = failing_q

        # Propagation reports the delivery error on pd_view without crashing or aborting q_view.
        ops.connect("src.data", "pd_view.table")
        ops.connect("src.data", "q_view.data")
        pd_view = editor._component_instances[ops._instance("pd_view")]
        q_view = editor._component_instances[ops._instance("q_view")]
        assert pd_view.table is None
        assert q_view.data is failing_q

        # Global filter application also catches materialization errors without crashing.
        editor.mode = "dashboard"
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        assert q_view.data is failing_q

        # Port preview handles failing and restricted Queryables via an error alert.
        preview_err = editor._value_preview(failing_q)
        assert isinstance(preview_err, pn.ui.Alert)
        restricted_q = FailingQueryable(PermissionError("secret metric 'payroll' denied"))
        preview_restricted = editor._value_preview(restricted_q)
        assert isinstance(preview_restricted, pn.ui.Alert)
        assert "payroll" not in str(preview_restricted.objects[0].object)

        # Dispose must not crash even with a failing Queryable wired into a pandas consumer.
        editor.dispose()

    def test_is_queryable_fast_paths(self):
        for scalar in (None, 0, 42, 3.14, True, "hello", b"bytes", {"a": 1}, [1, 2]):
            assert not is_queryable(scalar)
            assert try_as_queryable(scalar) is None
        assert is_queryable(FLEET_PD)
        q = NarwhalsQueryable(FLEET_PD)
        assert is_queryable(q)
        assert try_as_queryable(q) is q

        class RegisteredQueryable:
            pass

        Queryable.register(RegisteredQueryable)
        virt = RegisteredQueryable()
        assert _implements_queryable(virt)
        assert is_queryable(virt)
        assert try_as_queryable(virt) is virt

        class DynamicQueryable:
            def __init__(self):
                self.schema = dict
                self.distinct_values = lambda col, limit=200: []
                self.apply_filters = lambda predicates: (self, [])
                self.to_frame = lambda *, limit=None: nw.from_native(FLEET_PD)

        dyn = DynamicQueryable()
        assert _implements_queryable(dyn)
        assert is_queryable(dyn)
        assert try_as_queryable(dyn) is dyn

        class MixedQueryable:
            def __init__(self):
                self.schema = dict
                self.distinct_values = lambda col, limit=200: []
                self.to_frame = lambda *, limit=None: nw.from_native(FLEET_PD)

            def apply_filters(self, predicates):
                return self, []

        mixed = MixedQueryable()
        assert _implements_queryable(mixed)
        assert is_queryable(mixed)
        assert try_as_queryable(mixed) is mixed

        class RaisingGetAttr:
            def __getattr__(self, name):
                raise RuntimeError(f"unexpected lookup {name!r}")

        obj = RaisingGetAttr()
        assert not _implements_queryable(obj)
        assert not is_queryable(obj)
        assert try_as_queryable(obj) is None

    def test_combined_narwhals_predicates(self):
        q = NarwhalsQueryable(FLEET_PD)
        filtered_q, unapplied = q.apply_filters(
            [
                Predicate("state", "in", ("TX", "CA")),
                Predicate("year", "range", (2005, 2020)),
                Predicate("year", "range", ("not-a-number", "still-bad")),
            ]
        )
        assert len(unapplied) == 1
        assert unapplied[0].column == "year"
        assert filtered_q.to_frame()["mw"].to_list() == [3.0, 4.0]

        clean_q, clean_unapplied = q.apply_filters(
            [
                Predicate("state", "in", ("TX", "CA")),
                Predicate("year", "range", (2005, 2020)),
            ]
        )
        assert clean_unapplied == []
        assert clean_q.to_frame()["mw"].to_list() == [3.0, 4.0]

    def test_combined_narwhals_predicates_fallback_attributes_backend_error(self):
        df = pd.DataFrame({"a": [1, 2, 3], "m": pd.Series([1, "x", 2.5], dtype=object)})
        preds = [Predicate("a", "range", (1, 2)), Predicate("m", "range", (1, 2))]

        q = NarwhalsQueryable(df)
        filtered_q, unapplied = q.apply_filters(preds)
        assert filtered_q.to_frame()["a"].to_list() == [1, 2]
        assert unapplied == [
            UnappliedFilter("m", "holds values the filter cannot be compared with")
        ]

        # Result matches applying each predicate one by one.
        step_q, step_unapplied = q, []
        for pred in preds:
            step_q, one_unapplied = step_q.apply_filters([pred])
            step_unapplied.extend(one_unapplied)
        assert filtered_q.to_frame()["a"].to_list() == step_q.to_frame()["a"].to_list()
        assert unapplied == step_unapplied


class _DeliveryPorts(param.Parameterized):
    frame = param.DataFrame()
    queryable = param.ClassSelector(class_=Queryable)
    lazy = param.ClassSelector(class_=nw.LazyFrame)
    other = param.ClassSelector(class_=dict)
    untyped = param.Parameter()


@pytest.mark.parametrize(
    "name, port_type, kind",
    [
        ("frame", None, "pandas"),
        ("queryable", None, "queryable"),
        ("lazy", None, "nw_lazy"),
        ("other", "dataframe", None),
        ("untyped", "dataframe", "pandas"),
        ("untyped", None, None),
    ],
)
def test_one_delivery_kind_answers_every_delivery_question(name, port_type, kind):
    parameter = _DeliveryPorts.param[name]
    port = SimpleNamespace(name=name, type=port_type, parameter=parameter)
    spec = SimpleNamespace(inputs=[port])
    value = NarwhalsQueryable(pd.DataFrame({"n": [1]}))
    assert delivery_kind(parameter, port_type) == kind
    assert _port_adapts_queryable(_DeliveryPorts(), name, spec) is (kind is not None)
    delivered = deliver_inputs(_DeliveryPorts(), {name: value}, spec)[name]
    if kind == "nw_lazy":
        assert isinstance(delivered, nw.LazyFrame)
    else:
        assert delivered is deliver_for_port(value, parameter, port_type)
    assert (delivered is value) is (kind in (None, "queryable"))
    accepted = kind is not None or name == "untyped"
    assert accepts_queryable_delivery(parameter, port_type) is accepted


class _TableWithOwnParams(pn.widgets.Tabulator):
    value = param.Parameter()
    threshold = param.Number(default=0)


@pytest.mark.parametrize(
    "parameter, kind",
    [
        (_TableWithOwnParams.param.value, "pandas"),
        (pn.widgets.Tabulator.param.value, "pandas"),
        (_TableWithOwnParams.param.threshold, None),
        (pn.widgets.Tabulator.param.page_size, None),
        (pn.widgets.Tabulator.param.selection, None),
    ],
)
def test_only_a_table_widgets_value_is_delivered_as_pandas(parameter, kind):
    assert delivery_kind(parameter) == kind
    assert accepts_queryable_delivery(parameter) is (kind is not None)


def test_a_table_widgets_own_number_refuses_a_queryable():
    from panel_flowdash.component_spec import InputPort

    port = InputPort(name="threshold", type="float", parameter=_TableWithOwnParams.param.threshold)
    error = port.check_value(as_queryable(pd.DataFrame({"a": [1]})))
    assert error is not None and "numeric" in error


def test_port_delivery_cache_does_not_keep_a_class_alive():
    import weakref

    class Ports(param.Parameterized):
        lazy = param.ClassSelector(class_=nw.LazyFrame)

    deliver_inputs(Ports(), {"lazy": NarwhalsQueryable(pd.DataFrame({"n": [1]}))})
    ref = weakref.ref(Ports)
    del Ports
    collect_garbage()
    assert ref() is None


def test_deliver_inputs_classifies_each_port_of_a_class_once(monkeypatch):
    class Ports(param.Parameterized):
        frame = param.DataFrame()

    calls = []
    classify = queryable_module.delivery_kind
    monkeypatch.setattr(
        queryable_module, "delivery_kind", lambda *args: calls.append(args) or classify(*args)
    )
    value = NarwhalsQueryable(pd.DataFrame({"n": [1]}))
    for _ in range(3):
        assert isinstance(deliver_inputs(Ports(), {"frame": value})["frame"], pd.DataFrame)
    assert len(calls) == 1
