"""Edge transform steps on Queryables push their work down instead of fetching every row."""

from __future__ import annotations

import warnings
from collections.abc import Sequence
from typing import Any

import narwhals as nw
import pandas as pd
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import (
    ComponentSpec,
    DataflowGraph,
    InputPort,
    OutputPort,
    register,
    register_converter,
    register_port_type,
)
from panel_flowdash.editor import FlowDash
from panel_flowdash.queryable import (
    ColumnMeta,
    NarwhalsQueryable,
    Predicate,
    UnappliedFilter,
    lazy_method,
    to_pandas_frame,
)
from panel_flowdash.transform_editor import (
    _column_error,
    _filter_value,
    _table_columns,
    check_steps,
    describe,
    kind,
    missing_argument,
    needs,
    shape,
)
from panel_flowdash.transforms import (
    Aggregate,
    Round,
    Unique,
    apply_transform,
    parse_transform,
)
from panel_flowdash.ui.status_bar import select_on_canvas

duckdb = pytest.importorskip("duckdb")

# Groups of 4, 3, 2 and 1 rows whose totals all differ, so every way of
# reducing them orders the groups without ties.
ROWS = pd.DataFrame(
    {
        "id": list(range(10)),
        "g": ["a", "b", "a", "c", "b", "a", "d", "c", "b", "a"],
        "v": [1.0, 20.0, 3.0, 400.0, 50.0, 6.0, 7000.0, 80.0, 900.0, 10.0],
        "label": [f"row {i}" for i in range(10)],
    }
)


# Missing values in both the key and the measure, so count differs from size
# and sorting has to place the missing values last.
NULLS = pd.DataFrame(
    {
        "id": list(range(8)),
        "g": ["a", "b", None, "a", "b", "a", None, "c"],
        "v": [1.0, None, 3.0, None, 50.0, 6.0, 700.0, None],
    }
)


def run(steps, value):
    return apply_transform(parse_transform(steps), value)


def as_frame(value):
    if isinstance(value, pd.Series):
        return value.reset_index(drop=True)
    return to_pandas_frame(value).reset_index(drop=True)


def assert_same(lazy, eager):
    if isinstance(eager, pd.Series):
        pd.testing.assert_series_equal(as_frame(lazy), as_frame(eager), check_dtype=False)
    else:
        pd.testing.assert_frame_equal(as_frame(lazy), as_frame(eager), check_dtype=False)


@pytest.fixture
def relation():
    con = duckdb.connect()
    rows = ROWS  # noqa: F841 (read by the SQL below)
    rel = con.sql("SELECT * FROM rows ORDER BY id")
    with warnings.catch_warnings():
        # Narwhals < 2.15 imports duckdb.typing, which DuckDB 1.4+ deprecates.
        warnings.filterwarnings(
            "ignore", message=".*duckdb\\.typing.*", category=DeprecationWarning
        )
        nw.from_native(rel)
    yield rel
    con.close()


def duckdb_relation(con, frame):
    rows = frame  # noqa: F841 (read by the SQL below)
    return con.sql("SELECT * FROM rows ORDER BY id")


STEPS = [
    *(
        [{"op": "filter", "column": "v", "comparison": comparison, "value": 50.0}]
        for comparison in ("==", "!=", "<", "<=", ">", ">=")
    ),
    [{"op": "filter", "column": "g", "comparison": "in", "value": ["a", "d"]}],
    [{"op": "filter", "column": "g", "comparison": "==", "value": None}],
    [{"op": "sort", "column": "v", "ascending": True}],
    [{"op": "sort", "column": "v", "ascending": False}],
    [{"op": "sort", "column": "v"}, {"op": "head", "n": 3}],
    [{"op": "column", "column": "label"}],
    *(
        [{"op": "group", "by": "g", "column": "v", "how": how}]
        for how in ("sum", "mean", "min", "max", "count", "size")
    ),
    [{"op": "group", "by": "g", "column": "v", "how": "sum", "top": 2}],
    [
        {"op": "filter", "column": "g", "comparison": "!=", "value": "d"},
        {"op": "sort", "column": "v", "ascending": False},
        {"op": "column", "column": "v"},
        {"op": "aggregate", "how": "max"},
    ],
]


