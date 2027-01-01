"""Global filters: column matching, opt-outs, local filters, the protocol, the YAML and the stores."""

import datetime as dt
import json
import sqlite3
from contextlib import closing

import pandas as pd
import panel as pn
import param
import pytest
import yaml
from panel.viewable import Viewer

from panel_flowdash import (
    FlowDash,
    MemoryAssetStore,
    Predicate,
    Selection,
    register,
    request_filters,
)
from panel_flowdash.agent import DashboardOps
from panel_flowdash.agent.yaml_format import (
    DashboardYAMLError,
    dashboard_from_yaml,
    dashboard_to_dict,
)
from panel_flowdash.asset_store import AssetModel, AssetStore
from panel_flowdash.global_filters import (
    MAX_OPTIONS,
    FilterError,
    FilterTarget,
    check_filters,
    column_span,
    filter_frame,
    predicate,
    resolve_view,
    skipped_filters,
)
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.port_types import register_port_type
from panel_flowdash.queryable import NarwhalsQueryable
from panel_flowdash.turns import change_labels
from panel_flowdash.ui.global_filters import FilterBar
from panel_flowdash.value_text import RESTRICTED_ERROR_TEXT
from panel_flowdash.views.table import TABLE_ID
from tests._helpers.global_filters import (
    BY_REGION,
    COMPONENTS,
    FLEET,
    Table,
    rows,
)


