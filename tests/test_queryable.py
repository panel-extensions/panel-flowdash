"""Tests for panel_flowdash.queryable: protocol, NarwhalsQueryable, delivery, and global filters."""

from __future__ import annotations

import ast
import datetime as dt
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import narwhals as nw
import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import (
    ColumnMeta,
    FlowDash,
    NarwhalsQueryable,
    Predicate,
    Queryable,
    Selection,
    UnappliedFilter,
    as_queryable,
    columns_of,
    is_queryable,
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
    deliver_for_port,
    queryable_dataset,
    queryable_span,
    to_pandas_frame,
    try_as_queryable,
)
from panel_flowdash.transforms import Column, Filter, Group, Head, Sort, apply_transform
from panel_flowdash.ui.global_filters import FilterBar

# ---------------------------------------------------------------------------
# Multi-backend fixtures
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Protocol, types, and Predicate
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# NarwhalsQueryable backend conformance
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Port delivery and compatibility
# ---------------------------------------------------------------------------


class TestPortDelivery:
    def test_port_types_compatible_between_queryable_and_dataframe(self):
        assert port_types_compatible("Queryable", "DataFrame")
        assert port_types_compatible("DataFrame", "Queryable")
        assert port_types_compatible("pl.DataFrame", "DataFrame")
        assert port_types_compatible("nw.DataFrame", "Queryable")
        assert port_types_compatible("DataFrameLike", "Queryable")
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

    def test_deliver_for_port_respects_consumer_declaration_polars(self):
        pl = pytest.importorskip("polars")
        pl_df = pl.DataFrame({"a": [1, 2], "b": ["x", "y"]})
        pl_lf = pl_df.lazy()
        q = NarwhalsQueryable(pl_lf)

        assert isinstance(deliver_for_port(q, parameter=param.DataFrame()), pd.DataFrame)
        assert isinstance(deliver_for_port(pl_df, parameter=param.DataFrame()), pd.DataFrame)
        assert isinstance(deliver_for_port(pl_lf, parameter=param.DataFrame()), pd.DataFrame)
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

        q = TrackingQueryable(pd.DataFrame({"state": ["TX", "OK"], "mw": [1.0, 3.0]}))
        assert columns_of(q) == [("state", "string"), ("mw", "number")]
        assert columns_of(q, "Queryable") == [("state", "string"), ("mw", "number")]

        assert list(apply_transform([Column(column="mw")], q)) == [1.0, 3.0]
        assert len(apply_transform([Head(n=1)], q)) == 1
        assert list(
            apply_transform([Filter(column="state", comparison="==", value="TX")], q)["mw"]
        ) == [1.0]
        assert list(apply_transform([Sort(column="mw", ascending=False)], q)["mw"]) == [3.0, 1.0]
        grouped = apply_transform([Group(by="state", column="mw", how="sum")], q)
        assert set(grouped["state"]) == {"TX", "OK"}

    def test_preview_and_sample_value_limit_queryable(self):
        from panel_flowdash.agent.preview import sample_value

        q = TrackingQueryable(FLEET_PD)
        sampled = sample_value(q, rows=2)
        assert sampled["type"] == "TrackingQueryable"
        assert len(sampled["head"]) == 2
        assert list(sampled["columns"]) == ["state", "year", "mw"]
        assert ("to_frame", 2) in q.log
        assert ("to_frame", None) not in q.log


# ---------------------------------------------------------------------------
# FlowDash global filter bar, push-down, and UnappliedFilter hints
# ---------------------------------------------------------------------------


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
