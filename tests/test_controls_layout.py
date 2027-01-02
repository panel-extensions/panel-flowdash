"""Tests for placing the dashboard controls around the tile grid in every tab."""

import panel as pn
import pytest
from bokeh.document import Document

from panel_flowdash.asset_store import AssetItem, AssetModel
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.tile_layout import SIDEBAR, move_to_area
from tests._helpers.layout import CHART, FILTER, MAP, ChartView, MapView, StateFilter

COMPONENTS = {MAP: MapView, CHART: ChartView, FILTER: StateFilter}


def _editor(**params):
    editor = FlowDash(COMPONENTS, notifications=False, **params)
    for component in (FILTER, MAP, CHART):
        editor.add_component(component)
    return editor


def _grid_pane(editor) -> list:
    """Return everything in the Split tab's grid pane, one level deep."""
    right = list(editor._split_view.right)
    return right + [o for r in right if hasattr(r, "objects") for o in r.objects]


class TestControlsInTheSplit:
    def test_left_controls_sit_above_the_grid_in_the_split(self):
        editor = _editor(controls_position="left")
        editor.param.update(mode="dashboard", split=True)
        controls = editor._view_controls
        pane = _grid_pane(editor)
        assert controls._row in pane and controls._row.visible
        assert controls._panel not in pane and not controls._panel.visible
        assert editor._tile_grid in pane
        assert controls._controls.objects == list(controls._wrappers.values())

    def test_switching_to_left_in_the_split_keeps_the_controls(self):
        editor = _editor()
        editor.param.update(mode="dashboard", split=True)
        editor.settings.controls_position = "left"
        controls = editor._view_controls
        assert controls._row in _grid_pane(editor)
        assert controls._row.visible
        assert len(controls._controls) == 1

    def test_leaving_the_split_restores_the_left_panel(self):
        editor = _editor(controls_position="left")
        editor.param.update(mode="dashboard", split=True)
        editor.split = False
        controls = editor._view_controls
        assert editor._canvas_area.objects[0] is controls._left_row
        assert controls._panel.visible and not controls._row.visible
        assert editor._layout_panel.arrange_section in controls.__panel__()
        assert editor._tile_grid in controls._grid_slot

    def test_switching_position_in_the_dashboard_tab_lays_out_again(self):
        editor = _editor(mode="dashboard")
        controls = editor._view_controls
        editor.settings.controls_position = "left"
        assert editor._canvas_area.objects[0] is controls._left_row
        assert controls.__panel__() in controls._grid_slot
        assert controls.__panel__() not in editor._canvas_area
        editor.settings.controls_position = "top"
        assert editor._canvas_area.objects[0] is controls.__panel__()
        assert editor._canvas_area.objects.count(controls.__panel__()) == 1


@pytest.mark.parametrize("position", ["top", "left"])
def test_tiles_keep_their_models_across_mode_changes(position):
    editor = _editor(controls_position=position, editable=False)
    pn.panel(editor).get_root(Document())

    def models():
        grid = {id(m) for m, _ in editor._tile_grid._models.values()}
        tiles = {
            id(m) for tile in editor._inspect_tiles.values() for m, _ in tile._models.values()
        }
        return grid, tiles

    before = models()
    assert before[0] and before[1]
    for change in (
        {"editable": True, "mode": "dashboard"},
        {"editable": False},
        {"editable": True},
        {"preview": True},
        {"preview": False},
        {"editable": False},
    ):
        editor.param.update(**change)
        assert models() == before, change


def test_controls_can_sync_before_the_layout_panel_exists(monkeypatch):
    editor = _editor(mode="dashboard")
    controls = editor._view_controls
    monkeypatch.setattr(editor, "_layout_panel_obj", None)
    controls.sync()
    assert controls.__panel__().objects == [controls._row]
    assert controls._row.visible


def test_the_controls_follow_controls_bar_and_fullscreen_changed_in_one_update():
    editor = _editor(mode="dashboard")
    controls = editor._view_controls
    assert controls.visible
    editor.param.update(controls_bar=False, fullscreen=False)
    assert not controls.visible
    editor.param.update(controls_bar=True, fullscreen=True)
    assert controls.visible