@pytest.fixture
def ops():
    editor = FlowDash(COMPONENTS, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("T/Fleet", {}, name="fleet")
    ops.add_node("T/Regions", {}, name="regions")
    ops.add_node("T/Recent", {}, name="recent")
    for name in ("by_state", "reference", "regional", "latest"):
        ops.add_node("T/Table", {}, name=name)
    ops.connect("fleet.data", "by_state.table")
    ops.connect("fleet.data", "reference.table")
    ops.connect("regions.data", "regional.table")
    ops.connect("fleet.data", "recent.data")
    ops.connect("recent.filtered", "latest.table")
    yield ops
    editor.dispose()


def notes(ops, name):
    return ops.editor._global_filters.notes(ops._instance(name))


def test_linked_selection_filters_view_inputs_but_not_transforms(ops):
    ops.add_node("Views/VegaLite", {}, name="map")
    ops.connect("fleet.data", "map.data")
    ops.editor.set_filters([{"column": "mw", "value": [2, 5]}])
    chart = ops.editor._component_instances["map"]
    chart.selection = Selection((Predicate("state", "in", ("TX",)),))
    assert rows(ops, "by_state") == [3.0]
    assert notes(ops, "regional")[1] == "Not filtered by map selection"
    assert "no column 'state'" in notes(ops, "regional")[2]
    assert len(ops.editor._component_instances["recent"].data) == 5
    ops.editor.exclude_from_selections("by_state")
    assert rows(ops, "by_state") == [2.0, 3.0, 4.0, 5.0]
    chart.selection = Selection()
    assert rows(ops, "latest") == [3.0, 4.0, 5.0]


def test_filter_target_without_selection_support_does_not_report_skips(ops):
    ops.add_node("Views/VegaLite", {}, name="map")
    ops.add_node("T/Query", {}, name="query")
    ops.editor.set_filters([{"column": "state", "value": ["TX"]}])
    query = ops.editor._component_instances["query"]
    received = query.received
    ops.editor._component_instances["map"].selection = Selection(
        (Predicate("year", "in", (2001,)),)
    )
    assert notes(ops, "query") == ([], "", "")
    assert query.received is received


def test_selection_target_receives_one_selection_per_source_and_reports_skips(ops):
    ops.add_node("Views/VegaLite", {}, name="map")
    ops.connect("fleet.data", "map.data")
    ops.add_node("T/Query", {}, name="query")
    query = ops.editor._component_instances["query"]
    received = []

    def apply(selections):
        received.append(tuple(selections))
        return {s.source: "unsupported by backend" for s in selections}

    query.__flowdash_apply_selections__ = apply
    ops.editor.set_selections([{"group": "a"}, {"group": "b"}])
    chart = ops.editor._component_instances["map"]
    selection = Selection((Predicate("state", "in", ("TX",)),), source="map")
    chart.selection = selection
    assert received == [(selection,)]
    assert notes(ops, "query")[1:] == (
        "Not filtered by map selection",
        "map selection: unsupported by backend",
    )
    chart.selection = Selection()
    assert received[-1] == ()
    assert not notes(ops, "query")[1]


class TestMatching:
    def test_filter_failure_marks_the_tile_until_recovery(self, ops, monkeypatch):
        def fail(*args):
            raise RuntimeError("backend unavailable")

        editor = ops.editor
        editor.mode = "dashboard"
        tile = editor._inspect_tiles[ops._instance("by_state")]
        with monkeypatch.context() as patch:
            patch.setattr(NarwhalsQueryable, "apply_filters", fail)
            editor.set_filters([{"column": "state", "value": ["TX"]}])
            assert rows(ops, "by_state") == FLEET.mw.tolist()
            assert [n["label"] for n in tile.notes] == ["Not filtered by state"]
            assert "backend unavailable" not in notes(ops, "by_state")[2]
        editor.set_filter_value("state", ["OK"])
        assert rows(ops, "by_state") == [2.0]
        assert not tile.notes

    def test_same_schema_changes_choices_and_range_on_builtin_table(self):
        editor = FlowDash(COMPONENTS, notifications=False)
        source = editor.add_component("T/Fleet")
        table = editor.add_component(TABLE_ID)
        editor.connect(source, "data", table, "data")
        editor.set_filters(
            [{"column": "state", "widget": "select"}, {"column": "year", "widget": "range"}]
        )
        bar = FilterBar(filters=editor._global_filters, editable=True)
        select, slider = bar._widgets["state"][0], bar._widgets["year"][0]
        assert "CA" in select.options and slider.end == 2021
        editor._component_instances[source].data = FLEET.iloc[:2]
        assert select.options == ["OK", "TX"]
        assert (slider.start, slider.end) == (2001, 2005)
        editor.dispose()

    def test_a_filter_reaches_every_view_with_the_column(self, ops):
        editor = ops.editor
        editor.set_filters([{"column": "state", "widget": "select"}])
        assert rows(ops, "by_state") == [1.0, 2.0, 3.0, 4.0, 5.0]
        editor.set_filter_value("state", ["TX"])
        assert rows(ops, "by_state") == rows(ops, "reference") == [1.0, 3.0]
        assert rows(ops, "regional") == [6.0, 4.0]
        editor.set_filter_value("state", None)
        assert rows(ops, "by_state") == [1.0, 2.0, 3.0, 4.0, 5.0]

    def test_sources_and_transforms_are_not_filtered(self, ops):
        editor = ops.editor
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        fleet = editor.graph.get_state(ops._instance("fleet")).data
        assert len(fleet) == 5
        assert len(editor._component_instances[ops._instance("recent")].data) == 5

    def test_a_range_filter(self, ops):
        ops.editor.set_filters([{"column": "year", "widget": "range", "value": [2005, 2020]}])
        assert rows(ops, "by_state") == [2.0, 3.0, 4.0]
        ops.editor.set_filter_value("year", [None, 2005])
        assert rows(ops, "by_state") == [1.0, 2.0]

    def test_the_widget_follows_the_column_type(self, ops):
        filters = ops.editor._global_filters
        assert filters.widget({"column": "year"}) == "range"
        assert filters.widget({"column": "state"}) == "select"
        assert filters.options("state") == ["CA", "IA", "OK", "TX"]
        assert filters.span("year") == (2001, 2021)

    def test_new_data_is_filtered_as_it_arrives(self, ops):
        ops.editor.set_filters([{"column": "state", "value": ["CA"]}])
        fleet = ops.editor._component_instances[ops._instance("fleet")]
        fleet.data = pd.concat([FLEET, FLEET])
        assert rows(ops, "by_state") == [4.0, 4.0]

    def test_columns_are_added_to_the_menu(self, ops):
        assert ops.editor._global_filters.available_columns() == ["mw", "region", "state", "year"]
        ops.editor.set_filters([{"column": "state"}])
        assert "state" not in ops.editor._global_filters.available_columns()


class TestOptOutAndHints:
    def test_a_view_opts_out_and_back_in_as_undoable_edits(self, ops):
        editor = ops.editor
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        editor.exclude_from_filter("state", ops._instance("reference"))
        assert rows(ops, "reference") == [1.0, 2.0, 3.0, 4.0, 5.0]
        assert rows(ops, "by_state") == [1.0, 3.0]
        assert editor.filters[0]["exclude"] == [ops._instance("reference")]
        editor.undo()
        assert rows(ops, "reference") == [1.0, 3.0]
        editor.exclude_from_filter("state", ops._instance("reference"))
        editor.exclude_from_filter("state", ops._instance("reference"), excluded=False)
        assert "exclude" not in editor.filters[0]
        assert rows(ops, "reference") == [1.0, 3.0]

    def test_a_view_without_the_column_says_so(self, ops):
        editor = ops.editor
        editor.set_filters([{"column": "state", "label": "State"}])
        assert notes(ops, "regional")[1] == ""
        editor.set_filter_value("state", ["TX"])
        _, hint, detail = notes(ops, "regional")
        assert hint == "Not filtered by State"
        assert "no column 'state'" in detail
        assert notes(ops, "by_state")[1] == ""

    def test_an_opted_out_view_says_so(self, ops):
        editor = ops.editor
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        editor.exclude_from_filter("state", ops._instance("reference"))
        _, hint, detail = notes(ops, "reference")
        assert hint == "Not filtered by state"
        assert "opts out" in detail

    def test_the_hint_is_on_the_tile(self, ops):
        editor = ops.editor
        editor.mode = "dashboard"
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        tile = editor._inspect_tiles[ops._instance("regional")]
        assert bool(tile.notes)
        assert [n["label"] for n in tile.notes] == ["Not filtered by state"]
        editor.set_filter_value("state", None)
        assert not tile.notes

    def test_removing_a_view_drops_its_opt_out(self, ops):
        editor = ops.editor
        editor.set_filters([{"column": "state"}])
        editor.exclude_from_filter("state", ops._instance("reference"))
        ops.remove_node("reference")
        assert editor.filters == [{"column": "state"}]


@register(component=True, page=False, provides=[{"key": "total", "type": "Number"}])
class Total(Viewer):
    total = param.Number(default=None, allow_None=True)

    def __panel__(self):
        return pn.pane.Str("total")


@pytest.fixture
def kpi():
    editor = FlowDash({**COMPONENTS, "T/Total": Total}, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("T/Fleet", {}, name="fleet")
    ops.add_node("T/Table", {}, name="by_state")
    ops.connect("fleet.data", "by_state.table")
    ops.add_node("T/Total", {}, name="total")
    ops.add_node("Widgets/KPI", {"label": "Capacity"}, name="capacity")
    ops.connect("total.total", "capacity.value")
    yield ops
    editor.dispose()


class TestSummaryViews:
    def test_a_kpi_says_a_filter_does_not_reach_it(self, kpi):
        editor = kpi.editor
        editor._component_instances[kpi._instance("total")].total = 15.0
        editor.set_filters([{"column": "state", "label": "State"}])
        assert notes(kpi, "capacity")[1] == ""
        editor.set_filter_value("state", ["TX"])
        _, hint, detail = notes(kpi, "capacity")
        assert hint == "Not filtered by State"
        assert "worked out before the filters" in detail
        assert notes(kpi, "by_state")[1] == ""

    def test_an_opted_out_kpi_says_so(self, kpi):
        editor = kpi.editor
        editor._component_instances[kpi._instance("total")].total = 15.0
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        editor.exclude_from_filter("state", kpi._instance("capacity"))
        assert "opts out" in notes(kpi, "capacity")[2]

    def test_a_kpi_without_a_number_has_no_hint(self, kpi):
        kpi.editor.set_filters([{"column": "state", "value": ["TX"]}])
        assert notes(kpi, "capacity")[1] == ""

    def test_a_kpi_given_its_number_directly_has_no_hint(self, kpi):
        editor = kpi.editor
        kpi.add_node("Widgets/KPI", {"label": "Share"}, name="share")
        iid = kpi._instance("share")
        editor.graph.set_literal(iid, "value", 0.5)
        assert editor.graph.get_state(iid).value == 0.5
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        assert notes(kpi, "share")[1] == ""

    def test_the_hint_comes_with_the_number(self, kpi):
        editor = kpi.editor
        editor.mode = "dashboard"
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        tile = editor._inspect_tiles[kpi._instance("capacity")]
        assert not tile.notes
        editor._component_instances[kpi._instance("total")].total = 15.0
        assert bool(tile.notes)
        assert [n["label"] for n in tile.notes] == ["Not filtered by state"]
        editor._component_instances[kpi._instance("total")].total = None
        assert not tile.notes

    @pytest.mark.parametrize("area", ["top", "sidebar"])
    def test_a_kpi_beside_the_grid_shows_the_hint(self, kpi, area):
        from panel_flowdash.ui import tile_layout

        editor = kpi.editor
        editor.mode = "dashboard"
        iid = kpi._instance("capacity")
        tile_layout.move_to_area(editor, iid, area)
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        editor._component_instances[kpi._instance("total")].total = 15.0
        _, note = editor._view_controls._provenance[iid]
        assert note.visible
        (hint,) = note.objects
        assert hint.label == "Not filtered by state"
        assert "worked out before the filters" in hint.description
        editor._component_instances[kpi._instance("total")].total = None
        assert not note.visible


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class MaybeFleet(Viewer):
    """A source whose rows may not have arrived yet."""

    data = param.DataFrame(default=FLEET, allow_None=True)

    def __panel__(self):
        return pn.ui.Str("fleet")


class TestLocalFilters:
    def test_global_and_local_filters_combine(self, ops):
        ops.editor.set_filters([{"column": "state", "value": ["TX"]}])
        assert rows(ops, "latest") == [3.0]

    def test_a_shared_filter_node_chip_counts_views_whose_data_arrived_later(self):
        editor = FlowDash({**COMPONENTS, "T/MaybeFleet": MaybeFleet}, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("T/MaybeFleet", {}, name="fleet")
        ops.add_node("T/Recent", {}, name="recent")
        ops.add_node("T/Table", {}, name="first")
        ops.add_node("T/Table", {}, name="second")
        ops.connect("fleet.data", "recent.data")
        ops.connect("recent.filtered", "first.table")
        ops.connect("recent.filtered", "second.table")
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        filters = editor._global_filters
        chip = (ops._instance("recent"), editor._instance_title(ops._instance("recent")))
        assert filters.shared == [chip]
        instance(ops, "fleet").data = None
        filters.apply()
        assert filters.shared == []
        instance(ops, "fleet").data = FLEET
        filters.apply(only={ops._instance("first")})
        assert filters.shared == [chip]
        editor.remove_component(ops._instance("second"))
        filters.apply(only={ops._instance("first")})
        assert filters.shared == []
        editor.dispose()

    def test_filter_nodes_are_chips_on_the_views_they_feed(self, ops):
        chips, _, _ = notes(ops, "latest")
        assert chips == [
            (ops._instance("recent"), ops.editor._instance_title(ops._instance("recent")))
        ]
        assert notes(ops, "by_state")[0] == []
        ops.editor.mode = "dashboard"
        tile = ops.editor._inspect_tiles[ops._instance("latest")]
        assert [n["icon"] for n in tile.notes] == ["filter_alt"]


class TestProtocol:
    def test_a_component_filtering_itself_gets_the_predicates_of_its_columns(self):
        editor = FlowDash(COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("T/Query", {}, name="query")
        query = editor._component_instances[ops._instance("query")]
        assert isinstance(query, FilterTarget)
        editor.set_filters([{"column": "state"}, {"column": "mw", "widget": "range"}])
        editor.set_filter_value("state", ["TX"])
        editor.set_filter_value("mw", [1, 2])
        assert query.received[-1] == {"state": Predicate("state", "in", ("TX",))}
        assert "NM" in editor._global_filters.options("state")
        editor.exclude_from_filter("state", ops._instance("query"))
        assert query.received[-1] == {}
        _, hint, _ = editor._global_filters.notes(ops._instance("query"))
        assert hint == "Not filtered by state, mw"
        editor.dispose()


@pytest.fixture
def late():
    editor = FlowDash(COMPONENTS, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("T/Spec", {}, name="spec")
    ops.add_node("T/LateQuery", {}, name="late")
    ops.connect("spec.spec", "late.spec")
    editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
    yield ops
    editor.dispose()


def instance(ops, name):
    return ops.editor._component_instances[ops._instance(name)]


@register(
    component=True,
    page=False,
    config=["columns"],
    provides=[{"key": "spec", "type": "dict"}],
)
class ColumnSpec(Viewer):
    """A source whose config names the columns of the query it hands on."""

    columns = param.List(default=[])

    @param.output(param.Dict)
    @param.depends("columns")
    def spec(self):
        return {"columns": list(self.columns)}

    def __panel__(self):
        return pn.ui.Str("columns")


class TestLateColumns:
    def test_a_new_query_at_an_input_reads_the_columns_again(self, late):
        query = instance(late, "late")
        assert query.received[-1:] in ([], [{}])
        assert notes(late, "late")[1] == "Not filtered by State"
        instance(late, "spec").spec = {"columns": ["state", "year"]}
        assert query.received[-1] == {"state": Predicate("state", "in", ("TX",))}
        assert notes(late, "late")[1] == ""
        assert "year" in late.editor._global_filters.available_columns()

    def test_a_config_edit_reapplies_the_filters_downstream_only(self, monkeypatch):
        editor = FlowDash({**COMPONENTS, "T/ColumnSpec": ColumnSpec}, notifications=False)
        ops = DashboardOps(editor)
        for source, view in (("spec", "late"), ("other_spec", "other")):
            ops.add_node("T/ColumnSpec", {}, name=source)
            ops.add_node("T/LateQuery", {}, name=view)
            ops.connect(f"{source}.spec", f"{view}.spec")
        editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
        filters = editor._global_filters
        updated = []
        update = filters._update
        monkeypatch.setattr(
            filters,
            "_update",
            lambda iid, *args, **kw: updated.append(iid) or update(iid, *args, **kw),
        )
        ops.set_config("spec", {"columns": ["state"]})
        assert instance(ops, "late").received[-1] == {"state": Predicate("state", "in", ("TX",))}
        assert notes(ops, "late")[1] == ""
        assert ops._instance("other") not in updated
        updated.clear()
        editor.set_node_description(ops._instance("late"), "Late rows")
        assert updated == []
        ops.disconnect("other_spec.spec", "other.spec")
        assert ops._instance("other") in updated
        updated.clear()
        editor.set_input_value(ops._instance("other"), "spec", {"columns": ["state"]})
        assert ops._instance("other") in updated
        assert ops._instance("late") not in updated
        editor.dispose()

    def test_request_filters_hands_the_filters_over_again(self, late):
        query = instance(late, "late")
        query.extra = ["state"]
        assert query.received[-1:] in ([], [{}])
        assert request_filters(query) is True
        assert query.received[-1] == {"state": Predicate("state", "in", ("TX",))}
        count = len(query.received)
        assert request_filters(query) is True
        assert len(query.received) == count + 1
        assert request_filters(object()) is False

    def test_requesting_filters_while_taking_them_hands_them_over_once_more(self, late):
        query = instance(late, "late")
        calls = []

        def apply(filters):
            calls.append(dict(filters))
            assert request_filters(query) is True

        query.__flowdash_apply_filters__ = apply
        query.extra = ["state"]
        request_filters(query)
        assert calls == [{"state": Predicate("state", "in", ("TX",))}] * 2
        calls.clear()
        late.editor.set_filter_value("state", ["OK"])
        assert calls == [{"state": Predicate("state", "in", ("OK",))}] * 2


register_port_type("test.TypedQuery", columns=lambda query: query.get("types"))


@register(component=True, page=False, provides=[{"key": "query", "type": "test.TypedQuery"}])
class TypedSource(Viewer):
    """A source handing on a query whose port type reads its column types, as a Lumen pipeline."""

    query = param.Dict(default={"types": {"state": "string", "mw": "number", "year": "integer"}})

    def __panel__(self):
        return pn.pane.Str("typed")


@register(
    component=True,
    page=False,
    tags=["view"],
    requires=[{"key": "query", "type": "test.TypedQuery"}],
)
class TypedQueryView(Viewer):
    """A view declaring its columns, one of them with no type its input's reader knows."""

    query = param.Dict(default=None, allow_None=True)

    def __flowdash_columns__(self):
        return None if self.query is None else [*self.query["types"], "dimension"]

    def __flowdash_apply_filters__(self, filters):
        return {}

    def __panel__(self):
        return pn.pane.Str("typed view")


@pytest.fixture
def typed():
    editor = FlowDash({"T/TypedSource": TypedSource, "T/TypedQueryView": TypedQueryView})
    ops = DashboardOps(editor)
    ops.add_node("T/TypedSource", {}, name="source")
    ops.add_node("T/TypedQueryView", {}, name="view")
    ops.connect("source.query", "view.query")
    yield ops
    editor.dispose()


@register(component=True, page=False, tags=["view"])
class TypedResultView(Viewer):
    """A view declaring the columns of its own result with their types, as a SQL tile does."""

    columns = param.Dict(default={"t_state": "VARCHAR", "total": "number", "dimension": None})

    def __flowdash_columns__(self):
        return self.columns

    def __flowdash_apply_filters__(self, filters):
        return {}

    def __panel__(self):
        return pn.pane.Str("result")


def _add_labels(editor):
    from panel_flowdash.ui.global_filters import FilterBar

    bar = FilterBar(filters=editor._global_filters, editable=True)
    bar.sync()
    return {item["column"]: item["label"] for item in bar._add.items}


class TestColumnTypes:
    def test_a_view_declaring_typed_columns_of_its_own_result_shows_their_icons(self):
        editor = FlowDash({"T/Result": TypedResultView}, notifications=False)
        DashboardOps(editor).add_node("T/Result", {}, name="result")
        assert _add_labels(editor) == {
            "dimension": "dimension",
            "t_state": ":material/text_fields@color=fdmuted: t_state",
            "total": ":material/numbers@color=fdmuted: total",
        }
        editor.dispose()

    def test_declared_types_win_over_the_reader_of_the_views_input(self, typed):
        view = typed.editor._component_instances[typed._instance("view")]
        view.__flowdash_columns__ = lambda: {"state": "string", "year": "string"}
        assert typed.editor._global_filters.column_types() == {"state": "string", "year": "string"}

    def test_the_add_menu_reads_types_from_the_port_types_column_reader(self, typed):
        assert _add_labels(typed.editor) == {
            "dimension": "dimension",
            "mw": ":material/numbers@color=fdmuted: mw",
            "state": ":material/text_fields@color=fdmuted: state",
            "year": ":material/numbers@color=fdmuted: year",
        }

    def test_leaving_edit_mode_keeps_the_add_menu_rendered(self, typed):
        from bokeh.document import Document

        bar = FilterBar(filters=typed.editor._global_filters, editable=True)
        root = bar.__panel__().get_root(Document())
        menu = bar._add._models[root.ref["id"]][0]

        bar.editable = False
        assert not bar._add.visible and not bar.has_content
        bar.editable = True

        assert bar._add.visible and bar.has_content
        assert bar._add._models[root.ref["id"]][0] is menu

    def test_a_filter_on_a_typed_column_shows_its_icon(self, typed, served_stylesheets):
        from panel_flowdash.ui.global_filters import FilterBar

        typed.editor.set_filters([{"column": "mw"}, {"column": "dimension"}])
        bar = FilterBar(filters=typed.editor._global_filters, editable=True)
        bar.sync()
        assert "/assets/column-icon.css" in bar._add.stylesheets
        assert "/assets/column-icon.css" in bar._widgets["mw"][0].stylesheets
        labels = {column: w.label for column, (w, _) in bar._widgets.items()}
        assert labels == {"mw": ":material/numbers@color=fdmuted: mw", "dimension": "dimension"}

    def test_a_reader_that_fails_leaves_the_columns_untyped(self, typed, monkeypatch, caplog):
        import panel_flowdash.ui.global_filters as module

        def broken(value, port_type=None):
            raise RuntimeError("no schema")

        monkeypatch.setattr(module, "columns_of", broken)
        assert typed.editor._global_filters.column_types() == {}
        assert "Reading the column types" in caplog.text

    def test_dataframe_columns_keep_their_schema(self, ops):
        types = ops.editor._global_filters.column_types()
        assert {column: meta.kind for column, meta in types.items()} == {
            "state": "string",
            "year": "integer",
            "mw": "number",
            "region": "string",
        }


class TestReportedSkips:
    def test_a_skipped_filter_shows_as_a_hint_with_its_reason(self, late):
        late.editor.mode = "dashboard"
        query = instance(late, "late")
        query.unsupported = {"state": "is a number in this table"}
        instance(late, "spec").spec = {"columns": ["state"]}
        assert query.received[-1] == {"state": Predicate("state", "in", ("TX",))}
        _, hint, detail = notes(late, "late")
        assert hint == "Not filtered by State"
        assert detail == "State: is a number in this table"
        tile = late.editor._inspect_tiles[late._instance("late")]
        assert [n["label"] for n in tile.notes] == ["Not filtered by State"]
        query.unsupported = {}
        request_filters(query)
        assert notes(late, "late")[1] == ""
        assert not tile.notes

    def test_a_failure_skips_every_filter_handed_over(self, late):
        query = instance(late, "late")
        query.unsupported = {"raise": True}
        instance(late, "spec").spec = {"columns": ["state"]}
        _, hint, detail = notes(late, "late")
        assert hint == "Not filtered by State"
        assert "the query is broken" in detail

    def test_a_refusal_shows_as_restricted_without_naming_the_resource(self, late):
        query = instance(late, "late")
        query.unsupported = {"refuse": True}
        instance(late, "spec").spec = {"columns": ["state"]}
        _, hint, detail = notes(late, "late")
        assert hint == "Not filtered by State"
        assert RESTRICTED_ERROR_TEXT in detail
        assert "salaries" not in detail and "permission" not in detail

    def test_skipped_filters_takes_a_mapping_or_pairs(self):
        assert skipped_filters(None, {"a"}) == {}
        assert skipped_filters({"a": "no", "z": "x"}, {"a"}) == {"a": "no"}
        assert skipped_filters([("a", "no")], {"a"}) == {"a": "no"}
        assert skipped_filters(["a"], {"a"}) == {"a": "could not be applied"}
        with pytest.raises(TypeError):
            skipped_filters(3, {"a"})


class TestSelectionCap:
    def test_a_selection_larger_than_the_options_limit_is_refused(self, ops):
        editor = ops.editor
        editor.set_filters([{"column": "state", "widget": "select"}])
        editor.set_filter_value("state", [f"S{i}" for i in range(MAX_OPTIONS)])
        with pytest.raises(FilterError, match=f"at most {MAX_OPTIONS} values"):
            editor.set_filter_value("state", [f"S{i}" for i in range(MAX_OPTIONS + 1)])
        with pytest.raises(FilterError, match="at most"):
            check_filters([{"column": "state", "value": list(range(MAX_OPTIONS + 1))}])

    def test_options_stop_at_the_limit(self, ops):
        feed(ops, "fleet", pd.DataFrame({"state": [f"S{i:05}" for i in range(3 * MAX_OPTIONS)]}))
        feed(ops, "regions", pd.DataFrame({"state": [f"R{i:05}" for i in range(MAX_OPTIONS)]}))
        assert len(ops.editor._global_filters.options("state")) == MAX_OPTIONS


class TestPure:
    def test_filter_frame_skips_missing_columns(self):
        keep = {"state": Predicate("state", "in", ("TX",)), "x": Predicate("x", "in", (1,))}
        assert filter_frame(FLEET, keep)["mw"].tolist() == [1.0, 3.0]
        assert filter_frame(BY_REGION, keep) is BY_REGION
        assert filter_frame("text", keep) == "text"

    def test_predicates(self):
        assert predicate({"column": "s"}, None) is None
        assert predicate({"column": "s", "widget": "select"}, []) is None
        assert predicate({"column": "y", "widget": "range"}, [None, None]) is None
        dated = predicate({"column": "d", "widget": "range"}, ["2020-01-01", None])
        assert str(dated) == "d >= 2020-01-01"

    def test_resolve_view_of_a_summary(self):
        filters = [{"column": "a"}, {"column": "b", "exclude": ["v"]}]
        active = {c: Predicate(c, "in", (1,)) for c in ("a", "b")}
        applied, skipped = resolve_view(filters, active, "v", None, summary=True)
        assert applied == {}
        assert skipped == {"a": "summary", "b": "excluded"}

    def test_resolve_view(self):
        filters = [{"column": "a"}, {"column": "b", "exclude": ["v"]}, {"column": "c"}]
        active = {c: Predicate(c, "in", (1,)) for c in ("a", "b")}
        applied, skipped = resolve_view(filters, active, "v", {"b"})
        assert applied == {}
        assert skipped == {"a": "missing", "b": "excluded"}

    @pytest.mark.parametrize(
        ("filters", "message"),
        [
            ({}, "must be a list"),
            ([{"label": "x"}], r"filters\[0\].column: must name a column"),
            ([{"column": "a"}, {"column": "a"}], "a second time"),
            ([{"column": "a", "widget": "slider"}], "must be select or range"),
            ([{"column": "a", "widget": "range", "value": [1]}], r"\[start, end\]"),
            ([{"column": "a", "value": "TX"}], "must be a list"),
            ([{"column": "a", "exclude": "v"}], "list of node names"),
            ([{"column": "a", "pinned": True}], "unknown key 'pinned'"),
        ],
    )
    def test_refuses_malformed_filters(self, filters, message):
        with pytest.raises(FilterError, match=message):
            check_filters(filters)


FILTERS = """\
filters:
- column: state
  label: State
  widget: select
  value: [TX]
  exclude: [reference]
- column: year
  widget: range
"""


class TestYAML:
    def test_round_trip(self, ops):
        editor = ops.editor
        editor.set_filters(
            [
                {
                    "column": "state",
                    "label": "State",
                    "widget": "select",
                    "value": ["TX"],
                    "exclude": [ops._instance("reference")],
                },
                {"column": "year", "widget": "range"},
            ]
        )
        doc = dashboard_to_dict(editor)
        assert doc["filters"] == yaml.safe_load(FILTERS)["filters"]
        text = ops.get_dashboard()
        assert [i for i in ops.validate(text) if i.severity == "error"] == []
        editor.set_filters([])
        ops.replace_yaml(text, revision=ops.revision())
        assert editor.filters == doc["filters"]
        assert rows(ops, "by_state") == [1.0, 3.0]
        assert rows(ops, "reference") == [1.0, 2.0, 3.0, 4.0, 5.0]

    def test_no_filters_key_is_no_filters(self, ops):
        assert "filters" not in dashboard_to_dict(ops.editor)
        assert "filters" not in dashboard_from_yaml(ops.get_dashboard())

    def test_the_schema_accepts_filters(self, ops):
        jsonschema = pytest.importorskip("jsonschema")
        from panel_flowdash.agent import dashboard_schema

        ops.editor.set_filters([{"column": "state", "value": ["TX"]}])
        schema = dashboard_schema(ops.editor.component_specs)
        doc = dashboard_to_dict(ops.editor)
        jsonschema.validate(doc, schema)
        doc["filters"][0]["widget"] = "slider"
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(doc, schema)

    @pytest.mark.parametrize(
        ("filters", "message"),
        [
            ([{"column": "state", "exclude": ["nope"]}], r"filters\[0\].exclude: names no node"),
            ([{"column": "state", "pinned": True}], r"filters\[0\]: unknown key 'pinned'"),
            ([{"column": ""}], r"filters\[0\].column"),
        ],
    )
    def test_refuses_malformed_filters(self, ops, filters, message):
        doc = yaml.safe_load(ops.get_dashboard())
        doc["filters"] = filters
        with pytest.raises(DashboardYAMLError, match=message):
            dashboard_from_yaml(yaml.safe_dump(doc))

    def test_changes_are_labelled(self, ops):
        before = dashboard_to_dict(ops.editor)
        ops.editor.set_filters([{"column": "state"}])
        assert change_labels(before, dashboard_to_dict(ops.editor)) == ["Changed the filters"]


class TestStores:
    def _model(self):
        model = AssetModel(asset_id="d1", user_id="alice", title="T")
        model.filters = [{"column": "state", "value": ["TX"], "exclude": ["n1"]}]
        return model

    def test_an_older_model_loads_without_filters(self):
        data = {"asset_id": "d", "user_id": "u", "title": "T", "version": 3, "items": []}
        assert AssetModel.from_dict(data).filters == []
        assert "filters" not in AssetModel.from_dict(data).to_dict()

    @pytest.mark.parametrize("kind", ["memory", "sqlite", "json"])
    def test_selection_groups_survive_storage(self, kind, tmp_path):
        store = {
            "memory": MemoryAssetStore,
            "sqlite": lambda: AssetStore(tmp_path / "db.sqlite"),
            "json": lambda: JSONFolderAssetStore(tmp_path),
        }[kind]()
        model = self._model()
        model.selections = [{"group": "ships", "exclude": ["n1"]}]
        store.save_asset(model)
        model.selections[0]["exclude"].append("n2")
        assert store.load_asset("alice", "d1").selections == [
            {"group": "ships", "exclude": ["n1"]}
        ]

    def test_memory_store(self):
        store = MemoryAssetStore()
        store.save_asset(self._model())
        assert store.load_asset("alice", "d1").filters == self._model().filters

    def test_sqlite_store_drops_malformed_filters(self, tmp_path):
        store = AssetStore(tmp_path / "db.sqlite")
        store.save_asset(self._model())
        assert store.load_asset("alice", "d1").filters == self._model().filters
        with closing(sqlite3.connect(tmp_path / "db.sqlite")) as conn, conn:
            conn.execute("UPDATE assets SET filters_json = '[{\"column\": 1}]'")
        assert store.load_asset("alice", "d1").filters == []

    def test_json_store_drops_malformed_filters(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(self._model())
        assert store.load_asset("alice", "d1").filters == self._model().filters
        path = next(tmp_path.glob("*.json"))
        data = json.loads(path.read_text())
        data["filters"] = {"bad": True}
        path.write_text(json.dumps(data))
        assert store.load_asset("alice", "d1").filters == []

    def test_saved_and_loaded_by_the_editor(self, ops):
        editor = ops.editor
        editor.store = MemoryAssetStore()
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        model = editor.save()
        other = FlowDash(COMPONENTS, notifications=False, store=editor.store)
        other.load(model.asset_id)
        assert other.filters == editor.filters
        table = other._component_instances[ops._instance("by_state")].table
        assert table["mw"].tolist() == [1.0, 3.0]
        other.dispose()


@pytest.fixture
def mixed():
    """Two sources whose columns share names but not types, each feeding a view."""
    editor = FlowDash(COMPONENTS, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("T/Fleet", {}, name="left")
    ops.add_node("T/Fleet", {}, name="right")
    ops.add_node("T/Table", {}, name="a")
    ops.add_node("T/Table", {}, name="b")
    ops.connect("left.data", "a.table")
    ops.connect("right.data", "b.table")
    yield ops
    editor.dispose()


def feed(ops, name, frame):
    ops.editor._component_instances[ops._instance(name)].data = frame


def mws(ops, name):
    return rows(ops, name)


class TestTypeMismatches:
    def test_int_and_text_columns_of_one_name(self, mixed, caplog):
        feed(mixed, "right", FLEET.assign(year=FLEET["year"].astype(str)))
        editor = mixed.editor
        editor.set_filters([{"column": "year", "widget": "select", "value": [2005, "2010"]}])
        assert mws(mixed, "a") == [2.0, 3.0]
        assert mws(mixed, "b") == [2.0, 3.0]
        editor.set_filters([{"column": "year", "widget": "range", "value": [2005, 2020]}])
        assert mws(mixed, "a") == [2.0, 3.0, 4.0]
        assert mws(mixed, "b") == FLEET["mw"].tolist()
        _, hint, detail = notes(mixed, "b")
        assert hint == "Not filtered by year"
        assert "holds text" in detail
        assert notes(mixed, "a")[1] == ""
        assert "Runtime wiring error" not in caplog.text
        assert editor._global_filters.span("year") == (2001, 2021)

    def test_numeric_strings_filter_a_column_of_numbers(self, mixed):
        mixed.editor.set_filters(
            [{"column": "year", "widget": "range", "value": ["2005", "2010"]}]
        )
        assert mws(mixed, "a") == [2.0, 3.0]

    def test_a_date_range_on_a_column_of_dates(self, mixed):
        days = FLEET.assign(day=[dt.date(y, 1, 1) for y in FLEET["year"]])
        feed(mixed, "left", days)
        feed(mixed, "right", days.assign(day=pd.to_datetime(days["day"])))
        mixed.editor.set_filters(
            [{"column": "day", "widget": "range", "value": ["2005-01-01", "2010-06-01"]}]
        )
        assert mws(mixed, "a") == mws(mixed, "b") == [2.0, 3.0]
        assert notes(mixed, "a")[1] == ""

    def test_a_range_on_unordered_categories_is_not_applied(self, mixed):
        feed(mixed, "left", FLEET.assign(state=FLEET["state"].astype("category")))
        mixed.editor.set_filters([{"column": "state", "widget": "range", "value": ["A", "P"]}])
        assert mws(mixed, "a") == FLEET["mw"].tolist()
        assert "unordered categories" in notes(mixed, "a")[2]

    def test_a_select_on_datetimes_takes_iso_strings(self, mixed):
        stamped = FLEET.assign(when=pd.to_datetime(FLEET["year"].astype(str) + "-01-01"))
        feed(mixed, "left", stamped)
        filters = mixed.editor._global_filters
        mixed.editor.set_filters([{"column": "when", "widget": "select"}])
        assert filters.options("when")[0] == "2001-01-01T00:00:00"
        mixed.editor.set_filter_value("when", ["2005-01-01T00:00:00", "2020-01-01"])
        assert mws(mixed, "a") == [2.0, 4.0]

    def test_set_value_checks_the_value(self, mixed):
        mixed.editor.set_filters([{"column": "year", "widget": "range"}])
        with pytest.raises(FilterError, match=r"\[start, end\]"):
            mixed.editor.set_filter_value("year", [2001])
        with pytest.raises(FilterError, match="must be a list"):
            mixed.editor.set_filter_value("year", "2001")

    def test_spans_that_cannot_be_compared_are_dropped(self):
        stamps = pd.DataFrame({"x": pd.to_datetime(["2020-01-01", "2021-01-01"])})
        numbers = pd.DataFrame({"x": [1, 5]})
        text = pd.DataFrame({"x": ["a", "b"]})
        assert column_span([numbers, text, numbers.assign(x=[0, 2])], "x") == (0, 5)
        assert column_span([stamps], "x") == (dt.datetime(2020, 1, 1), dt.datetime(2021, 1, 1))
        assert column_span([text], "x") is None


class TestSharedChips:
    def test_a_filter_node_feeding_every_view_is_shown_once(self):
        editor = FlowDash(COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("T/Fleet", {}, name="fleet")
        ops.add_node("T/Recent", {}, name="recent")
        ops.add_node("T/Table", {}, name="a")
        ops.add_node("T/Table", {}, name="b")
        ops.connect("fleet.data", "recent.data")
        ops.connect("recent.filtered", "a.table")
        ops.connect("recent.filtered", "b.table")
        filters = editor._global_filters
        assert [iid for iid, _ in filters.shared] == [ops._instance("recent")]
        assert notes(ops, "a")[0] == notes(ops, "b")[0] == []
        from panel_flowdash.ui.global_filters import FilterBar

        bar = FilterBar(filters=filters)
        assert [o.label for o in bar._row if "fd-filter-shared" in o.css_classes] == [
            "Recent · all views"
        ]
        ops.add_node("T/Table", {}, name="c")
        ops.connect("fleet.data", "c.table")
        assert filters.shared == []
        assert [iid for iid, _ in notes(ops, "a")[0]] == [ops._instance("recent")]
        editor.dispose()

    def test_the_bar_reads_the_column_schemas_once_per_sync(self, ops, monkeypatch):
        from panel_flowdash.ui.global_filters import FilterBar

        filters = ops.editor._global_filters
        ops.editor.set_filters([{"column": "state", "value": ["TX"]}, {"column": "mw"}])
        bar = FilterBar(filters=filters, editable=True)
        calls = []
        original = type(filters).column_schemas
        monkeypatch.setattr(
            type(filters), "column_schemas", lambda self: calls.append(1) or original(self)
        )
        monkeypatch.setattr(
            type(filters), "column_meta", lambda self, column: pytest.fail("read per column")
        )
        bar._widgets.clear()
        bar.sync()
        assert calls == [1]
        labels = {w.label for w, _ in bar._widgets.values()}
        assert any(label.endswith(" mw") and "numbers" in label for label in labels)

    def test_notes_reuse_one_pass_over_the_views(self, ops, monkeypatch):
        filters = ops.editor._global_filters
        calls = []
        original = type(filters).targets
        monkeypatch.setattr(
            type(filters), "targets", lambda self: calls.append(1) or original(self)
        )
        ops.editor.set_filters([{"column": "state", "value": ["TX"]}])
        calls.clear()
        for name in ("by_state", "reference", "regional", "latest"):
            filters.notes(ops._instance(name))
        assert calls == []
        assert notes(ops, "regional")[1] == "Not filtered by state"


class TestBatching:
    def test_load_model_coalesces_filter_bar_sync_once(self, monkeypatch):
        from panel_flowdash.ui.global_filters import FilterBar

        editor = FlowDash(COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("T/Fleet", {}, name="fleet")
        for idx in range(6):
            ops.add_node("T/Table", {}, name=f"t{idx}")
            ops.connect("fleet.data", f"t{idx}.table")
        editor.set_filters(
            [
                {"column": "state", "value": ["TX", "OK"]},
                {"column": "year", "widget": "range", "value": [2005, 2021]},
            ]
        )
        model = AssetModel.from_dict(
            {**dashboard_from_yaml(ops.get_dashboard()), "asset_id": "d", "user_id": "u"}
        )
        editor.dispose()

        target = FlowDash(COMPONENTS, notifications=False)
        bar = FilterBar(filters=target._global_filters)
        sync_calls = []
        orig_sync = bar.sync
        monkeypatch.setattr(bar, "sync", lambda: sync_calls.append(1) or orig_sync())

        target.load_model(model)
        assert len(sync_calls) == 1
        assert target._global_filters.options("state") == ["CA", "IA", "OK", "TX"]
        assert target._global_filters.span("year") == (2001, 2021)
        table_views = [
            inst for inst in target._component_instances.values() if isinstance(inst, Table)
        ]
        assert len(table_views) == 6
        assert all(inst.table["mw"].tolist() == [2.0, 3.0] for inst in table_views)
        target.dispose()

        # Also coalesce to a single sync when a Filter node feeds every view (shared chip).
        shared_src = FlowDash(COMPONENTS, notifications=False)
        shared_ops = DashboardOps(shared_src)
        shared_ops.add_node("T/Fleet", {}, name="fleet")
        shared_ops.add_node("T/Recent", {}, name="recent")
        shared_ops.connect("fleet.data", "recent.data")
        for name in ("a", "b", "c"):
            shared_ops.add_node("T/Table", {}, name=name)
            shared_ops.connect("recent.filtered", f"{name}.table")
        shared_src.set_filters([{"column": "state", "value": ["TX", "CA"]}])
        shared_model = AssetModel.from_dict(
            {**dashboard_from_yaml(shared_ops.get_dashboard()), "asset_id": "d2", "user_id": "u"}
        )
        shared_src.dispose()

        shared_target = FlowDash(COMPONENTS, notifications=False)
        shared_bar = FilterBar(filters=shared_target._global_filters)
        shared_sync_calls = []
        orig_shared_sync = shared_bar.sync
        monkeypatch.setattr(
            shared_bar, "sync", lambda: shared_sync_calls.append(1) or orig_shared_sync()
        )

        shared_target.load_model(shared_model)
        assert len(shared_sync_calls) == 1
        assert [title for _, title in shared_target._global_filters.shared] == ["Recent"]
        assert [o.label for o in shared_bar._row if "fd-filter-shared" in o.css_classes] == [
            "Recent · all views"
        ]
        shared_target.dispose()

    def test_hold_exception_does_not_flush_or_mask_error(self, monkeypatch):
        from panel_flowdash.ui.global_filters import FilterBar

        editor = FlowDash(COMPONENTS, notifications=False)
        filters = editor._global_filters
        bar = FilterBar(filters=filters)
        monkeypatch.setattr(
            bar, "sync", lambda: (_ for _ in ()).throw(AssertionError("should not sync"))
        )

        with pytest.raises(RuntimeError, match="hydrate aborted"):
            with filters.hold():
                filters._held_bar_sync = True
                filters._held_revision = True
                filters._held_chips = True
                raise RuntimeError("hydrate aborted")

        assert filters._hold_depth == 0
        assert filters._batch_filter_cache is None
        assert not filters._held_bar_sync
        assert not filters._held_revision
        assert not filters._held_chips
        editor.dispose()

    def test_shared_upstream_frame_is_filtered_and_scanned_once_across_views(self, monkeypatch):
        import panel_flowdash.ui.global_filters as ui_gf

        editor = FlowDash(COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("T/Fleet", {}, name="fleet")
        for name in ("a", "b", "c", "d"):
            ops.add_node("T/Table", {}, name=name)
            ops.connect("fleet.data", f"{name}.table")

        filters = editor._global_filters
        filter_calls = []
        orig_ffc = ui_gf.filter_frame_checked

        def counting_ffc(*args, **kwargs):
            filter_calls.append(1)
            return orig_ffc(*args, **kwargs)

        monkeypatch.setattr(ui_gf, "filter_frame_checked", counting_ffc)
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        assert len(filter_calls) == 1
        assert filters._batch_filter_cache is None

        tables = [
            editor._component_instances[ops._instance(n)].table for n in ("a", "b", "c", "d")
        ]
        assert all(t["mw"].tolist() == [1.0, 3.0] for t in tables)
        assert all(t is tables[0] for t in tables[1:])

        span_calls = []
        orig_qspan = ui_gf.queryable_span
        monkeypatch.setattr(
            ui_gf,
            "queryable_span",
            lambda q, col: span_calls.append(1) or orig_qspan(q, col),
        )
        assert filters.span("year") == (2001, 2021)
        assert len(span_calls) == 1
        editor.dispose()

    def test_shared_adapter_applies_single_pass_predicates(self, ops):
        q = ops.editor._global_filters.queryable_for(FLEET)
        predicates = (Predicate("state", "eq", state) for state in ["TX"])
        filtered, skipped = q.apply_filters(predicates)
        assert not skipped
        assert filtered.to_frame()["mw"].to_list() == [1.0, 3.0]

    def test_view_releases_shared_adapter_without_editor(self, ops, monkeypatch):
        ops.add_node(TABLE_ID, {}, name="table")
        ops.connect("fleet.data", "table.data")
        table = instance(ops, "table")
        assert table._input_adapter is not None
        monkeypatch.setattr(table, "_editor", None)
        assert table._input_queryable() is not None
        assert table._input_adapter is None

    def test_spec_views_share_filter_scans_with_input_filtered_views(self, monkeypatch):
        editor = FlowDash(COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("T/Fleet", {}, name="fleet")
        for name in ("a", "b"):
            ops.add_node(TABLE_ID, {}, name=name)
            ops.connect("fleet.data", f"{name}.data")
        ops.add_node("T/Table", {}, name="c")
        ops.connect("fleet.data", "c.table")
        filters = editor._global_filters
        a, b = (editor._component_instances[name] for name in ("a", "b"))
        calls = []

        def count(method):
            def counted(*args, **kwargs):
                calls.append(method.__name__)
                return method(*args, **kwargs)

            return counted

        for method in ("distinct_values", "column_span", "apply_filters"):
            monkeypatch.setattr(
                NarwhalsQueryable, method, count(getattr(NarwhalsQueryable, method))
            )
        for _ in range(2):
            assert filters.options("state") == sorted(FLEET.state.unique())
            assert filters.span("year") == (2001, 2021)
        editor.set_filters([{"column": "state", "value": ["TX"]}])
        assert calls.count("distinct_values") == calls.count("column_span") == 1
        assert calls.count("apply_filters") == 1
        assert a._last_queryable is b._last_queryable
        assert a._last_frame["mw"].to_list() == [1.0, 3.0]

        editor._component_instances["fleet"].data = FLEET.iloc[:1].copy()
        assert filters.options("state") == ["TX"]
        assert a._last_frame["mw"].to_list() == [1.0]
        editor.dispose()

    def test_deduplicated_span_preserves_view_majority_kind(self):
        editor = FlowDash(COMPONENTS, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("T/Fleet", {}, name="nums")
        ops.add_node("T/Fleet", {}, name="dates")
        editor._component_instances[ops._instance("nums")].data = pd.DataFrame({"x": [10, 20]})
        editor._component_instances[ops._instance("dates")].data = pd.DataFrame(
            {"x": pd.to_datetime(["2020-01-01", "2021-01-01"])}
        )
        for name in ("v1", "v2", "v3"):
            ops.add_node("T/Table", {}, name=name)
            ops.connect("nums.data", f"{name}.table")
        ops.add_node("T/Table", {}, name="v4")
        ops.connect("dates.data", "v4.table")

        assert editor._global_filters.span("x") == (10, 20)
        editor.dispose()
