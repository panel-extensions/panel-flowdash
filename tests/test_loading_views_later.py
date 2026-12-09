"""A dashboard or report opened in a served session shows its slow views a tick after the page."""

from unittest.mock import MagicMock

import panel as pn
import param
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash import register
from panel_flowdash.asset_store import REPORT_KIND, AssetItem, AssetModel
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.states import VIEW_FAILED_CLASS, is_view_loading

_SPEC = {
    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
    "data": {"values": [{"x": 1, "y": 2}]},
    "mark": "point",
    "encoding": {"x": {"field": "x"}, "y": {"field": "y"}},
}


@register(
    page=False, component=True, title="Fill chart", provides=[{"key": "value", "type": "int"}]
)
class FillChart(pn.viewable.Viewer):
    """A chart that fills its tile, like Vega-Lite with ``height: "container"``."""

    value = param.Integer(default=1)

    def __panel__(self):
        return pn.pane.Vega({**_SPEC, "height": "container"}, sizing_mode="stretch_both")


@register(
    page=False, component=True, title="Tall chart", provides=[{"key": "value", "type": "int"}]
)
class TallChart(pn.viewable.Viewer):
    """A chart with a height of its own, so its tile follows its content."""

    value = param.Integer(default=1)

    def __panel__(self):
        return pn.pane.Vega(_SPEC, height=300, sizing_mode="stretch_width")


class _Broken(pn.pane.Markdown):
    """A view whose rendering fails, see `test_a_view_that_fails_to_render_does_not_hold_up_the_others`."""

    # Below Markdown, so pn.panel never picks it for other tests' text once it is imported.
    priority = 0


@register(page=False, component=True, title="Broken", provides=[{"key": "value", "type": "int"}])
class BrokenChart(pn.viewable.Viewer):
    value = param.Integer(default=1)

    def __panel__(self):
        return _Broken("broken", sizing_mode="stretch_both")


COMPONENTS = {"t/fill": FillChart, "t/tall": TallChart, "t/broken": BrokenChart}


class _SessionDoc(Document):
    """A served session's document, with its next-tick callbacks run by `tick`."""

    def __init__(self):
        super().__init__()
        self.ticks = []
        self._session = MagicMock()

    @property
    def session_context(self):
        return self._session

    def add_next_tick_callback(self, callback):
        self.ticks.append(callback)

    def tick(self):
        self.ticks.pop(0)()

    def run_ticks(self):
        while self.ticks:
            self.tick()


def _model(items, layout=None, **fields):
    return AssetModel(
        asset_id="d",
        user_id="u",
        title="Charts",
        items=[AssetItem(iid, cid) for iid, cid in items],
        tile_layout=layout or [],
        **fields,
    )


def _editor():
    return FlowDash(
        COMPONENTS, include_builtin_components=False, notifications=False, editable=False
    )


def _views(editor):
    return {iid: tile.view for iid, tile in editor._inspect_tiles.items()}


def _sizes(editor):
    grid = editor._tile_grid
    return [entry.get("height") for entry in grid.layout], grid.responsive_layouts


CHARTS = [("fill", "t/fill"), ("tall", "t/tall")]
LAYOUT = [
    {"instance_id": "fill", "index": 0, "width": 50},
    {"instance_id": "tall", "index": 1, "width": 50, "height": 500},
]


def test_a_served_load_shows_placeholders_and_then_the_views():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.load_model(_model(CHARTS, LAYOUT))
        views = _views(editor)
        assert all(is_view_loading(view) for view in views.values())

        doc.tick()
        views = _views(editor)
        assert not is_view_loading(views["fill"]) and is_view_loading(views["tall"])
        doc.run_ticks()
    assert not any(is_view_loading(view) for view in _views(editor).values())
    editor.dispose()


