"""Tests for the command palette's items and the actions it and the shortcuts run."""

import dataclasses
from types import SimpleNamespace

import panel as pn
import pytest
from panel.util import edit_readonly

from panel_flowdash.app import ASSET_ROUTE_PREFIX, COMPONENTS_ROUTE, FlowDashApp
from panel_flowdash.asset_store import AssetStore
from panel_flowdash.ui.command_palette import (
    PALETTE_SHORTCUT,
    PLACEHOLDER,
    RAIL_SHORTCUT,
    SHORTCUTS,
    CommandPaletteController,
)
from panel_flowdash.ui.home import HOME_BROWSE_URL
from panel_flowdash.ui.status_bar import select_on_canvas
from tests._helpers.command_palette import _open
from tests._helpers.projects import project_package

SELECTOR = "Analytics/selector"
CHART = "Analytics/chart"


def _ids(controller, group=None):
    # The rail's action, offered only with Page.rail_open, has its own tests in TestRailCommand.
    return [
        i["id"]
        for i in controller.items()
        if (group is None or i["group"] == group) and i["id"] != "action:rail"
    ]


def _item(controller, item_id):
    return next(i for i in controller.items() if i["id"] == item_id)


def _shortcut_labels(controller):
    return [s["label"] for s in controller.palette.shortcuts]


# Refresh is only listed on a dashboard that offers it.
NO_REFRESH = [s for s in SHORTCUTS if s["label"] != "Refresh"]


class TestPlacement:
    async def test_fills_the_shell_search_slot(self, app):
        palette = app._command_palette.palette
        assert isinstance(palette, pn.ui.CommandPalette)
        assert app._shell.search_slot.objects == [palette]
        assert palette.placeholder == PLACEHOLDER == "Search dashboards, components and actions"
        assert [
            {k: v for k, v in s.items() if k != "id"}
            for s in palette.shortcuts
            if s is not RAIL_SHORTCUT
        ] == NO_REFRESH

    async def test_needs_the_shell(self, tmp_path):
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            app = FlowDashApp(
                project_dir=project_dir, package=package, store=store, nav_variant="left"
            )
            assert app._command_palette is None