@pytest.mark.parametrize("steps", STEPS, ids=lambda steps: " › ".join(s["op"] for s in steps))  # noqa: RUF001
def test_steps_on_a_duckdb_queryable_give_the_pandas_result(relation, steps):
    lazy = run(steps, NarwhalsQueryable(relation))
    eager = run(steps, ROWS)
    if isinstance(eager, (pd.DataFrame, pd.Series)):
        assert_same(lazy, eager)
    else:
        assert lazy == eager


@pytest.mark.parametrize(
    "steps",
    [
        [{"op": "group", "by": "g", "column": "v", "how": "count"}],
        [{"op": "group", "by": "g", "column": "v", "how": "size"}],
        [{"op": "sort", "column": "v", "ascending": True}],
        [{"op": "sort", "column": "v", "ascending": False}],
        [{"op": "filter", "column": "v", "comparison": ">", "value": 2}],
    ],
    ids=lambda steps: "-".join(str(v) for v in steps[0].values()),
)
def test_missing_values_give_the_pandas_result(steps):
    con = duckdb.connect()
    try:
        lazy = run(steps, NarwhalsQueryable(duckdb_relation(con, NULLS)))
        assert_same(lazy, run(steps, NULLS))
    finally:
        con.close()


@pytest.mark.parametrize("steps", STEPS, ids=lambda steps: " › ".join(s["op"] for s in steps))  # noqa: RUF001
def test_steps_on_an_empty_table_give_the_pandas_result(steps):
    empty = ROWS.iloc[:0]
    eager = run(steps, empty)
    con = duckdb.connect()
    try:
        lazy = run(steps, NarwhalsQueryable(duckdb_relation(con, empty)))
        if isinstance(eager, (pd.DataFrame, pd.Series)):
            lazy = as_frame(lazy)
            assert len(lazy) == len(eager) == 0
            if isinstance(eager, pd.DataFrame):
                assert list(lazy.columns) == list(eager.columns)
        else:
            assert pd.isna(lazy) and pd.isna(eager)
    finally:
        con.close()


def test_a_filter_without_a_value_keeps_the_queryable(relation):
    q = NarwhalsQueryable(relation)
    assert run([{"op": "filter", "column": "v", "comparison": ">"}], q) is q


@pytest.mark.parametrize("steps", STEPS, ids=lambda steps: " › ".join(s["op"] for s in steps))  # noqa: RUF001
def test_steps_on_a_polars_lazy_frame_give_the_pandas_result(steps):
    pl = pytest.importorskip("polars")
    lazy = run(steps, NarwhalsQueryable(pl.from_pandas(ROWS).lazy()))
    eager = run(steps, ROWS)
    if isinstance(eager, (pd.DataFrame, pd.Series)):
        assert_same(lazy, eager)
    else:
        assert lazy == eager


@pytest.mark.parametrize(
    "step",
    [
        {"op": "filter", "column": "v", "comparison": ">", "value": 10},
        {"op": "sort", "column": "v", "ascending": False},
        {"op": "group", "by": "g", "column": "v", "how": "sum", "top": 2},
    ],
)
def test_steps_on_a_lazy_queryable_stay_lazy(relation, step):
    result = run([step], NarwhalsQueryable(relation))
    assert isinstance(result, NarwhalsQueryable)
    assert result.is_lazy
    assert result.frame.implementation.is_duckdb()


def test_head_fetches_only_its_rows(relation):
    result = run([{"op": "head", "n": 2}], NarwhalsQueryable(relation))
    assert isinstance(result, NarwhalsQueryable)
    assert not result.is_lazy
    assert len(result.to_frame()) == 2


def test_steps_on_pandas_frames_still_return_pandas():
    for steps in STEPS:
        result = run(steps, ROWS)
        assert not isinstance(result, NarwhalsQueryable), steps


def test_a_filter_the_source_cannot_apply_compares_the_fetched_rows(relation):
    # The source cannot coerce text to the numeric column, so pandas compares it.
    result = run(
        [{"op": "filter", "column": "v", "comparison": "==", "value": "many"}],
        NarwhalsQueryable(relation),
    )
    assert isinstance(result, pd.DataFrame)
    assert result.empty
    assert list(result.columns) == list(ROWS.columns)


@pytest.mark.parametrize(
    "step",
    [
        {"op": "column", "column": "nope"},
        {"op": "filter", "column": "nope", "comparison": "==", "value": 1},
        {"op": "sort", "column": "nope"},
        {"op": "sort"},
        {"op": "group", "by": "nope", "column": "v"},
        {"op": "group", "by": "g", "column": "nope"},
    ],
)
def test_a_missing_column_fails_as_on_pandas(relation, step):
    with pytest.raises(KeyError):
        run([step], ROWS)
    with pytest.raises(KeyError):
        run([step], NarwhalsQueryable(relation))


