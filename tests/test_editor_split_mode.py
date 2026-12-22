"""Tests for the Split tab: the canvas and the tile grid side by side, and what it remembers."""

import json

import pytest
from panel_splitjs import HSplit

from panel_flowdash.ui.command_palette import SHORTCUTS
from panel_flowdash.ui.split_view import (
    DEFAULT_SIZES,
    REPORT_MIN_WIDTH,
    SplitPreferences,
    is_collapsed,
    sizes_for_min_right,
    valid_sizes,
)
from panel_flowdash.ui.status_bar import select_on_canvas
from tests._helpers.command_palette import _open
from tests._helpers.layout import CHART, MAP


def _selected_tile(editor):
    return editor._selected_tile_id()


def _click_tile(editor, instance_id):
    """Select a tile as a click on the grid does."""
    editor._tile_grid.selected = editor._grid_ids.index(instance_id)


class TestPreferences:
    async def test_round_trip(self):
        prefs = SplitPreferences(split=True, sizes=(60.0, 40.0))
        restored = SplitPreferences()
        assert restored.load(prefs.to_json())
        assert (restored.split, restored.sizes) == (True, (60.0, 40.0))

    @pytest.mark.parametrize(
        "stored",
        [
            None,
            "",
            "not json",
            "[1, 2]",
            json.dumps({"split": "yes", "sizes": "wide"}),
            json.dumps({"sizes": [100, 0]}),
            json.dumps({"sizes": [50, 50, 0]}),
            json.dumps({"sizes": [True, False]}),
            json.dumps({"bottom_height": True, "sidecar_width": "big", "code_dock": "top"}),
        ],
    )
    async def test_malformed_entries_are_ignored(self, stored):
        prefs = SplitPreferences()
        assert not prefs.load(stored)
        assert (prefs.split, prefs.sizes) == (False, DEFAULT_SIZES)

    async def test_sizes_are_normalized(self):
        assert valid_sizes([30, 10]) == (75.0, 25.0)
        assert valid_sizes((99, 1)) is None

    @pytest.mark.parametrize(
        ("collapsed", "sizes", "pane"),
        [(None, (50, 50), None), (0, (50, 50), 0), (None, (0.5, 99.5), 0), (None, (97, 3), 1)],
    )
    async def test_collapsed_pane(self, collapsed, sizes, pane):
        assert is_collapsed(collapsed, sizes) == pane