class TestItems:
    async def test_launcher(self, app):
        app.store.create_asset(app._user_id, "Depot")
        controller = app._command_palette
        assert _ids(controller, "Dashboards") == [
            f"dashboard:{d.asset_id}" for d in app.store.list_accessible(app._identity)
        ]
        depot = controller.items()[0]
        assert (depot["label"], depot["description"]) == ("Depot", "Owned by you")
        components = _ids(controller, "Components")
        assert {f"component:{SELECTOR}", f"component:{CHART}", "component:Widgets/Slider"} <= set(
            components
        )
        assert _ids(controller, "Actions") == ["action:theme", "action:dashboards", "action:home"]
        assert not _ids(controller, "On this dashboard")

    async def test_groups_come_in_order(self, app):
        _open(app, components=[SELECTOR])
        editor = app._editor
        instance_id = editor._tile_items[0]["instance_id"]
        editor._inspect_tiles[instance_id] = SimpleNamespace(shown=True, expand=lambda: None)
        groups = list(dict.fromkeys(i["group"] for i in app._command_palette.items()))
        assert groups == ["Dashboards", "Components", "On this dashboard", "Actions"]

    async def test_view_mode(self, app):
        model = _open(app)
        controller = app._command_palette
        current = _item(controller, f"dashboard:{model.asset_id}")
        assert current["description"] == "Current dashboard"
        assert _ids(controller, "Actions") == [
            "action:edit",
            "action:fullscreen",
            "action:settings",
            "action:create_report",
            "action:theme",
            "action:dashboards",
            "action:home",
        ]
        assert _item(controller, f"component:{SELECTOR}")["hint"] == "View"

    async def test_edit_mode(self, app):
        _open(app, edit=True)
        controller = app._command_palette
        assert _ids(controller, "Actions") == [
            "action:refresh",
            "action:save",
            "action:split",
            "action:previews",
            "action:palette",
            "action:view",
            "action:settings",
            "action:create_report",
            "action:theme",
            "action:dashboards",
            "action:home",
        ]
        component = _item(controller, f"component:{SELECTOR}")
        assert (component["hint"], component["description"]) == ("Add", "Add to this dashboard")
        assert _item(controller, "action:save")["shortcut"] == ["Mod", "S"]

    async def test_arrange_actions_with_components_to_arrange(self, app):
        _open(app, edit=True, components=[SELECTOR, CHART])
        controller = app._command_palette
        actions = _ids(controller, "Actions")
        assert actions[actions.index("action:split") + 1 :][:2] == [
            "action:arrange_canvas",
            "action:arrange_layout",
        ]
        editor = app._editor
        editor._flow.patch_node_props(
            editor._tile_items[1]["instance_id"], {"position": {"x": 0, "y": 0}}
        )
        editor._flow.patch_node_props(
            editor._tile_items[0]["instance_id"], {"position": {"x": 0, "y": 0}}
        )
        controller.run("action:arrange_canvas")
        assert len({(n["position"]["x"], n["position"]["y"]) for n in editor._flow.nodes}) == 2
        assert editor.turns[-1].summary.endswith("Arranged the dataflow.")
        controller.run("action:arrange_layout")
        assert editor.turns[-1].summary.endswith("Arranged the tile layout.")
        assert {e["instance_id"] for e in editor.layout} == {
            item["instance_id"] for item in editor._tile_items
        }

    async def test_save_says_whether_there_are_changes(self, app):
        _open(app, edit=True)
        controller = app._command_palette
        assert _item(controller, "action:save")["description"] == "No unsaved changes"
        app._editor.add_component(SELECTOR)
        assert _item(controller, "action:save")["description"] == "Unsaved changes"

    async def test_read_only_dashboard(self, app):
        _open(app)
        app._dashboard_rights = lambda _dashboard: (False, False)
        app._editor.read_only = True
        assert _ids(app._command_palette, "Actions") == [
            "action:fullscreen",
            "action:create_report",
            "action:theme",
            "action:dashboards",
            "action:home",
        ]

    async def test_unauthorized_components_are_left_out(self, app):
        app._editor.authorize_component = lambda entry: entry.title != "chart"
        components = _ids(app._command_palette, "Components")
        assert f"component:{SELECTOR}" in components
        assert f"component:{CHART}" not in components

    async def test_theme_action_names_the_other_theme(self, app):
        controller = app._command_palette
        app._page.dark_theme = False
        assert _item(controller, "action:theme")["label"] == "Switch to dark theme"
        app._page.dark_theme = True
        assert _item(controller, "action:theme")["label"] == "Switch to light theme"

    async def test_inspect_for_tiles_with_outputs(self, app):
        _open(app, components=[SELECTOR, CHART])
        editor = app._editor
        editor.inspect_outputs = True
        selector = next(i for i in editor._tile_items if i["component_id"] == SELECTOR)
        editor._grid_view(selector, editor._tile_objects[0])
        # Framed tiles also offer Expand; this test is about Inspect only.
        items = [i for i in app._command_palette.items() if i["id"].startswith("inspect:")]
        assert [i["id"] for i in items] == [f"inspect:{selector['instance_id']}"]
        assert items[0]["label"] == "Inspect selector"

    async def test_expand_when_the_tile_offers_it(self, app):
        _open(app, components=[CHART])
        editor = app._editor
        instance_id = editor._tile_items[0]["instance_id"]
        expanded = []
        editor._inspect_tiles[instance_id] = SimpleNamespace(
            shown=True, expand=lambda: expanded.append(1)
        )
        controller = app._command_palette
        assert _ids(controller, "On this dashboard") == [f"expand:{instance_id}"]
        controller.run(f"expand:{instance_id}")
        assert expanded == [1]

    async def test_no_tile_items_for_a_hidden_tile(self, app):
        from panel_flowdash.ui import tile_layout

        _open(app, components=[SELECTOR, CHART])
        editor = app._editor
        editor.inspect_outputs = True
        hidden = next(i for i in editor._tile_items if i["component_id"] == SELECTOR)
        tile_layout.update_tile(editor, hidden["instance_id"], visible=False)
        assert not editor._inspect_tiles[hidden["instance_id"]].shown
        ids = _ids(app._command_palette, "On this dashboard")
        assert ids and not [i for i in ids if i.endswith(hidden["instance_id"])]

    async def test_no_tile_items_in_edit_mode(self, app):
        _open(app, edit=True, components=[SELECTOR])
        editor = app._editor
        editor._inspect_tiles[editor._tile_items[0]["instance_id"]] = SimpleNamespace(
            shown=True, expand=lambda: None
        )
        assert not _ids(app._command_palette, "On this dashboard")

    async def test_a_failing_group_leaves_the_actions(self, app, monkeypatch):
        def fail(*_args, **_kwargs):
            raise RuntimeError("store down")

        monkeypatch.setattr(app.store, "list_accessible", fail)
        assert _ids(app._command_palette) == ["action:theme", "action:dashboards", "action:home"]


