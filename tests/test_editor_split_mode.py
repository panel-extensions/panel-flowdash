"""Tests for the Split tab: the canvas and the tile grid side by side, and what it remembers."""

import json

import pytest
from panel_splitjs import HSplit

from panel_flowdash.editor import FlowDash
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
from tests.test_ui_command_palette import (
    _open,
    app,  # noqa: F401
)
from tests.test_ui_layout_tab import CHART, FILTER, MAP, ChartView, MapView, StateFilter


@pytest.fixture
def editor():
    return FlowDash({MAP: MapView, CHART: ChartView, FILTER: StateFilter}, notifications=False)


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
    async def test_shows_canvas_and_grid_in_a_splitter(self, editor):
        editor.param.update(mode="dashboard", split=True)
        split = editor._workspace_area[0]
        assert isinstance(split, HSplit)
        left, right = split.objects
        assert list(left) == [editor._flow, editor._split_view.events]
        assert editor._tile_grid in list(right)
        assert editor._side_panel.visible
        assert editor._inspector.visible
        assert editor._layout_panel.visible
        assert editor._split_view.events.active

    async def test_offered_by_a_separate_split_button(self, editor):
        bar = editor._dashboard_bar
        assert list(bar.mode_tabs.options.values()) == ["wiring", "dashboard"]
        # Disabled while looking at Dataflow itself.
        assert bar.split_button.disabled
        bar.mode_tabs.value = "dashboard"
        assert not bar.split_button.disabled
        bar.split_button.value = True
        assert editor.split and editor._is_split
        bar.split_button.value = False
        assert not editor.split and not editor._is_split
        # Not offered in view mode.
        editor.editable = False
        assert bar.split_button not in bar._view_actions()

    async def test_split_button_not_pressed_while_disabled_on_dataflow(self, editor):
        bar = editor._dashboard_bar
        editor.param.update(mode="dashboard", split=True)
        assert not bar.split_button.disabled and bar.split_button.value
        editor.mode = "wiring"
        assert bar.split_button.disabled
        assert not bar.split_button.value
        assert editor.split
        editor.mode = "dashboard"
        assert not bar.split_button.disabled and bar.split_button.value

    async def test_view_mode_shows_only_the_grid(self, editor):
        editor.param.update(mode="dashboard", split=True)
        editor.editable = False
        assert editor._workspace_area[1] is editor._tile_grid
        assert not editor._side_panel.visible
        assert not editor._split_view.events.active

    async def test_added_and_removed_components_reach_the_grid(self, editor):
        editor.param.update(mode="dashboard", split=True)
        map_id = editor.add_component(MAP)
        assert editor._grid_ids == [map_id]
        chart_id = editor.add_component(CHART)
        assert editor._grid_ids == [map_id, chart_id]
        editor.remove_component(map_id)
        assert editor._grid_ids == [chart_id]
        assert len(editor._tile_grid.objects) == 1

    async def test_tile_layout_survives_leaving_the_split(self, editor):
        editor.param.update(mode="dashboard", split=True)
        map_id = editor.add_component(MAP)
        editor.add_component(CHART)
        editor._tile_grid.layout = [
            {"index": i, "width": 50.0, "height": 300, "visible": True} for i in range(2)
        ]
        editor.mode = "wiring"
        assert {e["instance_id"]: e["width"] for e in editor.layout}[map_id] == 50.0
        editor.param.update(mode="dashboard", split=True)
        assert editor._tile_grid.layout[0]["width"] == 50.0

    async def test_canvas_selection_selects_its_tile(self, editor):
        editor.param.update(mode="dashboard", split=True)
        map_id, chart_id = editor.add_component(MAP), editor.add_component(CHART)
        select_on_canvas(editor._flow, node_id=chart_id)
        assert _selected_tile(editor) == chart_id
        select_on_canvas(editor._flow, node_id=map_id)
        assert _selected_tile(editor) == map_id
        select_on_canvas(editor._flow)
        assert _selected_tile(editor) is None

    async def test_clicked_tile_selects_its_component(self, editor):
        editor.param.update(mode="dashboard", split=True)
        editor.add_component(MAP)
        chart_id = editor.add_component(CHART)
        _click_tile(editor, chart_id)
        assert editor._flow.selection == {"nodes": [chart_id], "edges": []}
        assert editor._inspector._shown == ("node", chart_id)
        assert _selected_tile(editor) == chart_id

    async def test_canvas_fits_its_view_when_shown_and_resized(self, editor, monkeypatch):
        fits = []
        monkeypatch.setattr(editor._flow, "fit_view", lambda *a, **k: fits.append((a, k)))
        editor.param.update(mode="dashboard", split=True)
        editor._split_view.events._handle_msg({"type": "resize"})
        fit = ((), {"max_zoom": 1})
        assert fits == [fit]
        editor._split_view.split.sizes = (40.0, 60.0)
        assert fits == [fit, fit]


