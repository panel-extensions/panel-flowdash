"""Tiles that fit their content follow it in every band, and keep their stored heights."""

import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.asset_store import AssetItem, AssetModel
from panel_flowdash.editor import FlowDash, _fills_tile
from panel_flowdash.ui.status_bar import select_on_canvas
from panel_flowdash.ui.waiting import WaitingPlaceholder
from panel_flowdash.widgets import KPI

CONTAINER = {
    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
    "mark": "bar",
    "width": "container",
    "height": "container",
}


@register(page=False, component=True, title="Note", fit_content=True)
def note(config):
    return pn.pane.Markdown("A note")


@register(page=False, component=True, title="Chart")
def chart(config):
    return pn.pane.Vega(CONTAINER, sizing_mode="stretch_both", min_height=160)


@register(page=False, component=True, title="Later", fit_content=True)
class Later(Viewer):
    """Shows text until it is told to show a chart that fills its tile."""

    shown = param.Boolean(default=False)

    @param.depends("shown")
    def _render(self):
        return pn.pane.Vega(CONTAINER) if self.shown else pn.pane.Markdown("Waiting")

    def __panel__(self):
        return pn.panel(self._render)


FRAME = pd.DataFrame({"a": range(500)})
LONG_TEXT = "\n\n".join(f"Paragraph {i}" for i in range(100))
# Views without a stretching height that are not registered to fit their content.
UNSIZED = {
    "tabulator": lambda: pn.widgets.Tabulator(FRAME),
    "stretched tabulator": lambda: pn.widgets.Tabulator(FRAME, sizing_mode="stretch_width"),
    "dataframe": lambda: pn.pane.DataFrame(FRAME, sizing_mode="stretch_width"),
    "long text": lambda: pn.pane.Markdown(LONG_TEXT),
    "chart as wide as its container": lambda: pn.pane.Vega({**CONTAINER, "height": 300}),
}
UNSIZED_VIEW = {"view": None}


@register(page=False, component=True, title="Plain")
def plain(config):
    return UNSIZED_VIEW["view"]()


@register(page=False, component=True, title="Fixed")
def fixed(config):
    return pn.pane.Vega({**CONTAINER, "height": 300}, height=340)


NOTE, CHART, LATER = "Test/note", "Test/chart", "Test/later"
PLAIN, FIXED = "Test/plain", "Test/fixed"


def _editor():
    return FlowDash(
        {NOTE: note, CHART: chart, LATER: Later, PLAIN: plain, FIXED: fixed}, notifications=False
    )


def _entry(instance_id, index, width, height):
    return {
        "index": index,
        "width": width,
        "height": height,
        "visible": True,
        "instance_id": instance_id,
    }


def _model(items, layout, responsive=None):
    return AssetModel(
        asset_id="d1",
        user_id="alice",
        title="Sized",
        items=[AssetItem(instance_id=i, component_id=c) for i, c in items],
        tile_layout=layout,
        breakpoints=[768, 1200],
        responsive_layouts=responsive or {},
    )


def _positional(entries):
    return [{k: v for k, v in e.items() if k != "instance_id"} for e in entries]


LAYOUT = [_entry("n", 0, 40, 250), _entry("c", 1, 60, 400)]
BAND = [_entry("n", 0, 100, 180), _entry("c", 1, 100, 300)]


def _loaded(responsive=None):
    editor = _editor()
    editor.load_model(_model([("n", NOTE), ("c", CHART)], LAYOUT, responsive))
    editor.mode = "dashboard"
    return editor


def test_a_tile_with_a_height_of_its_own_is_shown_without_its_stored_height():
    editor = _loaded()

    note_entry, chart_entry = editor._tile_grid.layout
    assert note_entry["height"] is None
    # A chart that stretches to its tile keeps the height it was given.
    assert chart_entry["height"] == 400


def test_it_follows_its_content_in_every_band():
    editor = _loaded({"sm": BAND})

    note_entry, chart_entry = editor._tile_grid.responsive_layouts["sm"]
    assert note_entry["height"] is None
    assert chart_entry["height"] == 300