class TestRun:
    @pytest.fixture
    def navigations(self, app):
        calls = []
        app._request_navigation = lambda path, search="", **kw: calls.append(f"{path}{search}")
        return calls

    async def test_dashboard_navigates(self, app, navigations):
        _open(app)
        other = app.store.create_asset(app._user_id, "Depot")
        app._command_palette.run(f"dashboard:{other.asset_id}")
        assert navigations == [f"{ASSET_ROUTE_PREFIX}{other.asset_id}"]

    async def test_component_opens_the_library_outside_edit_mode(self, app, navigations):
        _open(app)
        app._command_palette.run(f"component:{SELECTOR}")
        assert navigations == [COMPONENTS_ROUTE]
        assert not app._editor._tile_items

    async def test_component_is_added_in_edit_mode(self, app, navigations):
        _open(app, edit=True)
        app._command_palette.run(f"component:{SELECTOR}")
        assert [i["component_id"] for i in app._editor._tile_items] == [SELECTOR]
        assert app._editor.dirty
        assert not navigations

    @pytest.fixture
    def presets(self, app):
        calls = []

        def hook(context):
            calls.append(context)
            return [
                {
                    "title": f"{name} selector",
                    "tooltip": f"Company {name}",
                    "tags": ["firm"],
                    "config": {"company": name},
                }
                for name in context.get("companies", [])
            ]

        entry = app._editor._component_entries[SELECTOR]
        entry.metadata = dataclasses.replace(entry.metadata, palette_presets=hook)
        app._editor.context = {"companies": ["ACME", "Initech"]}
        return calls

    def _preset_ids(self, app):
        return {
            item["label"]: item["id"]
            for item in app._command_palette.items()
            if item["id"].startswith("preset:")
        }

    async def test_presets_are_offered_only_while_editing(self, app, presets):
        _open(app)
        assert not self._preset_ids(app)
        _open(app, title="Depot", edit=True)
        item = _item(app._command_palette, self._preset_ids(app)["Initech selector"])
        assert item["description"] == "Company Initech"
        assert item["hint"] == "Add"
        assert "firm" in item["keywords"]

    async def test_preset_is_added_with_its_config(self, app, presets, navigations):
        _open(app, edit=True)
        app._command_palette.run(self._preset_ids(app)["ACME selector"])
        (tile,) = app._editor._tile_items
        assert tile["component_id"] == SELECTOR
        assert tile["config"] == {"company": "ACME"}
        app._command_palette.run(f"preset:nope:{SELECTOR}")
        app._command_palette.run("preset:x:nope")
        assert len(app._editor._tile_items) == 1
        assert not navigations

    async def test_a_listed_preset_keeps_its_config_when_presets_change(self, app, presets):
        _open(app, edit=True)
        listed = self._preset_ids(app)["Initech selector"]
        app._editor.context = {"companies": ["Hooli", "Initech", "ACME"]}
        app._command_palette.run(listed)
        assert app._editor._tile_items[0]["config"] == {"company": "Initech"}
        app._editor.context = {"companies": ["Hooli"]}
        app._command_palette.run(listed)
        assert len(app._editor._tile_items) == 1

    async def test_listing_and_adding_ask_the_hook_once_per_context(self, app, presets):
        _open(app, edit=True)
        presets.clear()
        app._editor.context = {"companies": ["ACME"]}
        for _ in range(3):
            app._command_palette.items()
        app._command_palette.run(self._preset_ids(app)["ACME selector"])
        assert len(presets) == 1

    async def test_presets_of_a_placed_singleton_are_not_offered(self, app, presets):
        entry = app._editor._component_entries[SELECTOR]
        entry.metadata = dataclasses.replace(entry.metadata, singleton=True)
        _open(app, edit=True, components=[SELECTOR])
        assert not self._preset_ids(app)

    async def test_unknown_component_is_ignored(self, app, navigations):
        _open(app, edit=True)
        app._command_palette.run("component:nope")
        assert not app._editor._tile_items
        assert not navigations

    async def test_dashboards_action_opens_dashboards_page(self, app, navigations):
        _open(app)
        item = _item(app._command_palette, "action:dashboards")
        assert (item["label"], item["description"], item["icon"]) == (
            "Dashboards",
            "All dashboards",
            "space_dashboard",
        )
        app._command_palette.run("action:dashboards")
        assert navigations == ["/dashboards"]

    async def test_browse_action_opens_home_browse(self, app, navigations):
        _open(app)
        item = _item(app._command_palette, "action:home")
        assert item["label"] == "Browse"
        app._command_palette.run("action:home")
        assert navigations == [HOME_BROWSE_URL]

    async def test_browse_opens_the_launcher_route_with_a_home_dashboard(self, app, navigations):
        _open(app)
        app.home_dashboard = "Plant"
        app._command_palette.run("action:home")
        assert navigations == [HOME_BROWSE_URL]

    async def test_edit_and_back_to_view(self, app):
        _open(app)
        controller = app._command_palette
        controller.run("action:edit")
        assert app._editor.editable
        assert pn.state.location.search == "?edit=true"
        controller.run("action:view")
        assert not app._editor.editable
        assert pn.state.location.search == ""

    async def test_back_to_view_with_changes_asks_first(self, app):
        _open(app, edit=True)
        app._editor.add_component(SELECTOR)
        app._command_palette.run("action:view")
        assert app._unsaved_dialog.open
        assert app._editor.editable

    async def test_save(self, app):
        model = _open(app, edit=True)
        app._editor.add_component(SELECTOR)
        app._command_palette.run("action:save")
        assert not app._editor.dirty
        assert len(app.store._load_any(model.asset_id).items) == 1

    async def test_settings_opens_the_dialog(self, app):
        _open(app)
        app._command_palette.run("action:settings")
        assert app._editor._settings_dialog.open

    async def test_refresh(self, app):
        _open(app)
        app._editor.settings.refresh_enabled = True
        refreshed = []
        app._editor.param.watch(lambda _event: refreshed.append(1), "refresh")
        app._command_palette.run("action:refresh")
        assert refreshed == [1]

    async def test_refresh_follows_the_dashboard_setting_in_view_mode(self, app):
        _open(app)
        controller, editor = app._command_palette, app._editor
        refreshed = []
        editor.param.watch(lambda _event: refreshed.append(1), "refresh")
        assert "action:refresh" not in _ids(controller)
        assert "Refresh" not in _shortcut_labels(controller)
        controller.run("action:refresh")
        controller.run("shortcut:refresh")
        assert refreshed == []
        editor.settings.refresh_enabled = True
        assert _ids(controller, "Actions")[0] == "action:refresh"
        refresh = next(s for s in controller.palette.shortcuts if s["label"] == "Refresh")
        assert (refresh["id"], refresh["keys"]) == ("refresh", ["R"])
        controller.run("shortcut:refresh")
        assert refreshed == [1]

    async def test_refresh_is_always_offered_while_editing(self, app):
        _open(app, edit=True)
        controller = app._command_palette
        assert not app._editor.settings.refresh_enabled
        assert _ids(controller, "Actions")[0] == "action:refresh"
        assert "Refresh" in _shortcut_labels(controller)

    async def test_refresh_description_follows_settings_with_a_dirty_canvas(self, app):
        _open(app, edit=True, components=[SELECTOR])
        controller, editor = app._command_palette, app._editor
        editor.settings.param.update(refresh_enabled=True, refresh_period=300)
        editor.add_component(SELECTOR)
        assert editor.dirty
        assert "auto-refresh every 5 min" in _item(controller, "action:refresh")["description"]
        editor.settings.refresh_enabled = False
        assert "auto-refresh" not in _item(controller, "action:refresh")["description"]
        editor.settings.refresh_enabled = True
        assert "auto-refresh every 5 min" in _item(controller, "action:refresh")["description"]

    async def test_refresh_needs_edit_access_while_editing(self, app):
        """A refused save leaves `editable` on but sets `read_only`."""
        _open(app, edit=True)
        controller, editor = app._command_palette, app._editor
        refreshed = []
        editor.param.watch(lambda _event: refreshed.append(1), "refresh")
        editor.read_only = True
        assert "action:refresh" not in _ids(controller)
        assert "Refresh" not in _shortcut_labels(controller)
        controller.run("shortcut:refresh")
        assert refreshed == []
        editor.settings.refresh_enabled = True
        controller.run("shortcut:refresh")
        assert refreshed == [1]

    async def test_theme(self, app):
        dark = app._page.dark_theme
        app._command_palette.run("action:theme")
        assert app._page.dark_theme is not dark
        app._command_palette.run("action:theme")
        assert app._page.dark_theme is dark

    async def test_inspect_opens_the_inspection(self, app):
        _open(app, components=[SELECTOR])
        editor = app._editor
        editor.inspect_outputs = True
        item = editor._tile_items[0]
        editor._grid_view(item, editor._tile_objects[0])
        app._command_palette.run(f"inspect:{item['instance_id']}")
        assert editor._inspect_dialog.open
        assert editor._inspected_id == item["instance_id"]

    async def test_actions_without_a_dashboard_do_nothing(self, app):
        controller = app._command_palette
        for action in ("refresh", "edit", "save", "settings"):
            controller.run(f"action:{action}")
        assert not app._editor._settings_dialog.open


