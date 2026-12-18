"""Tests for the hooks built-in views offer: inputs filtering on columns beyond their schema, column labels."""

from __future__ import annotations

import gc
import typing as t
import weakref
from collections.abc import Sequence

import narwhals as nw
import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import FlowDash, NarwhalsQueryable, Predicate, Table, UnappliedFilter, VegaLite
from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.editor import _dispose_on_session_end
from panel_flowdash.export.build import FAILED_TEXT, ExportContext
from panel_flowdash.export.document import Placeholder
from panel_flowdash.registry import register
from panel_flowdash.views.table import TABLE_ID
from panel_flowdash.views.vegalite import VEGALITE_ID

ROWS = pd.DataFrame(
    {
        "state": ["CA", "TX", "TX", "TX", "IA"],
        "year": [1999, 2001, 2010, 2010, 2015],
        "capacity": [3.0, 1.5, 2.0, 2.5, 1.0],
    }
)


class Aggregated:
    """A Queryable summing ``capacity`` by ``by``, filtered on the rows it sums, like a metric."""

    def __init__(self, rows: pd.DataFrame, by: Sequence[str] = ()):
        self._rows = rows
        self._by = list(by)

    def _result(self) -> pd.DataFrame:
        if not self._by:
            return pd.DataFrame({"capacity": [self._rows["capacity"].sum()]})
        return self._rows.groupby(self._by, as_index=False)["capacity"].sum()

    def schema(self):
        return NarwhalsQueryable(nw.from_native(self._result())).schema()

    def distinct_values(self, col: str, limit: int = 200) -> list[t.Any]:
        return NarwhalsQueryable(nw.from_native(self._result())).distinct_values(col, limit)

    def filterable_columns(self) -> list[str]:
        return list(dict.fromkeys([*self._by, "capacity", *self._rows.columns]))

    def filter_values(self, column: str) -> list[t.Any] | None:
        if column not in self._rows:
            return None
        values = self._rows[column]
        if column == "year":
            return values.min().item(), values.max().item()
        return sorted(values.unique().tolist())

    def apply_filters(
        self, predicates: Sequence[Predicate]
    ) -> tuple[Aggregated, list[UnappliedFilter]]:
        filtered, unapplied = NarwhalsQueryable(nw.from_native(self._rows)).apply_filters(
            predicates
        )
        return Aggregated(filtered.to_frame().to_pandas(), self._by), unapplied

    def to_frame(self, *, limit: int | None = None) -> nw.DataFrame[t.Any]:
        frame = nw.from_native(self._result())
        return frame if limit is None else frame.head(limit)


KPI_SPEC = {"mark": "text", "encoding": {"text": {"field": "capacity", "type": "quantitative"}}}


class TestViewOverAnAggregate:
    def test_a_view_offers_the_columns_its_input_filters_on(self):
        view = VegaLite(data=Aggregated(ROWS), spec=KPI_SPEC)
        assert view.__flowdash_columns__() == ["capacity", "state", "year"]

    def test_a_view_asks_its_input_for_the_values_of_a_column(self):
        view = VegaLite(data=Aggregated(ROWS), spec=KPI_SPEC)
        assert view.__flowdash_column_values__("state") == ["CA", "IA", "TX"]
        assert view.__flowdash_column_values__("year") == (1999, 2015)

    def test_a_filter_on_a_column_the_input_aggregates_filters_before_it_aggregates(self):
        view = VegaLite(data=Aggregated(ROWS), spec=KPI_SPEC)
        assert view._last_frame["capacity"].to_list() == [10.0]
        assert (
            view.__flowdash_apply_filters__({"state": Predicate("state", "in", ("TX",))}) is None
        )
        assert view._last_frame["capacity"].to_list() == [6.0]
        view.__flowdash_apply_filters__({"year": Predicate("year", "range", (2005, 2020))})
        assert view._last_frame["capacity"].to_list() == [5.5]

    def test_a_grouped_aggregate_filters_on_its_group_and_the_rows_it_sums(self):
        table = Table(data=Aggregated(ROWS, by=["state"]))
        assert table.__flowdash_columns__() == ["state", "capacity", "year"]
        table.__flowdash_apply_filters__(
            {
                "state": Predicate("state", "in", ("TX", "IA")),
                "year": Predicate("year", "range", (2005, 2020)),
            }
        )
        assert table._last_frame.rows() == [("IA", 1.0), ("TX", 4.5)]

    def test_the_input_reports_the_filters_it_skips(self):
        view = VegaLite(data=Aggregated(ROWS), spec=KPI_SPEC)
        skipped = view.__flowdash_apply_filters__({"state": Predicate("state", "range", (1, 2))})
        assert list(skipped) == ["state"]
        assert view._last_frame["capacity"].to_list() == [10.0]

    def test_an_input_without_the_hooks_offers_its_schema(self):
        view = VegaLite(data=ROWS, spec=KPI_SPEC)
        assert view.__flowdash_columns__() == ["state", "year", "capacity"]
        assert view.__flowdash_column_values__("state") == ["CA", "IA", "TX"]
        assert view.__flowdash_column_values__("year") == (1999, 2015)


@pytest.fixture
def aggregate_editor():
    @register(
        page=False,
        component=True,
        title="Aggregate Source",
        provides=[{"key": "data", "type": "Queryable"}],
    )
    class AggregateSource(Viewer):
        @param.output("data", param.Parameter)
        def data_out(self):
            return Aggregated(ROWS)

        def __panel__(self):
            return pn.pane.Str("aggregate")

    editor = FlowDash({"Test/AggregateSource": AggregateSource}, notifications=False)
    yield editor
    editor.dispose()


