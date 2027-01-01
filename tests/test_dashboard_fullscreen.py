"""Tests for showing a whole dashboard in full screen."""

import panel as pn
import pytest

from panel_flowdash.asset_store import AssetModel
from panel_flowdash.editor import FlowDash
from tests._helpers.components import COMPONENTS, SELECTOR
from tests._helpers.fullscreen import _open


@pytest.fixture
def editor():
    editor = FlowDash(COMPONENTS, notifications=False)
    editor.add_component(SELECTOR)
    editor.editable = False
    return editor


def _labels(editor):
    return [item["label"] for item in editor._dashboard_bar.overflow.items if item]


def _presenting(editor) -> bool:
    return editor._fullscreen.active


class TestEditor:
    async def test_button_follows_the_view_actions(self, editor):
        editor.settings.refresh_enabled = True
        bar = editor._dashboard_bar
        actions = bar.shown(bar._actions)
        assert bar.fullscreen_button in actions
        assert actions.index(bar.fullscreen_button) == actions.index(bar.refresh_period) + 1
        assert pn.ui.Fullscreen.TOGGLE_CLASS in bar.fullscreen_button.css_classes

    async def test_button_follows_extra_toolbar_items(self, editor):
        share = pn.ui.Button(label="Share")
        editor.toolbar_extra = [share]
        actions = editor._dashboard_bar.shown(editor._dashboard_bar._actions)
        assert actions.index(editor._dashboard_bar.fullscreen_button) == actions.index(share) + 1

    async def test_button_in_view_mode_only_and_not_repeated_in_the_menu(self, editor):
        bar = editor._dashboard_bar
        assert "Full screen" not in _labels(editor)
        editor.read_only = True
        assert bar.fullscreen_button in bar.shown(bar._actions)
        editor.param.update(read_only=False, editable=True)
        assert bar.fullscreen_button not in bar.shown(bar._actions)

    async def test_setting_the_param_enters_full_screen(self, editor):
        editor.fullscreen = True
        assert editor._fullscreen.active

    async def test_editor_is_wrapped_for_full_screen(self, editor):
        assert editor.__panel__() is editor._fullscreen
        assert editor._fullscreen.object is editor._view
        assert not editor._fullscreen.show_button

    async def test_full_screen_shows_only_the_dashboard(self, editor):
        editor.fullscreen = True
        assert not editor._dashboard_bar.__panel__().visible
        assert _presenting(editor)
        assert editor._view_controls.__panel__() in editor._workspace_area
        assert editor._tile_grid in editor._workspace_area

    async def test_overlay_shows_the_health_and_is_named_by_the_title(self, editor):
        editor.new_dashboard("Plant")
        editor.add_component(SELECTOR)
        editor.editable = False
        editor.fullscreen = True
        chip, exit_button = editor._fullscreen.toolbar
        assert editor._fullscreen.label == "Plant, full screen controls"
        assert chip.object == editor._dashboard_bar.health_chip.label == "1/1 up to date"
        assert chip.sx == editor._dashboard_bar.health_chip.sx
        assert pn.ui.Fullscreen.EXIT_CLASS in exit_button.css_classes

    async def test_overlay_is_named_by_the_asset_shown_while_it_loads(self):
        editor = FlowDash(COMPONENTS, notifications=False)
        assert editor._fullscreen.label == "Untitled dashboard, full screen controls"
        editor._loading_asset = AssetModel(asset_id="a1", user_id="u", title="Plant")
        editor._name_fullscreen_toolbar()
        assert editor._fullscreen.label == "Plant, full screen controls"

    async def test_the_overlay_is_named_by_the_dashboard_that_is_loading(self, editor):
        model = editor.to_model("Plant")
        model.title = "Plant"
        fresh = FlowDash(COMPONENTS, notifications=False)
        fresh.editable = False
        assert fresh.show_loading_view(model)
        assert fresh._fullscreen.label == "Plant, full screen controls"
        fresh.load_model(model)
        assert fresh._fullscreen.label == "Plant, full screen controls"

    async def test_the_button_toggles_this_editor_from_outside_it(self, editor):
        # With the compact header the button sits in the app's top bar.
        toggle_class = editor._fullscreen.toggle_class
        assert toggle_class
        assert toggle_class in editor._dashboard_bar.fullscreen_button.css_classes

    async def test_leaving_full_screen_in_the_browser_restores_the_layout(self, editor):
        editor.fullscreen = True
        # Esc or the browser's own control: the browser turns the hook off.
        editor._fullscreen.active = False
        assert not editor.fullscreen
        assert editor._dashboard_bar.__panel__().visible

    async def test_bar_stays_hidden_without_a_toolbar(self, editor):
        editor.toolbar = False
        editor.fullscreen = True
        editor.fullscreen = False
        assert not editor._dashboard_bar.__panel__().visible

    async def test_edit_mode_leaves_full_screen(self, editor):
        editor.fullscreen = True
        editor.editable = True
        assert not editor.fullscreen
        assert not _presenting(editor)
        assert editor._fullscreen.disabled
        assert editor._dashboard_bar.__panel__().visible

    async def test_not_available_in_edit_mode(self, editor):
        editor.editable = True
        editor.fullscreen = True
        assert not editor.fullscreen
        assert not _presenting(editor)

    async def test_enabled_in_view_mode(self, editor):
        assert not editor._fullscreen.disabled


class TestApp:
    async def test_kiosk_link_opens_in_full_screen(self, app):
        _open(app, "?kiosk=1")
        assert app._editor.fullscreen
        assert pn.state.location.search == "?kiosk=1"

    async def test_leaving_kiosk_drops_the_query(self, app):
        _open(app, "?kiosk=1")
        app._editor._fullscreen.active = False
        assert not app._editor.fullscreen
        assert pn.state.location.search == ""

    async def test_kiosk_is_ignored_in_edit_mode(self, app):
        _open(app, "?edit=true&kiosk=1")
        assert app._editor.editable
        assert not app._editor.fullscreen

    async def test_plain_link_opens_normally(self, app):
        _open(app)
        assert not app._editor.fullscreen

    async def test_navigating_leaves_full_screen(self, app):
        _open(app)
        app._editor.fullscreen = True
        app._begin_navigation()
        assert not app._editor.fullscreen

    async def test_palette_action(self, app):
        _open(app)
        controller = app._command_palette
        item = next(i for i in controller.items() if i["id"] == "action:fullscreen")
        assert (item["label"], item["shortcut"]) == ("Full screen", ["F"])
        controller.run("action:fullscreen")
        assert app._editor.fullscreen
        item = next(i for i in controller.items() if i["id"] == "action:fullscreen")
        assert item["label"] == "Exit full screen"
        controller.run("action:fullscreen")
        assert not app._editor.fullscreen

    async def test_palette_action_not_offered_in_edit_mode(self, app):
        _open(app, "?edit=true")
        assert "action:fullscreen" not in [i["id"] for i in app._command_palette.items()]
        app._command_palette.run("action:fullscreen")
        assert not app._editor.fullscreen

    async def test_shortcut_is_listed(self, app):
        shortcuts = app._command_palette.palette.shortcuts
        assert {"group": "Viewing", "label": "Full screen", "keys": ["F"]} in shortcuts