class TestCanvasViewCommands:
    async def test_offered_while_the_canvas_is_shown(self, app):
        _open(app, components=[SELECTOR])
        controller = app._command_palette
        assert "action:previews" not in _ids(controller)
        app._show_edit_mode()
        assert {"action:previews", "action:collapse_all"} <= set(_ids(controller))
        app._editor.mode = "dashboard"
        assert "action:previews" not in _ids(controller)
        assert "action:collapse_all" not in _ids(controller)
        app._editor.param.update(mode="dashboard", split=True)
        assert "action:collapse_all" in _ids(controller)

    async def test_collapse_all_needs_nodes(self, app):
        _open(app, edit=True)
        controller = app._command_palette
        assert "action:previews" in _ids(controller)
        assert "action:collapse_all" not in _ids(controller)
        app._editor.add_component(SELECTOR)
        assert "action:collapse_all" in _ids(controller)

    async def test_previews_follow_and_drive_the_status_bar(self, app):
        _open(app, edit=True, components=[SELECTOR])
        controller, editor = app._command_palette, app._editor
        toggle = editor._status_bar.preview_toggle
        shown = toggle.value
        item = _item(controller, "action:previews")
        assert item["label"] == ("Hide node previews" if shown else "Show node previews")
        assert item["shortcut"] == ["P"]
        controller.run("action:previews")
        assert toggle.value is not shown
        assert all(card.show_preview is not shown for card in editor._node_cards().values())
        assert _item(controller, "action:previews")["label"] == (
            "Show node previews" if shown else "Hide node previews"
        )
        assert not editor.dirty

    async def test_collapse_all_follows_and_drives_the_status_bar(self, app):
        _open(app, edit=True, components=[SELECTOR, CHART])
        controller, editor = app._command_palette, app._editor
        cards = editor._node_cards().values()
        item = _item(controller, "action:collapse_all")
        assert (item["label"], item["shortcut"]) == ("Collapse all nodes", ["C"])
        controller.run("action:collapse_all")
        assert all(card.collapsed for card in cards)
        assert editor._status_bar.collapse_toggle.value
        assert _item(controller, "action:collapse_all")["label"] == "Expand all nodes"
        controller.run("action:collapse_all")
        assert not any(card.collapsed for card in cards)
        assert _item(controller, "action:collapse_all")["label"] == "Collapse all nodes"

    async def test_palette_fold_follows_and_drives_the_palette(self, app):
        _open(app, edit=True, components=[SELECTOR])
        controller, editor = app._command_palette, app._editor
        drawer = editor._palette_drawer
        item = _item(controller, "action:palette")
        assert item["label"] == "Hide components"
        assert "shortcut" not in item
        controller.run("action:palette")
        assert not drawer.open
        item = _item(controller, "action:palette")
        assert (item["label"], item["shortcut"]) == ("Show components", ["/"])
        controller.run("action:palette")
        assert drawer.open
        assert drawer.bridge.focus_target == "search"
        editor.mode = "dashboard"
        assert "action:palette" not in _ids(controller)
        controller.run("action:palette")
        assert drawer.open
        assert not editor.dirty

    async def test_not_run_on_the_layout_tab(self, app):
        _open(app, edit=True, components=[SELECTOR])
        editor = app._editor
        editor.mode = "dashboard"
        app._command_palette.run("action:collapse_all")
        assert not any(card.collapsed for card in editor._node_cards().values())

    async def test_their_keys_are_listed(self):
        keys = {entry["label"]: entry["keys"] for entry in SHORTCUTS}
        assert keys["Show or hide node previews"] == ["P"]
        assert keys["Collapse or expand all nodes"] == ["C"]
        assert keys["Search components, opening a folded palette"] == ["/"]


