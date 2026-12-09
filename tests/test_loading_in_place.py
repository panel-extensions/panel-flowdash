"""A dashboard or report shows its outputs loading in the page it opens in, which loading then fills."""

from unittest.mock import MagicMock

import panel as pn
import panel_material_ui as pmui
import param
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash import register
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND, AssetItem, AssetModel
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.states import is_view_loading
from panel_flowdash.ui.tile import Tile


@register(page=False, component=True, title="Chart", provides=[{"key": "value", "type": "int"}])
class Chart(pn.viewable.Viewer):
    value = param.Integer(default=1)

    def __panel__(self):
        return pn.pane.Markdown("chart", sizing_mode="stretch_both")


@register(page=False, component=True, sidebar=True, title="Unit")
class Unit(pn.viewable.Viewer):
    unit = param.String(default="kW")

    @param.output(param.String)
    @param.depends("unit")
    def picked(self):
        return self.unit

    def __panel__(self):
        return pmui.Select(label="Unit", options=["kW", "MW"], value=self.unit)


COMPONENTS = {"t/chart": Chart, "t/unit": Unit}


class _SessionDoc(Document):
    """A served session's document, with its next-tick callbacks run by `run_ticks`."""

    def __init__(self):
        super().__init__()
        self.ticks = []
        self._session = MagicMock()

    @property
    def session_context(self):
        return self._session

    def add_next_tick_callback(self, callback):
        self.ticks.append(callback)

    def add_timeout_callback(self, callback, timeout):
        self.ticks.append(callback)

    def run_ticks(self):
        while self.ticks:
            self.ticks.pop(0)()


ITEMS = [("unit", "t/unit"), ("first", "t/chart"), ("second", "t/chart"), ("hidden", "t/chart")]
LAYOUT = [
    {"instance_id": "second", "index": 0, "width": 40, "height": 300},
    {"instance_id": "first", "index": 1, "width": 60, "height": 300},
    {"instance_id": "hidden", "index": 2, "visible": False},
]


def _model(kind="dashboard", **fields):
    return AssetModel(
        asset_id="d",
        user_id="u",
        title="Plant",
        kind=kind,
        items=[AssetItem(iid, cid) for iid, cid in ITEMS],
        tile_layout=LAYOUT,
        **fields,
    )


def _editor(editable=False):
    return FlowDash(
        COMPONENTS, include_builtin_components=False, notifications=False, editable=editable
    )


def test_a_dashboard_shows_its_tiles_loading_in_the_order_and_sizes_it_saved():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        assert editor.show_loading_view(_model())
        grid = editor._tile_grid
        assert all(isinstance(tile, Tile) and is_view_loading(tile.view) for tile in grid.objects)
        assert list(editor._loading_tiles) == ["second", "first", "hidden"]
        assert [(e.get("width"), e.get("visible")) for e in grid.layout] == [
            (40, None),
            (60, None),
            (None, False),
        ]
        # The control is not a tile: the row above the grid holds its room.
        assert len(editor._view_controls._controls) == 1
        assert editor._view_controls._row.visible
    editor.dispose()


def test_loading_shows_the_views_in_the_tiles_it_showed_while_loading():
    editor, doc = _editor(), _SessionDoc()
    model = _model()
    with set_curdoc(doc):
        editor.show_loading_view(model)
        shown = {iid: tile for iid, tile in editor._loading_tiles.items()}
        placeholders = {iid: tile.view for iid, tile in shown.items()}
        editor.load_model(model)
        assert list(editor._tile_grid.objects) == list(shown.values())
        assert all(editor._inspect_tiles[iid] is tile for iid, tile in shown.items())
        assert not editor._loading_tiles
        # The slow views take the placeholders' places in turn, the same placeholders.
        assert editor._inspect_tiles["first"].view is placeholders["first"]
        doc.run_ticks()
    views = {iid: editor._inspect_tiles[iid].view for iid in ("first", "second")}
    assert not any(is_view_loading(view) for view in views.values())
    assert editor._inspect_tiles["first"].label == "Chart"
    editor.dispose()


def test_the_grid_keeps_the_tiles_loading_until_the_dashboard_has_loaded():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.show_loading_view(_model())
        tiles = list(editor._tile_grid.objects)
        editor._rebuild_tile_grid()
        assert list(editor._tile_grid.objects) == tiles
    editor.dispose()


def test_only_a_dashboard_or_report_opened_in_view_mode_shows_its_view_loading():
    editor = _editor(editable=True)
    assert not editor.show_loading_view(_model())
    editor.dispose()
    editor = _editor()
    assert not editor.show_loading_view(_model(kind=CHAT_KIND))
    # A report without blocks of its own is read from the grid it does not have yet.
    assert not editor.show_loading_view(_model(kind=REPORT_KIND))
    editor.dispose()


REPORT = {
    "title": "Plant report",
    "blocks": [
        {"heading": "Output"},
        {"text": "The plant runs in {{ unit.picked }}."},
        {"node": "first", "height": 280},
    ],
}


def _texts(view):
    return [getattr(obj, "object", None) for obj in view._blocks.objects]


def test_a_report_shows_its_saved_blocks_while_it_loads():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        assert editor.show_loading_view(_model(kind=REPORT_KIND, report=REPORT))
        view = editor.report_view
        assert editor.surface == "report"
        assert view._title.object == "Plant report"
        heading, text, node = view._blocks.objects
        assert heading.object == "Output"
        assert "The plant runs in" in text.object
        body = node.objects[0]
        assert body.height == 280 and is_view_loading(body.objects[0])
        # The editor still holds the dashboard before, which the view must not show.
        blocks = list(view._blocks.objects)
        view.sync()
        assert list(view._blocks.objects) == blocks
    editor.dispose()


def test_loading_a_report_builds_it_in_place_of_its_saved_blocks():
    editor, doc = _editor(), _SessionDoc()
    model = _model(kind=REPORT_KIND, report=REPORT)
    with set_curdoc(doc):
        editor.show_loading_view(model)
        editor.load_model(model)
        doc.run_ticks()
        view = editor.report_view
        assert not view._loading
        assert ">kW</span>" in _texts(view)[1]
        assert view.__panel__().select(pn.pane.Markdown)
    editor.dispose()
