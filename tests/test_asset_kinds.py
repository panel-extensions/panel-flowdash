"""Tests for turning kinds of asset off in Admin > General: chats, dashboards and reports."""

import sys
from types import SimpleNamespace

import panel as pn
import pytest

from panel_flowdash import app as app_module, project as project_module
from panel_flowdash.admin.sections import ASSET_KIND_KEYS, asset_kinds
from panel_flowdash.agent.exploration import ExplorationOps
from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.agent.tools import _while_dashboards_on
from panel_flowdash.app import ADMIN_ROUTE, ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    KINDS,
    REPORT_KIND,
    AssetStore,
)
from panel_flowdash.project import PROJECT_FILE, load_project
from panel_flowdash.ui.add_to_menu import AddToMenu
from panel_flowdash.ui.chat_dashboards import NEW_DASHBOARD, NEW_REPORT, _target_groups
from panel_flowdash.ui.chats import CHATS_SECTION_ID
from panel_flowdash.ui.home import HomePage
from panel_flowdash.ui.reports import REPORTS_SECTION_ID
from tests.test_admin import ADMINS
from tests.test_navigation import FakeLocation, _create_project


@pytest.fixture
def sections(monkeypatch):
    monkeypatch.setattr(project_module, "_SECTIONS", dict(project_module._SECTIONS))
    monkeypatch.setattr(project_module, "_entry_points_loaded", True)
    return project_module._SECTIONS


async def _no_layout():
    return None


@pytest.fixture
def make_app(tmp_path, sections, monkeypatch):
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    _create_project(tmp_path)
    sys.path.insert(0, str(tmp_path))
    previous = pn.state._location
    pn.state._location = FakeLocation()
    store = AssetStore(tmp_path / "test.db")

    async def make(general: str | None = None, **params):
        if general is not None:
            (tmp_path / PROJECT_FILE).write_text(f"general:\n{general}" if general else "")
            # The file is read again rather than the copy an earlier session loaded.
            app_module._SETTINGS_PROJECTS.clear()
        params.setdefault("auth_config", ADMINS)
        app = FlowDashApp(project_dir=tmp_path, store=store, notifications=False, **params)
        await app._ensure_components_loaded()
        app._load_page_layout = _no_layout
        return app

    try:
        yield make
    finally:
        pn.state._location = previous
        sys.path.remove(str(tmp_path))


class TestSetting:
    def test_every_kind_is_on_without_a_setting(self, tmp_path):
        (tmp_path / PROJECT_FILE).write_text("general:\n  tile_cards: false\n")
        assert asset_kinds(load_project(tmp_path / PROJECT_FILE)) == frozenset(KINDS)
        assert asset_kinds(None) == frozenset(KINDS)

    def test_a_kind_turned_off_is_left_out(self, tmp_path):
        (tmp_path / PROJECT_FILE).write_text("general:\n  reports: false\n  chats: true\n")
        kinds = asset_kinds(load_project(tmp_path / PROJECT_FILE))
        assert kinds == {DASHBOARD_KIND, CHAT_KIND}

    def test_turning_every_kind_off_is_refused_once(self, tmp_path, sections):
        path = tmp_path / PROJECT_FILE
        path.write_text("general:\n  chats: false\n  dashboards: false\n  reports: false\n")
        with pytest.raises(project_module.ProjectError) as raised:
            load_project(path).get("general")
        problems = raised.value.problems
        assert [p.message for p in problems] == ["Keep at least one kind of asset on."]
        assert problems[0].keys == ("chats",)

    async def test_admin_saves_a_switch_and_a_new_session_hides_the_kind(self, make_app, tmp_path):
        app = await make_app(home="explore")
        page = app._admin_view(f"{ADMIN_ROUTE}/general")
        form = page.view("general")
        assert all(form._widgets[key].value is True for key in ASSET_KIND_KEYS)
        form._widgets["reports"].value = False
        assert page.save("general")
        assert "general:\n  reports: false\n" in (tmp_path / PROJECT_FILE).read_text()
        # The admin's own session follows at once.
        assert REPORTS_SECTION_ID not in {s.id for s in app.sections}
        assert app._editor.asset_kinds == [DASHBOARD_KIND, CHAT_KIND]
        assert app._editor._dashboard_bar.on_standalone_report is None

        app = await make_app(home="explore")
        assert not app._kind_on(REPORT_KIND)
        assert app._kind_on(DASHBOARD_KIND) and app._kind_on(CHAT_KIND)
        assert app._editor.asset_kinds == [DASHBOARD_KIND, CHAT_KIND]

    async def test_admin_refuses_to_turn_the_last_kind_off(self, make_app, tmp_path):
        app = await make_app("  chats: false\n  reports: false\n")
        form = app._admin_view(f"{ADMIN_ROUTE}/general").view("general")
        form._widgets["dashboards"].value = False
        assert not form.save()
        assert form._row_errors["chats"] == "Keep at least one kind of asset on."
        assert "dashboards" not in (tmp_path / PROJECT_FILE).read_text()


