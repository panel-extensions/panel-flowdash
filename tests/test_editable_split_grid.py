"""Tests for the tile grid in Split, which shares the Layout tab's edit band."""

from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.status_bar import select_on_canvas
from tests._helpers.layout import MAP, MapView


def _band(editor):
    return editor._tile_grid.preview_band


async def test_split_grid_is_arranged_like_the_layout_tab(layout_editor):
    map_id = layout_editor.add_component(MAP)
    layout_editor.param.update(mode="dashboard", split=True)
    assert layout_editor._tile_grid.editable
    assert layout_editor._tile_grid.card
    assert not layout_editor._inspect_tiles[map_id].chrome


async def test_split_grid_defaults_to_the_base_band(layout_editor):
    layout_editor.add_component(MAP)
    layout_editor.param.update(mode="dashboard", split=True)
    grid = layout_editor._tile_grid
    assert _band(layout_editor) == "md"
    assert not grid.show_breakpoint_toolbar
    grid.reference_width = 1000
    assert _band(layout_editor) == "sm"
    layout_editor.split = False
    assert _band(layout_editor) == "sm"


async def test_split_preview_locks_only_the_grid(layout_editor):
    layout_editor.add_component(MAP)
    layout_editor.param.update(mode="dashboard", split=True)
    layout_editor._layout_panel.split_preview.value = True
    assert not layout_editor._tile_grid.editable
    assert not layout_editor._tile_drag.enabled
    assert not layout_editor._layout_panel.visible
    assert layout_editor._flow.editable
    assert _band(layout_editor) is None
    layout_editor._layout_panel.split_preview.value = False
    assert layout_editor._tile_grid.editable
    assert _band(layout_editor) == "md"


async def test_editor_preview_resets_split_preview(layout_editor):
    layout_editor.add_component(MAP)
    layout_editor.param.update(mode="dashboard", split=True)
    layout_editor._layout_panel.split_preview.value = True

    layout_editor.preview = True
    assert not layout_editor._layout_panel.split_preview.value
    assert not layout_editor._tile_grid.editable
    layout_editor.preview = False
    assert layout_editor._tile_grid.editable


async def test_arrange_button_tracks_split_preview_without_breakpoints():
    """The Tile tab must update even when the preview band stays None."""
    editor = FlowDash({MAP: MapView}, notifications=False, breakpoints=[])
    map_id = editor.add_component(MAP)
    editor.param.update(mode="dashboard", split=True)
    select_on_canvas(editor._flow, node_id=map_id)
    editor._inspector.open_tab(map_id, "Tile")
    arrange = editor._inspector.tile_options.arrange_button
    assert not arrange.visible

    # The button should follow the layout panel without waiting for a grid rebuild.
    with editor._holding_tile_grid():
        editor._layout_panel.split_preview.value = True
        assert arrange.visible
        editor._layout_panel.split_preview.value = False
        assert not arrange.visible


async def test_wiring_tab_lets_the_grid_follow_its_width(layout_editor):
    layout_editor.add_component(MAP)
    layout_editor.param.update(mode="dashboard", split=True)
    layout_editor.mode = "wiring"
    assert _band(layout_editor) is None
    assert not layout_editor._layout_panel.visible


async def test_view_mode_grid_follows_the_page_width(layout_editor):
    layout_editor.add_component(MAP)
    layout_editor.param.update(mode="dashboard", split=True)
    layout_editor.editable = False
    assert _band(layout_editor) is None
    assert not layout_editor._tile_grid.editable
    assert not layout_editor._layout_panel.visible


async def test_loaded_dashboard_sets_the_split_to_its_base_band(layout_editor):
    layout_editor.add_component(MAP)
    layout_editor.param.update(mode="dashboard", split=True)
    model = layout_editor.to_model()
    model.reference_width = 1000
    layout_editor.load_model(model)
    assert (layout_editor.mode, layout_editor.split) == ("dashboard", True)
    assert _band(layout_editor) == "sm"
