"""Tests that a hidden data tile's view is not rendered, so it runs no queries, until it is shown."""

import gc
import weakref

import panel as pn
import param
import pytest
from bokeh.document import Document

from panel_flowdash import FlowDash, Predicate, Selection, register
from panel_flowdash.asset_store import AssetEdge, AssetItem, AssetModel, MemoryAssetStore
from panel_flowdash.editor import current_node_id, placement_context
from panel_flowdash.export import Text, build_document, show_node
from panel_flowdash.ui import tile_layout
from panel_flowdash.ui.tile import Tile
from tests._helpers.collect import collect_garbage


@register(page=False, component=True, title="Reading", tags=["source"])
class Reading(pn.viewable.Viewer):
    value = param.Integer(default=1)

    def __init__(self, **params):
        super().__init__(**params)
        self.views = []
        self.outputs = []

    @param.output(param.Integer)
    @param.depends("value")
    def number(self):
        self.outputs.append(self.value)
        return self.value

    def __panel__(self):
        self.views.append((current_node_id(), placement_context()))
        return pn.ui.Markdown(f"Reading: {self.value}")


@register(page=False, component=True, title="Brush", tags=["view"])
class Brush(Reading):
    @param.output(param.ClassSelector(class_=Selection))
    @param.depends("value")
    def selection(self):
        return Selection((Predicate("reading", "in", (self.value,)),))


@register(page=False, component=True, title="Display")
class Display(pn.viewable.Viewer):
    number = param.Integer(default=None, allow_None=True)

    views = 0

    def __panel__(self):
        self.views += 1
        return pn.ui.Markdown(self.param.number.rx().rx.pipe(str))


@pytest.fixture
def reader():
    editor = FlowDash(
        components={"T/reading": Reading, "T/display": Display, "T/brush": Brush},
        include_builtin_components=False,
        editable=False,
        notifications=False,
    )
    yield editor
    editor.dispose()


def _dashboard(**params):
    return AssetModel(
        asset_id="readings",
        user_id="u",
        title="Readings",
        items=[AssetItem("sensor", "T/reading"), AssetItem("display", "T/display")],
        tile_layout=[{"instance_id": "sensor", "visible": False}, {"instance_id": "display"}],
        **params,
    )


def test_hidden_source_feeds_visible_tile_without_building_its_view(reader):
    model = _dashboard(edges=[AssetEdge("sensor", "number", "display", "number")])
    reader.load_model(model)
    source = reader._component_instances["sensor"]
    source.value = 42
    assert reader._component_instances["display"].number == 42
    assert not source.views
    tile_layout.update_tile(reader, "sensor", visible=True)
    assert reader._inspect_tiles["sensor"].view.object == "Reading: 42"
    tile_layout.update_tile(reader, "sensor", visible=False)
    tile_layout.update_tile(reader, "sensor", visible=True)
    assert source.views == [("sensor", "load")]


def test_unconnected_hidden_source_waits_for_demand(reader):
    reader.load_model(_dashboard())
    source = reader._component_instances["sensor"]
    source.value = 42
    assert not source.outputs and not source.views
    assert reader.connect("sensor", "number", "display", "number") is True
    assert reader._component_instances["display"].number == 42
    assert not source.views
    assert show_node(reader, "sensor").object == "Reading: 42"
    assert source.outputs == [42]


@pytest.mark.parametrize("demand", ["state", "edit", "edge_input", "relay"])
def test_reading_or_editing_starts_outputs_without_building_hidden_data_views(reader, demand):
    reader.load_model(_dashboard())
    source = reader._component_instances["sensor"]
    assert not source.outputs
    if demand == "edit":
        reader.editable = True
        assert source.outputs == [1]
    elif demand == "edge_input":
        assert reader.graph.edge_input("sensor", "number", "display", "number") == 1
    elif demand == "relay":
        assert reader.graph._relay("sensor", "number").value == 1
    assert reader.graph.get_state("sensor").number == 1
    assert source.outputs == [1]
    assert not source.views