class TestFittingAfterAnAgentRequest:
    @pytest.fixture
    def fits(self, editor, monkeypatch):
        fits = []
        monkeypatch.setattr(editor._flow, "fit_view", lambda *a, **k: fits.append((a, k)))
        return fits

    async def test_a_request_that_adds_nodes_fits_the_canvas_never_past_100_percent(
        self, editor, fits
    ):
        editor.mode = "wiring"
        editor.add_component(MAP, position=(0, 0))
        editor.add_component(CHART, position=(400, 0))
        editor.end_agent_turns()
        assert fits == [((), {"max_zoom": 1})]

    async def test_a_request_that_leaves_the_nodes_be_keeps_the_viewport(self, editor, fits):
        editor.mode = "wiring"
        map_id = editor.add_component(MAP, position=(0, 0))
        editor.end_agent_turns()
        fits.clear()
        editor.set_default(map_id, {})
        editor.end_agent_turns()
        assert fits == []

    async def test_nodes_added_by_hand_before_the_request_keep_the_viewport(self, editor, fits):
        editor.mode = "wiring"
        editor.add_component(MAP, position=(0, 0))
        editor.end_agent_turns()
        fits.clear()
        chart_id = editor.add_component(CHART, position=(400, 0))
        editor.end_turn()
        editor.set_default(chart_id, {})
        editor.end_agent_turns()
        assert fits == []

    async def test_with_the_grid_on_screen_the_fit_waits_for_the_canvas(self, editor, fits):
        editor.mode = "dashboard"
        editor.add_component(MAP, position=(0, 0))
        editor.end_agent_turns()
        assert fits == []
        editor.mode = "wiring"
        assert fits == [((), {"max_zoom": 1})]


class TestRevealingTheNodeOfAClickedTile:
    @pytest.fixture
    def fits(self, editor, monkeypatch):
        fits = []
        monkeypatch.setattr(editor._flow, "fit_view", lambda *a, **k: fits.append((a, k)))
        return fits

    def _click(self, editor, instance_id):
        _click_tile(editor, instance_id)

    async def test_off_screen_node_is_panned_to_at_the_same_zoom(self, editor, fits):
        editor.param.update(mode="dashboard", split=True)
        map_id = editor.add_component(MAP, position=(2000, 1500))
        editor._split_view.events.pane_size = [500, 600]
        editor._flow.viewport = {"x": 0, "y": 0, "zoom": 0.5}
        self._click(editor, map_id)
        assert fits == [((map_id,), {"min_zoom": 0.5, "max_zoom": 0.5, "duration": 300})]

    async def test_node_in_view_stays_put(self, editor, fits):
        editor.param.update(mode="dashboard", split=True)
        map_id = editor.add_component(MAP, position=(100, 100))
        editor._split_view.events.pane_size = [500, 600]
        editor._flow.viewport = {"x": 0, "y": 0, "zoom": 1}
        self._click(editor, map_id)
        assert fits == []
        assert editor._flow.selection["nodes"] == [map_id]

    async def test_panned_viewport_puts_a_near_node_off_screen(self, editor, fits):
        editor.param.update(mode="dashboard", split=True)
        map_id = editor.add_component(MAP, position=(100, 100))
        editor._split_view.events.pane_size = [500, 600]
        editor._flow.viewport = {"x": -900, "y": 0, "zoom": 1}
        self._click(editor, map_id)
        assert [a for a, _ in fits] == [(map_id,)]

    async def test_unknown_pane_size_leaves_the_viewport(self, editor, fits):
        editor.param.update(mode="dashboard", split=True)
        map_id = editor.add_component(MAP, position=(5000, 5000))
        self._click(editor, map_id)
        assert fits == []