class Capped:
    """A Queryable that, like a Lumen pipeline, returns at most a ceiling of rows unless pushed down."""

    CEILING = 100_000

    def __init__(self, inner: NarwhalsQueryable, log: list | None = None):
        self._inner = inner
        self.log = [] if log is None else log

    def schema(self) -> dict[str, ColumnMeta]:
        return self._inner.schema()

    def distinct_values(self, col: str, limit: int = 200) -> list[Any]:
        return self._inner.distinct_values(col, limit)

    def apply_filters(self, predicates: Sequence[Predicate]):
        self.log.append("apply_filters")
        filtered, unapplied = self._inner.apply_filters(predicates)
        return Capped(filtered, self.log), unapplied

    def sorted(self, order):
        self.log.append("sorted")
        return Capped(self._inner.sorted(order), self.log)

    def grouped(self, by, column, how, top=0):
        self.log.append("grouped")
        return Capped(self._inner.grouped(by, column, how, top), self.log)

    def select(self, columns):
        self.log.append(("select", list(columns)))
        return Capped(self._inner.select(columns), self.log)

    def to_frame(self, *, limit: int | None = None):
        self.log.append(("to_frame", limit))
        return self._inner.to_frame(limit=self.CEILING if limit is None else limit)


class Ungrouped(Capped):
    grouped = None  # type: ignore[assignment]


def test_column_selects_before_fetching(relation):
    source = Capped(NarwhalsQueryable(relation))
    result = run([{"op": "column", "column": "v"}], source)
    assert result.tolist() == ROWS["v"].tolist()
    assert source.log == [("select", ["v"]), ("to_frame", None)]


def test_group_without_grouped_fetches_only_its_two_columns(relation):
    source = Ungrouped(NarwhalsQueryable(relation))
    result = run([{"op": "group", "by": "g", "column": "v", "how": "sum"}], source)
    assert_same(result, run([{"op": "group", "by": "g", "column": "v", "how": "sum"}], ROWS))
    assert source.log == [("select", ["g", "v"]), ("to_frame", None)]


@pytest.mark.parametrize(
    "step",
    [
        {"op": "column", "column": "nope"},
        {"op": "filter", "column": "nope", "comparison": "==", "value": 1},
        {"op": "sort", "column": "nope"},
        {"op": "group", "by": "nope", "column": "v"},
    ],
)
def test_a_missing_column_fails_before_any_row_is_fetched(step):
    fetched = []

    class Tracking(Plain):
        def to_frame(self, *, limit=None):
            fetched.append(limit)
            return super().to_frame(limit=limit)

    with pytest.raises(KeyError):
        run([step], Tracking(ROWS))
    assert fetched == []


class TestBeyondARowCeiling:
    """300,000 rows behind a source that returns at most 100,000 rows at once."""

    @pytest.fixture
    def source(self):
        con = duckdb.connect()
        rel = con.sql(
            "SELECT range AS a, range % 2 AS b, (range % 3)::VARCHAR AS g FROM range(300000)"
        )
        yield Capped(NarwhalsQueryable(rel))
        con.close()

    def test_filter(self, source):
        result = run([{"op": "filter", "column": "a", "comparison": ">", "value": 250000}], source)
        assert len(result.to_frame()) == 49_999
        assert source.log == ["apply_filters", ("to_frame", None)]

    def test_sort_then_head(self, source):
        steps = [{"op": "sort", "column": "a", "ascending": False}, {"op": "head", "n": 1}]
        result = run(steps, source)
        assert result.to_frame()["a"].to_list() == [299_999]
        assert source.log == ["sorted", ("to_frame", 1)]

    def test_group(self, source):
        result = run([{"op": "group", "by": "g", "column": "b", "how": "sum"}], source)
        totals = dict(zip(*result.to_frame().to_dict(as_series=False).values(), strict=True))
        assert totals == {"0": 50_000, "1": 50_000, "2": 50_000}
        assert source.log == ["grouped", ("to_frame", None)]

    def test_fetching_the_rows_first_would_see_only_the_ceiling(self, source):
        assert len(to_pandas_frame(source)) == Capped.CEILING