class TestShortcuts:
    async def test_edit_in_view_mode(self, app):
        _open(app)
        app._command_palette.run("shortcut:edit")
        assert app._editor.editable

    async def test_edit_needs_edit_rights(self, app):
        _open(app)
        app._dashboard_rights = lambda _dashboard: (False, False)
        app._editor.read_only = True
        app._command_palette.run("shortcut:edit")
        assert not app._editor.editable

    async def test_save_only_in_edit_mode(self, app):
        model = _open(app, edit=True)
        editor = app._editor
        editor.add_component(SELECTOR)
        app._show_view_mode()
        app._command_palette.run("shortcut:save")
        assert editor.dirty
        app._show_edit_mode()
        app._command_palette.run("shortcut:save")
        assert not editor.dirty
        assert len(app.store._load_any(model.asset_id).items) == 1

    async def test_save_refused_for_a_viewer(self, app):
        _open(app, edit=True)
        app._editor.add_component(SELECTOR)
        app._editor.read_only = True
        app._command_palette.run("shortcut:save")
        assert app._editor.dirty

    async def test_escape_returns_to_view(self, app):
        _open(app, edit=True)
        app._command_palette.run("shortcut:view")
        assert not app._editor.editable

    async def test_deselect_clears_the_canvas_selection_and_stays_in_edit_mode(self, app):
        _open(app, edit=True)
        editor = app._editor
        node = editor.add_component(SELECTOR)
        editor.dirty = False
        select_on_canvas(editor._flow, node_id=node)
        app._command_palette.run("shortcut:deselect")
        assert editor.editable
        assert editor._flow.selection == {"nodes": [], "edges": []}

    async def test_escape_clears_a_selection_before_leaving_edit_mode(self, app):
        _open(app, edit=True)
        editor = app._editor
        node = editor.add_component(SELECTOR)
        editor.dirty = False
        editor.mode = "dashboard"
        select_on_canvas(editor._flow, node_id=node)
        app._command_palette.run("shortcut:escape")
        assert editor.editable
        assert editor._flow.selection == {"nodes": [], "edges": []}
        app._command_palette.run("shortcut:escape")
        assert not editor.editable

    async def test_shortcuts_need_a_dashboard(self, app):
        # The app keeps a session without a dashboard read-only, so edit mode is entered directly.
        app._editor.editable = True
        app._command_palette.run("shortcut:view")
        app._command_palette.run("shortcut:save")
        assert app._editor.editable

    async def test_unknown_shortcut(self, app):
        _open(app)
        app._command_palette.run("shortcut:delete")
        assert not app._editor.editable


