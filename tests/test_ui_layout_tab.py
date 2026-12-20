"""Tests for the Layout tab: the layout panel, the tile handles and the status bar."""

import panel as pn
import pytest

from panel_flowdash.ui import inspector
from panel_flowdash.ui.status_bar import select_on_canvas
from panel_flowdash.ui.tile_layout import (
    HIDDEN,
    OffGrid,
    off_grid,
    tile_entry,
    to_columns,
    to_width,
    update_tile,
)
from tests._helpers.layout import CHART, FILTER, MAP


def _place(editor, *component_ids) -> list[str]:
    """Place components on the canvas, then switch to the Layout tab as an author would."""
    editor.mode = "wiring"
    placed = [editor.add_component(component_id) for component_id in component_ids]
    editor.mode = "dashboard"
    return placed


def _texts(viewable) -> list[str]:
    texts = []
    for obj in pn.panel(viewable).select(lambda o: hasattr(o, "param")):
        if isinstance(obj, pn.pane.HTML):
            continue
        for name in ("object", "label"):
            value = getattr(obj, name, None) if name in obj.param else None
            if isinstance(value, str) and value:
                texts.append(value)
    return texts


class TestTileLayoutHelpers:
    async def test_inspector_reuses_the_shared_helpers(self):
        assert inspector.tile_entry is tile_entry
        assert inspector.update_tile is update_tile

    @pytest.mark.parametrize(
        ("width", "columns"), [(None, 12), (100, 12), (50, 6), (33.33, 4), (8, 1), (1, 1)]
    )
    async def test_widths_map_onto_twelve_columns(self, width, columns):
        assert to_columns(width) == columns

    async def test_columns_map_back_onto_widths(self):
        assert to_width(6) == 50.0
        assert to_width(7) == 58.33
        assert to_columns(to_width(7)) == 7

    async def test_off_grid_lists_sidebar_and_hidden_components(self, filtered_editor):
        map_id, chart_id, filter_id = _place(filtered_editor, MAP, CHART, FILTER)
        update_tile(filtered_editor, chart_id, visible=False)
        assert off_grid(filtered_editor) == [
            OffGrid(chart_id, "Chart", HIDDEN, hidden=True),
            OffGrid(filter_id, "State Filter", "in top bar", area="top"),
        ]
        assert [entry.restorable for entry in off_grid(filtered_editor)] == [True, False]
        assert map_id not in [entry.instance_id for entry in off_grid(filtered_editor)]

    async def test_off_grid_says_sidebar_without_a_controls_bar(self, filtered_editor):
        filtered_editor.controls_bar = False
        _, _, filter_id = _place(filtered_editor, MAP, CHART, FILTER)
        assert OffGrid(filter_id, "State Filter", "in sidebar", area="top") in off_grid(
            filtered_editor
        )


def _tile_options(editor, instance_id):
    select_on_canvas(editor._flow, node_id=instance_id)
    return editor._inspector.tile_options