class TestHoldingTheControls:
    """Loading a dashboard empties the sidebar and fills it again without moving the grid."""

    def test_the_grid_stays_put_while_held_and_is_placed_once_after(self):
        editor = _editor(mode="dashboard", controls_position="left")
        controls = editor._view_controls
        assert editor._canvas_area.objects[0] is controls._left_row
        with editor._holding_controls():
            editor.settings.controls_position = "top"
            assert not controls.grid_placed
            assert editor._tile_grid in controls._grid_slot
            assert editor._canvas_area.objects[0] is controls._left_row
        assert controls.grid_placed
        assert editor._canvas_area.objects[0] is controls.__panel__()
        assert len(controls._grid_slot) == 0

    def test_a_sidebar_refilled_while_held_leaves_the_grid_where_it_was(self):
        editor = _editor(mode="dashboard", controls_position="left")
        controls = editor._view_controls
        with editor._holding_controls():
            editor.settings.controls_position = "top"
            editor.settings.controls_position = "left"
        assert controls.grid_placed
        assert editor._canvas_area.objects[0] is controls._left_row
        assert editor._tile_grid in controls._grid_slot

    def test_nested_holds_place_the_grid_only_after_the_outermost(self):
        editor = _editor(mode="dashboard", controls_position="left")
        controls = editor._view_controls
        with editor._holding_controls():
            with editor._holding_controls():
                editor.settings.controls_position = "top"
            assert not controls.grid_placed
            assert editor._canvas_area.objects[0] is controls._left_row
        assert editor._canvas_area.objects[0] is controls.__panel__()

    def test_the_grid_is_placed_even_when_the_held_edits_raise(self):
        editor = _editor(mode="dashboard", controls_position="left")
        controls = editor._view_controls
        with pytest.raises(RuntimeError), editor._holding_controls():
            editor.settings.controls_position = "top"
            raise RuntimeError
        assert controls.grid_placed
        assert editor._canvas_area.objects[0] is controls.__panel__()


def test_a_viewer_of_a_split_canvas_gets_a_sidebar_added_after_the_grid():
    editor = FlowDash(
        COMPONENTS,
        notifications=False,
        mode="dashboard",
        split=True,
        editable=False,
        controls_position="left",
    )
    for component in (MAP, CHART):
        editor.add_component(component)
    controls = editor._view_controls
    assert editor._canvas_area.objects[0] is not controls._left_row
    editor.add_component(FILTER)
    assert editor._canvas_area.objects[0] is controls._left_row
    assert editor._tile_grid in controls._grid_slot


def test_items_in_the_top_bar_keep_a_widgets_side_margin_from_their_view_or_wrapper():
    editor = FlowDash(notifications=False)
    ids = ("kpi", "select", "heading", "slider")
    editor.load_model(
        AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Atlas",
            items=[
                AssetItem(instance_id="kpi", component_id="Widgets/KPI"),
                AssetItem(instance_id="select", component_id="Widgets/Select"),
                AssetItem(instance_id="heading", component_id="Text/Heading"),
                AssetItem(instance_id="slider", component_id="Widgets/Slider"),
            ],
            tile_layout=[{"instance_id": iid, "area": "top"} for iid in ids],
        )
    )
    editor.mode = "dashboard"
    wrappers = editor._view_controls._wrappers
    kpi, select, heading, slider = (wrappers[iid] for iid in ids)
    # A KPI has no margin of its own, so its wrapper keeps the select's 10 px
    # beside it and narrows by as much. A heading's 12 px margin is 2 px more,
    # so its wrapper pulls it back by 2, and a slider's 20 px by 10.
    assert (kpi.margin, kpi.width) == ((0, 10, 0, 10), 220)
    assert (select.margin, select.width) == ((0, 0, 0, 0), 240)
    assert (heading.margin, heading.width) == ((0, -2, 0, -2), 244)
    assert (slider.margin, slider.width) == ((0, -10, 0, -10), 260)
    # The drag handle moves with the wrapper's margin, so it stays as far before every item's content.
    assert [w[0].styles for w in (kpi, select, slider)] == [
        {"left": "-16px"},
        {"left": "-6px"},
        {"left": "4px"},
    ]

    move_to_area(editor, "kpi", SIDEBAR)
    assert wrappers["kpi"].margin == 0
    assert wrappers["kpi"][0].styles == {}


@pytest.mark.parametrize("back", ["layout", "view"])
def test_a_sidebar_added_in_dataflow_shows_the_grid_again(back):
    editor = _editor(controls_position="left")
    editor.clear()
    editor.add_component(MAP)
    editor.mode = "dashboard"
    editor._canvas_area.get_root()
    controls = editor._view_controls
    assert not controls._placed_side
    editor.mode = "wiring"
    assert not editor._tile_grid.visible
    editor.add_component(FILTER)
    if back == "layout":
        editor.mode = "dashboard"
    else:
        editor.editable = False
    assert editor._canvas_area.objects[0] is controls._left_row
    assert controls._left_row.visible
    assert editor._tile_grid.visible
    assert controls.__panel__().visible