class TestSidecarInNarrowWindows:
    @pytest.mark.parametrize("width", [44, 1440])
    async def test_resizing_the_sidecar_overrides_the_split_budget(self, editor, width):
        editor._split_view.storage.window_width = 1700
        editor.param.update(mode="dashboard", split=True)
        inspector = editor._inspector
        inspector.handle.size = width
        assert inspector.current_width == width
        restored = SplitPreferences()
        restored.load(editor._split_view.preferences.to_json())
        assert restored.sidecar_width == width

    async def test_folded_where_the_split_has_no_room(self, editor):
        map_id = editor.add_component(MAP)
        editor._split_view.storage.window_width = 1280
        editor.param.update(mode="dashboard", split=True)
        assert editor._inspector.collapsed
        # A selection opens it, as the person wants to see it.
        select_on_canvas(editor._flow, node_id=map_id)
        assert not editor._inspector.collapsed
        select_on_canvas(editor._flow)
        assert not editor._inspector.collapsed

    async def test_a_selection_marks_the_strip_the_person_folded(self, editor):
        map_id = editor.add_component(MAP)
        editor._split_view.storage.window_width = 1920
        editor._inspector.collapse_button.clicks += 1
        select_on_canvas(editor._flow, node_id=map_id)
        assert editor._inspector.collapsed
        assert "fd-sidecar-badge" in editor._inspector.expand_button.css_classes
        select_on_canvas(editor._flow)
        assert "fd-sidecar-badge" not in editor._inspector.expand_button.css_classes

    async def test_opened_again_when_leaving_the_split(self, editor):
        editor._split_view.storage.window_width = 1280
        editor.param.update(mode="dashboard", split=True)
        assert editor._inspector.collapsed
        editor.mode = "wiring"
        assert not editor._inspector.collapsed

    async def test_opened_by_the_person_it_stays_open(self, editor):
        editor._split_view.storage.window_width = 1280
        editor.param.update(mode="dashboard", split=True)
        editor._inspector.expand_button.clicks += 1
        assert not editor._inspector.collapsed
        editor.mode = "wiring"
        editor.param.update(mode="dashboard", split=True)
        assert not editor._inspector.collapsed
        # Until the window is resized, when the budget decides again.
        editor._split_view.storage.window_width = 1300
        assert editor._inspector.collapsed

    async def test_left_as_the_user_set_it(self, editor):
        editor._split_view.storage.window_width = 1280
        editor.param.update(mode="dashboard", split=True)
        editor._inspector.collapsed = False
        editor._inspector.collapsed = True
        editor.mode = "wiring"
        assert editor._inspector.collapsed
        editor.mode = "dashboard"
        assert editor._inspector.collapsed

    async def test_open_in_wide_windows(self, editor):
        editor._split_view.storage.window_width = 1920
        editor.param.update(mode="dashboard", split=True)
        assert not editor._inspector.collapsed

    async def test_folded_where_the_canvas_would_get_too_little(self, editor):
        editor._split_view.storage.window_width = 1024
        assert not editor._inspector.collapsed
        editor._split_view.storage.window_width = 800
        assert editor._inspector.collapsed
        # Without the palette the grid has room.
        editor.mode = "dashboard"
        assert not editor._inspector.collapsed


class TestToggleAndCollapse:
    async def test_toggle_opens_and_closes_split(self, editor):
        editor.mode = "dashboard"
        editor.toggle_split()
        assert (editor.mode, editor.split) == ("dashboard", True)
        editor.toggle_split()
        assert (editor.mode, editor.split) == ("dashboard", False)

    async def test_toggle_from_dataflow_opens_layout_beside_canvas(self, editor):
        assert (editor.mode, editor.split) == ("wiring", False)
        editor.toggle_split()
        assert (editor.mode, editor.split) == ("dashboard", True)
        editor.toggle_split()
        assert (editor.mode, editor.split) == ("dashboard", False)

    async def test_collapsing_the_grid_falls_back_to_dataflow(self, editor):
        editor.param.update(mode="dashboard", split=True)
        split = editor._split_view.split
        split.param.update(collapsed=1, sizes=(100.0, 0.0))
        assert (editor.mode, editor.split) == ("wiring", False)
        assert split.collapsed is None
        assert split.sizes == DEFAULT_SIZES

    async def test_collapsing_the_canvas_falls_back_to_layout(self, editor):
        editor.param.update(mode="dashboard", split=True)
        editor._split_view.split.sizes = (2.0, 98.0)
        assert (editor.mode, editor.split) == ("dashboard", False)
        assert editor._split_view.preferences.sizes == DEFAULT_SIZES

    async def test_resizing_is_remembered(self, editor):
        editor.param.update(mode="dashboard", split=True)
        split_view = editor._split_view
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
        editor.split = False
        assert json.loads(split_view.storage.value)["split"] is False
        editor.split = True
        assert split_view.split.sizes == (70.0, 30.0)