class TestNavigation:
    async def test_the_rail_leaves_out_a_kind_turned_off(self, make_app):
        app = await make_app(home="explore")
        assert {CHATS_SECTION_ID, REPORTS_SECTION_ID} <= {s.id for s in app.sections}
        app = await make_app("  chats: false\n  reports: false\n", home="explore")
        assert [s.id for s in app.sections] == ["dashboards"]

    async def test_without_dashboards_browse_lists_no_dashboards_in_the_rail(self, make_app):
        app = await make_app("  dashboards: false\n")
        app.store.create_asset(app._user_id, "Fleet")
        section = app.sections[0]
        assert app._list_dashboard_items(app._sidebar_context(section)) == []
        assert [i["label"] for i in app._get_dashboard_menu_items()] == []

    async def test_its_pages_and_assets_go_home_with_a_notice(self, make_app, monkeypatch):
        app = await make_app("  reports: false\n", home="explore")
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        fleet = app.store.create_asset(app._user_id, "Fleet")
        assert app._turned_off_at("/reports") == REPORT_KIND
        assert app._turned_off_at(f"{ASSET_ROUTE_PREFIX}{report.asset_id}") == REPORT_KIND
        assert app._turned_off_at(f"{ASSET_ROUTE_PREFIX}{fleet.asset_id}") is None
        assert app._turned_off_at("/chats") is None
        assert app._turned_off_at("/browse") is None

        notices = []
        monkeypatch.setattr(app, "_notify", lambda *args, **kwargs: notices.append(args))
        pn.state.location.pathname = "/reports"
        await app._show_route()
        assert pn.state.location.pathname == "/"
        assert notices == [("info", "Reports are turned off in this app.")]

    async def test_assets_are_kept_and_come_back_when_turned_on(self, make_app, tmp_path):
        app = await make_app("  reports: false\n")
        app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        assert [m.title for m in app._build_launcher().assets] == []
        app = await make_app("")
        assert [m.title for m in app._build_launcher().assets] == ["Board deck"]


class TestBrowse:
    async def test_browse_leaves_out_the_kind_its_chip_and_new(self, make_app):
        app = await make_app("  reports: false\n", home="explore")
        app.store.create_asset(app._user_id, "Fleet")
        app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        launcher = app._build_launcher()
        assert [m.title for m in launcher.assets] == ["Fleet"]
        assert [c["key"] for c in launcher._browser.kinds] == ["all", DASHBOARD_KIND, CHAT_KIND]
        news = [i["new"] for i in launcher._new_items() if i is not None]
        assert REPORT_KIND not in news and DASHBOARD_KIND in news

    async def test_with_one_kind_left_browse_has_no_chips(self, make_app):
        app = await make_app("  chats: false\n  dashboards: false\n", home="explore")
        launcher = app._build_launcher()
        assert launcher._browser.show_kinds is False
        # Templates make dashboards; a file may still import a report.
        assert [i and i["new"] for i in launcher._new_items()] == [REPORT_KIND, None, "import"]
        launcher.new(DASHBOARD_KIND)
        assert not app._dialog.open


class TestHome:
    async def test_without_chats_home_has_no_ask_switch(self, make_app, monkeypatch):
        monkeypatch.setattr(FlowDashApp, "_can_ask", lambda self: True)
        app = await make_app(home="explore")
        assert HomePage(app).switch.visible
        app = await make_app("  chats: false\n", home="explore")
        home = HomePage(app)
        assert not home.asking and not home.switch.visible
        assert not app._ask_from_home("How many turbines?")


class TestAssistant:
    def test_add_to_offers_new_assets_of_the_kinds_on(self):
        menu = AddToMenu(lambda target: None)
        menu.offer([], "Capacity", kinds=(REPORT_KIND,))
        assert [t.title for t in menu.shown] == ["New report"]

    def test_the_chat_dialog_offers_new_assets_of_the_kinds_on(self):
        assert _target_groups([], "alice")["New"] == {
            "New dashboard": NEW_DASHBOARD,
            "New report": NEW_REPORT,
        }
        assert _target_groups([], "alice", (DASHBOARD_KIND,))["New"] == {
            "New dashboard": NEW_DASHBOARD
        }

    async def test_template_tools_are_offered_only_with_dashboards(self):
        editor = SimpleNamespace(asset_kinds=[REPORT_KIND])
        ctx = SimpleNamespace(deps=SimpleNamespace(ops=SimpleNamespace(editor=editor)))
        assert await _while_dashboards_on(ctx, "tool") is None
        editor.asset_kinds = list(KINDS)
        assert await _while_dashboards_on(ctx, "tool") == "tool"

    async def test_exploration_targets_follow_the_kinds_on(self, make_app):
        app = await make_app("  reports: false\n", home="explore")
        ops = ExplorationOps(DashboardOps(app._editor))
        assert ops.target_kinds() == (DASHBOARD_KIND,)
        app._editor.asset_kinds = [CHAT_KIND]
        assert ops.target_kinds() == ()