def test_stored_heights_are_saved_as_they_were_loaded():
    editor = _loaded({"sm": BAND})

    model = editor.to_model()
    assert model.tile_layout == LAYOUT
    assert model.responsive_layouts == {"sm": BAND}


def test_a_tile_without_a_stored_height_is_saved_without_one():
    editor = _editor()
    editor.load_model(_model([("n", NOTE)], [{"index": 0, "width": 50, "instance_id": "n"}]))
    editor.mode = "dashboard"

    assert editor._tile_grid.layout == [{"index": 0, "width": 50}]
    editor._tile_grid._process_events({"layout": [{"index": 0, "width": 50, "height": None}]})
    assert editor.to_model().tile_layout == [{"index": 0, "width": 50, "instance_id": "n"}]


def test_a_drag_on_its_edge_only_changes_its_width():
    editor = _loaded({"sm": BAND})

    # A drag in a split row gives the row the dragged height; only the widths are kept.
    note_entry, chart_entry = _positional(LAYOUT)
    dragged = [
        {**note_entry, "width": 50, "height": 320},
        {**chart_entry, "width": 50, "height": 320},
    ]
    editor._tile_grid._process_events({"layout": dragged})
    note_band, chart_band = _positional(BAND)
    band = [{**note_band, "height": 220}, {**chart_band, "height": 220}]
    editor._tile_grid._process_events({"responsive_layouts": {"sm": band}})

    assert [(e["width"], e["height"]) for e in editor._tile_grid.layout] == [(50, None), (50, 400)]
    assert [e["height"] for e in editor._tile_grid.responsive_layouts["sm"]] == [None, 300]
    model = editor.to_model()
    assert [e["height"] for e in model.tile_layout] == [250, 400]
    assert model.responsive_layouts == {"sm": BAND}


def test_a_drag_on_another_tile_still_resizes_it():
    editor = _loaded()

    note_entry, chart_entry = editor._tile_grid.layout
    editor._tile_grid._process_events({"layout": [note_entry, {**chart_entry, "height": 480}]})

    assert [e["height"] for e in editor._tile_grid.layout] == [None, 480]
    assert [e["height"] for e in editor.to_model().tile_layout] == [250, 480]


def test_a_view_that_turns_out_to_fill_its_tile_gets_its_stored_height_back():
    editor = _editor()
    layout = [_entry("l", 0, 50, 280)]
    band = [_entry("l", 0, 100, 210)]
    editor.load_model(_model([("l", LATER)], layout, {"sm": band}))
    editor.mode = "dashboard"
    assert editor._tile_grid.layout[0]["height"] is None
    assert editor._tile_grid.responsive_layouts["sm"][0]["height"] is None

    editor._component_instances["l"].shown = True

    assert editor._tile_grid.layout[0]["height"] == 280
    assert editor._tile_grid.responsive_layouts["sm"][0]["height"] == 210
    assert editor.to_model().tile_layout == layout


def test_a_placeholder_keeps_its_height():
    editor = _editor()
    editor.load_model(
        _model(
            [("gone", "Gone/missing"), ("n", NOTE)],
            [_entry("gone", 0, 50, 260), _entry("n", 1, 50, 260)],
        )
    )
    editor.mode = "dashboard"

    assert [e["height"] for e in editor._tile_grid.layout] == [260, None]


@pytest.mark.parametrize("view", list(UNSIZED))
def test_a_view_not_registered_to_fit_its_content_keeps_its_stored_height(view):
    UNSIZED_VIEW["view"] = UNSIZED[view]
    editor = _editor()
    editor.load_model(
        _model([("p", PLAIN)], [_entry("p", 0, 100, 400)], {"sm": [_entry("p", 0, 100, 300)]})
    )
    editor.mode = "dashboard"

    assert not editor._follows_content("p")
    assert editor._tile_grid.layout[0]["height"] == 400
    assert editor._tile_grid.responsive_layouts["sm"][0]["height"] == 300
    select_on_canvas(editor._flow, node_id="p")
    editor._inspector.open_tab("p", "Tile")
    height = editor._inspector.tile_options.height_select
    assert not height.disabled and height.value == 400