def test_hidden_selection_is_published_without_a_saved_edge(reader):
    model = _dashboard()
    model.items[0].component_id = "T/brush"
    reader.load_model(model)
    brush = reader._component_instances["sensor"]
    published = reader._global_filters._published
    assert published["sensor"] == Selection((Predicate("reading", "in", (1,)),), source="sensor")
    brush.value = 2
    assert published["sensor"].predicates == (Predicate("reading", "in", (2,)),)
    assert not brush.views


@pytest.mark.parametrize("demand", ["report", "compact_report", "html", "explore"])
def test_only_the_requested_hidden_view_is_built(reader, demand):
    model = _dashboard(report={"blocks": [{"node": "display"}]})
    model.tile_layout[1]["visible"] = False
    model.items[1].inputs = {"number": 42}
    reader.load_model(model)
    source = reader._component_instances["sensor"]
    display = reader._component_instances["display"]
    assert display.views == 0
    if demand == "html":
        document = build_document(reader, format="html")
        assert any(isinstance(b, Text) and b.markdown == "42" for b in document.walk())
    else:
        if demand == "explore":
            body = reader.explore_feed._output("display")
        else:
            reader.settings.compact_rows = demand == "compact_report"
            reader.surface = "report"
            body = reader.report_view._blocks
        assert any(pane.object == "42" for pane in body.select(pn.ui.Markdown))
    assert display.views == 1
    assert not source.views and not source.outputs


@pytest.mark.parametrize("removed", ["component", "node"])
def test_disposed_hidden_viewer_cannot_be_started_again(reader, removed):
    reader.load_model(_dashboard(report={"blocks": [{"node": "sensor"}]}))
    source = reader._component_instances["sensor"]
    if removed == "component":
        reader._dispose_component("sensor")
        assert reader.graph.get_state("sensor").number is None
    else:
        reader.graph.remove_node("sensor")
        with pytest.raises(KeyError, match="sensor"):
            reader.graph.edge_input("sensor", "number", "display", "number")
    tile_layout.update_tile(reader, "sensor", visible=True)
    assert show_node(reader, "sensor") is None
    reader.settings.compact_rows = True
    reader.surface = "report"
    assert not source.outputs and not source.views


def test_reload_drops_unstarted_outputs(reader):
    reader.load_model(_dashboard())
    old = reader._component_instances["sensor"]
    reader.load_model(_dashboard())
    assert reader.graph.get_state("sensor").number == 1
    assert not old.outputs and not old.views


def test_showing_hidden_source_starts_its_outputs(reader):
    reader.load_model(_dashboard())
    source = reader._component_instances["sensor"]
    assert not source.outputs
    tile_layout.update_tile(reader, "sensor", visible=True)
    source.value = 2
    assert source.outputs == [1, 2]


def test_saved_hidden_chart_uses_current_input_when_first_shown(reader):
    model = _dashboard(edges=[AssetEdge("sensor", "number", "display", "number")])
    model.tile_layout[1]["visible"] = False
    reader.load_model(model)
    tile = reader._inspect_tiles["display"]
    assert not tile.shown
    reader._component_instances["sensor"].value = 42
    tile_layout.update_tile(reader, "display", visible=True)
    assert tile.view.object == "42"
    tile_layout.update_tile(reader, "display", visible=False)
    assert tile.shown


def test_failed_deferred_view_keeps_its_live_output(reader, monkeypatch):
    def fail(self):
        raise ValueError("bad view")

    monkeypatch.setattr(Reading, "__panel__", fail)
    reader.load_model(_dashboard())
    assert not reader._placeholders()
    tile_layout.update_tile(reader, "sensor", visible=True)
    assert show_node(reader, "sensor").object == "This view could not be shown."
    assert reader.graph.get_state("sensor").number == 1


def test_visible_in_one_band_builds_the_view(reader):
    reader.load_model(_dashboard(responsive_layouts={"xs": [{"instance_id": "sensor"}]}))
    assert reader._component_instances["sensor"].views == [("sensor", "load")]