class TestSplitTab:
    async def test_shows_canvas_and_grid_in_a_splitter(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        split = filtered_editor._workspace_area[0]
        assert isinstance(split, HSplit)
        left, right = split.objects
        assert list(left) == [filtered_editor._flow, filtered_editor._split_view.events]
        assert filtered_editor._tile_grid in list(right)
        assert filtered_editor._side_panel.visible
        assert filtered_editor._inspector.visible
        assert filtered_editor._layout_panel.visible
        assert filtered_editor._split_view.events.active

    async def test_offered_by_a_separate_split_button(self, filtered_editor):
        bar = filtered_editor._dashboard_bar
        assert list(bar.mode_tabs.options.values()) == ["wiring", "dashboard"]
        # Disabled while looking at Dataflow itself.
        assert bar.split_button.disabled
        bar.mode_tabs.value = "dashboard"
        assert not bar.split_button.disabled
        bar.split_button.value = True
        assert filtered_editor.split and filtered_editor._is_split
        bar.split_button.value = False
        assert not filtered_editor.split and not filtered_editor._is_split
        # Not offered in view mode.
        filtered_editor.editable = False
        assert bar.split_button not in bar._view_actions()

    async def test_split_button_not_pressed_while_disabled_on_dataflow(self, filtered_editor):
        bar = filtered_editor._dashboard_bar
        filtered_editor.param.update(mode="dashboard", split=True)
        assert not bar.split_button.disabled and bar.split_button.value
        filtered_editor.mode = "wiring"
        assert bar.split_button.disabled
        assert not bar.split_button.value
        assert filtered_editor.split
        filtered_editor.mode = "dashboard"
        assert not bar.split_button.disabled and bar.split_button.value

    async def test_view_mode_shows_only_the_grid(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        filtered_editor.editable = False
        assert filtered_editor._workspace_area[1] is filtered_editor._tile_grid
        assert not filtered_editor._side_panel.visible
        assert not filtered_editor._split_view.events.active

    async def test_added_and_removed_components_reach_the_grid(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        map_id = filtered_editor.add_component(MAP)
        assert filtered_editor._grid_ids == [map_id]
        chart_id = filtered_editor.add_component(CHART)
        assert filtered_editor._grid_ids == [map_id, chart_id]
        filtered_editor.remove_component(map_id)
        assert filtered_editor._grid_ids == [chart_id]
        assert len(filtered_editor._tile_grid.objects) == 1

    async def test_tile_layout_survives_leaving_the_split(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        map_id = filtered_editor.add_component(MAP)
        filtered_editor.add_component(CHART)
        filtered_editor._tile_grid.layout = [
            {"index": i, "width": 50.0, "height": 300, "visible": True} for i in range(2)
        ]
        filtered_editor.mode = "wiring"
        assert {e["instance_id"]: e["width"] for e in filtered_editor.layout}[map_id] == 50.0
        filtered_editor.param.update(mode="dashboard", split=True)
        assert filtered_editor._tile_grid.layout[0]["width"] == 50.0

    async def test_canvas_selection_selects_its_tile(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        map_id, chart_id = filtered_editor.add_component(MAP), filtered_editor.add_component(CHART)
        select_on_canvas(filtered_editor._flow, node_id=chart_id)
        assert _selected_tile(filtered_editor) == chart_id
        select_on_canvas(filtered_editor._flow, node_id=map_id)
        assert _selected_tile(filtered_editor) == map_id
        select_on_canvas(filtered_editor._flow)
        assert _selected_tile(filtered_editor) is None

    async def test_clicked_tile_selects_its_component(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        filtered_editor.add_component(MAP)
        chart_id = filtered_editor.add_component(CHART)
        _click_tile(filtered_editor, chart_id)
        assert filtered_editor._flow.selection == {"nodes": [chart_id], "edges": []}
        assert filtered_editor._inspector._shown == ("node", chart_id)
        assert _selected_tile(filtered_editor) == chart_id

    async def test_canvas_fits_its_view_when_shown_and_resized(self, filtered_editor, monkeypatch):
        fits = []
        monkeypatch.setattr(filtered_editor._flow, "fit_view", lambda *a, **k: fits.append((a, k)))
        filtered_editor.param.update(mode="dashboard", split=True)
        filtered_editor._split_view.events._handle_msg({"type": "resize"})
        fit = ((), {"max_zoom": 1})
        assert fits == [fit]
        filtered_editor._split_view.split.sizes = (40.0, 60.0)
        assert fits == [fit, fit]


class TestFittingAfterAnAgentRequest:
    @pytest.fixture
    def fits(self, filtered_editor, monkeypatch):
        fits = []
        monkeypatch.setattr(filtered_editor._flow, "fit_view", lambda *a, **k: fits.append((a, k)))
        return fits

    async def test_a_request_that_adds_nodes_fits_the_canvas_never_past_100_percent(
        self, filtered_editor, fits
    ):
        filtered_editor.mode = "wiring"
        filtered_editor.add_component(MAP, position=(0, 0))
        filtered_editor.add_component(CHART, position=(400, 0))
        filtered_editor.end_agent_turns()
        assert fits == [((), {"max_zoom": 1})]

    async def test_a_request_that_leaves_the_nodes_be_keeps_the_viewport(
        self, filtered_editor, fits
    ):
        filtered_editor.mode = "wiring"
        map_id = filtered_editor.add_component(MAP, position=(0, 0))
        filtered_editor.end_agent_turns()
        fits.clear()
        filtered_editor.set_default(map_id, {})
        filtered_editor.end_agent_turns()
        assert fits == []

    async def test_nodes_added_by_hand_before_the_request_keep_the_viewport(
        self, filtered_editor, fits
    ):
        filtered_editor.mode = "wiring"
        filtered_editor.add_component(MAP, position=(0, 0))
        filtered_editor.end_agent_turns()
        fits.clear()
        chart_id = filtered_editor.add_component(CHART, position=(400, 0))
        filtered_editor.end_turn()
        filtered_editor.set_default(chart_id, {})
        filtered_editor.end_agent_turns()
        assert fits == []

    async def test_with_the_grid_on_screen_the_fit_waits_for_the_canvas(
        self, filtered_editor, fits
    ):
        filtered_editor.mode = "dashboard"
        filtered_editor.add_component(MAP, position=(0, 0))
        filtered_editor.end_agent_turns()
        assert fits == []
        filtered_editor.mode = "wiring"
        assert fits == [((), {"max_zoom": 1})]


class TestRevealingTheNodeOfAClickedTile:
    @pytest.fixture
    def fits(self, filtered_editor, monkeypatch):
        fits = []
        monkeypatch.setattr(filtered_editor._flow, "fit_view", lambda *a, **k: fits.append((a, k)))
        return fits

    def _click(self, editor, instance_id):
        _click_tile(editor, instance_id)

    async def test_off_screen_node_is_panned_to_at_the_same_zoom(self, filtered_editor, fits):
        filtered_editor.param.update(mode="dashboard", split=True)
        map_id = filtered_editor.add_component(MAP, position=(2000, 1500))
        filtered_editor._split_view.events.pane_size = [500, 600]
        filtered_editor._flow.viewport = {"x": 0, "y": 0, "zoom": 0.5}
        self._click(filtered_editor, map_id)
        assert fits == [((map_id,), {"min_zoom": 0.5, "max_zoom": 0.5, "duration": 300})]

    async def test_node_in_view_stays_put(self, filtered_editor, fits):
        filtered_editor.param.update(mode="dashboard", split=True)
        map_id = filtered_editor.add_component(MAP, position=(100, 100))
        filtered_editor._split_view.events.pane_size = [500, 600]
        filtered_editor._flow.viewport = {"x": 0, "y": 0, "zoom": 1}
        self._click(filtered_editor, map_id)
        assert fits == []
        assert filtered_editor._flow.selection["nodes"] == [map_id]

    async def test_panned_viewport_puts_a_near_node_off_screen(self, filtered_editor, fits):
        filtered_editor.param.update(mode="dashboard", split=True)
        map_id = filtered_editor.add_component(MAP, position=(100, 100))
        filtered_editor._split_view.events.pane_size = [500, 600]
        filtered_editor._flow.viewport = {"x": -900, "y": 0, "zoom": 1}
        self._click(filtered_editor, map_id)
        assert [a for a, _ in fits] == [(map_id,)]

    async def test_unknown_pane_size_leaves_the_viewport(self, filtered_editor, fits):
        filtered_editor.param.update(mode="dashboard", split=True)
        map_id = filtered_editor.add_component(MAP, position=(5000, 5000))
        self._click(filtered_editor, map_id)
        assert fits == []


class TestSidecarInNarrowWindows:
    @pytest.mark.parametrize("width", [44, 1440])
    async def test_resizing_the_sidecar_overrides_the_split_budget(self, filtered_editor, width):
        filtered_editor._split_view.storage.window_width = 1700
        filtered_editor.param.update(mode="dashboard", split=True)
        inspector = filtered_editor._inspector
        inspector.handle.size = width
        assert inspector.current_width == width
        restored = SplitPreferences()
        restored.load(filtered_editor._split_view.preferences.to_json())
        assert restored.sidecar_width == width

    async def test_folded_where_the_split_has_no_room(self, filtered_editor):
        map_id = filtered_editor.add_component(MAP)
        filtered_editor._split_view.storage.window_width = 1280
        filtered_editor.param.update(mode="dashboard", split=True)
        assert filtered_editor._inspector.collapsed
        # A selection opens it, as the person wants to see it.
        select_on_canvas(filtered_editor._flow, node_id=map_id)
        assert not filtered_editor._inspector.collapsed
        select_on_canvas(filtered_editor._flow)
        assert not filtered_editor._inspector.collapsed

    async def test_a_selection_marks_the_strip_the_person_folded(self, filtered_editor):
        map_id = filtered_editor.add_component(MAP)
        filtered_editor._split_view.storage.window_width = 1920
        filtered_editor._inspector.collapse_button.clicks += 1
        select_on_canvas(filtered_editor._flow, node_id=map_id)
        assert filtered_editor._inspector.collapsed
        assert "fd-sidecar-badge" in filtered_editor._inspector.expand_button.css_classes
        select_on_canvas(filtered_editor._flow)
        assert "fd-sidecar-badge" not in filtered_editor._inspector.expand_button.css_classes

    async def test_opened_again_when_leaving_the_split(self, filtered_editor):
        filtered_editor._split_view.storage.window_width = 1280
        filtered_editor.param.update(mode="dashboard", split=True)
        assert filtered_editor._inspector.collapsed
        filtered_editor.mode = "wiring"
        assert not filtered_editor._inspector.collapsed

    async def test_opened_by_the_person_it_stays_open(self, filtered_editor):
        filtered_editor._split_view.storage.window_width = 1280
        filtered_editor.param.update(mode="dashboard", split=True)
        filtered_editor._inspector.expand_button.clicks += 1
        assert not filtered_editor._inspector.collapsed
        filtered_editor.mode = "wiring"
        filtered_editor.param.update(mode="dashboard", split=True)
        assert not filtered_editor._inspector.collapsed
        # Until the window is resized, when the budget decides again.
        filtered_editor._split_view.storage.window_width = 1300
        assert filtered_editor._inspector.collapsed

    async def test_left_as_the_user_set_it(self, filtered_editor):
        filtered_editor._split_view.storage.window_width = 1280
        filtered_editor.param.update(mode="dashboard", split=True)
        filtered_editor._inspector.collapsed = False
        filtered_editor._inspector.collapsed = True
        filtered_editor.mode = "wiring"
        assert filtered_editor._inspector.collapsed
        filtered_editor.mode = "dashboard"
        assert filtered_editor._inspector.collapsed

    async def test_open_in_wide_windows(self, filtered_editor):
        filtered_editor._split_view.storage.window_width = 1920
        filtered_editor.param.update(mode="dashboard", split=True)
        assert not filtered_editor._inspector.collapsed

    async def test_folded_where_the_canvas_would_get_too_little(self, filtered_editor):
        filtered_editor._split_view.storage.window_width = 1024
        assert not filtered_editor._inspector.collapsed
        filtered_editor._split_view.storage.window_width = 800
        assert filtered_editor._inspector.collapsed
        # Without the palette the grid has room.
        filtered_editor.mode = "dashboard"
        assert not filtered_editor._inspector.collapsed


class TestToggleAndCollapse:
    async def test_toggle_opens_and_closes_split(self, filtered_editor):
        filtered_editor.mode = "dashboard"
        filtered_editor.toggle_split()
        assert (filtered_editor.mode, filtered_editor.split) == ("dashboard", True)
        filtered_editor.toggle_split()
        assert (filtered_editor.mode, filtered_editor.split) == ("dashboard", False)

    async def test_toggle_from_dataflow_opens_layout_beside_canvas(self, filtered_editor):
        assert (filtered_editor.mode, filtered_editor.split) == ("wiring", False)
        filtered_editor.toggle_split()
        assert (filtered_editor.mode, filtered_editor.split) == ("dashboard", True)
        filtered_editor.toggle_split()
        assert (filtered_editor.mode, filtered_editor.split) == ("dashboard", False)

    async def test_collapsing_the_grid_falls_back_to_dataflow(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        split = filtered_editor._split_view.split
        split.param.update(collapsed=1, sizes=(100.0, 0.0))
        assert (filtered_editor.mode, filtered_editor.split) == ("wiring", False)
        assert split.collapsed is None
        assert split.sizes == DEFAULT_SIZES

    async def test_collapsing_the_canvas_falls_back_to_layout(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        filtered_editor._split_view.split.sizes = (2.0, 98.0)
        assert (filtered_editor.mode, filtered_editor.split) == ("dashboard", False)
        assert filtered_editor._split_view.preferences.sizes == DEFAULT_SIZES

    async def test_resizing_is_remembered(self, filtered_editor):
        filtered_editor.param.update(mode="dashboard", split=True)
        split_view = filtered_editor._split_view
        split_view.split.sizes = (70.0, 30.0)
        assert split_view.preferences.sizes == (70.0, 30.0)
        assert split_view.split.expanded_sizes == (70.0, 30.0)
        assert json.loads(split_view.storage.value) == {
            "split": True,
            "edit_views": {},
            "sizes": [70.0, 30.0],
            "code_dock": "sidecar",
            "bottom_height": 400,
            "spec_view": "form",
            "spec_text": "yaml",
            "sidecar_width": 360,
            "palette_open": True,
            "ask_width": 480,
            "assistant_width": 360,
        }
        filtered_editor.split = False
        assert json.loads(split_view.storage.value)["split"] is False
        filtered_editor.split = True
        assert split_view.split.sizes == (70.0, 30.0)


class TestSplitAcrossSurfaces:
    async def test_split_on_report_shows_canvas_beside_report(self, filtered_editor):
        map_id = filtered_editor.add_component(MAP)
        filtered_editor.surface = "report"
        assert not filtered_editor._dashboard_bar.split_button.disabled
        filtered_editor.split = True
        assert filtered_editor._is_split
        assert filtered_editor._ask_row[1] is filtered_editor._editor_row
        split = filtered_editor._workspace_area[0]
        assert isinstance(split, HSplit)
        left, right = split.objects
        assert list(left) == [filtered_editor._flow, filtered_editor._split_view.events]
        assert list(right) == [filtered_editor.report_view.__panel__()]
        assert filtered_editor.report_view.shown
        assert filtered_editor._side_panel.visible
        assert filtered_editor._inspector.visible
        assert filtered_editor._status_bar.visible
        assert filtered_editor._split_view.events.active
        assert map_id in filtered_editor._node_cards()

    async def test_switching_between_layout_and_report_keeps_split(self, filtered_editor):
        filtered_editor.add_component(MAP)
        filtered_editor.param.update(mode="dashboard", split=True)
        assert filtered_editor._tile_grid in list(filtered_editor._split_view.right)
        filtered_editor.surface = "report"
        assert filtered_editor.split and filtered_editor._is_split
        assert list(filtered_editor._split_view.right) == [filtered_editor.report_view.__panel__()]
        assert filtered_editor.report_view.shown
        filtered_editor.surface = "workspace"
        assert filtered_editor.split and filtered_editor._is_split
        assert filtered_editor._tile_grid in list(filtered_editor._split_view.right)
        assert not filtered_editor.report_view.shown

    async def test_collapsing_panes_on_report_falls_back_cleanly(self, filtered_editor):
        filtered_editor.add_component(MAP)
        filtered_editor.param.update(surface="report", split=True)
        # Collapse canvas -> full-width Report
        filtered_editor._split_view.split.sizes = (2.0, 98.0)
        assert (filtered_editor.surface, filtered_editor.split) == ("report", False)
        assert filtered_editor._ask_row[1] is filtered_editor.report_view.__panel__()
        assert filtered_editor.report_view.__panel__() not in list(
            filtered_editor._split_view.right
        )

        # Reopen split, collapse report -> full-width Dataflow
        filtered_editor.split = True
        assert list(filtered_editor._split_view.right) == [filtered_editor.report_view.__panel__()]
        filtered_editor._split_view.split.param.update(collapsed=1, sizes=(100.0, 0.0))
        assert (filtered_editor.surface, filtered_editor.mode, filtered_editor.split) == (
            "workspace",
            "wiring",
            False,
        )
        assert filtered_editor._workspace_area[0] is filtered_editor._flow

    async def test_view_mode_and_phone_exit_report_split(self, filtered_editor):
        filtered_editor.add_component(MAP)
        filtered_editor.param.update(surface="report", split=True)
        filtered_editor.editable = False
        assert not filtered_editor._is_split
        assert filtered_editor._ask_row[1] is filtered_editor.report_view.__panel__()
        filtered_editor.editable = True
        assert filtered_editor._is_split
        assert list(filtered_editor._split_view.right) == [filtered_editor.report_view.__panel__()]
        filtered_editor._on_phone_changed(True)
        assert not filtered_editor._is_split
        assert filtered_editor._ask_row[1] is filtered_editor.report_view.__panel__()
        filtered_editor._on_phone_changed(False)
        assert filtered_editor._is_split
        assert list(filtered_editor._split_view.right) == [filtered_editor.report_view.__panel__()]

    async def test_split_on_explore_shows_canvas_beside_feed(self, filtered_editor):
        filtered_editor.surface = "explore"
        assert not filtered_editor._dashboard_bar.split_button.disabled
        filtered_editor.split = True
        assert filtered_editor._is_split
        assert filtered_editor._ask_row[1] is filtered_editor._editor_row
        assert list(filtered_editor._split_view.right) == [
            filtered_editor.explore_feed.__panel__()
        ]
        assert filtered_editor.explore_feed.shown
        filtered_editor._split_view.split.sizes = (2.0, 98.0)
        assert (filtered_editor.surface, filtered_editor.split) == ("explore", False)
        assert filtered_editor._ask_row[1] is filtered_editor.explore_feed.__panel__()

    async def test_report_canvas_selection_linking(self, filtered_editor, monkeypatch):
        map_id = filtered_editor.add_component(MAP, position=(2000, 1500))
        chart_id = filtered_editor.add_component(CHART, position=(0, 0))
        filtered_editor.set_report(
            {
                "title": "Summary",
                "blocks": [{"node": map_id}, {"node": chart_id}],
            },
            label="Author report",
        )
        filtered_editor.param.update(surface="report", split=True)
        report_view = filtered_editor.report_view
        report_view.sync()

        # Canvas selection highlights the report block and requests scroll.
        select_on_canvas(filtered_editor._flow, node_id=chart_id)
        items = {item.ident: item for item in report_view._edit_items if item.kind == "node"}
        assert "fd-report-selected" in items[chart_id].layout.css_classes
        assert "fd-report-selected" not in items[map_id].layout.css_classes
        assert report_view._selection.scroll_target["key"] == report_view._node_key(chart_id)

        # Clicking a report block selects its node on the canvas and pans when off-screen.
        fits = []
        monkeypatch.setattr(filtered_editor._flow, "fit_view", lambda *a, **k: fits.append((a, k)))
        filtered_editor._split_view.events.pane_size = [500, 600]
        filtered_editor._flow.viewport = {"x": 0, "y": 0, "zoom": 1}
        report_view._selection._handle_msg(
            {"type": "select", "key": report_view._node_key(map_id)}
        )
        assert filtered_editor._flow.selection == {"nodes": [map_id], "edges": []}
        assert fits == [((map_id,), {"min_zoom": 1, "max_zoom": 1, "duration": 300})]
        assert "fd-report-selected" in items[map_id].layout.css_classes
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

        # Block menu "Select on canvas" stays in split report when split is active.
        report_view._select_on_canvas(chart_id)
        assert filtered_editor.surface == "report" and filtered_editor._is_split
        assert filtered_editor._flow.selection == {"nodes": [chart_id], "edges": []}

        # Without split, "Select on canvas" switches to Dataflow as before.
        filtered_editor.split = False
        report_view._select_on_canvas(map_id)
        assert (filtered_editor.surface, filtered_editor.mode) == ("workspace", "wiring")

    async def test_report_selection_inactive_outside_split(self, filtered_editor):
        map_id = filtered_editor.add_component(MAP)
        chart_id = filtered_editor.add_component(CHART)
        filtered_editor.set_report(
            {"title": "Summary", "blocks": [{"node": map_id}, {"node": chart_id}]},
            label="Author report",
        )
        filtered_editor.param.update(surface="report", split=False)
        report_view = filtered_editor.report_view
        report_view.sync()
        items = {item.ident: item for item in report_view._edit_items if item.kind == "node"}

        assert not report_view._selection.active
        # Clicking a block in full-width Report edit mode does not select or highlight.
        report_view._selection._handle_msg(
            {"type": "select", "key": report_view._node_key(map_id)}
        )
        assert (filtered_editor._flow.selection or {}).get("nodes", []) == []
        assert "fd-report-selected" not in items[map_id].layout.css_classes

        # Selecting on canvas while not split does not highlight report blocks.
        select_on_canvas(filtered_editor._flow, node_id=chart_id)
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

        # Opening split activates selection linking and highlights the selected node.
        filtered_editor.split = True
        assert report_view._selection.active
        assert "fd-report-selected" in items[chart_id].layout.css_classes

        # Closing split clears the outline and deactivates click-to-select.
        filtered_editor.split = False
        assert not report_view._selection.active
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

        # Entering phone layout while split also clears selection linking.
        filtered_editor.split = True
        assert "fd-report-selected" in items[chart_id].layout.css_classes
        filtered_editor._on_phone_changed(True)
        assert not report_view._selection.active
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

    async def test_derived_report_canvas_selection_linking(self, filtered_editor):
        map_id = filtered_editor.add_component(MAP)
        chart_id = filtered_editor.add_component(CHART)
        filtered_editor.param.update(surface="report", split=True)
        report_view = filtered_editor.report_view
        report_view.sync()
        assert filtered_editor.report is None
        assert report_view._authoring
        assert map_id in report_view._node_wrappers
        assert chart_id in report_view._node_wrappers
        items = {item.ident: item for item in report_view._edit_items if item.kind == "node"}
        assert set(items) == {map_id, chart_id}

        select_on_canvas(filtered_editor._flow, node_id=chart_id)
        assert "fd-report-selected" in items[chart_id].layout.css_classes
        assert "fd-report-selected" not in items[map_id].layout.css_classes

        report_view._selection._handle_msg(
            {"type": "select", "key": report_view._node_key(map_id)}
        )
        assert filtered_editor._flow.selection == {"nodes": [map_id], "edges": []}
        assert filtered_editor.report is None
        assert "fd-report-selected" in items[map_id].layout.css_classes
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

        filtered_editor.split = False
        assert "fd-report-selected" not in items[map_id].layout.css_classes

    async def test_report_edit_chips_show_titles_not_raw_ids(self, filtered_editor):
        from panel_flowdash.asset_store import DashboardGroup

        map_id = filtered_editor.add_component(MAP)
        chart_id = filtered_editor.add_component(CHART, {"label": "Sales trend"})
        filtered_editor._groups["grp_raw_id"] = DashboardGroup(
            id="grp_raw_id", label="Executive overview", nodes=[map_id]
        )
        filtered_editor.set_report(
            {
                "title": "Summary",
                "blocks": [
                    {"node": map_id},
                    {"node": chart_id},
                    {"group": "grp_raw_id"},
                ],
            },
            label="Author report",
        )
        filtered_editor.param.update(surface="report", split=True)
        report_view = filtered_editor.report_view
        report_view.sync()

        by_ident = {(item.kind, item.ident): item for item in report_view._edit_items}
        map_chip = by_ident[("node", map_id)].extras["name"].object
        chart_chip = by_ident[("node", chart_id)].extras["name"].object
        group_chip = by_ident[("group", "grp_raw_id")].extras["name"].object

        assert ">Map<" in map_chip and map_id not in map_chip
        assert ">Sales trend<" in chart_chip and chart_id not in chart_chip
        assert ">Executive overview<" in group_chip and "grp_raw_id" not in group_chip

    async def test_report_node_keys_pruned_when_nodes_removed(self, filtered_editor):
        map_id = filtered_editor.add_component(MAP)
        chart_id = filtered_editor.add_component(CHART)
        filtered_editor.set_report(
            {"title": "Summary", "blocks": [{"node": map_id}, {"node": chart_id}]},
            label="Author report",
        )
        filtered_editor.param.update(surface="report", split=True)
        report_view = filtered_editor.report_view
        report_view.sync()
        removed_key = report_view._node_key(chart_id)
        assert chart_id in report_view._node_keys

        filtered_editor.remove_component(chart_id)
        filtered_editor.set_report(
            {"title": "Summary", "blocks": [{"node": map_id}]},
            label="Drop chart block",
        )
        report_view.sync()
        assert map_id in report_view._node_keys
        assert chart_id not in report_view._node_keys
        assert removed_key not in report_view._key_nodes

    async def test_report_split_reserves_min_width_and_folds_palette_when_tight(
        self, filtered_editor
    ):
        assert sizes_for_min_right((55.0, 45.0), None, REPORT_MIN_WIDTH) == (55.0, 45.0)
        assert sizes_for_min_right((55.0, 45.0), 1400, REPORT_MIN_WIDTH) == (55.0, 45.0)
        left, right = sizes_for_min_right((55.0, 45.0), 1036, REPORT_MIN_WIDTH)
        assert right > 52.0 and left + right == pytest.approx(100.0)

        map_id = filtered_editor.add_component(MAP)
        filtered_editor._split_view.storage.window_width = 1440
        filtered_editor.param.update(surface="report", split=True)
        # At 1440 px, inspector starts folded and palette stays open.
        assert filtered_editor._inspector.collapsed
        assert filtered_editor._palette_drawer.open

        # Selecting a node opens the inspector and auto-folds the palette without changing saved prefs.
        select_on_canvas(filtered_editor._flow, node_id=map_id)
        assert not filtered_editor._inspector.collapsed
        assert not filtered_editor._palette_drawer.open
        assert filtered_editor._split_view.preferences.palette_open is True
        # Report pane gets at least REPORT_MIN_WIDTH without overwriting stored sizes.
        avail = 1440 - filtered_editor._side_panel.width - filtered_editor._inspector.width - 8
        assert avail * (filtered_editor._split_view.split.sizes[1] / 100.0) >= REPORT_MIN_WIDTH - 1
        assert filtered_editor._split_view.preferences.sizes == DEFAULT_SIZES

        # Switching to Layout while split restores the auto-folded palette and default sizes.
        filtered_editor.param.update(surface="workspace", mode="dashboard")
        assert filtered_editor._is_split
        assert filtered_editor._palette_drawer.open
        assert filtered_editor._split_view.split.sizes == DEFAULT_SIZES


class TestStoredPreference:
    async def test_stored_split_opens_the_split_tab(self, filtered_editor):
        stored = json.dumps({"split": True, "sizes": [65, 35]})
        filtered_editor._split_view.storage._handle_msg({"type": "load", "value": stored})
        assert (filtered_editor.mode, filtered_editor.split) == ("dashboard", True)
        assert filtered_editor._split_view.split.sizes == (65.0, 35.0)

    async def test_nothing_stored_keeps_the_tab(self, filtered_editor):
        filtered_editor.mode = "dashboard"
        filtered_editor._split_view.storage._handle_msg({"type": "load", "value": None})
        assert (filtered_editor.mode, filtered_editor.split) == ("dashboard", False)
        assert filtered_editor._split_view.storage.value is None


class TestCommandPalette:
    async def test_split_shortcut_is_listed(self):
        assert {
            "group": "Editing",
            "label": "Dataflow and Layout side by side",
            "keys": ["S"],
        } in (SHORTCUTS)

    async def test_action_toggles_the_split(self, app):
        _open(app, edit=True)
        controller = app._command_palette
        item = next(i for i in controller.items() if i["id"] == "action:split")
        assert (item["label"], item["shortcut"]) == ("Split view", ["S"])
        controller.run("shortcut:split")
        assert (app._editor.mode, app._editor.split) == ("dashboard", True)
        item = next(i for i in controller.items() if i["id"] == "action:split")
        assert item["label"] == "Close split view"
        controller.run("action:split")
        assert (app._editor.mode, app._editor.split) == ("dashboard", False)

    async def test_shortcut_does_nothing_in_view_mode(self, app):
        _open(app)
        app._command_palette.run("shortcut:split")
        assert (app._editor.mode, app._editor.split) == ("wiring", False)

    async def test_show_in_editor_keeps_the_split(self, app):
        _open(app)
        app._editor.param.update(mode="dashboard", split=True)
        app._show_in_editor("anything")
        assert (app._editor.mode, app._editor.split) == ("dashboard", True)
        assert app._editor.editable

    async def test_show_in_editor_on_phone_switches_to_wiring_even_with_split(self, app):
        _open(app)
        app._editor.param.update(mode="dashboard", split=True)
        app._editor._on_phone_changed(True)
        app._show_in_editor("anything")
        assert app._editor.mode == "wiring"
        assert app._editor.editable
