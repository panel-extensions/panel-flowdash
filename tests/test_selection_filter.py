"""Tests for the Filter by selection node."""

from types import SimpleNamespace

import pandas as pd
import panel as pn
import param
import pytest
import yaml
from panel.viewable import Viewer

from panel_flowdash import SELECTION_TYPE, FlowDash, Predicate, Selection, register
from panel_flowdash.agent import DashboardOps, OperationError
from panel_flowdash.agent.yaml_format import DashboardYAMLError, dashboard_from_yaml
from panel_flowdash.asset_store import AssetModel
from panel_flowdash.selection import EMPTY, SelectionFilter
from panel_flowdash.views import DeckGL, Table, register_view

FILTER = "Data/FilterBySelection"

FRAME = pd.DataFrame({"category": ["A", "B", "C", "A"], "price": [5.0, 15.0, 25.0, 35.0]})


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class Rows(Viewer):
    data = param.DataFrame(default=FRAME)

    def __panel__(self):
        return pn.pane.Str("rows")


@register(component=True, page=False, provides=[{"key": "selection", "type": SELECTION_TYPE}])
class Picker(Viewer):
    selection = param.ClassSelector(class_=Selection, default=EMPTY)

    def __panel__(self):
        return pn.pane.Str("picker")


def dashboard():
    editor = FlowDash({"Test/Rows": Rows, "Test/Picker": Picker}, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("Test/Rows", {}, name="rows")
    ops.add_node("Test/Picker", {}, name="chart")
    ops.add_node(FILTER, {}, name="brushed")
    ops.connect("rows.data", "brushed.data")
    ops.connect("chart.selection", "brushed.selection")
    return ops


def node(ops, name):
    return ops.editor._component_instances[ops._instance(name)]


def filtered(ops):
    return ops.editor.graph.get_state(ops._instance("brushed")).filtered


@register_view()
class CustomTable(Table):
    pass


@register_view(requires=[{"key": "filter_selection", "type": SELECTION_TYPE, "required": False}])
class SelectionInput(Table):
    filter_selection = param.ClassSelector(class_=Selection, default=None, allow_None=True)


@pytest.fixture
def linked():
    components = {
        "Test/Rows": Rows,
        "Test/CustomTable": CustomTable,
        "Test/SelectionInput": SelectionInput,
    }
    editor = FlowDash(components, notifications=False, user="alice")
    ops = DashboardOps(editor)
    ops.add_node("Test/Rows", {}, name="rows")
    for name in ("a", "b", "c"):
        spec = {
            "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
            "mark": "point",
            "encoding": {
                "x": {"field": "price", "type": "quantitative"},
                "y": {"field": "category", "type": "nominal"},
            },
        }
        ops.add_node("Views/VegaLite", {"spec": spec}, name=name)
        ops.connect("rows.data", f"{name}.data")
    ops.add_node("Views/Table", {}, name="table")
    ops.connect("rows.data", "table.data")
    yield ops
    editor.dispose()


def prices(ops, name):
    return node(ops, name)._last_frame["price"].to_list()


def ranges(ops, name):
    return node(ops, name)._pane.brushes["values"][0]


def test_projected_lasso_round_trip(linked, monkeypatch):
    """Send key predicates back to the original rows, intersect peer brushes and clear."""
    pytest.importorskip("datashader_rs")
    pytest.importorskip("panel_deckgl")
    monkeypatch.setattr(
        "panel_flowdash.views._points._layer_module", lambda _: "data:text/javascript,"
    )
    linked.add_node("Data/EmbedAndProject", {"row_key": "price", "method": "pca"}, name="project")
    linked.connect("rows.data", "project.data")
    linked.add_node("Views/DeckGL", {}, name="map")
    linked.connect("project.projected", "map.data")
    linked.add_node("Widgets/KPI", {"column": "price", "aggregation": "sum"}, name="kpi")
    linked.connect("rows.data", "kpi.data")
    view = node(linked, "map")
    assert not view._error
    assert view._pane.object["views"][0]["@@type"] == "OrthographicView"
    assert view._pane.object["mapStyle"] is None
    assert view.spec == DeckGL.default_spec(view.data.schema())
    points = view._points
    x, y = view.data.projection.position
    frame = view.data.to_native()
    a, b = frame.loc[0, [x, y]]
    polygon = [[a - 0.1, b - 0.1], [a + 0.1, b - 0.1], [a + 0.1, b + 0.1], [a - 0.1, b + 0.1]]
    points._message(
        SimpleNamespace(
            msg={
                "kind": "geometry",
                "geometry": {"type": "polygon", "polygon": polygon},
                "bounds": [-2, -2, 2, 2],
                "size": [400, 400],
            }
        )
    )
    assert view.selection == Selection((Predicate("price", "in", [5, 35]),), view.node_id())
    assert prices(linked, "table") == [5, 35]
    assert node(linked, "kpi")._resolved_value() == 40
    assert prices(linked, "a") == FRAME.price.tolist()
    assert node(linked, "a")._pane.brushes["values"] == [[[5, 35]]]
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert view._points is points and points.data.mask.count() == 0
    assert not prices(linked, "table")
    points._publish(Selection())
    assert points.data.mask.to_indices().tolist() == [1, 2]
    assert prices(linked, "table") == [15, 25]
    node(linked, "a")._pane.selection.brush = None
    assert points.data.mask is None
    assert node(linked, "kpi")._resolved_value() == 80
    points._message(
        SimpleNamespace(
            msg={
                "kind": "geometry",
                "geometry": {"type": "box", "x_range": [10, 12], "y_range": [10, 12]},
            }
        )
    )
    assert not view.selection.empty
    assert not prices(linked, "table")
    assert points.data.mask.count() == 0


def test_each_brush_highlights_every_chart_and_filters_the_table(linked):
    table = node(linked, "table")._rendered
    for name in ("a", "b", "c"):
        chart = node(linked, name)
        pane = chart._pane
        pane.selection.brush = {"price": [10, 30]}
        assert chart._pane is pane
        assert not chart.selection.empty
        for other in ("a", "b", "c"):
            assert prices(linked, other) == FRAME.price.tolist()
            assert ranges(linked, other) == [[10, 30]]
        assert prices(linked, "table") == [15, 25]
        assert node(linked, "table")._rendered is table
        assert table.value.price.tolist() == [15, 25]
        pane.selection.brush = None
        assert prices(linked, "table") == FRAME.price.tolist()
        assert not ranges(linked, name)
    pd.testing.assert_frame_equal(node(linked, "rows").data, FRAME)


def test_chart_filters_other_brushes_and_keeps_its_own_highlight(linked):
    chart = node(linked, "b")
    pane = chart._pane
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    pane.selection.brush = {"price": [0, 20]}
    linked.set_config("b", {"filter_selections": True})
    assert chart._pane is pane
    assert pane.filters["values"] == [[[10, 30]]]
    assert ranges(linked, "b") == [[0, 20]]
    assert ranges(linked, "a") == [[10, 30], [0, 20]]
    assert prices(linked, "table") == [15]
    assert prices(linked, "b") == FRAME.price.tolist()
    saved = linked.get_dashboard()
    assert yaml.safe_load(saved)["nodes"]["b"]["config"]["filter_selections"] is True
    linked.editor.exclude_from_selections("b")
    assert not pane.filters["active"][0] and not ranges(linked, "b")
    linked.editor.import_dashboard(saved)
    node(linked, "a")._pane.selection.brush = {"price": [20, 40]}
    assert node(linked, "b")._pane.filters["values"] == [[[20, 40]]]
    assert not ranges(linked, "b")


def test_switching_back_to_highlight_restores_bin_totals(linked):
    chart = node(linked, "b")
    chart.spec = {
        "mark": "bar",
        "encoding": {
            "x": {"field": "category", "type": "nominal"},
            "y": {"aggregate": "count", "type": "quantitative"},
        },
    }
    pane = chart._pane
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    linked.set_config("b", {"filter_selections": True})
    assert chart._last_frame["__total"].sum() == 2
    linked.set_config("b", {"filter_selections": False})
    assert chart._last_frame["__total"].sum() == len(FRAME)
    assert chart._last_frame["__selected"].sum() == 2
    assert chart._pane is pane


def test_brush_cancels_only_affected_reads_before_filtering(linked, monkeypatch):
    filters = linked.editor._global_filters
    linked.editor.exclude_from_selections("c")
    cancelled = []

    class Queries:
        pending_nodes = ("table", "c")
        cancel = staticmethod(cancelled.append)

    monkeypatch.setattr(filters, "queries", Queries())
    before_filtering = []
    table = node(linked, "table")
    apply = table._apply_effective_filters

    def record(q, filters):
        before_filtering.append(cancelled.copy())
        return apply(q, filters)

    monkeypatch.setattr(table, "_apply_effective_filters", record)
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert before_filtering == [["table"]]


def test_brushes_intersect_with_each_other_and_a_global_filter(linked):
    linked.editor.set_filters([{"column": "price", "value": [5, 25]}])
    a, b = (node(linked, name)._pane for name in ("a", "b"))
    a.selection.brush = {"price": [0, 20]}
    b.selection.brush = {"price": [10, 40]}
    for name in ("a", "b", "c"):
        assert prices(linked, name) == [5, 15, 25]
        assert ranges(linked, name) == [[0, 20], [10, 40]]
    assert prices(linked, "table") == [15]
    a.selection.brush = {"price": [20, 30]}
    assert prices(linked, "table") == [25]
    b.selection.brush = None
    assert ranges(linked, "b") == [[20, 30]]


def test_layered_chart_keeps_its_rows_with_a_visible_fallback_hint(linked):
    chart = node(linked, "b")
    chart.spec = {"layer": [{"mark": "point", "encoding": chart.spec["encoding"]}]}
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert prices(linked, "b") == FRAME.price.tolist()
    assert "Not highlighted" in linked.editor._global_filters.shown_notes("b")[1]
    node(linked, "a")._pane.selection.brush = None
    assert not linked.editor._global_filters.shown_notes("b")[1]


def test_layered_chart_filters_peers_without_a_highlight_warning(linked):
    chart = node(linked, "b")
    chart.spec = {"layer": [{"mark": "point", "encoding": chart.spec["encoding"]}]}
    pane = chart._pane
    linked.set_config("b", {"filter_selections": True})
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert pane.filters["values"] == [[[10, 30]]]
    assert not linked.editor._global_filters.shown_notes("b")[1]
    linked.set_config("b", {"filter_selections": False})
    assert not pane.filters["active"][0]
    assert "Not highlighted" in linked.editor._global_filters.shown_notes("b")[1]
    assert chart._pane is pane
    node(linked, "a").selection = Selection((Predicate("depth", "ge", 1),))
    linked.set_config("b", {"filter_selections": True})
    _, hint, detail = linked.editor._global_filters.shown_notes("b")
    assert hint == "Not filtered by a selection"
    assert "depth" in detail


@pytest.mark.parametrize(("field", "reason"), [("depth", "no column"), ("category", "range")])
def test_unapplied_selection_names_the_source_and_reason(linked, field, reason):
    node(linked, "a").selection = Selection((Predicate(field, "range", (0, 1)),))
    _, hint, detail = linked.editor._global_filters.shown_notes("table")
    assert hint == "Not filtered by a selection"
    assert reason in detail
    _, hint, detail = linked.editor._global_filters.shown_notes("b")
    assert hint == "Not highlighted by a selection"
    assert reason in detail
    linked.set_config("b", {"filter_selections": True})
    _, hint, detail = linked.editor._global_filters.shown_notes("b")
    assert hint == "Not filtered by a selection"
    assert reason in detail
    assert prices(linked, "table") == FRAME.price.tolist()
    node(linked, "a").selection = EMPTY
    assert not linked.editor._global_filters.shown_notes("table")[1]


def test_selection_groups_round_trip_without_brush_values(linked):
    doc = yaml.safe_load(linked.get_dashboard())
    assert "selections" not in doc
    doc["selections"] = [
        {"group": "left", "exclude": ["c", "table"]},
        {"group": "right", "exclude": ["a", "b"]},
    ]
    linked.replace_yaml(yaml.safe_dump(doc), revision=linked.revision())
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert ranges(linked, "b") == [[10, 30]]
    assert not ranges(linked, "c")
    assert prices(linked, "c") == prices(linked, "table") == FRAME.price.tolist()
    node(linked, "c")._pane.selection.brush = {"price": [0, 10]}
    assert prices(linked, "table") == [5]
    assert prices(linked, "a") == FRAME.price.tolist()
    saved = linked.get_dashboard()
    assert yaml.safe_load(saved)["selections"] == doc["selections"]
    linked.editor.import_dashboard(saved)
    assert prices(linked, "b") == prices(linked, "table") == FRAME.price.tolist()
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert ranges(linked, "b") == [[10, 30]]
    assert prices(linked, "table") == FRAME.price.tolist()


def test_legacy_view_selection_edges_become_group_links(linked):
    doc = yaml.safe_load(linked.get_dashboard())
    doc["edges"].append({"from": "a.selection", "to": "table.filter_selection"})
    linked.replace_yaml(yaml.safe_dump(doc), revision=linked.revision())
    assert "filter_selection" not in linked.get_dashboard()
    assert all(
        p.name != "filter_selection" for p in linked.editor.component_specs["Views/Table"].inputs
    )
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert prices(linked, "table") == [15, 25]


def test_migration_respects_registered_view_inputs(linked):
    linked.add_node("Test/CustomTable", {}, name="custom")
    linked.connect("rows.data", "custom.data")
    linked.add_node("Test/SelectionInput", {}, name="sink")
    doc = yaml.safe_load(linked.get_dashboard())
    for target in ("custom", "sink"):
        doc["edges"].append({"from": "a.selection", "to": f"{target}.filter_selection"})
    text = yaml.safe_dump(doc)
    editor = linked.editor
    data = dashboard_from_yaml(text, specs=editor.component_specs)
    assert [e["target"] for e in data["edges"] if e["target_port"] == "filter_selection"] == [
        "sink"
    ]
    linked.replace_yaml(text, revision=linked.revision())
    assert "custom.filter_selection" not in linked.get_dashboard()
    assert "sink.filter_selection" in linked.get_dashboard()

    saved = dashboard_from_yaml(text)
    model = AssetModel.from_dict({**saved, "asset_id": "legacy", "user_id": "alice"})
    editor.load_model(model)
    assert not editor._unresolved_edges
    assert [e.target for e in model.edges if e.target_port == "filter_selection"] == ["sink"]
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert prices(linked, "custom") == [15, 25]
    assert node(linked, "sink").filter_selection == node(linked, "a").selection


def test_restoring_a_version_drops_legacy_edges_like_loading(linked):
    linked.add_node("Test/CustomTable", {}, name="custom")
    linked.connect("rows.data", "custom.data")
    doc = yaml.safe_load(linked.get_dashboard())
    doc["edges"].append({"from": "a.selection", "to": "custom.filter_selection"})
    linked.editor._restore_version(yaml.safe_dump(doc))
    assert not linked.editor._unresolved_edges
    assert "custom.filter_selection" not in linked.get_dashboard()
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert prices(linked, "custom") == [15, 25]


def test_saved_legacy_edge_is_removed_without_touching_data_edges(linked):
    data = linked.editor.export_dashboard()
    data["edges"].append(
        {
            "source": "a",
            "source_port": "selection",
            "target": "table",
            "target_port": "filter_selection",
        }
    )
    model = AssetModel.from_dict({**data, "asset_id": "legacy", "user_id": "alice"})
    linked.editor.load_model(model)
    assert len(model.edges) == 4
    node(linked, "a")._pane.selection.brush = {"price": [10, 30]}
    assert prices(linked, "table") == [15, 25]


def test_excluding_a_chart_stops_both_directions_and_is_undoable(linked):
    editor = linked.editor
    editor.exclude_from_selections("a")
    node(linked, "a")._pane.selection.brush = {"price": [0, 10]}
    assert prices(linked, "b") == FRAME.price.tolist()
    node(linked, "b")._pane.selection.brush = {"price": [10, 30]}
    assert not ranges(linked, "a")
    assert prices(linked, "table") == [15, 25]
    editor.undo(whole_runs=False)
    assert not editor.selections
    node(linked, "b")._pane.selection.brush = {"price": [0, 10]}
    assert ranges(linked, "a") == [[0, 10], [0, 10]]


def test_removing_a_chart_releases_its_selection(linked):
    chart = node(linked, "a")
    chart._pane.selection.brush = {"price": [10, 30]}
    assert prices(linked, "table") == [15, 25]
    linked.remove_node("a")
    assert prices(linked, "table") == FRAME.price.tolist()
    chart.selection = Selection((Predicate("price", "ge", 30),))
    assert prices(linked, "table") == FRAME.price.tolist()


@pytest.mark.parametrize(
    "groups",
    [
        [{"exclude": ["missing"]}],
        [{"exclude": "a"}],
        [{"group": " "}],
        [{"group": "x"}, {"group": "x"}],
        [{"value": {}}],
    ],
)
def test_invalid_selection_groups_are_rejected(groups):
    with pytest.raises(DashboardYAMLError, match="selections"):
        dashboard_from_yaml(yaml.safe_dump({"flowdash": 1, "nodes": {}, "selections": groups}))


def test_without_a_selection_every_row_passes():
    ops = dashboard()
    pd.testing.assert_frame_equal(filtered(ops), FRAME)
    assert node(ops, "brushed")._summary() == "All 4 rows"


def test_selection_keeps_the_matching_rows():
    ops = dashboard()
    node(ops, "chart").selection = Selection(
        (Predicate("category", "in", ("A",)), Predicate("price", "range", (0, 30)))
    )
    assert filtered(ops).price.tolist() == [5.0]
    assert node(ops, "brushed")._summary() == "1 of 4 rows: category in [A]; 0 <= price <= 30"

    node(ops, "chart").selection = Selection(source="chart")
    pd.testing.assert_frame_equal(filtered(ops), FRAME)


def test_filter_waits_for_its_data_but_not_for_a_selection():
    editor = FlowDash({}, notifications=False)
    spec = editor.component_specs[FILTER]
    assert [(p.name, p.required, p.blocking) for p in spec.inputs] == [
        ("data", True, True),
        ("selection", False, False),
    ]
    assert [(p.name, p.type) for p in spec.outputs] == [("filtered", "DataFrame")]


def test_selection_by_position_is_refused():
    instance = SelectionFilter(data=FRAME, selection=Selection(index=(0,)))
    with pytest.raises(ValueError, match="by their position"):
        instance.filtered()
    assert "by their position" in instance._summary()


def test_selection_on_a_missing_column_is_refused():
    instance = SelectionFilter(data=FRAME, selection=Selection((Predicate("x", "in", (1,)),)))
    with pytest.raises(ValueError, match="no column 'x'"):
        instance.filtered()


def test_selection_input_only_takes_selections():
    ops = dashboard()
    ops.editor.disconnect(
        ops._instance("chart"), "selection", ops._instance("brushed"), "selection"
    )
    with pytest.raises(OperationError, match="Type mismatch"):
        ops.connect("rows.data", "brushed.selection")


import datetime as dt
import json

import numpy as np

from panel_flowdash import from_holoviews

TIMES = pd.DataFrame(
    {
        "when": pd.date_range("2025-01-01", periods=4, freq="D"),
        "price": [1.0, np.nan, 3.0, 4.0],
        "kind": pd.Categorical(["a", "b", "a", "c"]),
        "size": pd.Categorical(["s", "m", "l", "m"], categories=["s", "m", "l"], ordered=True),
    }
)


def keep(predicate, frame=TIMES):
    return Selection((predicate,)).filter(frame)


def test_naive_bounds_are_read_as_utc_on_a_tz_aware_column():
    frame = TIMES.assign(when=TIMES.when.dt.tz_localize("UTC").dt.tz_convert("America/New_York"))
    kept = keep(
        Predicate(
            "when", "range", (dt.datetime(2025, 1, 2), dt.datetime(2025, 1, 3)), closed="left"
        ),
        frame,
    )
    assert kept.index.tolist() == [1]


def test_date_bounds_on_a_datetime_column():
    kept = keep(
        Predicate("when", "range", (dt.date(2025, 1, 2), dt.date(2025, 1, 4)), closed="left")
    )
    assert kept.index.tolist() == [1, 2]


@pytest.mark.parametrize(
    "bound", [np.datetime64("2025-01-02T00:00:00", "us"), np.datetime64("2025-01-02", "ns")]
)
def test_numpy_datetime_bounds(bound):
    assert keep(Predicate("when", "range", (bound, None))).index.tolist() == [1, 2, 3]


def test_missing_values_are_left_out():
    assert keep(Predicate("price", "range", (0, 10))).index.tolist() == [0, 2, 3]
    assert keep(Predicate("price", "in", (1.0, 3.0))).index.tolist() == [0, 2]


def test_ranges_on_categories():
    assert keep(Predicate("size", "range", ("m", "l"))).index.tolist() == [1, 2, 3]
    assert keep(Predicate("kind", "in", ("a",))).index.tolist() == [0, 2]
    with pytest.raises(ValueError, match="unordered categories"):
        keep(Predicate("kind", "range", ("a", "b")))


def test_values_that_cannot_be_compared_name_the_field_and_type():
    with pytest.raises(
        ValueError, match="'price' cannot be compared with the column's values of type float64"
    ):
        keep(Predicate("price", "range", ("a", "b")))


def test_tile_shows_why_a_selection_cannot_filter():
    lasso = from_holoviews(type("Lasso", (), {})(), None)
    instance = SelectionFilter(data=FRAME, selection=lasso)
    assert "lasso" in instance._summary()
    tz = TIMES.assign(when=TIMES.when.dt.tz_localize("UTC"))
    instance = SelectionFilter(
        data=tz, selection=Selection((Predicate("price", "range", ("a", "b")),))
    )
    assert "cannot be compared" in instance._summary()


@pytest.mark.parametrize(
    "value, kind",
    [
        (np.datetime64("2025-01-02T03:04:05", "us"), "datetime"),
        (np.datetime64("2025-01-02T03:04:05", "ns"), "datetime"),
        (pd.Timestamp("2025-01-02 03:04:05"), "datetime"),
        (pd.Timestamp("2025-01-02 03:04:05", tz="UTC"), "datetime"),
        (dt.datetime(2025, 1, 2, 3, 4, 5), "datetime"),
        (dt.date(2025, 1, 2), "date"),
        (np.datetime64("NaT", "ns"), None),
        (np.float64(1.5), None),
    ],
)
def test_dict_is_json_safe_for_every_temporal_type(value, kind):
    data = Predicate("x", "in", (value,)).to_dict()
    restored = Predicate.from_dict(json.loads(json.dumps(data)))
    assert data.get("types", [None]) == [kind]
    if kind is None:
        assert restored.values == ((None,) if isinstance(value, np.datetime64) else (1.5,))
    else:
        assert pd.Timestamp(restored.values[0]) == pd.Timestamp(value)


def test_temporal_bounds_are_shown_to_the_second():
    predicate = Predicate(
        "when",
        "range",
        (pd.Timestamp("2025-02-01"), dt.datetime(2025, 3, 1, 12, 30, 15, 999)),
        closed="left",
    )
    assert str(predicate) == "2025-02-01 <= when < 2025-03-01 12:30:15"