@pytest.mark.parametrize("method", ["_view_actions", "_update_view_meta"])
def test_loading_does_not_sync_the_toolbar_for_partial_canvases(reader, monkeypatch, method):
    synced = []
    bar = reader._dashboard_bar
    update = getattr(bar, method)

    def record():
        synced.append(len(reader._tile_items))
        return update()

    monkeypatch.setattr(bar, method, record)
    reader.load_model(_dashboard(settings={"description": "Sensor readings"}))
    assert synced == [2]
    assert bar.title.object == "Readings"
    assert bar.description.object == "Sensor readings"
    assert not reader._flow.bottom_panel


def test_failed_canvas_patch_updates_the_empty_hint(reader, monkeypatch):
    # Only an editable canvas shows the start card as its empty hint.
    reader.editable = True
    model = _dashboard()
    model.items = [AssetItem("replacement", "T/reading")]
    model.tile_layout = []
    reader.load_model(model)
    version, _ = reader.edit_history.snapshot()
    reader.load_model(_dashboard())

    def fail(*args, **kwargs):
        raise ValueError("bad replacement")

    monkeypatch.setattr(reader, "_place", fail)
    with pytest.raises(ValueError, match="bad replacement"):
        reader._restore_version(version)
    assert reader._flow.bottom_panel == [reader._empty_hint]


class _Preview(param.Parameterized):
    """A view that counts its renders, as a table's preview runs one query each."""

    rev = param.Integer(default=0)

    queries = 0

    @param.depends("rev")
    def render(self):
        type(self).queries += 1
        return pn.pane.Markdown(f"rows {self.rev}")


_SOURCES: dict[str, _Preview] = {}


@register(page=False, component=True, title="Preview", tags=["source"])
def preview(config):
    source = _SOURCES[config.name] = _Preview()
    return pn.param.ParamMethod(source.render, lazy=True)


@register(page=False, component=True, title="Chart")
def chart(config):
    return pn.pane.Markdown("chart")


@pytest.fixture(params=[False, True], ids=["", "propagate_failures"])
def editor(request):
    _Preview.queries = 0
    editor = FlowDash(
        components={"T/preview": preview, "T/chart": chart},
        propagate_failures=request.param,
        notifications=False,
        history_coalesce=0,
        store=MemoryAssetStore(),
        user="alice",
    )
    editor.new_dashboard("Hidden")
    editor.add_component("T/preview", instance_id="shown")
    editor.add_component("T/preview", instance_id="hidden")
    tile_layout.update_tile(editor, "hidden", visible=False)
    editor.mode = "dashboard"
    yield editor
    editor.dispose()


def _render(editor):
    doc = Document()
    editor._tile_grid.get_root(doc)
    return doc


def test_a_hidden_tile_runs_no_query_when_rendered_or_refreshed(editor):
    _render(editor)
    assert _Preview.queries == 1
    _SOURCES["shown"].rev += 1
    _SOURCES["hidden"].rev += 1
    _SOURCES["hidden"].rev += 1
    assert _Preview.queries == 2


def test_showing_a_hidden_tile_renders_its_view(editor):
    _render(editor)
    tile = editor._inspect_tiles["hidden"]
    assert tile.view is not editor._tile_objects[1]
    tile_layout.update_tile(editor, "hidden", visible=True)
    assert editor._inspect_tiles["hidden"].view is editor._tile_objects[1]
    assert _Preview.queries == 2
    _SOURCES["hidden"].rev += 1
    assert _Preview.queries == 3


def test_a_hidden_tile_keeps_its_stand_in_across_rebuilds(editor):
    tile = editor._inspect_tiles["hidden"]
    editor._rebuild_tile_grid()
    assert editor._inspect_tiles["hidden"] is tile


def _failure_watchers(editor):
    failures = editor._dataflow_graph.get_failures("hidden")
    if failures is None:
        return 0
    return len(failures.param.watchers.get("failed", {}).get("value", []))


def _tiles():
    return [o for o in gc.get_objects() if isinstance(o, Tile)]


