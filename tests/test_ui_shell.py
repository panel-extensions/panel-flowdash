"""Tests for the app shell (top bar, navigation rail) and the dashboard bar."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import panel as pn
import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash import (
    BreadcrumbItem,
    BreadcrumbSegment,
    SidebarAction,
    SidebarContext,
    SidebarItem,
    SidebarSection,
)
from panel_flowdash.ai import UsageLedger
from panel_flowdash.app import ASSET_ROUTE_PREFIX, COMPONENTS_ROUTE, FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, AssetStore, MemoryAssetStore
from panel_flowdash.auth import AuthConfig, Identity, Permission
from panel_flowdash.editor import FlowDash
from panel_flowdash.sidebar import RESERVED_SECTION_IDS
from panel_flowdash.ui.dashboard_bar import _PHONE_INFO_AT, _parked_class, breakpoint_for_width
from panel_flowdash.ui.shell import DOCS_URL, HEADER_SX, RAIL_PREFERENCE
from panel_flowdash.ui.shell_routes import Crumb
from tests._helpers.components import COMPONENTS, SELECTOR
from tests._helpers.fakes import FakeLocation
from tests._helpers.projects import project_package


@pytest.fixture
def editor():
    return FlowDash(COMPONENTS, notifications=False)


@pytest.fixture
def store_editor():
    store = MemoryAssetStore()
    editor = FlowDash(COMPONENTS, notifications=False, store=store, user="alice")
    editor.new_dashboard("Plant")
    editor.add_component(SELECTOR)
    editor.save()
    return editor


def _actions(bar):
    return [item["action"] for item in bar.overflow.items if item]


def _labels(editor):
    return [item["label"] for item in editor._dashboard_bar.overflow.items if item]


class TestDashboardBarSections:
    async def test_edit_section(self, editor):
        bar = editor._dashboard_bar
        assert bar.shown(bar._actions)[:2] == [bar.mode_tabs, bar.split_button]
        # Without a host's assistant, Ask is offered in view mode only.
        assert bar.ask_button not in bar.shown(bar._actions)
        editor.assistant = True
        assert bar.shown(bar._actions)[:3] == [
            bar.mode_tabs,
            bar.split_button,
            bar.ask_button,
        ]
        for item in (bar.settings_button, bar.overflow, bar.discard_button, bar.done_button):
            assert item in bar.shown(bar._actions)
        assert bar.shown(bar._actions)[-3:] == [
            editor._save_button,
            bar.done_button,
            bar.download_button,
        ]
        assert bar.shown(bar.lead) == [bar.title, bar.save_state]

    async def test_view_section(self, editor):
        editor.editable = False
        bar = editor._dashboard_bar
        assert bar.shown(bar._actions) == [
            bar.ask_button,
            bar.edit_button,
            bar.fullscreen_button,
            bar.overflow,
            bar.download_button,
        ]
        assert bar.shown(bar.lead) == [bar.title]
        editor.settings.refresh_enabled = True
        assert bar.shown(bar._actions) == [
            bar.ask_button,
            bar.edit_button,
            bar.refresh_button,
            bar.refresh_period,
            bar.fullscreen_button,
            bar.overflow,
            bar.download_button,
        ]

    async def test_only_the_view_mode_overflow_takes_the_view_button_look(self, editor):
        bar = editor._dashboard_bar
        parked = _parked_class(bar.overflow)
        assert sorted(bar.overflow.css_classes) == sorted(["fd-more-actions", parked])
        editor.editable = False
        assert sorted(bar.overflow.css_classes) == sorted(
            ["fd-more-actions", parked, "fd-view-utility"]
        )
        editor.editable = True
        assert sorted(bar.overflow.css_classes) == sorted(["fd-more-actions", parked])

    async def test_a_parked_empty_overflow_keeps_its_parked_class(self, editor):
        bar = editor._dashboard_bar
        bar.__panel__().get_root(Document())
        editor.editable = False
        editor.read_only = True
        bar.sync()
        assert bar.overflow not in bar.shown(bar._actions)
        parked = _parked_class(bar.overflow)
        assert f".{parked}" in "".join(str(s) for s in bar._actions.stylesheets)
        assert parked in bar.overflow.css_classes

    async def test_mode_switches_keep_both_modes_rendered(self, editor):
        editor.settings.description = "Output of the plant"
        editor.editable = False
        bar = editor._dashboard_bar
        root = bar.__panel__().get_root(Document())
        items = (
            bar.info,
            bar.edit_button,
            bar.fullscreen_button,
            bar.done_button,
            bar.save_button,
        )
        editor.editable = True
        rendered = [item._models[root.ref["id"]][0] for item in items]

        editor.editable = False
        editor.editable = True

        # Switching back shows the same components rather than building them again.
        assert [item._models[root.ref["id"]][0] for item in items] == rendered
        assert bar.info not in bar.shown(bar.lead)
        assert bar.done_button in bar.shown(bar._actions)
        assert bar.edit_button not in bar.shown(bar._actions)
        editor.editable = False
        assert bar.info in bar.shown(bar.lead)
        assert bar.shown(bar._actions)[:2] == [bar.ask_button, bar.edit_button]
        assert bar.done_button not in bar.shown(bar._actions)
        # One stylesheet hides the other mode's items, however often the modes switch.
        assert len(bar._actions.stylesheets) == 1

    async def test_a_view_session_never_renders_the_edit_items(self, editor):
        editor.editable = False
        bar = editor._dashboard_bar
        bar.__panel__().get_root(Document())
        for item in (bar.mode_tabs, bar.split_button, bar.save_button, bar.done_button):
            assert item not in bar._actions.objects
            assert not item._models

    async def test_an_edit_session_never_renders_the_view_items(self, editor):
        editor.settings.description = "Output of the plant"
        editor.editable = False
        assert editor._dashboard_bar.info in editor._dashboard_bar.lead.objects
        editor.editable = True
        bar = editor._dashboard_bar
        bar.__panel__().get_root(Document())
        assert bar.info not in bar.lead.objects
        assert bar.edit_button not in bar._actions.objects
        assert not bar.info._models

    async def test_hidden_edit_switchers_are_left_alone_in_view_mode(self, editor):
        bar = editor._dashboard_bar
        bar.__panel__().get_root(Document())
        editor.editable = False
        tab = bar.mode_tabs.value
        editor.surface = "report"
        assert bar.mode_tabs.value == tab
        editor.editable = True
        assert bar.mode_tabs.value == "dashboard"

    async def test_hidden_health_chip_is_left_alone_in_edit_mode(self, editor):
        popover = editor._dashboard_bar.health_popover
        updates = []
        popover.pipeline.update = updates.append
        popover.popup.open = True
        updates.clear()
        popover.health.param.trigger("tiles")
        assert not popover.popup.open
        assert not popover.banner.active
        assert updates == []
        editor.editable = False
        assert popover.banner.active
        popover.popup.open = True
        assert updates

    async def test_health_chip_text_follows_the_health_in_edit_mode(self, editor):
        from panel_flowdash.ui.health_popover import chip_label

        # The full-screen toolbar mirrors the chip's text.
        popover = editor._dashboard_bar.health_popover
        popover.chip.label = "stale"
        popover.health.param.trigger("tiles")
        assert popover.chip.label == chip_label(popover.health)

    async def test_entering_edit_mode_closes_the_info_popup(self, editor):
        editor.settings.description = "Output of the plant"
        editor.editable = False
        bar = editor._dashboard_bar
        bar.info_popup.open = True
        editor.editable = True
        assert not bar.info_popup.open

    async def test_layout_switches_leave_no_items_behind(self, editor):
        editor.settings.description = "Output of the plant"
        editor.editable = False
        bar = editor._dashboard_bar
        bar.__panel__().get_root(Document())
        bar.layout = "full"
        assert not bar.lead.objects and not bar.lead.stylesheets
        assert bar.description in bar.shown(bar._meta)
        bar.layout = "compact"
        assert not bar._meta.objects and not bar._meta.stylesheets

    async def test_header_placement_leaves_the_title_to_the_host(self, editor):
        editor.editable = False
        bar = editor._dashboard_bar
        bar.placement = "header"
        assert bar.title not in bar.shown(bar.lead)
        assert not bar.__panel__().visible
        assert bar.lead.visible and bar.actions.visible
        editor.toolbar = False
        assert not bar.lead.visible
        assert not bar.actions.visible

    async def test_view_section_of_a_read_only_dashboard(self, editor):
        editor.settings.refresh_enabled = True
        editor.param.update(editable=False, read_only=True)
        bar = editor._dashboard_bar
        assert bar.shown(bar._actions) == [
            bar.ask_button,
            bar.refresh_button,
            bar.refresh_period,
            bar.fullscreen_button,
        ]

    async def test_a_phone_finds_the_view_actions_in_the_overflow_menu(self, editor):
        editor.editable = False
        bar = editor._dashboard_bar
        bar.breakpoint = "xs"
        actions = [item["action"] if item else None for item in bar.overflow.items]
        assert actions == [
            "mode:explore",
            "mode:edit",
            "fullscreen",
            None,
            "download",
            "download_yaml",
            "settings",
        ]
        editor.settings.refresh_enabled = True
        actions = [item["action"] if item else None for item in bar.overflow.items]
        assert actions[:4] == ["mode:explore", "mode:edit", "refresh", "fullscreen"]
        bar.breakpoint = "lg"
        assert [item["action"] for item in bar.overflow.items] == [
            "download",
            "download_yaml",
            "settings",
        ]

    async def test_a_narrow_window_finds_comments_and_full_screen_in_the_overflow_menu(
        self, editor
    ):
        editor.editable = False
        bar = editor._dashboard_bar
        opened = []
        editor.on_comments = opened.append
        bar.breakpoint = "sm"
        actions = [item["action"] if item else None for item in bar.overflow.items]
        assert actions[:3] == ["comments", "fullscreen", None]
        bar._on_overflow(bar.overflow.items[0])
        assert opened == [None]
        editor.on_comments = None
        actions = [item["action"] if item else None for item in bar.overflow.items]
        assert actions[:2] == ["fullscreen", None]
        # Edit mode has neither.
        editor.editable = True
        assert "fullscreen" not in [(item or {}).get("action") for item in bar.overflow.items]

    async def test_a_phone_finds_comments_in_the_overflow_menu(self, editor):
        editor.param.update(editable=False, on_comments=lambda anchor: None)
        bar = editor._dashboard_bar
        bar.breakpoint = "xs"
        actions = [item["action"] if item else None for item in bar.overflow.items]
        assert actions[2:4] == ["comments", "fullscreen"]

    async def test_no_output_switch_entry_at_any_width(self, editor):
        bar = editor._dashboard_bar
        for bp in ("xs", "sm", "md", "lg", "xl"):
            bar.breakpoint = bp
            assert all(
                (item or {}).get("action") not in ("output:report", "mode:report", "tab:report")
                for item in bar.overflow.items
            )

    @pytest.mark.parametrize(
        ("width", "expected"),
        [
            (360, "xs"),
            (599, "xs"),
            (600, "sm"),
            (899, "sm"),
            (900, "md"),
            (1199, "md"),
            (1200, "lg"),
            (1535, "lg"),
            (1536, "xl"),
        ],
    )
    def test_breakpoint_for_width_matches_mui_thresholds(self, width, expected):
        assert breakpoint_for_width(width) == expected

    async def test_standalone_editor_updates_bar_breakpoint_from_window_width(self, editor):
        bar = editor._dashboard_bar
        editor._split_view.storage.window_width = 360
        assert bar.breakpoint == "xs"
        assert "settings" in _actions(bar)
        editor._split_view.storage.window_width = 700
        assert bar.breakpoint == "sm"
        assert "settings" in _actions(bar)
        editor._split_view.storage.window_width = 1000
        assert bar.breakpoint == "md"
        assert "settings" not in _actions(bar)
        editor._split_view.storage.window_width = 1440
        assert bar.breakpoint == "lg"

    async def test_app_keeps_page_breakpoint_authoritative_over_window_width(self, tmp_path):
        from panel.util import edit_readonly

        app = FlowDashApp(project_dir=tmp_path, store=MemoryAssetStore(), notifications=False)
        bar = app._editor._dashboard_bar
        with edit_readonly(app._page):
            app._page.breakpoint = "lg"
        assert bar.breakpoint == "lg"
        app._editor._split_view.storage.window_width = 360
        assert bar.breakpoint == "lg"

    async def test_a_reader_on_a_phone_gets_an_overflow_menu(self, editor):
        editor.param.update(editable=False, read_only=True)
        bar = editor._dashboard_bar
        bar.breakpoint = "xs"
        assert bar.overflow in bar.shown(bar._actions)
        assert [item["action"] for item in bar.overflow.items] == [
            "mode:explore",
            "fullscreen",
        ]

    async def test_a_phone_finds_the_edit_actions_in_the_overflow_menu(self, editor):
        bar = editor._dashboard_bar
        editor.mode = "wiring"
        bar.breakpoint = "xs"
        phone = [item["action"] for item in bar.overflow.items[:4]]
        assert phone == ["tab:explore", "tab:dashboard", "settings", "done"]
        editor.dirty = True
        assert "discard" in [item["action"] for item in bar.overflow.items if item]

    async def test_a_phone_opens_and_closes_the_assistant_from_the_overflow_menu(self, editor):
        bar = editor._dashboard_bar
        editor.mode = "wiring"
        bar.breakpoint = "xs"
        editor.assistant = True
        phone = [item["action"] for item in bar.overflow.items[:4]]
        assert phone[1:] == ["assistant:open", "settings", "done"]
        assert bar.overflow.items[1]["label"] == "Ask"
        assert bar.overflow.items[1]["icon"] == "forum"
        bar._on_overflow(bar.overflow.items[1])
        assert editor.ask and editor.editable and editor.surface == "canvas"
        assert bar.overflow.items[1]["label"] == "Close Ask"
        bar._on_overflow(bar.overflow.items[1])
        assert not editor.ask
        assert bar.overflow.items[1]["label"] == "Ask"
        # In view mode Ask is the Explore view, the menu's Ask.
        editor.editable = False
        assert _labels(editor).count("Ask") == 1

    async def test_the_phone_menu_leaves_the_explore_view_to_open_the_assistant(self, editor):
        bar = editor._dashboard_bar
        bar.breakpoint = "xs"
        editor.assistant = True
        editor.surface = "explore"
        bar._on_overflow({"action": "assistant:open"})
        assert editor.ask and editor.surface == "canvas"
        # The drawer closes on the Explore view, so the menu offers to open it there.
        editor.surface = "explore"
        assert editor.ask and "Ask" in _labels(editor)
        assert "Close Ask" not in _labels(editor)

    async def test_without_an_assistant_a_phone_menu_offers_only_explore_ask(self, editor):
        bar = editor._dashboard_bar
        bar.breakpoint = "xs"
        assert _labels(editor).count("Ask") == 1

    async def test_the_overflow_menu_switches_modes_on_a_phone(self, editor):
        bar = editor._dashboard_bar
        bar.breakpoint = "xs"
        bar._on_overflow({"action": "tab:dashboard"})
        assert editor.mode == "dashboard"
        bar._on_overflow({"action": "done"})
        assert not editor.editable
        bar._on_overflow({"action": "mode:explore"})
        assert editor.explore
        bar._on_overflow({"action": "mode:edit"})
        assert editor.editable and not editor.explore

    async def test_title_follows_the_dashboard(self, store_editor):
        assert store_editor._dashboard_bar.title.object == "Plant"

    async def test_untitled_without_a_dashboard(self, editor):
        assert editor._dashboard_bar.title.object == "Untitled dashboard"

    async def test_tabs_switch_the_editor_mode(self, editor):
        editor._dashboard_bar.mode_tabs.value = "dashboard"
        assert editor.mode == "dashboard"
        editor.mode = "wiring"
        assert editor._dashboard_bar.mode_tabs.value == "wiring"

    async def test_toolbar_false_hides_the_bar(self, editor):
        editor.toolbar = False
        assert not editor._dashboard_bar.__panel__().visible


class TestPhoneShareAndAbout:
    async def test_a_phone_offers_share_in_edit_mode_only_while_the_host_shares(self, editor):
        bar = editor._dashboard_bar
        editor.mode = "wiring"
        bar.breakpoint = "xs"
        assert "share" not in _actions(bar)
        shared = []
        bar.on_share = lambda: shared.append(True)
        assert "share" in _actions(bar)
        bar._on_overflow({"action": "share"})
        assert shared == [True]
        bar.on_share = None
        assert "share" not in _actions(bar)
        # A stale menu's entry does nothing once the host stops sharing.
        bar._on_overflow({"action": "share"})
        assert shared == [True]
        # View mode never offers it.
        bar.on_share = lambda: shared.append(True)
        editor.editable = False
        assert "share" not in _actions(bar)

    async def test_a_phone_offers_about_while_the_bar_offers_info(self, editor):
        editor.editable = False
        bar = editor._dashboard_bar
        bar.breakpoint = "xs"
        assert "about" not in _actions(bar)
        editor.settings.description = "Wind fleet"
        assert bar._offers_info()
        assert "about" in _actions(bar)
        # The full layout shows the description under the title instead.
        bar.layout = "full"
        assert not bar._offers_info()
        assert "about" not in _actions(bar)

    async def test_a_phone_offers_about_for_the_lineage_alone(self, store_editor):
        store_editor.editable = False
        bar = store_editor._dashboard_bar
        bar.breakpoint = "xs"
        assert "about" not in _actions(bar)
        bar.lineage = lambda asset_id: "Reads nothing"
        bar.sync()
        assert "about" in _actions(bar)
        bar.breakpoint = "lg"
        assert "about" not in _actions(bar)

    async def test_the_about_entry_opens_the_info_under_the_top_bar(self, editor):
        editor.editable = False
        editor.settings.description = "Wind fleet"
        bar = editor._dashboard_bar
        bar.breakpoint = "xs"
        bar._on_overflow({"action": "about"})
        for _ in range(5):
            await asyncio.sleep(0)
        assert bar.info_popup.open
        assert bar.info_popup.anchor_position == _PHONE_INFO_AT


class TestOverflow:
    async def test_edit_items(self, editor):
        assert _labels(editor) == [
            "Refresh now",
            "Download as file",
            "Download as YAML",
            "Import a file",
        ]
        editor.add_component(SELECTOR)
        assert _labels(editor) == [
            "Refresh now",
            "Download as file",
            "Download as YAML",
            "Import a file",
            "Clear canvas",
        ]
        assert editor._dashboard_bar.overflow.stylesheets

    async def test_view_items(self, editor):
        editor.editable = False
        assert _labels(editor) == ["Download as file", "Download as YAML", "Settings"]
        editor.read_only = True
        assert _labels(editor) == []

    async def test_view_settings_opens_the_general_section(self, editor):
        editor.editable = False
        editor._settings_view.section = "refresh"
        editor._dashboard_bar._on_overflow({"action": "settings"})
        assert editor._settings_dialog.open
        assert editor._settings_view.section == "general"

    async def test_download_sends_the_file(self, editor):
        editor.new_dashboard("Wind farm")
        editor._dashboard_bar._on_overflow({"action": "download"})
        assert editor._download_button.filename == "Wind_farm.json"
        assert editor._download_button.data.startswith("data:")


class TestSaveState:
    async def test_saved_state_after_loading(self, store_editor):
        store_editor.load("Plant")
        assert store_editor._dashboard_bar.save_state.object == "All changes saved"

    async def test_unsaved_changes(self, store_editor):
        store_editor.add_component(SELECTOR)
        assert store_editor._dashboard_bar.save_state.object == "Unsaved changes"
        assert not store_editor._save_button.disabled
        assert not store_editor._dashboard_bar.discard_button.disabled

    async def test_saved_time(self, store_editor):
        assert re.fullmatch(r"Saved \d\d\\:\d\d", store_editor._dashboard_bar.save_state.object)
        assert store_editor._save_button.disabled
        assert store_editor._dashboard_bar.discard_button.disabled

    async def test_read_only(self, store_editor):
        store_editor.read_only = True
        assert store_editor._dashboard_bar.save_state.object == "Read-only"
        assert store_editor._save_button.disabled

    async def test_read_only_without_a_dashboard_says_nothing(self, editor):
        editor.read_only = True
        assert editor._dashboard_bar.save_state.object == ""


class TestRearrangingIsAChange:
    async def test_moving_a_node(self, store_editor):
        store_editor._flow._emit("node_moved", {"type": "node_moved", "node_id": "x"})
        assert store_editor.dirty

    async def test_moving_a_node_in_view_mode_is_not(self, store_editor):
        store_editor.editable = False
        store_editor._flow._emit("node_moved", {"type": "node_moved", "node_id": "x"})
        assert not store_editor.dirty

    async def test_a_layout_from_the_browser(self, store_editor):
        store_editor.mode = "dashboard"
        grid = store_editor._tile_grid
        layout = [{"index": 0, "width": 50, "height": 400, "visible": True}]
        with set_curdoc(Document()):
            grid._process_events({"layout": layout})
        assert store_editor.dirty

    async def test_a_layout_set_by_the_editor_is_not(self, store_editor):
        store_editor.mode = "dashboard"
        store_editor.mode = "wiring"
        store_editor.mode = "dashboard"
        assert not store_editor.dirty


class TestModes:
    async def test_edit_request_without_handler(self, editor):
        editor.editable = False
        editor._dashboard_bar.edit_button.clicks += 1
        assert editor.editable

    async def test_done_without_changes(self, editor):
        editor._dashboard_bar.done_button.clicks += 1
        assert not editor.editable

    async def test_done_with_changes_asks_first(self, editor):
        editor.add_component(SELECTOR)
        editor._dashboard_bar.done_button.clicks += 1
        assert editor.editable

    async def test_handler_receives_requests(self, editor):
        requests = []
        editor._dashboard_bar.on_mode = requests.append
        editor._dashboard_bar.done_button.clicks += 1
        editor.editable = False
        editor._dashboard_bar.edit_button.clicks += 1
        assert requests == ["view", "edit"]
        assert not editor.editable

    async def test_discard_reloads_the_saved_dashboard(self, store_editor):
        store_editor.add_component(SELECTOR)
        store_editor._dashboard_bar.discard()
        assert len(store_editor._tile_items) == 1
        assert not store_editor.dirty

    async def test_discard_without_a_store(self, editor):
        editor.add_component(SELECTOR)
        editor._dashboard_bar.discard()
        assert editor._tile_items == []
        assert not editor.dirty


@pytest.fixture
async def app(tmp_path):
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            instance = FlowDashApp(project_dir=project_dir, package=package, store=store)
            await instance._ensure_components_loaded()
            yield instance
    finally:
        pn.state._location = previous


def _open(app, title="Plant", edit=False):
    model = app.store.create_asset(app._user_id, title)
    path = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
    pn.state.location.pathname = path
    app._load_dashboard_sync(model.asset_id, edit=edit)
    return model


def _rail_destinations(app):
    for item in app._shell.rail.items:
        if item is None:
            continue
        yield from item.get("items", [item])


def _rail_item(app, key):
    return next(i for i in _rail_destinations(app) if i["key"] == key)


def _rail_keys(app):
    return [i["key"] for i in _rail_destinations(app)]


def _rail_layout(items):
    """The rail's keys with each section as its label followed by its destinations' keys."""
    keys = []
    for item in items:
        if item is not None and "items" in item:
            keys.append(item["label"])
            keys.extend(child["key"] for child in item["items"])
        else:
            keys.append(None if item is None else item["key"])
    return keys


class TestAppShell:
    async def test_rail_is_the_default(self, app):
        assert app.nav_variant == "rail"
        assert app._page.header == app._shell.header
        assert app._shell.search_slot in app._page.header
        assert app._page.header_color == "paper"
        assert list(app._page.rail) == app._shell.rail_content
        for key, value in HEADER_SX.items():
            if isinstance(value, dict):
                # The trail's rules for phones are merged into the same media query.
                assert value.items() <= app._page.sx[key].items()
            else:
                assert app._page.sx[key] == value

    async def test_rail_items(self, app):
        items = {item["key"]: item for item in app._shell.rail_items()}
        assert list(items) == ["home", "dashboards", "reports", "components", "pages", "help"]
        assert items["dashboards"]["label"] == "Dashboards"
        assert items["dashboards"]["path"] == "/dashboards"
        assert items["components"]["path"] == COMPONENTS_ROUTE
        assert [i["label"] for i in items["pages"]["items"]] == ["Overview"]
        assert items["help"]["href"] == DOCS_URL

    async def test_home_stays_at_root_with_a_home_dashboard(self, app):
        _open(app)
        app.home_dashboard = "Plant"
        items = {item["key"]: item for item in app._shell.rail_items()}
        assert items["dashboards"]["path"] == "/dashboards"
        assert items["home"]["path"] == "/"

    async def test_refresh_keeps_the_rail_items(self, app):
        _open(app)
        app.home_dashboard = "Plant"
        app._shell.refresh()
        items = app._shell.rail.items
        _open(app, "Depot")
        app._refresh_sidebar_dashboards()
        assert app._shell.rail.items is items

    async def test_refresh_updates_menu_items_in_place(self, app):
        reports = [SidebarItem(title="Q1", url="/reports/q1")]
        app.add_section(
            SidebarSection(
                id="reports",
                label="Reports",
                icon="assessment",
                items=lambda _ctx: list(reports),
            )
        )
        rail = app._shell.rail
        reports.append(SidebarItem(title="Q2", url="/reports/q2"))
        app.refresh_sections("reports")
        assert app._shell.rail is rail
        assert [i["label"] for i in _rail_item(app, "reports")["menu"]] == ["Q1", "Q2"]

    async def test_refresh_updates_the_rail_when_its_destinations_change(self, app):
        target = ["/one"]
        app.add_section(
            SidebarSection(id="custom", label="Custom", icon="star", path=lambda _ctx: target[0])
        )
        assert _rail_item(app, "custom")["path"] == "/one"
        target[0] = "/two"
        app._shell.refresh()
        assert _rail_item(app, "custom")["path"] == "/two"

    async def test_rail_pages_open_a_menu(self, app):
        pages = _rail_item(app, "pages")
        assert "items" not in pages
        assert [i["label"] for i in pages["menu"]] == ["Overview"]

    async def test_rail_click_on_a_destination_navigates(self, app):
        navigated = []
        app._navigate_url = navigated.append
        app._shell._on_rail_click(_rail_item(app, "components"))
        assert navigated == [COMPONENTS_ROUTE]

    async def test_rail_keeps_admin_and_help_at_the_bottom(self, app):
        items = app._shell.rail.items
        help_item = _rail_item(app, "help")
        assert items[items.index(help_item) - 1] is None
        assert items.count(None) == 1
        assert help_item["href"] == DOCS_URL
        assert help_item["target"] == "_blank"
        assert help_item["selectable"] is False

    async def test_rail_groups_destinations_into_sections(self, app):
        app.add_section(
            SidebarSection(
                id="reports",
                label="Reports",
                icon="assessment",
                route="reports",
                view=lambda ctx, path: "",
            )
        )
        app.add_section(
            SidebarSection(
                id="catalog",
                label="Catalog",
                icon="book",
                route="catalog",
                view=lambda ctx, path: "",
            )
        )
        assert _rail_layout(app._shell.rail.items) == [
            "home",
            "catalog",
            "pages",
            "Assets",
            "dashboards",
            "reports",
            "Data",
            "components",
            None,
            "help",
        ]

    async def test_rail_leaves_out_empty_sections(self, app):
        items = app._shell._navigation_rail_items(
            [{"key": "home", "label": "Home"}, {"key": "dashboards", "label": "Dashboards"}]
        )
        assert _rail_layout(items) == [
            "home",
            "Assets",
            "dashboards",
            None,
        ]

    @pytest.mark.parametrize(
        ("path", "active"),
        [
            ("/", "home"),
            ("/dashboards", "dashboards"),
            (COMPONENTS_ROUTE, "components"),
            ("/Analytics/page", "pages"),
        ],
    )
    async def test_active_rail_item(self, app, path, active):
        app._shell.sync(path)
        assert app._shell._active() == active
        rail = app._shell.rail
        assert rail.value["key"] == active
        assert rail.active == app._shell._rail_index(active)

    async def test_no_active_rail_item_off_the_rail(self, app):
        app._shell.sync("/nowhere")
        assert app._shell.rail.active is None

    async def test_dashboard_crumbs_and_switcher(self, app):
        depot = _open(app, "Depot")
        model = _open(app, "Plant")
        # Most recently edited first, whatever order the store lists them in.
        depot.updated_at = datetime.now(UTC) - timedelta(days=2)
        model.updated_at = datetime.now(UTC)
        app.store.list_accessible = lambda *_args, **_kwargs: [depot, model]
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{model.asset_id}")
        shell = app._shell
        assert shell._active() == "dashboards"
        assert shell.crumbs() == [Crumb("Dashboards", "/dashboards"), Crumb("Plant")]
        dashboards, current = shell.breadcrumb.segments
        assert (dashboards["label"], dashboards["path"]) == ("Dashboards", "/dashboards")
        assert [i["label"] for i in dashboards["menu"]["items"]] == [
            "Dashboards",
            "Reports",
            "Components",
            "Pages",
        ]
        assert [i["current"] for i in dashboards["menu"]["items"]] == [True, False, False, False]
        # The dashboard segment lists its siblings, newest first.
        menu = current["menu"]
        assert [i["label"] for i in menu["items"]] == ["Plant", "Depot"]
        assert [i["current"] for i in menu["items"]] == [True, False]
        assert menu["items"][0]["path"] == f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        assert menu["items"][0]["href"].endswith(menu["items"][0]["path"])
        # The NestedBreadcrumbs tree starts at the top-level destinations, not Home.
        assert [n["label"] for n in shell.breadcrumb.items] == [
            "Dashboards",
            "Reports",
            "Components",
            "Pages",
        ]
        dash_node = shell.breadcrumb.items[0]
        assert (dash_node["label"], dash_node["path"]) == ("Dashboards", "/dashboards")
        assert [i["label"] for i in dash_node["items"]] == ["Plant", "Depot"]
        assert shell.breadcrumb.active == (0, 0)

    async def test_an_open_chat_belongs_to_chats_not_browse(self, app):
        chat = app.store.create_asset(app._user_id, "Turbine growth", kind=CHAT_KIND)
        pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{chat.asset_id}"
        app._load_dashboard_sync(chat.asset_id)
        shell = app._shell
        shell.sync(f"{ASSET_ROUTE_PREFIX}{chat.asset_id}")
        assert shell._active() == "chats"
        assert shell.crumbs() == [Crumb("Chats", "/chats"), Crumb("Turbine growth")]
        model = _open(app, "Plant")
        shell.sync(f"{ASSET_ROUTE_PREFIX}{model.asset_id}")
        assert shell._active() == "dashboards"
        assert shell.crumbs() == [Crumb("Dashboards", "/dashboards"), Crumb("Plant")]

    async def test_all_dashboards_opens_the_launcher_route_with_a_home_dashboard(self, app):
        model = _open(app, "Plant")
        app.home_dashboard = "Plant"
        shell = app._shell
        shell.sync(f"{ASSET_ROUTE_PREFIX}{model.asset_id}")
        assert shell.crumbs() == [Crumb("Dashboards", "/dashboards"), Crumb("Plant")]
        app._current_dashboard = None
        shell.sync("/", "?view=browse")
        assert shell._active() == "home"
        assert shell.crumbs() == [Crumb("Browse")]

    async def test_crumb_waits_for_the_dashboard_to_load(self, app):
        _open(app, "Plant")
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}other")
        assert app._shell.crumbs()[-1] == Crumb("Dashboard")

    @pytest.mark.parametrize(
        ("path", "crumbs"),
        [
            # Home is the root, so it has no trail.
            ("/", []),
            ("/dashboards", [Crumb("Dashboards")]),
            ("/dashboards/missing", [Crumb("Dashboards", "/dashboards"), Crumb("Page not found")]),
            (COMPONENTS_ROUTE, [Crumb("Components")]),
            ("/Analytics/page", [Crumb("Pages"), Crumb("Overview")]),
            ("/nowhere", [Crumb("Page not found")]),
            ("/access-denied", [Crumb("No access")]),
        ],
    )
    async def test_route_crumbs(self, app, path, crumbs):
        app._shell.sync(path)
        assert app._shell.crumbs() == crumbs

    async def test_switching_dashboards_goes_through_navigation(self, app):
        _open(app)
        calls = []
        app._request_navigation = lambda path, search="", **kw: calls.append(path)
        app._shell.breadcrumb.widget._handle_msg({"type": "click", "item": [0], "path": [0]})
        assert calls == ["/dashboards"]

    async def test_rename_updates_the_breadcrumb_and_bar(self, app):
        model = _open(app)
        app._rename_dashboard(model.asset_id, "Renamed")
        assert app._shell.breadcrumb.segments[-1]["label"] == "Renamed"
        assert app._editor._dashboard_bar.title.object == "Renamed"

    async def test_unsaved_title_change_updates_nested_breadcrumbs_label(self, app):
        model = _open(app, "Untitled", edit=True)
        app._editor.shown_asset.title = "Wind fleet"
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{model.asset_id}", "?edit=true")
        dash_node = app._shell.breadcrumb.items[0]
        assert dash_node["items"][0]["label"] == "Wind fleet"
        assert app.store.load_asset(app._user_id, model.asset_id).title == "Untitled"

    async def test_page_content_is_not_wrapped(self, app):
        content = pn.pane.Markdown("x")
        assert app._nav_content(content) is content

    async def test_dashboard_parts_join_the_top_bar(self, app):
        bar = app._editor._dashboard_bar
        assert bar.placement == "header"
        assert list(app._shell.dashboard_actions) == []
        _open(app)
        app._shell.sync(pn.state.location.pathname)
        assert list(app._shell.dashboard_lead) == [bar.lead]
        assert list(app._shell.dashboard_actions) == [bar.actions]
        assert app._shell.search_slot[0].compact
        assert "@media (max-width: 1535.95px)" in app._page.sx

    async def test_dashboard_parts_leave_the_top_bar_off_the_dashboard(self, app):
        _open(app)
        app._shell.sync(pn.state.location.pathname)
        pn.state.location.pathname = COMPONENTS_ROUTE
        app._shell.sync(COMPONENTS_ROUTE)
        assert list(app._shell.dashboard_lead) == []
        assert list(app._shell.dashboard_actions) == []
        assert not app._shell.search_slot[0].compact

    async def test_full_header_layout_leaves_the_top_bar_alone(self, app):
        _open(app)
        app._editor.settings.header_layout = "full"
        app._shell.sync(pn.state.location.pathname)
        assert list(app._shell.dashboard_actions) == []
        assert not app._shell.search_slot[0].compact
        assert app._editor._dashboard_bar.__panel__().visible
        app._editor.settings.header_layout = "compact"
        assert list(app._shell.dashboard_actions) == [app._editor._dashboard_bar.actions]
        assert app._shell.search_slot[0].compact

    async def test_header_layout_reaches_the_editor(self, tmp_path):
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            app = FlowDashApp(
                project_dir=project_dir, package=package, store=store, header_layout="full"
            )
            assert app._editor.header_layout == "full"
            assert app._editor._dashboard_bar.layout == "full"

    async def test_controls_position_reaches_the_editor(self, tmp_path):
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            app = FlowDashApp(
                project_dir=project_dir, package=package, store=store, controls_position="left"
            )
            assert app._editor.controls_position == "left"
            assert app._editor._view_controls.position == "left"

    async def test_no_shell_in_other_variants(self, tmp_path):
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            for variant in ("left", "right", "menubar"):
                app = FlowDashApp(
                    project_dir=project_dir, package=package, store=store, nav_variant=variant
                )
                assert app._shell is None
                assert app._editor._dashboard_bar.placement == "row"
                assert app._page.rail == []
                assert app._page.header_color == "primary"


class TestRailChoice:
    def _app(self, project, ledger, monkeypatch):
        project_dir, package = project
        monkeypatch.setattr(FlowDashApp, "_usage_ledger", lambda self: ledger)
        return FlowDashApp(
            project_dir=project_dir, package=package, store=AssetStore(project_dir / "test.db")
        )

    @pytest.fixture
    def project(self, tmp_path):
        with project_package(tmp_path) as project:
            yield project

    async def test_the_rail_is_shown_by_default(self, project, monkeypatch):
        app = self._app(project, UsageLedger(), monkeypatch)
        assert app._page.rail_open is True

    async def test_hiding_the_rail_is_remembered_per_person(self, project, monkeypatch):
        ledger = UsageLedger()
        app = self._app(project, ledger, monkeypatch)
        user = app._identity.user
        app._page.rail_open = False
        assert ledger.preference(user, RAIL_PREFERENCE) is False
        assert self._app(project, ledger, monkeypatch)._page.rail_open is False
        assert ledger.preference("someone else", RAIL_PREFERENCE) is None

        app._page.rail_open = True
        assert self._app(project, ledger, monkeypatch)._page.rail_open is True

    async def test_an_unreadable_choice_shows_the_rail(self, project, monkeypatch):
        ledger = UsageLedger()
        app = self._app(project, ledger, monkeypatch)
        ledger.set_preference(app._identity.user, RAIL_PREFERENCE, "hidden")
        assert self._app(project, ledger, monkeypatch)._page.rail_open is True

    async def test_other_variants_ignore_a_hidden_rail(self, project, monkeypatch):
        ledger = UsageLedger()
        user = self._app(project, ledger, monkeypatch)._identity.user
        ledger.set_preference(user, RAIL_PREFERENCE, False)
        monkeypatch.setattr(FlowDashApp, "_usage_ledger", lambda self: ledger)
        project_dir, package = project
        app = FlowDashApp(
            project_dir=project_dir,
            package=package,
            store=AssetStore(project_dir / "test.db"),
            nav_variant="left",
        )
        assert app._page.rail_open is True
        app._page.rail_open = False
        app._page.rail_open = True
        assert ledger.preference(user, RAIL_PREFERENCE) is False

    async def test_an_unwritable_ledger_does_not_break_the_toggle(self, project, monkeypatch):
        ledger = UsageLedger()

        def fail(*args):
            raise OSError("read-only")

        monkeypatch.setattr(ledger, "set_preference", fail)
        app = self._app(project, ledger, monkeypatch)
        app._page.rail_open = False
        assert app._page.rail_open is False


class TestAppSidebar:
    async def test_empty_by_default(self, app):
        assert app._page.sidebar == []

    async def test_app_items_come_before_dashboard_views(self, app):
        item, view = pn.pane.Markdown("app"), pn.pane.Markdown("filter")
        app._set_sidebar_views([view])
        app.sidebar = [item]
        assert app._page.sidebar == [item, view]
        app._set_sidebar_views([])
        assert app._page.sidebar == [item]
        app.sidebar = []
        assert app._page.sidebar == []


class TestAppModes:
    async def test_edit_request_sets_the_url(self, app):
        _open(app)
        app._on_dashboard_bar_mode("edit")
        assert app._editor.editable
        assert pn.state.location.search == "?edit=true"
        # Sharing is an edit action.
        assert app._share_button.visible

    async def test_view_request_without_changes(self, app):
        _open(app, edit=True)
        app._on_dashboard_bar_mode("view")
        assert not app._editor.editable
        assert pn.state.location.search == ""
        assert not app._share_button.visible

    async def test_view_request_with_changes_asks(self, app):
        model = _open(app, edit=True)
        app._editor.add_component("Analytics/selector")
        app._on_dashboard_bar_mode("view")
        assert app._unsaved_dialog.open
        assert app._pending_navigation == (f"{ASSET_ROUTE_PREFIX}{model.asset_id}", "")
        assert app._editor.editable

    async def test_the_phone_menu_shares_while_the_share_button_shows(self, app):
        _open(app)
        bar = app._editor._dashboard_bar
        assert bar.on_share is None
        app._on_dashboard_bar_mode("edit")
        assert bar.on_share == app._share_current_dashboard
        app._show_view_mode()
        assert bar.on_share is None
        # Someone who may edit but not administer the dashboard may not share it.
        app._dashboard_rights = lambda _dashboard: (False, True)
        app._show_edit_mode()
        assert app._editor.editable
        assert bar.on_share is None

    async def test_bar_routes_through_the_app(self, app):
        assert app._editor._dashboard_bar.on_mode == app._on_dashboard_bar_mode

    async def test_view_mode_is_read_only_for_viewers(self, app):
        _open(app)
        app._dashboard_rights = lambda _dashboard: (False, False)
        app._show_view_mode()
        assert app._editor.read_only
        assert not app._share_button.visible
        bar = app._editor._dashboard_bar
        assert bar.edit_button not in bar.shown(bar.actions)

    async def test_components_route_starts_from_an_empty_canvas(self, app):
        _open(app)
        app._editor.add_component("Analytics/selector")
        app._dirty = False
        pn.state.location.pathname = COMPONENTS_ROUTE
        await app._load_page_layout()
        assert app._editor._tile_items == []


class TestSidebarSections:
    async def test_default_sections_has_dashboards_and_reports(self, app):
        assert [section.id for section in app.sections] == ["dashboards", "reports"]
        dashboards, reports = app.sections
        assert (dashboards.label, dashboards.icon, dashboards.route) == (
            "Dashboards",
            "space_dashboard",
            "dashboards",
        )
        assert (reports.label, reports.icon, reports.route) == (
            "Reports",
            "description",
            "reports",
        )

    async def test_registering_second_section_orders_and_lists_items_per_user(self, tmp_path):
        previous = pn.state._location
        pn.state._location = FakeLocation()
        try:
            with project_package(tmp_path) as (project_dir, package):
                store = AssetStore(tmp_path / "test.db")
                seen_contexts: list[SidebarContext] = []

                def list_reports(ctx: SidebarContext):
                    seen_contexts.append(ctx)
                    return [
                        SidebarItem(
                            title=f"{ctx.user.user}'s weekly",
                            url="/Analytics/page",
                            subtitle=f"Owner: {ctx.user.user}",
                        ),
                    ]

                reports = SidebarSection(
                    id="reports",
                    label="Reports",
                    icon="assessment",
                    order=10,
                    items=list_reports,
                )
                data = SidebarSection(
                    id="data",
                    label="Data",
                    icon="storage",
                    order=20,
                    items=lambda _ctx: [SidebarItem(title="Tables", url="/data/tables")],
                )
                app = FlowDashApp(
                    project_dir=project_dir, package=package, store=store, sections=[data, reports]
                )

                assert seen_contexts and seen_contexts[-1].app is app
                assert seen_contexts[-1].user == app._identity
                assert seen_contexts[-1].section == reports
                assert [s.id for s in app.sections] == ["dashboards", "reports", "data"]
                keys = [item["key"] for item in app._shell.rail_items()]
                assert keys == [
                    "home",
                    "dashboards",
                    "reports",
                    "data",
                    "components",
                    "pages",
                    "help",
                ]

                pinned = SidebarSection(
                    id="pinned",
                    label="Pinned",
                    icon="push_pin",
                    order=-1,
                    path="/pinned",
                )
                app.add_section(pinned)
                assert [s.id for s in app.sections] == ["pinned", "dashboards", "reports", "data"]
                assert [item["key"] for item in app._shell.rail_items()][:5] == [
                    "home",
                    "pinned",
                    "dashboards",
                    "reports",
                    "data",
                ]

                app._identity = Identity(user="alice")
                app.refresh_sections("reports")
                rail_by_key = {item["key"]: item for item in app._shell.rail_items()}
                assert rail_by_key["reports"]["items"] == [
                    {
                        "label": "alice's weekly",
                        "icon": None,
                        "path": "/Analytics/page",
                        "secondary": "Owner: alice",
                    }
                ]
                drawer_by_key = {item["key"]: item for item in app._shell._nav_list.items}
                assert drawer_by_key["reports"]["selectable"] is False
                assert drawer_by_key["reports"]["items"][0]["secondary"] == "Owner: alice"

                app._identity = Identity(user="bob")
                app.refresh_sections("reports")
                rail_by_key = {item["key"]: item for item in app._shell.rail_items()}
                assert rail_by_key["reports"]["items"][0]["label"] == "bob's weekly"
                assert rail_by_key["reports"]["items"][0]["secondary"] == "Owner: bob"

                removed = app.remove_section("pinned")
                assert removed is pinned
                assert "pinned" not in [item["key"] for item in app._shell.rail_items()]
        finally:
            pn.state._location = previous

    async def test_assigning_sections_normalizes_dedupes_and_keeps_builtins(self, app):
        first = SidebarSection(id="reports", label="Old Reports", icon="assessment", order=20)
        second = SidebarSection(id="reports", label="Reports", icon="assessment", order=10)
        data = SidebarSection(id="data", label="Data", icon="storage", order=30, path="/data")

        app.sections = [data, first, second]

        assert [s.id for s in app.sections] == ["dashboards", "reports", "data"]
        assert app.sections[1].label == "Reports"
        assert [i["key"] for i in app._shell.rail_items()][:4] == [
            "home",
            "dashboards",
            "reports",
            "data",
        ]

        # An invalid assignment rolls back atomically, leaving previous sections and the rail intact.
        before_sections = list(app.sections)
        before_rail_keys = [i["key"] for i in app._shell.rail_items()]
        clashing = SidebarSection(
            id="analytics_ext",
            label="Analytics",
            icon="analytics",
            route="Analytics",
            view=lambda _ctx, _p: "",
        )
        with pytest.raises(ValueError, match="clashes with registry page section"):
            app.sections = [clashing]
        assert list(app.sections) == before_sections
        assert [i["key"] for i in app._shell.rail_items()] == before_rail_keys
        assert "reports" in _rail_keys(app)

    async def test_visible_predicate_receives_context_and_hides_section(self, app):
        seen: list[SidebarContext] = []

        def is_visible(ctx: SidebarContext) -> bool:
            seen.append(ctx)
            return ctx.app.is_admin or "analysts" in ctx.user.groups

        restricted = SidebarSection(
            id="catalog",
            label="Data",
            icon="storage",
            order=15,
            items=lambda _ctx: [SidebarItem(title="Sources", url="/catalog/sources")],
            visible=is_visible,
        )
        app._is_admin = False
        app._identity = Identity(user="viewer", groups=frozenset())
        app.add_section(restricted)

        assert seen and seen[-1].app is app and seen[-1].section == restricted
        assert "catalog" not in [item["key"] for item in app._shell.rail_items()]
        assert "catalog" not in _rail_keys(app)
        assert "catalog" not in [item["key"] for item in app._shell._nav_list.items]

        app._is_admin = True
        app.refresh_sections("catalog")

        assert "catalog" in [item["key"] for item in app._shell.rail_items()]
        assert "catalog" in _rail_keys(app)
        assert "catalog" in [item["key"] for item in app._shell._nav_list.items]

    async def test_new_action_receives_context_and_supports_routes(self, app):
        received: list[SidebarContext] = []
        reports = SidebarSection(
            id="reports",
            label="Reports",
            icon="assessment",
            order=10,
            items=lambda _ctx: [SidebarItem(title="Q1", url="/reports/q1")],
            new_action=SidebarAction(label="New report", action=lambda ctx: received.append(ctx)),
        )
        app.add_section(reports)
        assert _rail_item(app, "reports")["menu"][-1]["selectable"] is False

        rail_reports = next(i for i in app._shell.rail_items() if i["key"] == "reports")
        assert [i["label"] if i is not None else None for i in rail_reports["items"]] == [
            "Q1",
            None,
            "New report",
        ]
        app._shell._on_menu_item(rail_reports["items"][-1])
        assert len(received) == 1
        assert received[0].app is app and received[0].user == app._identity

        app._page.sidebar_open = True
        drawer_reports = next(i for i in app._shell._nav_list.items if i["key"] == "reports")
        app._shell._on_nav_list_click(drawer_reports["items"][-1])
        assert len(received) == 2
        assert not app._page.sidebar_open

        navigated = []
        app._request_navigation = lambda path, search="", **kw: navigated.append((path, search))
        route_section = SidebarSection(
            id="data",
            label="Data",
            icon="storage",
            order=20,
            new_action=SidebarAction(label="Add source", action="/data/new?kind=sql"),
        )
        app.add_section(route_section)
        rail_data = next(i for i in app._shell.rail_items() if i["key"] == "data")
        assert [i["label"] for i in rail_data["items"]] == ["Add source"]
        app._shell._on_menu_item(rail_data["items"][0])
        assert navigated == [("/data/new", "?kind=sql")]

    async def test_query_string_route_matching_and_breadcrumbs(self, app):
        reports = SidebarSection(
            id="reports",
            label="Reports",
            icon="assessment",
            order=10,
            route="reports",
            view=lambda ctx, subpath: f"view:{subpath}",
            items=lambda _ctx: [
                SidebarItem(title="Q1 report", url="/reports/view?id=q1"),
                SidebarItem(title="Q2 report", url="/reports/view?id=q2"),
                SidebarItem(title="Overview", url="/reports/overview"),
            ],
        )
        app.add_section(reports)
        reports_idx = next(
            i for i, item in enumerate(app._shell._nav_list.items) if item["key"] == "reports"
        )

        # Exact path + query matches distinguish q1 from q2.
        app._shell.sync("/reports/view?id=q2")
        assert app._shell._active() == "reports"
        assert app._shell._nav_list.active == (reports_idx, 1)
        assert app._shell.crumbs() == [
            Crumb("Reports", "/reports"),
            Crumb("Q2 report"),
        ]

        app._shell.sync("/reports/view", "?id=q1")
        assert app._shell._nav_list.active == (reports_idx, 0)
        assert app._shell.crumbs() == [
            Crumb("Reports", "/reports"),
            Crumb("Q1 report"),
        ]

        # Path-only fallback matches a query-less item when extra query params appear.
        app._shell.sync("/reports/overview?tab=details")
        assert app._shell._nav_list.active == (reports_idx, 2)
        assert app._shell.crumbs() == [
            Crumb("Reports", "/reports"),
            Crumb("Overview"),
        ]

        # Unknown query on a path with only query-specific items highlights neither item.
        app._shell.sync("/reports/view?id=unknown")
        assert app._shell._active() == "reports"
        assert app._shell._nav_list.active is None
        assert app._shell.crumbs() == [Crumb("Reports")]

    async def test_refresh_sections_updates_cache_without_requerying_on_navigation(self, app):
        store_items = [SidebarItem(title="Q1", url="/reports/q1")]
        calls = 0

        def list_reports(_ctx: SidebarContext):
            nonlocal calls
            calls += 1
            return list(store_items)

        reports = SidebarSection(
            id="reports",
            label="Reports",
            icon="assessment",
            order=10,
            items=list_reports,
        )
        app.add_section(reports)
        assert calls == 1

        # Calling rail_items() and sync() uses cached items and does not mutate state.
        before_cache = dict(app._shell._section_items_cache)
        _ = app._shell.rail_items()
        app._shell.sync("/reports/q1")
        app._shell.sync("/components")
        assert calls == 1
        assert app._shell._section_items_cache == before_cache

        # A new item added later appears once refresh_sections() is called.
        store_items.append(SidebarItem(title="Q2", url="/reports/q2"))
        app.refresh_sections("reports")
        assert calls == 2
        assert [i["label"] for i in _rail_item(app, "reports")["menu"]] == ["Q1", "Q2"]
        drawer_reports = next(i for i in app._shell._nav_list.items if i["key"] == "reports")
        assert [i["label"] for i in drawer_reports["items"]] == ["Q1", "Q2"]

        # Opening the rail menu or narrow drawer also re-fetches fresh items.
        store_items.append(SidebarItem(title="Q3", url="/reports/q3"))
        app._shell._on_rail_click(_rail_item(app, "reports"))
        assert calls == 3
        assert [i["label"] for i in _rail_item(app, "reports")["menu"]] == [
            "Q1",
            "Q2",
            "Q3",
        ]

        # Opening the desktop sidebar (narrow=False) must not re-fetch sections.
        from panel.util import edit_readonly

        store_items.append(SidebarItem(title="Q4", url="/reports/q4"))
        assert not app._shell.narrow
        app._page.sidebar_open = True
        assert calls == 3
        app._page.sidebar_open = False

        # Opening the narrow-screen drawer (narrow=True) re-fetches fresh items.
        with edit_readonly(app._page):
            app._page.breakpoint = "xs"
        app._page.sidebar_open = True
        assert calls == 4
        assert [i["label"] for i in _rail_item(app, "reports")["menu"]] == [
            "Q1",
            "Q2",
            "Q3",
            "Q4",
        ]

    async def test_cross_section_exact_match_beats_earlier_queryless_fallback(self, app):
        sec_a = SidebarSection(
            id="sec_a",
            label="Section A",
            icon="folder",
            order=10,
            items=lambda _ctx: [SidebarItem(title="All views", url="/shared/view")],
        )
        sec_b = SidebarSection(
            id="sec_b",
            label="Section B",
            icon="assessment",
            order=20,
            items=lambda _ctx: [SidebarItem(title="Scoped view", url="/shared/view?scope=b")],
        )
        app.add_section(sec_a)
        app.add_section(sec_b)
        a_idx = next(
            i for i, item in enumerate(app._shell._nav_list.items) if item["key"] == "sec_a"
        )
        b_idx = next(
            i for i, item in enumerate(app._shell._nav_list.items) if item["key"] == "sec_b"
        )

        app._shell.sync("/shared/view?scope=b")
        assert app._shell._active() == "sec_b"
        assert app._shell._nav_list.active == (b_idx, 0)
        assert app._shell.crumbs() == [
            Crumb("Section B"),
            Crumb("Scoped view"),
        ]

        app._shell.sync("/shared/view?scope=other")
        assert app._shell._active() == "sec_a"
        assert app._shell._nav_list.active == (a_idx, 0)
        assert app._shell.crumbs() == [Crumb("Section A"), Crumb("All views")]

    async def test_ctx_navigate_opens_external_urls_in_browser(self, app):
        internal: list[tuple[str, str]] = []
        external: list[str] = []
        app._request_navigation = lambda path, search="", **kw: internal.append((path, search))
        app._shell.open_url = lambda url: external.append(url)

        ctx = app._sidebar_context(app.sections[0])
        ctx.navigate("https://example.com/docs?v=1")
        ctx.navigate("http://example.org/help")
        ctx.navigate("/reports/q4?tab=2")

        assert external == ["https://example.com/docs?v=1", "http://example.org/help"]
        assert internal == [("/reports/q4", "?tab=2")]

    async def test_ctx_still_admin_rechecks_live_admin_status(self, app):
        app._is_admin = True
        live = [True]
        app._still_admin = lambda: live[0]
        ctx = app._sidebar_context(app.sections[0])

        assert ctx.is_admin is True
        assert ctx.still_admin() is True

        live[0] = False
        assert ctx.is_admin is True
        assert ctx.still_admin() is False

    async def test_build_routes_accepts_callable_sections_and_rejects_clashes(self, tmp_path):
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            reports = SidebarSection(
                id="reports",
                label="Reports",
                icon="assessment",
                route="reports",
                view=lambda _ctx, subpath: f"body:{subpath}",
            )
            routes = FlowDashApp.build_routes(
                project_dir=project_dir, package=package, store=store, sections=lambda: [reports]
            )
            app = routes["/"]()
            assert app._is_route("/reports")
            assert app._is_route("/reports/2026/q4")

            clashing = SidebarSection(
                id="analytics_ext",
                label="Analytics",
                icon="analytics",
                route="Analytics",
                view=lambda _ctx, _p: "clash",
            )
            with pytest.raises(ValueError, match="clashes with registry page section"):
                FlowDashApp.build_routes(
                    project_dir=project_dir, package=package, store=store, sections=[clashing]
                )

            nested = SidebarSection(
                id="sub_reports",
                label="Sub Reports",
                icon="assessment",
                route="reports/sub",
                view=lambda _ctx, _p: "nested",
            )
            with pytest.raises(ValueError, match="overlaps with section"):
                FlowDashApp.build_routes(
                    project_dir=project_dir,
                    package=package,
                    store=store,
                    sections=[reports, nested],
                )

    async def test_callable_path_switches_between_direct_link_and_menu(self, app):
        use_landing = [True]
        seen_ctx: list[SidebarContext] = []

        def resolve_path(ctx: SidebarContext) -> str | None:
            seen_ctx.append(ctx)
            return "/catalog" if use_landing[0] else None

        catalog = SidebarSection(
            id="catalog",
            label="Data",
            icon="storage",
            order=20,
            path=resolve_path,
            items=lambda _ctx: [SidebarItem(title="Tables", url="/catalog/tables")],
        )
        app.add_section(catalog)

        assert seen_ctx and seen_ctx[-1].app is app and seen_ctx[-1].section == catalog
        rail_cat = next(i for i in app._shell.rail_items() if i["key"] == "catalog")
        assert rail_cat["path"] == "/catalog"
        assert "items" not in rail_cat

        use_landing[0] = False
        app.refresh_sections("catalog")
        rail_cat = next(i for i in app._shell.rail_items() if i["key"] == "catalog")
        assert "path" not in rail_cat
        assert [i["label"] for i in rail_cat["items"]] == ["Tables"]

    async def test_section_route_serves_view_and_stays_out_of_pages(self, tmp_path):
        previous = pn.state._location
        pn.state._location = FakeLocation()
        try:
            with project_package(tmp_path) as (project_dir, package):
                store = AssetStore(tmp_path / "test.db")
                seen: list[tuple[str, str]] = []

                def report_view(ctx: SidebarContext, subpath: str):
                    seen.append((ctx.user.user, subpath))
                    return pn.pane.Markdown(f"Report body: {subpath or 'index'}")

                reports = SidebarSection(
                    id="reports",
                    label="Reports",
                    icon="assessment",
                    order=10,
                    route="reports",
                    view=report_view,
                    items=lambda _ctx: [SidebarItem(title="Q4 Report", url="/reports/q4")],
                )
                routes = FlowDashApp.build_routes(
                    project_dir=project_dir, package=package, store=store, sections=[reports]
                )
                assert list(routes) == ["/"]

                pn.state.location.pathname = "/reports/q4"
                app = routes["/"]()
                assert app._is_route("/reports/q4")
                # Section routes never appear in Pages.
                pages_entry = next(i for i in app._shell.rail_items() if i["key"] == "pages")
                assert all("/reports" not in i["path"] for i in pages_entry["items"] if i)

                await app._load_page_layout()
                assert seen[-1] == (app._identity.user, "q4")
                assert app._shell._active() == "reports"
                assert app._shell.crumbs() == [
                    Crumb("Reports", "/reports"),
                    Crumb("Q4 Report"),
                ]

                pn.state.location.pathname = "/reports"
                await app._load_page_layout()
                assert seen[-1] == (app._identity.user, "")
                assert app._shell.crumbs() == [Crumb("Reports")]

                # Hidden section refuses direct route access.
                secret_called = []
                secret = SidebarSection(
                    id="secret",
                    label="Secret",
                    icon="lock",
                    route="secret",
                    view=lambda _ctx, _p: secret_called.append(True) or "classified",
                    visible=lambda _ctx: False,
                )
                app.add_section(secret)
                pn.state.location.pathname = "/secret/top"
                await app._load_page_layout()
                assert secret_called == []
                assert "flowdash-empty-state" in app._page.main[0][0].css_classes
        finally:
            pn.state._location = previous

    async def test_bad_extension_items_are_logged_and_skipped(self, app, caplog):
        broken = SidebarSection(
            id="broken",
            label="Broken",
            icon="warning",
            order=30,
            items=lambda _ctx: [
                SidebarItem(title="Valid", url="/valid"),
                {"title": "Not a SidebarItem"},  # type: ignore[list-item]
            ],
        )
        with caplog.at_level("WARNING", logger="panel_flowdash"):
            app.add_section(broken)

        rail_broken = next(i for i in app._shell.rail_items() if i["key"] == "broken")
        assert [i["label"] for i in rail_broken["items"]] == ["Valid"]
        assert "Skipping invalid item" in caplog.text

    async def test_section_spec_validation_and_reserved_ids(self, app):
        with pytest.raises(ValueError, match="title"):
            SidebarItem(title=" ", url="/x")
        with pytest.raises(ValueError, match="url"):
            SidebarItem(title="X", url="")
        with pytest.raises(TypeError, match="callable or a route"):
            SidebarAction(label="New", action=123)  # type: ignore[arg-type]
        for bad_id in ("", " ", "my reports", "reports.v1", "-bad", "a/b"):
            with pytest.raises(ValueError, match="id"):
                SidebarSection(id=bad_id, label="X", icon="star")
        for reserved_id in sorted(RESERVED_SECTION_IDS):
            with pytest.raises(ValueError, match="reserved"):
                SidebarSection(id=reserved_id, label="X", icon="star")
        with pytest.raises(ValueError, match="static 'path'"):
            SidebarSection(
                id="combo",
                label="Combo",
                icon="star",
                path="/combo",
                items=lambda _ctx: [],
            )
        with pytest.raises(ValueError, match=r"route and SidebarSection\.view"):
            SidebarSection(id="only_route", label="R", icon="star", route="r")
        with pytest.raises(ValueError, match=r"route and SidebarSection\.view"):
            SidebarSection(id="only_view", label="V", icon="star", view=lambda _c, _p: "hi")
        for reserved_route in (
            "admin/extra",
            "static",
            "static/assets",
            "login",
            "logout",
            "ws",
            "metadata",
            "autoload.js",
        ):
            with pytest.raises(ValueError, match="reserved route prefix"):
                SidebarSection(
                    id="bad_route",
                    label="B",
                    icon="star",
                    route=reserved_route,
                    view=lambda _c, _p: "",
                )
        with pytest.raises(ValueError, match="clashes with registry page section"):
            app.add_section(
                SidebarSection(
                    id="analytics_ext",
                    label="Analytics",
                    icon="analytics",
                    route="Analytics",
                    view=lambda _c, _p: "",
                )
            )
        with pytest.raises(TypeError, match="SidebarSection"):
            app.add_section("not-a-section")  # type: ignore[arg-type]


class TestBreadcrumbTrail:
    async def test_admin_lists_its_sections_in_the_navs_groups(self, app):
        app._is_admin = True
        app._still_admin = lambda: True
        app._admin_view("/admin/theme")
        app._shell.sync("/admin/theme")
        admin, section = app._shell.segments()
        assert (admin.label, admin.path) == ("Admin", "/admin")
        assert [i["label"] for i in admin.items] == [
            "Dashboards",
            "Reports",
            "Components",
            "Pages",
            "Admin",
        ]
        assert [i["label"] for i in admin.items if i["current"]] == ["Admin"]
        assert section.label == "Theme"
        current = [i for i in section.items if i["current"]]
        assert [i["label"] for i in current] == ["Theme"]
        assert section.items[0]["group"] == "App"
        assert all(i["path"].startswith("/admin/") for i in section.items)

    async def test_admin_without_rights_is_no_access(self, app):
        app._is_admin = False
        app._shell.sync("/admin/theme")
        assert app._shell.crumbs() == [Crumb("No access")]

    async def test_a_refused_asset_says_no_access(self, app):
        pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}missing"
        app._load_dashboard_sync("missing")
        assert app._shell.crumbs() == [Crumb("No access")]

    async def test_a_path_below_a_list_page_is_not_found(self, app):
        app._shell.sync("/reports/nothing")
        assert app._shell.crumbs() == [Crumb("Reports", "/reports"), Crumb("Page not found")]
        app._shell.sync("/reports")
        assert app._shell.crumbs() == [Crumb("Reports")]

    async def test_a_section_names_the_places_inside_it(self, app):
        seen = []

        def crumbs(ctx, subpath, query):
            seen.append((ctx.section.id, subpath, query))
            metrics = [
                BreadcrumbItem("CO2", "/data/metrics/co2", meta="t", group="Emissions"),
                BreadcrumbItem("Renewables", "/data/metrics/renewables"),
            ]
            return [
                BreadcrumbSegment("Metrics", "/data/metrics"),
                BreadcrumbSegment("Renewables", "/data/metrics/renewables", items=metrics),
            ]

        app.add_section(
            SidebarSection(
                id="data",
                label="Data",
                icon="storage",
                route="data",
                view=lambda c, p: p,
                crumbs=crumbs,
            )
        )
        app._shell.sync("/data/metrics/renewables", "?unit=t")
        assert seen[-1] == ("data", "metrics/renewables", "unit=t")
        assert app._shell.crumbs() == [
            Crumb("Data", "/data"),
            Crumb("Metrics", "/data/metrics"),
            Crumb("Renewables"),
        ]
        data, metrics, current = app._shell.breadcrumb.segments
        assert [i["label"] for i in data["menu"]["items"]] == [
            "Dashboards",
            "Reports",
            "Data",
            "Components",
            "Pages",
        ]
        assert [i["label"] for i in data["menu"]["items"] if i["current"]] == ["Data"]
        assert metrics["menu"] is None
        rows = current["menu"]["items"]
        assert [(r["label"], r["current"], r["meta"], r["group"]) for r in rows] == [
            ("CO2", False, "t", "Emissions"),
            ("Renewables", True, None, None),
        ]

    async def test_a_failing_section_hook_falls_back_to_the_section(self, app, caplog):
        def crumbs(ctx, subpath, query):
            raise RuntimeError("boom")

        app.add_section(
            SidebarSection(
                id="data",
                label="Data",
                icon="storage",
                route="data",
                view=lambda c, p: p,
                crumbs=crumbs,
            )
        )
        app._shell.sync("/data/metrics")
        assert app._shell.crumbs() == [Crumb("Data")]
        assert "crumbs callable failed" in caplog.text

    @pytest.mark.parametrize("search", ["", "?view=browse"])
    async def test_the_ask_home_is_the_root_whichever_view_it_shows(self, app, search):
        app.home = "explore"
        app._shell.sync("/", search)
        assert app._shell.crumbs() == []

    async def test_edit_mode_makes_the_trail_compact(self, app):
        _open(app, "Plant", edit=True)
        assert app._shell.breadcrumb.compact
        current = app._shell.breadcrumb.segments[-1]["menu"]["items"][0]
        assert (current["label"], current["meta"], current["current"]) == (
            "Plant",
            "Editing",
            True,
        )

    async def test_replacement_dashboards_section_controls_the_dashboard_menu(self, app):
        first = _open(app, "First")
        second = _open(app, "Second")
        _open(app, "Hidden")
        first.updated_at = datetime.now(UTC)
        second.updated_at = datetime.now(UTC) - timedelta(days=2)
        app.add_section(
            SidebarSection(
                id="dashboards",
                label="Certified",
                icon="verified",
                order=0,
                items=lambda _ctx: [
                    SidebarItem(
                        title="Curated Second",
                        url=f"{ASSET_ROUTE_PREFIX}{second.asset_id}",
                        subtitle="Approved",
                        icon="verified",
                    ),
                    SidebarItem(
                        title="Curated First",
                        url=f"{ASSET_ROUTE_PREFIX}{first.asset_id}",
                    ),
                    SidebarItem(title="External docs", url="https://example.com/docs"),
                ],
            )
        )
        pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{first.asset_id}"
        app._load_dashboard_sync(first.asset_id)
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{first.asset_id}")
        menu = app._shell.breadcrumb.segments[-1]["menu"]
        assert [(i["label"], i["current"], i["meta"], i["icon"]) for i in menu["items"]] == [
            ("Curated Second", False, "Approved", "verified"),
            ("Curated First", True, None, None),
        ]
        app._show_edit_mode()
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{first.asset_id}")
        edit_items = app._shell.breadcrumb.segments[-1]["menu"]["items"]
        assert [i["meta"] for i in edit_items] == ["Approved", "Editing"]

    async def test_asset_menus_hide_other_users_private_dashboards_and_chats(self, tmp_path):
        previous = pn.state._location
        pn.state._location = FakeLocation()
        try:
            with project_package(tmp_path) as (project_dir, package):
                store = AssetStore(tmp_path / "access.db")
                alice_private = store.create_asset("alice", "Alice Private")
                alice_shared = store.create_asset("alice", "Alice Shared")
                store.set_permission(
                    alice_shared.asset_id, Permission(allow_users=frozenset({"bob"}))
                )
                alice_chat = store.create_asset("alice", "Alice Chat", kind=CHAT_KIND)
                bob_dash = store.create_asset("bob", "Bob Dash")
                bob_chat = store.create_asset("bob", "Bob Chat", kind=CHAT_KIND)

                bob_id = Identity(user="bob", oauth_user="bob")
                app = FlowDashApp(
                    project_dir=project_dir,
                    package=package,
                    store=store,
                    chats=True,
                    auth_config=AuthConfig(default_allow=False),
                )
                app._identity = bob_id

                pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{bob_dash.asset_id}"
                app._load_dashboard_sync(bob_dash.asset_id)
                app._shell.sync(f"{ASSET_ROUTE_PREFIX}{bob_dash.asset_id}")
                dash_labels = {
                    i["label"] for i in app._shell.breadcrumb.segments[-1]["menu"]["items"]
                }
                assert dash_labels == {"Bob Dash", "Alice Shared"}
                assert alice_private.title not in dash_labels
                assert alice_chat.title not in dash_labels
                assert bob_chat.title not in dash_labels

                pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{bob_chat.asset_id}"
                app._load_dashboard_sync(bob_chat.asset_id)
                app._shell.sync(f"{ASSET_ROUTE_PREFIX}{bob_chat.asset_id}")
                chat_labels = {
                    i["label"] for i in app._shell.breadcrumb.segments[-1]["menu"]["items"]
                }
                assert chat_labels == {"Bob Chat"}
                assert alice_chat.title not in chat_labels
        finally:
            pn.state._location = previous

    async def test_breadcrumb_hrefs_include_server_prefix_and_root_path(self, app, monkeypatch):
        model = _open(app, "Plant")
        doc = Document()
        monkeypatch.setattr(pn.state.param._base_url, "readonly", False)
        monkeypatch.setattr(pn.state.param._base_url, "constant", False)
        with set_curdoc(doc):
            monkeypatch.setattr(pn.state, "_base_url", "/proxy")
            monkeypatch.setitem(pn.state._base_urls, doc, "/dash/")
            app._shell.sync(f"{ASSET_ROUTE_PREFIX}{model.asset_id}")
            dashboards, current = app._shell.breadcrumb.segments
            assert dashboards["href"] == "/proxy/dash/dashboards"
            assert dashboards["menu"]["items"][0]["href"] == "/proxy/dash/dashboards"
            assert current["href"] == f"/proxy/dash{ASSET_ROUTE_PREFIX}{model.asset_id}"
            assert (
                current["menu"]["items"][0]["href"]
                == f"/proxy/dash{ASSET_ROUTE_PREFIX}{model.asset_id}"
            )
            dash_node = app._shell.breadcrumb.items[0]
            assert dash_node["href"] == "/proxy/dash/dashboards"
            assert (
                dash_node["items"][0]["href"] == f"/proxy/dash{ASSET_ROUTE_PREFIX}{model.asset_id}"
            )

            monkeypatch.setattr(pn.state, "_base_url", "/")
            monkeypatch.setitem(pn.state._base_urls, doc, "/dash/")
            app._shell.sync(COMPONENTS_ROUTE)
            assert app._shell.breadcrumb.segments[0]["href"] == f"/dash{COMPONENTS_ROUTE}"

    async def test_refused_asset_clears_when_opened_later(self, app):
        app.auth_config = AuthConfig(default_allow=False)
        model = app.store.create_asset("alice", "Secret")
        app._identity = Identity(user="bob", oauth_user="bob")
        pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        app._load_dashboard_sync(model.asset_id)
        assert app._refused_asset == model.asset_id
        assert app._shell.crumbs() == [Crumb("No access")]

        app.store.set_permission(model.asset_id, Permission(allow_users=frozenset({"bob"})))
        app._load_dashboard_sync(model.asset_id)
        assert app._refused_asset is None
        assert app._shell.crumbs() == [Crumb("Dashboards", "/dashboards"), Crumb("Secret")]

    async def test_pathless_ancestor_navigates_up_and_pathless_current_is_noop(self, app):
        calls = []
        app._request_navigation = lambda path, search="", **kw: calls.append(path)

        pn.state.location.pathname = "/Analytics/page"
        app._shell.sync("/Analytics/page")
        # Top-level destinations are [Dashboards, Reports, Components, Pages]; Pages is index 3.
        assert app._shell.breadcrumb.active == (3, 0)
        # Clicking pathless "Pages" ancestor falls back to Home ("/").
        app._shell.breadcrumb.widget._handle_msg({"type": "click", "item": [3], "path": [3]})
        assert calls == ["/"]
        # Route did not change, so active/path stay reconciled on the real trail.
        assert app._shell.breadcrumb.active == (3, 0)
        assert app._shell.breadcrumb.widget.path == (3, 0)

        calls.clear()
        pn.state.location.pathname = "/nowhere"
        app._shell.sync("/nowhere")
        assert app._shell.breadcrumb.active == (0,)
        # Clicking pathless current "Page not found" does nothing.
        app._shell.breadcrumb.widget._handle_msg({"type": "click", "item": [0], "path": [0]})
        assert calls == []
        assert app._shell.breadcrumb.active == (0,)

    async def test_hook_omitting_current_from_siblings_keeps_segment_label(self, app):
        def crumbs(_ctx, _subpath, _query):
            return [
                BreadcrumbSegment(
                    "Orphan",
                    "/data/orphan",
                    items=[BreadcrumbItem("Other", "/data/other")],
                )
            ]

        app.add_section(
            SidebarSection(
                id="data",
                label="Data",
                icon="storage",
                route="data",
                view=lambda c, p: p,
                crumbs=crumbs,
            )
        )
        app._shell.sync("/data/orphan")
        # Top-level items are [Dashboards, Reports, Data, Components, Pages].
        data_node = app._shell.breadcrumb.items[2]
        assert data_node["label"] == "Data"
        assert data_node["icon"] == "storage"
        assert [i["label"] for i in data_node["items"]] == ["Orphan", "Other"]
        assert app._shell.breadcrumb.active == (2, 0)

    async def test_batched_editor_editable_and_fullscreen_update_renders_breadcrumb(self, app):
        _open(app, "Plant")
        assert not app._shell.breadcrumb.compact
        assert app._shell.breadcrumb.visible
        app._editor.fullscreen = True
        assert not app._shell.breadcrumb.visible
        # Toggling both in one param.update passes two events to the watcher.
        app._editor.param.update(editable=True, fullscreen=False)
        assert app._shell.breadcrumb.compact
        assert app._shell.breadcrumb.visible
        app._editor.param.update(editable=False, fullscreen=True)
        assert not app._shell.breadcrumb.compact
        assert not app._shell.breadcrumb.visible

    async def test_direct_widget_active_change_reconciles_to_expected_trail(self, app):
        pn.state.location.pathname = "/Analytics/page"
        app._shell.sync("/Analytics/page")
        widget = app._shell.breadcrumb.widget
        assert widget.active == (3, 0)
        widget.active = (0,)
        assert widget.active == (3, 0)
        assert widget.path == (3, 0)
        widget.param.update(active=(3,), path=(3,))
        assert widget.active == (3, 0)
        assert widget.path == (3, 0)

    async def test_a_trail_the_browser_changed_is_not_put_back_before_its_click(
        self, app, monkeypatch
    ):
        # The click that changed it follows and may navigate there; putting the
        # old trail back first would show it for a moment.
        pn.state.location.pathname = "/Analytics/page"
        app._shell.sync("/Analytics/page")
        breadcrumb = app._shell.breadcrumb
        later = []
        doc = SimpleNamespace(
            session_context=object(),
            add_timeout_callback=lambda callback, ms: later.append(callback),
        )
        monkeypatch.setattr(type(pn.state), "curdoc", property(lambda _self: doc))
        breadcrumb.widget.active = (0,)
        assert breadcrumb.widget.active == (0,)
        monkeypatch.undo()
        # Nothing navigated, so the trail goes back once the click had its turn.
        (reconcile,) = later
        reconcile()
        assert breadcrumb.widget.active == (3, 0)

    async def test_a_reconcile_scheduled_before_a_newer_selection_leaves_it(
        self, app, monkeypatch
    ):
        # Select B, the route syncs to B, select C: B's reconcile, firing before
        # C's click arrives, must not put B back over C.
        pn.state.location.pathname = "/Analytics/page"
        app._shell.sync("/Analytics/page")
        breadcrumb = app._shell.breadcrumb
        b_path = breadcrumb.items[1]["path"]
        timeouts, ticks = [], []
        doc = SimpleNamespace(
            session_context=object(),
            add_timeout_callback=lambda callback, ms: timeouts.append(callback),
            add_next_tick_callback=ticks.append,
        )

        def in_session(change):
            with monkeypatch.context() as patched:
                patched.setattr(type(pn.state), "curdoc", property(lambda _self: doc))
                change()

        in_session(lambda: breadcrumb.widget.param.update(active=(1,)))
        pn.state.location.pathname = b_path
        app._shell.sync(b_path)
        assert breadcrumb.widget.active == (1,)
        in_session(lambda: breadcrumb.widget.param.update(active=(2,)))
        on_b, on_c = timeouts
        on_b()
        assert breadcrumb.widget.active == (2,)
        # C's click is held back (nothing navigates), so the trail goes back to B.
        in_session(lambda: breadcrumb._on_click(None))
        on_c()
        assert breadcrumb.widget.active == (2,)
        (clicked,) = ticks
        clicked()
        assert breadcrumb.widget.active == (1,)

    async def test_top_level_menu_matches_rail_order_and_omits_home_and_help(self, app):
        app.add_section(
            SidebarSection(
                id="data",
                label="Data",
                icon="storage",
                order=50,
                route="data",
                view=lambda _c, _p: "",
            )
        )
        app._shell.sync("/dashboards")
        rail_labels = [
            item["label"]
            for item in app._shell.rail_items()
            if item["key"] not in {"home", "help"}
        ]
        (head,) = app._shell.breadcrumb.segments
        menu_items = head["menu"]["items"]
        assert [i["label"] for i in menu_items] == rail_labels
        assert "Home" not in [i["label"] for i in menu_items]
        assert "Help" not in [i["label"] for i in menu_items]
        # From another top-level page, Pages links to the first registered page.
        pages_item = next(i for i in menu_items if i["label"] == "Pages")
        assert pages_item["path"] == "/Analytics/page"
        assert pages_item["href"].endswith("/Analytics/page")

    async def test_top_level_menu_handles_menu_only_and_external_only_sections(self, app):
        app.add_section(
            SidebarSection(
                id="guides",
                label="Guides",
                icon="menu_book",
                order=50,
                items=lambda _ctx: [
                    SidebarItem(title="External docs", url="https://example.com/docs"),
                    SidebarItem(title="Getting started", url="/Analytics/page"),
                ],
            )
        )
        app.add_section(
            SidebarSection(
                id="links",
                label="Links",
                icon="open_in_new",
                order=55,
                items=lambda _ctx: [
                    SidebarItem(title="Status", url="https://status.example.com"),
                ],
            )
        )
        app.add_section(
            SidebarSection(
                id="empty_menu",
                label="Empty",
                icon="folder",
                order=56,
                items=lambda _ctx: [],
            )
        )
        app._shell.sync("/dashboards")
        (head,) = app._shell.breadcrumb.segments
        by_label = {item["label"]: item for item in head["menu"]["items"]}
        assert "Guides" in by_label
        assert by_label["Guides"]["path"] == "/Analytics/page"
        assert by_label["Guides"]["href"].endswith("/Analytics/page")
        assert "Links" not in by_label
        assert "Empty" not in by_label

    async def test_home_route_matches_shown_asset_kind(self, app):
        report = app.store.create_asset("local", "Board deck", kind="report")
        app._load_dashboard_sync(report.asset_id)
        app._shell.sync("/")
        assert app._shell.crumbs() == [Crumb("Reports", "/reports"), Crumb("Board deck")]

    async def test_admin_without_active_section_clears_current_row_path(self, app):
        app._is_admin = True
        app._admin_page = None
        app._shell.sync("/admin")
        (admin,) = app._shell.segments()
        assert admin.path is None
        current_rows = [item for item in admin.items if item["current"]]
        assert len(current_rows) == 1
        assert current_rows[0]["path"] is None
        assert current_rows[0]["href"] is None
        (active_idx,) = app._shell.breadcrumb.active
        admin_node = app._shell.breadcrumb.items[active_idx]
        assert admin_node["label"] == "Admin"
        assert admin_node["path"] is None
        assert "href" not in admin_node


class TestBreadcrumbSpec:
    def test_a_hook_needs_a_route(self):
        with pytest.raises(ValueError, match="needs a route"):
            SidebarSection(id="x", label="X", icon="star", crumbs=lambda c, p, q: [])

    def test_a_hook_must_be_callable(self):
        with pytest.raises(TypeError, match="crumbs must be callable"):
            SidebarSection(
                id="x", label="X", icon="star", route="x", view=lambda c, p: p, crumbs="nope"
            )

    def test_segments_and_items_are_checked(self):
        with pytest.raises(ValueError, match="label"):
            BreadcrumbSegment(" ")
        with pytest.raises(ValueError, match="url"):
            BreadcrumbItem("A", "")
        with pytest.raises(ValueError, match="external URL"):
            BreadcrumbItem("A", "https://example.com")
        with pytest.raises(ValueError, match="external URL"):
            BreadcrumbItem("A", "//example.com")
        with pytest.raises(ValueError, match="external URL"):
            BreadcrumbItem("A", "javascript:alert(1)")
        with pytest.raises(ValueError, match="external URL"):
            BreadcrumbItem("A", "mailto:a@b")
        with pytest.raises(ValueError, match="external URL"):
            BreadcrumbSegment("A", "http://example.com")
        with pytest.raises(ValueError, match="external URL"):
            BreadcrumbSegment("A", "javascript:alert(1)")
        with pytest.raises(TypeError, match="BreadcrumbItem"):
            BreadcrumbSegment("A", items=["B"])
        assert BreadcrumbSegment("A", items=[BreadcrumbItem("B", "/b")]).items == (
            BreadcrumbItem("B", "/b"),
        )


class TestIdleNavigationPaths:
    def test_the_selected_destinations_are_published_for_the_browser(self, app):
        app._shell.refresh("home")
        progress = app._navigation_progress
        assert "/" in progress.idle_paths