def test_a_view_with_a_fixed_pixel_height_follows_its_content():
    editor = _editor()
    editor.load_model(_model([("f", FIXED)], [_entry("f", 0, 100, 500)]))
    editor.mode = "dashboard"

    assert editor._follows_content("f")
    assert editor._tile_grid.layout[0]["height"] is None
    assert editor.to_model().tile_layout[0]["height"] == 500


def test_the_agent_stores_a_height_it_gives_such_a_tile_and_says_it_is_not_shown():
    editor = _loaded()
    ops = DashboardOps(editor)

    assert ops.place_tile("n", height=600)["height"] == 600

    assert len(ops.layout_notes) == 1 and "'n' fits its content" in ops.layout_notes[0]
    # Its row partner keeps its height.
    assert [e["height"] for e in editor._tile_grid.layout] == [None, 400]
    assert [e["height"] for e in editor.to_model().tile_layout] == [600, 400]


def test_the_agent_still_resizes_the_row_of_a_tile_that_does_not():
    editor = _loaded()
    ops = DashboardOps(editor)

    ops.place_tile("c", height=600)

    assert ops.layout_notes == []
    assert editor._tile_grid.layout[1]["height"] == 600


def test_a_removed_tile_takes_its_stored_heights_with_it():
    editor = _loaded({"sm": BAND})
    assert {key[1] for key in editor._content_heights} == {"n"}

    editor.remove_component("n")

    assert editor._content_heights == {}


def test_the_agent_reads_a_tile_that_follows_its_content_as_auto():
    editor = _loaded()
    ops = DashboardOps(editor)

    rows = [line for line in ops.describe_layout().splitlines() if line.startswith("Row")]
    assert rows == ["Row 1: n 40% auto (content) | c 60% 400px"]
    assert ops.tile("n").height == 250
    assert ops.tile("n").shown_height is None


def test_the_layout_tab_offers_no_height_for_a_tile_that_follows_its_content():
    editor = _loaded()

    select_on_canvas(editor._flow, node_id="n")
    editor._inspector.open_tab("n", "Tile")
    height = editor._inspector.tile_options.height_select
    assert height.disabled and height.options == {"Fits its content": "auto"}
    select_on_canvas(editor._flow, node_id="c")
    editor._inspector.open_tab("c", "Tile")
    height = editor._inspector.tile_options.height_select
    assert not height.disabled and height.value == 400


def test_views_that_stretch_to_their_tile_despite_a_min_height():
    stretched = pn.pane.Vega(CONTAINER, sizing_mode="stretch_both", min_height=160)

    assert not _fills_tile(stretched)
    assert _fills_tile(stretched, with_min_height=True)
    assert _fills_tile(pn.Column(pn.pane.Markdown("a"), stretched), with_min_height=True)
    # Text stretched to its tile shows without the tile's height, but has none of its own either.
    assert _fills_tile(pn.pane.HTML("a", sizing_mode="stretch_both"), with_min_height=True)


def test_views_with_a_height_of_their_own_despite_stretching():
    scaled = pn.pane.Vega(CONTAINER, sizing_mode="scale_width", aspect_ratio=2)
    waiting = WaitingPlaceholder()

    assert not _fills_tile(scaled, with_min_height=True)
    assert not _fills_tile(waiting, with_min_height=True)
    assert not _fills_tile(pn.Column(waiting, pn.pane.Markdown("a")), with_min_height=True)
    assert not _fills_tile(pn.pane.Vega(CONTAINER, height=300), with_min_height=True)
    assert not _fills_tile(pn.pane.Markdown("a"), with_min_height=True)


def test_a_kpi_is_as_tall_as_its_text():
    kpi = KPI(label="Count", value=3)

    view = kpi.__panel__()
    assert not _fills_tile(view, with_min_height=True)
    # It keeps the line a comparison takes, so KPIs in a row are as tall as each other.
    assert kpi._html().count('class="fd-kpi-delta"') == 1
    assert KPI(label="Count", value=3, reference=2)._html().count('class="fd-kpi-delta"') == 1