def _existed(tile, before):
    ref = before.get(id(tile))
    return ref is not None and ref() is tile


def test_hiding_and_showing_a_tile_keeps_its_frame_and_watchers(editor):
    tile = editor._inspect_tiles["hidden"]
    wiring = len(editor._component_wiring["hidden"])
    failure_watchers = _failure_watchers(editor)
    collect_garbage()
    # Tiles other tests left behind may be freed meanwhile, so the test looks
    # for tiles that did not exist before rather than comparing counts.
    before = {id(other): weakref.ref(other) for other in _tiles()}
    for _ in range(5):
        tile_layout.update_tile(editor, "hidden", visible=True)
        assert editor._inspect_tiles["hidden"] is tile and tile.shown
        tile_layout.update_tile(editor, "hidden", visible=False)
        assert editor._inspect_tiles["hidden"] is tile and not tile.shown
    assert len(editor._component_wiring["hidden"]) == wiring
    if editor.propagate_failures:
        assert _failure_watchers(editor) == failure_watchers
    collect_garbage()
    assert [other for other in _tiles() if not _existed(other, before)] == []


def test_a_tile_hidden_on_the_base_layout_only_renders_its_view(editor):
    layout = [dict(e) for e in tile_layout._layout(editor)]
    editor._pending_grid_config = {
        **editor._grid_config(),
        "responsive_layouts": {"xs": [{"instance_id": "hidden", "visible": True}]},
    }
    editor._pending_tile_layout = layout
    editor._rebuild_tile_grid()
    assert editor._inspect_tiles["hidden"].shown
    editor._pending_grid_config = {
        **editor._grid_config(),
        "responsive_layouts": {"xs": [{"instance_id": "hidden", "visible": False}]},
    }
    editor._pending_tile_layout = layout
    editor._rebuild_tile_grid()
    assert not editor._inspect_tiles["hidden"].shown


def test_a_hidden_tile_cannot_be_expanded(editor):
    tile = editor._inspect_tiles["hidden"]
    tile.expand()
    assert not tile.expanded


def test_a_hidden_chart_keeps_its_view(editor):
    editor.add_component("T/chart", instance_id="chart")
    tile = editor._inspect_tiles["chart"]
    view = tile.view
    tile_layout.update_tile(editor, "chart", visible=False)
    assert editor._inspect_tiles["chart"] is tile and tile.view is view
    tile_layout.update_tile(editor, "chart", visible=True)
    assert editor._inspect_tiles["chart"] is tile and tile.view is view


@register(page=False, component=True, title="Count", provides=[{"key": "x", "type": "int"}])
def count(config):
    config.x = 1
    return "count"


@register(
    page=False,
    component=True,
    title="Needs",
    tags=["source"],
    requires=[{"key": "x", "type": "int"}],
)
def needs(config):
    return pn.pane.Markdown("needs")


@pytest.mark.parametrize("propagate_failures", [False, True], ids=["", "propagate_failures"])
def test_a_hidden_tile_whose_wiring_was_released_gets_a_new_frame(propagate_failures):
    editor = FlowDash(
        components={"T/count": count, "T/needs": needs},
        include_builtin_components=False,
        propagate_failures=propagate_failures,
        notifications=False,
        history_coalesce=0,
        store=MemoryAssetStore(),
        user="alice",
    )
    try:
        editor.new_dashboard("Rewired")
        editor.add_component("T/count", instance_id="count")
        editor.add_component("T/needs", instance_id="needs")
        editor.mode = "dashboard"
        tile_layout.update_tile(editor, "needs", visible=False)
        tile = editor._inspect_tiles["needs"]
        assert not tile.shown
        editor._dispose_component("needs")
        editor._rebuild_tile_grid()
        tile_layout.update_tile(editor, "needs", visible=True)
        shown = editor._inspect_tiles["needs"]
        assert shown is not tile and shown.shown
        assert shown.status_color is not None and shown.status_label == "Waiting"
        editor.connect("count", "x", "needs", "x")
        assert shown.status_color is None
    finally:
        editor.dispose()