def test_a_served_load_sizes_the_tiles_as_an_unserved_one():
    unserved = _editor()
    unserved.load_model(_model(CHARTS, LAYOUT))

    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.load_model(_model(CHARTS, LAYOUT))
        # Already from the first frame, while the placeholders show.
        assert _sizes(editor) == _sizes(unserved)
        doc.run_ticks()
    assert _sizes(editor) == _sizes(unserved)
    unserved.dispose()
    editor.dispose()


def test_a_view_that_fails_to_render_does_not_hold_up_the_others(monkeypatch):
    editor, doc = _editor(), _SessionDoc()
    layout = [{"instance_id": "broken", "index": 0}, {"instance_id": "fill", "index": 1}]
    with set_curdoc(doc):
        editor.load_model(_model([("broken", "t/broken"), ("fill", "t/fill")], layout))
        tile = editor._inspect_tiles["broken"]
        show_in_place = tile.show_in_place

        def render(view):
            if isinstance(view, _Broken):
                raise RuntimeError("cannot render")
            show_in_place(view)

        monkeypatch.setattr(tile, "show_in_place", render)
        doc.run_ticks()
    views = _views(editor)
    assert VIEW_FAILED_CLASS in views["broken"].css_classes
    assert not is_view_loading(views["fill"])
    editor.dispose()


def test_a_tile_rebuilt_before_its_turn_keeps_its_new_view():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.load_model(_model(CHARTS, LAYOUT))
        # The grid is built again, with the views at once, before the ticks run.
        editor._rebuild_tile_grid()
        views = _views(editor)
        doc.run_ticks()
    assert _views(editor) == views
    assert not any(is_view_loading(view) for view in views.values())
    editor.dispose()


def test_hidden_tiles_get_their_views_last():
    editor, doc = _editor(), _SessionDoc()
    layout = [{"instance_id": "fill", "index": 0, "visible": False}, LAYOUT[1]]
    with set_curdoc(doc):
        editor.load_model(_model(CHARTS, layout))
        doc.tick()
        views = _views(editor)
        assert not is_view_loading(views["tall"])
        doc.run_ticks()
    editor.dispose()


def test_only_the_first_build_after_a_load_shows_placeholders():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.load_model(_model(CHARTS, LAYOUT))
        doc.run_ticks()
        assert not editor.take_views_later("report")
    editor.dispose()


def test_a_load_outside_a_session_shows_the_views_at_once():
    editor = _editor()
    editor.load_model(_model(CHARTS, LAYOUT))
    assert not any(is_view_loading(view) for view in _views(editor).values())
    editor.dispose()


def _loading_blocks(view):
    return [o for o in view.__panel__().select() if is_view_loading(o)]


def _report_view(editor, blocks):
    editor.load_model(
        _model(CHARTS, kind=REPORT_KIND, report={"title": "Charts", "blocks": blocks})
    )
    view = editor.report_view
    view.shown = True
    return view


def test_a_served_report_shows_its_node_blocks_a_tick_later():
    editor, doc = _editor(), _SessionDoc()
    view = _report_view(editor, [{"node": "fill"}, {"node": "tall"}])
    with set_curdoc(doc):
        # As a report opened in a session is built the first time, with no blocks to reuse.
        editor._views_later = {"report"}
        view._wrappers = {}
        view.sync()
        assert len(_loading_blocks(view)) == 2
        doc.tick()
        assert len(_loading_blocks(view)) == 1
        doc.run_ticks()
        assert not _loading_blocks(view)
    editor.dispose()


def test_a_report_rebuilt_before_its_turn_still_gets_its_view():
    editor, doc = _editor(), _SessionDoc()
    view = _report_view(editor, [{"node": "fill"}])
    with set_curdoc(doc):
        editor._views_later = {"report"}
        view._wrappers = {}
        view.sync()
        # The rebuild reuses the block, placeholder and all, and builds no other.
        view.sync()
        doc.run_ticks()
        assert not _loading_blocks(view)
        assert len(view.__panel__().select(pn.pane.Vega)) == 1
    editor.dispose()