class TestRailCommand:
    async def test_collapses_and_shows_the_rail(self, app):
        controller = app._command_palette
        item = _item(controller, "action:rail")
        assert (item["label"], item["icon"], item["shortcut"]) == (
            "Collapse navigation",
            "keyboard_double_arrow_left",
            ["Mod", "\\"],
        )
        controller.run("action:rail")
        assert app._page.rail_open is False
        item = _item(controller, "action:rail")
        assert (item["label"], item["icon"]) == ("Show navigation", "keyboard_double_arrow_right")
        controller.run("action:rail")
        assert app._page.rail_open is True

    async def test_works_on_a_dashboard_too(self, app):
        _open(app)
        app._command_palette.run("action:rail")
        assert app._page.rail_open is False

    async def test_sits_before_the_theme_action(self, app):
        _open(app)
        controller = app._command_palette
        actions = [i["id"] for i in controller.items() if i["group"] == "Actions"]
        assert actions == [
            "action:edit",
            "action:fullscreen",
            "action:settings",
            "action:create_report",
            "action:rail",
            "action:theme",
            "action:dashboards",
            "action:home",
        ]

    async def test_lists_its_shortcut_after_the_palette_one(self, app):
        shortcuts = app._command_palette.palette.shortcuts
        assert shortcuts[:2] == [PALETTE_SHORTCUT, RAIL_SHORTCUT]
        assert RAIL_SHORTCUT == {
            "group": "Viewing",
            "label": "Collapse or show navigation",
            "keys": ["Mod", "\\"],
        }

    async def test_not_offered_on_narrow_screens(self, app):
        # The rail lives in the drawer there and the page ignores rail_open.
        controller = app._command_palette
        with edit_readonly(app._page):
            app._page.breakpoint = "xs"
        assert "action:rail" not in [i["id"] for i in controller.items()]
        assert [
            {k: v for k, v in s.items() if k != "id"} for s in controller.palette.shortcuts
        ] == NO_REFRESH
        controller.run("action:rail")
        assert app._page.rail_open is True

        with edit_readonly(app._page):
            app._page.breakpoint = "md"
        assert "action:rail" in [i["id"] for i in controller.items()]
        assert RAIL_SHORTCUT in controller.palette.shortcuts


