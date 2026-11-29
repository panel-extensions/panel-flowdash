"""Tests that a hidden data tile's view is not rendered, so it runs no queries, until it is shown."""

import gc

import panel as pn
import param
import pytest
from bokeh.document import Document

from panel_flowdash import FlowDash, register
from panel_flowdash.dashboard_store import MemoryDashboardStore
from panel_flowdash.ui import tile_layout
from panel_flowdash.ui.tile import Tile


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
        store=MemoryDashboardStore(),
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


def test_hiding_and_showing_a_tile_keeps_its_frame_and_watchers(editor):
    tile = editor._inspect_tiles["hidden"]
    wiring = len(editor._component_wiring["hidden"])
    failure_watchers = _failure_watchers(editor)
    gc.collect()
    tiles = sum(isinstance(o, Tile) for o in gc.get_objects())
    for _ in range(5):
        tile_layout.update_tile(editor, "hidden", visible=True)
        assert editor._inspect_tiles["hidden"] is tile and tile.shown
        tile_layout.update_tile(editor, "hidden", visible=False)
        assert editor._inspect_tiles["hidden"] is tile and not tile.shown
    assert len(editor._component_wiring["hidden"]) == wiring
    if editor.propagate_failures:
        assert _failure_watchers(editor) == failure_watchers
    gc.collect()
    assert sum(isinstance(o, Tile) for o in gc.get_objects()) == tiles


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
        store=MemoryDashboardStore(),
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
        assert shown.status.visible and shown.status.object == "Waiting"
        editor.connect("count", "x", "needs", "x")
        assert not shown.status.visible
    finally:
        editor.dispose()