def test_a_global_filter_on_an_aggregated_column_reaches_a_view(aggregate_editor):
    editor = aggregate_editor
    ops = DashboardOps(editor)
    ops.add_node("Test/AggregateSource", {}, name="src")
    ops.add_node(VEGALITE_ID, {"spec": KPI_SPEC}, name="kpi")
    ops.connect("src.data", "kpi.data")
    iid = ops._instance("kpi")
    kpi = editor._component_instances[iid]

    filters = editor._global_filters
    assert {"state", "year"} <= set(filters.available_columns())
    assert filters.options("state") == ["CA", "IA", "TX"]
    assert filters.span("year") == (1999, 2015)

    editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
    assert kpi._last_frame["capacity"].to_list() == [6.0]
    assert filters.notes(iid)[1] == ""


LABELS = {"state": "State", "capacity": "Capacity (MW)", "year": "Year online"}

CHART_SPEC = {
    "mark": "bar",
    "encoding": {
        "x": {"field": "state", "type": "nominal"},
        "y": {"field": "capacity", "type": "quantitative", "aggregate": "sum"},
        "color": {"field": "year", "type": "ordinal", "title": "Commissioned"},
    },
}


@pytest.fixture
def labelled_editor():
    editor = FlowDash(notifications=False, column_labels=LABELS.get)
    yield editor
    editor.dispose()


def _placed(editor, component, config):
    ops = DashboardOps(editor)
    ops.add_node(component, config, name="view")
    view = editor._component_instances[ops._instance("view")]
    view.data = ROWS
    return view


@pytest.mark.parametrize("component", [TABLE_ID, VEGALITE_ID])
def test_session_end_releases_view_and_editor(component):
    editor = FlowDash(notifications=False)
    view = _placed(editor, component, {})
    editor_ref, view_ref = weakref.ref(editor), weakref.ref(view)
    _dispose_on_session_end(editor_ref, None)
    del editor, view
    gc.collect()
    assert editor_ref() is None
    assert view_ref() is None


@pytest.mark.parametrize("component", [TABLE_ID, VEGALITE_ID])
@pytest.mark.parametrize("failure", ["schema", "collect"])
def test_failed_refresh_does_not_export_last_data(
    labelled_editor, component, failure, monkeypatch
):
    spec = (
        CHART_SPEC if component == VEGALITE_ID else {"sorters": [{"field": "state", "dir": "asc"}]}
    )
    view = _placed(labelled_editor, component, {"spec": spec})
    ctx = ExportContext(format="html", node="view")
    assert view._last_frame is not None
    if failure == "schema":
        view.data = ROWS.rename(columns={"state": "region"})
    else:

        def fail(*args, **kwargs):
            raise RuntimeError("could not collect")

        with monkeypatch.context() as patch:
            patch.setattr(view, "_materialize", fail)
            view.data = ROWS.iloc[:2]
    assert view._error
    assert view.__export__(ctx) == Placeholder(FAILED_TEXT, node="view")
    assert view._last_frame is None and view._last_spec is None
    view.data = ROWS.iloc[-1:]
    assert not view._error
    assert view.__export__(ctx) != Placeholder(FAILED_TEXT, node="view")
    assert len(view._last_frame) == 1


class TestColumnLabels:
    def test_a_chart_titles_its_channels_by_their_labels(self, labelled_editor):
        chart = _placed(labelled_editor, VEGALITE_ID, {"spec": CHART_SPEC})
        encoding = chart._rendered.object["encoding"]
        assert encoding["x"]["title"] == "State"
        assert encoding["y"]["title"] == "Sum of Capacity (MW)"
        assert encoding["color"]["title"] == "Commissioned"
        assert "title" not in chart.spec["encoding"]["x"]

    def test_a_table_heads_its_columns_by_their_labels(self, labelled_editor):
        table = _placed(labelled_editor, TABLE_ID, {"spec": {"titles": {"year": "Online"}}})
        assert table._rendered.titles == {
            "year": "Online",
            "state": "State",
            "capacity": "Capacity (MW)",
        }
        assert list(table.__flowdash_preview__().columns) == ["State", "Online", "Capacity (MW)"]
        assert table.spec == {"titles": {"year": "Online"}}

    def test_a_label_naming_another_column_is_left_out(self):
        editor = FlowDash(notifications=False, column_labels={"capacity": "year"}.get)
        try:
            table = _placed(editor, TABLE_ID, {})
            assert table._rendered.titles == {}
        finally:
            editor.dispose()

    def test_views_relabel_when_the_labels_change(self, labelled_editor):
        table = _placed(labelled_editor, TABLE_ID, {})
        labelled_editor.column_labels = {"state": "Region"}.get
        assert table._rendered.titles == {"state": "Region"}
        labelled_editor.column_labels = None
        assert table._rendered.titles == {}

    def test_a_failing_label_keeps_the_column_name(self):
        def broken(column):
            raise RuntimeError(column)

        editor = FlowDash(notifications=False, column_labels=broken)
        try:
            chart = _placed(editor, VEGALITE_ID, {"spec": CHART_SPEC})
            assert "title" not in chart._rendered.object["encoding"]["x"]
        finally:
            editor.dispose()