class TestSidecarInLayout:
    async def test_shown_while_arranging(self, filtered_editor):
        filtered_editor.mode = "dashboard"
        assert filtered_editor._inspector.visible and filtered_editor._layout_panel.visible
        filtered_editor.mode = "wiring"
        assert not filtered_editor._layout_panel.visible
        filtered_editor.mode = "dashboard"
        filtered_editor.editable = False
        assert not filtered_editor._inspector.visible

    async def test_shows_the_tile_selected_on_the_canvas(self, filtered_editor):
        filtered_editor.mode = "wiring"
        filtered_editor.add_component(MAP)
        chart_id = filtered_editor.add_component(CHART)
        select_on_canvas(filtered_editor._flow, node_id=chart_id)
        filtered_editor.mode = "dashboard"
        assert filtered_editor._inspector._shown == ("node", chart_id)
        assert filtered_editor._inspector.tile_options.instance_id == chart_id

    async def test_width_and_height_edit_the_selected_tile(self, filtered_editor):
        (map_id,) = _place(filtered_editor, MAP)
        options = _tile_options(filtered_editor, map_id)
        assert options.width_select.value == "auto"
        assert options.height_select.value == "auto"
        # Only heights within the component's size hints are offered.
        assert list(options.height_select.options.values()) == ["auto", 200, 300, 400, 500, 600]
        options.width_select.value = 6
        options.height_select.value = 400
        entry = filtered_editor.to_model().tile_layout[0]
        assert (entry["width"], entry["height"]) == (50.0, 400)
        assert filtered_editor.dirty
        options.height_select.value = "auto"
        assert "height" not in filtered_editor.to_model().tile_layout[0]

    async def test_resized_tile_is_shown(self, filtered_editor):
        (map_id,) = _place(filtered_editor, MAP)
        options = _tile_options(filtered_editor, map_id)
        filtered_editor._tile_grid.layout = [{"index": 0, "width": 50.0, "height": 437}]
        assert options.width_select.value == 6
        assert options.height_select.value == 437
        assert options.height_select.options["437 px"] == 437

    async def test_selecting_another_tile_shows_its_size(self, filtered_editor):
        map_id, chart_id = _place(filtered_editor, MAP, CHART)
        update_tile(filtered_editor, chart_id, width=25.0)
        options = _tile_options(filtered_editor, chart_id)
        assert options.width_select.value == 3
        assert options.width_select.options["Quarter (3/12)"] == 3
        assert tile_entry(filtered_editor, map_id).get("width") is None

    async def test_hidden_component_is_listed_and_restorable(self, filtered_editor):
        _, chart_id, _ = _place(filtered_editor, MAP, CHART, FILTER)
        _tile_options(filtered_editor, chart_id).show_switch.value = False
        assert tile_entry(filtered_editor, chart_id)["visible"] is False
        select_on_canvas(filtered_editor._flow)
        panel = filtered_editor._layout_panel
        texts = _texts(panel._off_grid)
        assert texts[:2] == ["Chart", HIDDEN]
        assert "State Filter" in texts and "in top bar" in texts
        assert panel.off_grid_section in filtered_editor._inspector._body.objects
        show = [
            b
            for b in panel._off_grid.select(pn.viewable.Viewable)
            if getattr(b, "label", None) == "Show"
        ]
        assert len(show) == 1
        show[0].clicks += 1
        assert tile_entry(filtered_editor, chart_id)["visible"] is True
        assert "Chart" not in _texts(panel._off_grid)

    async def test_tile_hidden_in_the_browser_is_listed(self, filtered_editor):
        _place(filtered_editor, MAP, CHART)
        filtered_editor._tile_grid.layout = [{"index": 0}, {"index": 1, "visible": False}]
        assert _texts(filtered_editor._layout_panel._off_grid)[:2] == ["Chart", HIDDEN]

    async def test_a_long_list_is_cut_short(self, filtered_editor, monkeypatch):
        from panel_flowdash.ui import layout_panel

        monkeypatch.setattr(layout_panel, "MAX_OFF_GRID", 1)
        _, chart_id, _ = _place(filtered_editor, MAP, CHART, FILTER)
        update_tile(filtered_editor, chart_id, visible=False)
        select_on_canvas(filtered_editor._flow)
        filtered_editor._layout_panel.refresh()
        texts = _texts(filtered_editor._layout_panel._off_grid)
        assert texts[0] == "Chart" and "State Filter" not in texts
        assert any(text.startswith("and 1 more") for text in texts)

    async def test_summary_lists_off_grid_components_only_when_arranging_tiles(
        self, filtered_editor
    ):
        _place(filtered_editor, MAP)
        section = filtered_editor._layout_panel.off_grid_section
        assert not section.visible
        _place(filtered_editor, FILTER)
        assert section.visible
        filtered_editor.mode = "wiring"
        assert not section.visible
        filtered_editor.param.update(mode="dashboard", split=True)
        assert section.visible

    @pytest.mark.parametrize("controls_bar", [True, False])
    async def test_arrange_for_stays_with_the_grid_while_editing(
        self, filtered_editor, controls_bar
    ):
        filtered_editor.controls_bar = controls_bar
        _place(filtered_editor, MAP)
        section = filtered_editor._layout_panel.arrange_section
        controls = filtered_editor._view_controls
        top = controls.__panel__()
        assert top.objects == [section, controls._row]
        assert section not in filtered_editor._inspector._body.objects
        filtered_editor.preview = True
        assert section not in top
        filtered_editor.preview = False
        assert top.objects == [section, controls._row]
        filtered_editor.mode = "wiring"
        assert section not in top


class TestLayoutGrid:
    async def test_grid_styles_its_edit_handles(self, served_stylesheets, filtered_editor):
        filtered_editor.mode = "dashboard"
        assert "/assets/grid-edit.css" in filtered_editor._tile_grid.stylesheets
        assert filtered_editor._tile_grid.editable


class TestLayoutStatusBar:
    async def test_describes_the_grid_in_the_layout_tab(self, filtered_editor):
        _, chart_id, _ = _place(filtered_editor, MAP, CHART, FILTER)
        bar = filtered_editor._status_bar
        assert bar.visible and bar.grid_label.visible
        assert bar.grid_label.object == "12-column grid"
        assert bar.counts.object == "2 tiles, 1 component hidden"
        update_tile(filtered_editor, chart_id, visible=False)
        assert bar.counts.object == "1 tile, 2 components hidden"
        assert not bar.issues_button.visible
        assert not bar.view_controls.visible

    async def test_counts_components_in_the_dataflow_tab(self, filtered_editor):
        _place(filtered_editor, MAP)
        filtered_editor.mode = "wiring"
        bar = filtered_editor._status_bar
        assert not bar.grid_label.visible
        assert bar.issues_button.visible and bar.view_controls.visible
        assert bar.counts.object == "1 component, 0 connections"

    async def test_hidden_in_view_mode(self, filtered_editor):
        filtered_editor.editable = False
        assert not filtered_editor._status_bar.visible