class TestMessages:
    async def test_open_sends_the_items(self, app):
        palette = app._command_palette.palette
        assert palette.items == []
        palette._handle_msg({"type": "open"})
        assert palette.items == app._command_palette.items()

    async def test_click_and_shortcut(self):
        commands = []
        palette = pn.ui.CommandPalette(
            items=[{"id": "action:home", "label": "All dashboards"}],
            shortcuts=[{"id": "save", "label": "Save", "keys": ["Mod", "S"]}],
            on_click=lambda item: commands.append(item["id"]),
            on_shortcut=lambda entry: commands.append(f"shortcut:{entry['id']}"),
        )
        palette._handle_msg(
            {"type": "select", "index": 0, "id": "action:home", "label": "All dashboards"}
        )
        palette._handle_msg({"type": "shortcut", "id": "save"})
        palette._handle_msg(
            {"type": "select", "index": 99, "id": "action:home", "label": "All dashboards"}
        )
        palette._handle_msg("open")
        assert commands == ["action:home", "shortcut:save"]

    async def test_without_handlers(self):
        palette = pn.ui.CommandPalette()
        palette._handle_msg({"type": "open"})
        palette._handle_msg({"type": "select", "index": 0, "id": "action:home", "label": "Home"})
        assert palette.items == []

    async def test_controller_without_shell(self, app):
        app._shell = None
        assert CommandPaletteController.install(app) is None