class Plain:
    """A Queryable with none of the optional methods."""

    def __init__(self, frame: pd.DataFrame):
        self._inner = NarwhalsQueryable(frame)

    def schema(self):
        return self._inner.schema()

    def distinct_values(self, col, limit=200):
        return self._inner.distinct_values(col, limit)

    def apply_filters(self, predicates):
        return self._inner.apply_filters(predicates)

    def to_frame(self, *, limit=None):
        return self._inner.to_frame(limit=limit)


@pytest.mark.parametrize(
    "steps",
    [
        [{"op": "sort", "column": "v", "ascending": False}],
        [{"op": "group", "by": "g", "column": "v", "how": "mean"}],
        [{"op": "column", "column": "v"}],
    ],
)
def test_a_queryable_without_optional_methods_falls_back_to_pandas(steps):
    assert lazy_method(Plain(ROWS), "sorted") is None
    result = run(steps, Plain(ROWS))
    assert isinstance(result, (pd.DataFrame, pd.Series))
    assert_same(result, run(steps, ROWS))


def test_lazy_method_only_looks_up_protocol_methods(relation):
    q = NarwhalsQueryable(relation)
    assert lazy_method(q, "grouped") == q.grouped
    with pytest.raises(ValueError, match="not a LazyQueryable method"):
        lazy_method(q, "to_native")  # type: ignore[arg-type]


def test_grouped_keeps_the_largest_and_breaks_ties_by_the_key(relation):
    q = NarwhalsQueryable(relation)
    result = q.grouped("g", "v", "count").to_frame().to_pandas()
    assert result.to_dict("list") == {"g": ["a", "b", "c", "d"], "v": [4, 3, 2, 1]}
    tied = NarwhalsQueryable(pd.DataFrame({"g": ["y", "x", None], "v": [1, 1, 5]}))
    result = tied.grouped("g", "v", "sum", top=1).to_frame().to_pandas()
    assert result.to_dict("list") == {"g": ["x"], "v": [1]}


@pytest.mark.parametrize("top", [-1, -5])
def test_grouped_rejects_a_negative_top(relation, top):
    with pytest.raises(ValueError, match="top must be non-negative"):
        NarwhalsQueryable(relation).grouped("g", "v", "sum", top=top)


def test_grouped_rejects_an_unknown_reduction(relation):
    with pytest.raises(ValueError, match="Unsupported grouping"):
        NarwhalsQueryable(relation).grouped("g", "v", "median")  # type: ignore[arg-type]


class TestEditorOnQueryables:
    def test_columns_come_from_the_schema(self, relation):
        q = NarwhalsQueryable(relation)
        assert list(_table_columns(q)) == list(ROWS.columns)
        assert kind(q) == "a table"
        assert shape(q) == "query, 4 columns"

    def test_steps_after_a_filter_still_offer_columns(self, relation):
        steps = parse_transform(
            [
                {"op": "filter", "column": "v", "comparison": ">", "value": 10},
                {"op": "column", "column": "labl"},
            ]
        )
        filtered, column = check_steps(steps, NarwhalsQueryable(relation))
        assert filtered.error is None
        assert column.error == "No column named labl."
        assert column.suggestion == "label"
        assert _column_error(steps[1], filtered.after) == ("No column named labl.", "label")

    def test_a_sort_without_a_column_waits_for_one(self, relation):
        (sort,) = parse_transform([{"op": "sort"}])
        assert missing_argument(sort, NarwhalsQueryable(relation)) == (
            "Choose a column to apply this step."
        )

    def test_a_query_is_described_by_its_columns(self, relation):
        assert describe(NarwhalsQueryable(relation)) == "Query · 4 cols"

    def test_a_fetched_head_shows_its_rows(self, relation):
        q = NarwhalsQueryable(relation)
        head = run([{"op": "head", "n": 5}], q)
        assert shape(head) == "5 rows, 4 columns"
        assert shape(head, q) == "5 rows"

    @pytest.mark.parametrize("step", [Aggregate, Unique, Round])
    def test_series_steps_suggest_a_column_first(self, step):
        q = NarwhalsQueryable(pd.DataFrame({"v": [1.5, 2.5], "g": ["a", "b"]}))
        assert needs(step, q).endswith("; add Column first")
        assert needs(step, ROWS[["v", "g"]]) == needs(step, q)

    def test_typed_values_follow_the_column_kind(self, relation):
        schema = NarwhalsQueryable(relation).schema()
        assert _filter_value("50", ">", schema["v"]) == 50
        assert _filter_value("50", ">", schema["label"]) == "50"
        assert _filter_value("1, 2.5", "in", schema["v"]) == [1, 2.5]


