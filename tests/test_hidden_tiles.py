"""Tests that a hidden tile's view is not rendered, so it runs no queries, until it is shown."""

import panel as pn
import param
import pytest
from bokeh.document import Document

from panel_flowdash import FlowDash, register
from panel_flowdash.dashboard_store import MemoryDashboardStore
from panel_flowdash.ui import tile_layout


class _Preview(param.Parameterized):
    """A view that counts its renders, as a table's preview runs one query each."""

    rev = param.Integer(default=0)

    queries = 0

    @param.depends("rev")
    def render(self):
        type(self).queries += 1
        return pn.pane.Markdown(f"rows {self.rev}")


_SOURCES: dict[str, _Preview] = {}


@register(page=False, component=True, title="Preview")
def preview(config):
    source = _SOURCES[config.name] = _Preview()
    return pn.param.ParamMethod(source.render, lazy=True)


@pytest.fixture
def editor():
    _Preview.queries = 0
    editor = FlowDash(
        components={"T/preview": preview},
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