class TestSplitAcrossSurfaces:
    async def test_split_on_report_shows_canvas_beside_report(self, editor):
        map_id = editor.add_component(MAP)
        editor.surface = "report"
        assert not editor._dashboard_bar.split_button.disabled
        editor.split = True
        assert editor._is_split
        assert editor._ask_row[1] is editor._editor_row
        split = editor._workspace_area[0]
        assert isinstance(split, HSplit)
        left, right = split.objects
        assert list(left) == [editor._flow, editor._split_view.events]
        assert list(right) == [editor.report_view.__panel__()]
        assert editor.report_view.shown
        assert editor._side_panel.visible
        assert editor._inspector.visible
        assert editor._status_bar.visible
        assert editor._split_view.events.active
        assert map_id in editor._node_cards()

    async def test_switching_between_layout_and_report_keeps_split(self, editor):
        editor.add_component(MAP)
        editor.param.update(mode="dashboard", split=True)
        assert editor._tile_grid in list(editor._split_view.right)
        editor.surface = "report"
        assert editor.split and editor._is_split
        assert list(editor._split_view.right) == [editor.report_view.__panel__()]
        assert editor.report_view.shown
        editor.surface = "workspace"
        assert editor.split and editor._is_split
        assert editor._tile_grid in list(editor._split_view.right)
        assert not editor.report_view.shown

    async def test_collapsing_panes_on_report_falls_back_cleanly(self, editor):
        editor.add_component(MAP)
        editor.param.update(surface="report", split=True)
        # Collapse canvas -> full-width Report
        editor._split_view.split.sizes = (2.0, 98.0)
        assert (editor.surface, editor.split) == ("report", False)
        assert editor._ask_row[1] is editor.report_view.__panel__()
        assert editor.report_view.__panel__() not in list(editor._split_view.right)

        # Reopen split, collapse report -> full-width Dataflow
        editor.split = True
        assert list(editor._split_view.right) == [editor.report_view.__panel__()]
        editor._split_view.split.param.update(collapsed=1, sizes=(100.0, 0.0))
        assert (editor.surface, editor.mode, editor.split) == ("workspace", "wiring", False)
        assert editor._workspace_area[0] is editor._flow

    async def test_view_mode_and_phone_exit_report_split(self, editor):
        editor.add_component(MAP)
        editor.param.update(surface="report", split=True)
        editor.editable = False
        assert not editor._is_split
        assert editor._ask_row[1] is editor.report_view.__panel__()
        editor.editable = True
        assert editor._is_split
        assert list(editor._split_view.right) == [editor.report_view.__panel__()]
        editor._on_phone_changed(True)
        assert not editor._is_split
        assert editor._ask_row[1] is editor.report_view.__panel__()
        editor._on_phone_changed(False)
        assert editor._is_split
        assert list(editor._split_view.right) == [editor.report_view.__panel__()]

    async def test_split_on_explore_shows_canvas_beside_feed(self, editor):
        editor.surface = "explore"
        assert not editor._dashboard_bar.split_button.disabled
        editor.split = True
        assert editor._is_split
        assert editor._ask_row[1] is editor._editor_row
        assert list(editor._split_view.right) == [editor.explore_feed.__panel__()]
        assert editor.explore_feed.shown
        editor._split_view.split.sizes = (2.0, 98.0)
        assert (editor.surface, editor.split) == ("explore", False)
        assert editor._ask_row[1] is editor.explore_feed.__panel__()

    async def test_report_canvas_selection_linking(self, editor, monkeypatch):
        map_id = editor.add_component(MAP, position=(2000, 1500))
        chart_id = editor.add_component(CHART, position=(0, 0))
        editor.set_report(
            {
                "title": "Summary",
                "blocks": [{"node": map_id}, {"node": chart_id}],
            },
            label="Author report",
        )
        editor.param.update(surface="report", split=True)
        report_view = editor.report_view
        report_view.sync()

        # Canvas selection highlights the report block and requests scroll.
        select_on_canvas(editor._flow, node_id=chart_id)
        items = {item.ident: item for item in report_view._edit_items if item.kind == "node"}
        assert "fd-report-selected" in items[chart_id].layout.css_classes
        assert "fd-report-selected" not in items[map_id].layout.css_classes
        assert report_view._selection.scroll_target["key"] == report_view._node_key(chart_id)

        # Clicking a report block selects its node on the canvas and pans when off-screen.
        fits = []
        monkeypatch.setattr(editor._flow, "fit_view", lambda *a, **k: fits.append((a, k)))
        editor._split_view.events.pane_size = [500, 600]
        editor._flow.viewport = {"x": 0, "y": 0, "zoom": 1}
        report_view._selection._handle_msg(
            {"type": "select", "key": report_view._node_key(map_id)}
        )
        assert editor._flow.selection == {"nodes": [map_id], "edges": []}
        assert fits == [((map_id,), {"min_zoom": 1, "max_zoom": 1, "duration": 300})]
        assert "fd-report-selected" in items[map_id].layout.css_classes
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

        # Block menu "Select on canvas" stays in split report when split is active.
        report_view._select_on_canvas(chart_id)
        assert editor.surface == "report" and editor._is_split
        assert editor._flow.selection == {"nodes": [chart_id], "edges": []}

        # Without split, "Select on canvas" switches to Dataflow as before.
        editor.split = False
        report_view._select_on_canvas(map_id)
        assert (editor.surface, editor.mode) == ("workspace", "wiring")

    async def test_report_selection_inactive_outside_split(self, editor):
        map_id = editor.add_component(MAP)
        chart_id = editor.add_component(CHART)
        editor.set_report(
            {"title": "Summary", "blocks": [{"node": map_id}, {"node": chart_id}]},
            label="Author report",
        )
        editor.param.update(surface="report", split=False)
        report_view = editor.report_view
        report_view.sync()
        items = {item.ident: item for item in report_view._edit_items if item.kind == "node"}

        assert not report_view._selection.active
        # Clicking a block in full-width Report edit mode does not select or highlight.
        report_view._selection._handle_msg(
            {"type": "select", "key": report_view._node_key(map_id)}
        )
        assert (editor._flow.selection or {}).get("nodes", []) == []
        assert "fd-report-selected" not in items[map_id].layout.css_classes

        # Selecting on canvas while not split does not highlight report blocks.
        select_on_canvas(editor._flow, node_id=chart_id)
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

        # Opening split activates selection linking and highlights the selected node.
        editor.split = True
        assert report_view._selection.active
        assert "fd-report-selected" in items[chart_id].layout.css_classes

        # Closing split clears the outline and deactivates click-to-select.
        editor.split = False
        assert not report_view._selection.active
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

        # Entering phone layout while split also clears selection linking.
        editor.split = True
        assert "fd-report-selected" in items[chart_id].layout.css_classes
        editor._on_phone_changed(True)
        assert not report_view._selection.active
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

    async def test_derived_report_canvas_selection_linking(self, editor):
        map_id = editor.add_component(MAP)
        chart_id = editor.add_component(CHART)
        editor.param.update(surface="report", split=True)
        report_view = editor.report_view
        report_view.sync()
        assert editor.report is None
        assert report_view._authoring
        assert map_id in report_view._node_wrappers
        assert chart_id in report_view._node_wrappers
        items = {item.ident: item for item in report_view._edit_items if item.kind == "node"}
        assert set(items) == {map_id, chart_id}

        select_on_canvas(editor._flow, node_id=chart_id)
        assert "fd-report-selected" in items[chart_id].layout.css_classes
        assert "fd-report-selected" not in items[map_id].layout.css_classes

        report_view._selection._handle_msg(
            {"type": "select", "key": report_view._node_key(map_id)}
        )
        assert editor._flow.selection == {"nodes": [map_id], "edges": []}
        assert editor.report is None
        assert "fd-report-selected" in items[map_id].layout.css_classes
        assert "fd-report-selected" not in items[chart_id].layout.css_classes

        editor.split = False
        assert "fd-report-selected" not in items[map_id].layout.css_classes

    async def test_report_edit_chips_show_titles_not_raw_ids(self, editor):
        from panel_flowdash.asset_store import DashboardGroup

        map_id = editor.add_component(MAP)
        chart_id = editor.add_component(CHART, {"label": "Sales trend"})
        editor._groups["grp_raw_id"] = DashboardGroup(
            id="grp_raw_id", label="Executive overview", nodes=[map_id]
        )
        editor.set_report(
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
        editor.param.update(surface="report", split=True)
        report_view = editor.report_view
        report_view.sync()

        by_ident = {(item.kind, item.ident): item for item in report_view._edit_items}
        map_chip = by_ident[("node", map_id)].extras["name"].object
        chart_chip = by_ident[("node", chart_id)].extras["name"].object
        group_chip = by_ident[("group", "grp_raw_id")].extras["name"].object

        assert ">Map<" in map_chip and map_id not in map_chip
        assert ">Sales trend<" in chart_chip and chart_id not in chart_chip
        assert ">Executive overview<" in group_chip and "grp_raw_id" not in group_chip

    async def test_report_node_keys_pruned_when_nodes_removed(self, editor):
        map_id = editor.add_component(MAP)
        chart_id = editor.add_component(CHART)
        editor.set_report(
            {"title": "Summary", "blocks": [{"node": map_id}, {"node": chart_id}]},
            label="Author report",
        )
        editor.param.update(surface="report", split=True)
        report_view = editor.report_view
        report_view.sync()
        removed_key = report_view._node_key(chart_id)
        assert chart_id in report_view._node_keys

        editor.remove_component(chart_id)
        editor.set_report(
            {"title": "Summary", "blocks": [{"node": map_id}]},
            label="Drop chart block",
        )
        report_view.sync()
        assert map_id in report_view._node_keys
        assert chart_id not in report_view._node_keys
        assert removed_key not in report_view._key_nodes

    async def test_report_split_reserves_min_width_and_folds_palette_when_tight(self, editor):
        assert sizes_for_min_right((55.0, 45.0), None, REPORT_MIN_WIDTH) == (55.0, 45.0)
        assert sizes_for_min_right((55.0, 45.0), 1400, REPORT_MIN_WIDTH) == (55.0, 45.0)
        left, right = sizes_for_min_right((55.0, 45.0), 1036, REPORT_MIN_WIDTH)
        assert right > 52.0 and left + right == pytest.approx(100.0)

        map_id = editor.add_component(MAP)
        editor._split_view.storage.window_width = 1440
        editor.param.update(surface="report", split=True)
        # At 1440 px, inspector starts folded and palette stays open.
        assert editor._inspector.collapsed
        assert editor._palette_drawer.open

        # Selecting a node opens the inspector and auto-folds the palette without changing saved prefs.
        select_on_canvas(editor._flow, node_id=map_id)
        assert not editor._inspector.collapsed
        assert not editor._palette_drawer.open
        assert editor._split_view.preferences.palette_open is True
        # Report pane gets at least REPORT_MIN_WIDTH without overwriting stored sizes.
        avail = 1440 - editor._side_panel.width - editor._inspector.width - 8
        assert avail * (editor._split_view.split.sizes[1] / 100.0) >= REPORT_MIN_WIDTH - 1
        assert editor._split_view.preferences.sizes == DEFAULT_SIZES

        # Switching to Layout while split restores the auto-folded palette and default sizes.
        editor.param.update(surface="workspace", mode="dashboard")
        assert editor._is_split
        assert editor._palette_drawer.open
        assert editor._split_view.split.sizes == DEFAULT_SIZES


class TestStoredPreference:
    async def test_stored_split_opens_the_split_tab(self, editor):
        stored = json.dumps({"split": True, "sizes": [65, 35]})
        editor._split_view.storage._handle_msg({"type": "load", "value": stored})
        assert (editor.mode, editor.split) == ("dashboard", True)
        assert editor._split_view.split.sizes == (65.0, 35.0)

    async def test_nothing_stored_keeps_the_tab(self, editor):
        editor.mode = "dashboard"
        editor._split_view.storage._handle_msg({"type": "load", "value": None})
        assert (editor.mode, editor.split) == ("dashboard", False)
        assert editor._split_view.storage.value is None


class TestCommandPalette:
    async def test_split_shortcut_is_listed(self):
        assert {
            "group": "Editing",
            "label": "Dataflow and Layout side by side",
            "keys": ["S"],
        } in (SHORTCUTS)

    async def test_action_toggles_the_split(self, app):  # noqa: F811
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

    async def test_shortcut_does_nothing_in_view_mode(self, app):  # noqa: F811
        _open(app)
        app._command_palette.run("shortcut:split")
        assert (app._editor.mode, app._editor.split) == ("wiring", False)

    async def test_show_in_editor_keeps_the_split(self, app):  # noqa: F811
        _open(app)
        app._editor.param.update(mode="dashboard", split=True)
        app._show_in_editor("anything")
        assert (app._editor.mode, app._editor.split) == ("dashboard", True)
        assert app._editor.editable

    async def test_show_in_editor_on_phone_switches_to_wiring_even_with_split(self, app):  # noqa: F811
        _open(app)
        app._editor.param.update(mode="dashboard", split=True)
        app._editor._on_phone_changed(True)
        app._show_in_editor("anything")
        assert app._editor.mode == "wiring"
        assert app._editor.editable