def test_unapplied_filters_are_reported_by_the_source():
    # Guards the fallback: a source reporting the predicate unapplied gets pandas.
    class Refusing(Plain):
        def apply_filters(self, predicates):
            return self, [UnappliedFilter(p.field, "no") for p in predicates]

    result = run([{"op": "filter", "column": "v", "comparison": ">", "value": 50}], Refusing(ROWS))
    assert isinstance(result, pd.DataFrame)
    assert result["v"].tolist() == [400.0, 7000.0, 80.0, 900.0]


register_port_type("test.Pipeline")


class TestEdgesFromADualConverterSource:
    """A source converting to both a DataFrame and a Queryable, like a Lumen pipeline."""

    @pytest.fixture
    def graph(self, relation):
        calls = []

        def to_rows(value):
            calls.append("DataFrame")
            return value.to_frame().to_pandas()

        def to_query(value):
            calls.append("Queryable")
            return value

        register_converter("test.Pipeline", "DataFrame", to_rows)
        register_converter("test.Pipeline", "Queryable", to_query)

        def spec(component_id, **ports):
            return ComponentSpec(
                component_id=component_id,
                title=component_id,
                description=None,
                icon=None,
                tags=[],
                outputs=ports.get("outputs", []),
                inputs=ports.get("inputs", []),
                default_size=None,
            )

        graph = DataflowGraph(
            {
                "p": spec("p", outputs=[OutputPort(name="result", type="test.Pipeline")]),
                "v": spec("v", inputs=[InputPort(name="data", type="Queryable")]),
            }
        )
        graph.add_node("p1", "p")
        graph.add_node("v1", "v")
        graph.calls = calls
        graph.source = Capped(NarwhalsQueryable(relation))
        return graph

    @pytest.mark.parametrize(
        "steps",
        [
            [{"op": "filter", "column": "v", "comparison": ">", "value": 50.0}],
            [{"op": "sort", "column": "v", "ascending": False}, {"op": "head", "n": 2}],
            [{"op": "group", "by": "g", "column": "v", "how": "sum"}],
        ],
        ids=lambda steps: " › ".join(s["op"] for s in steps),  # noqa: RUF001
    )
    def test_steps_push_down_into_the_queryable(self, graph, steps):
        assert graph.add_edge("p1", "result", "v1", "data", steps) is True
        graph.get_state("p1").result = graph.source
        received = graph.get_state("v1").data
        assert not isinstance(received, pd.DataFrame)
        assert "DataFrame" not in graph.calls
        assert "Queryable" in graph.calls
        assert_same(received, run(steps, ROWS))


register_port_type("test.Staged")


@register(
    page=False,
    component=True,
    title="Staged rows",
    provides=[{"key": "rows", "type": "test.Staged"}],
)
class StagedRows(Viewer):
    source = param.Parameter(default=None)

    @param.output(param.Parameter)
    @param.depends("source")
    def rows(self):
        return self.source

    def __panel__(self):
        return "rows"


@register(page=False, component=True, title="Sink")
class Sink(Viewer):
    rows = param.Parameter(default=None)

    def __panel__(self):
        return "sink"


def test_the_editor_previews_steps_on_the_queryable_a_source_converts_to(relation):
    calls = []
    register_converter(
        "test.Staged", "DataFrame", lambda q: calls.append("DataFrame") or q.to_frame().to_pandas()
    )
    register_converter("test.Staged", "Queryable", lambda q: calls.append("Queryable") or q)
    editor = FlowDash({"T/staged": StagedRows, "T/sink": Sink}, notifications=False)
    src = editor.add_component("T/staged")
    dst = editor.add_component("T/sink")
    editor._component_instances[src].source = NarwhalsQueryable(relation)
    assert editor.connect(src, "rows", dst, "rows", [{"op": "as", "type": "DataFrame"}]) is True
    (edge_id,) = editor._edge_id_map
    select_on_canvas(editor._flow, edge_id=edge_id)
    (transform_editor,) = editor._transform_editors.values()
    calls.clear()
    preview = transform_editor._table_input()
    assert isinstance(preview, NarwhalsQueryable)
    assert calls == ["Queryable"]
