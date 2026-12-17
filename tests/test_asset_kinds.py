"""Tests for turning kinds of asset off in Admin > General: chats, dashboards and reports."""

import json
import sys

import panel as pn
import pytest

from panel_flowdash import app as app_module, project as project_module
from panel_flowdash.admin.sections import ASSET_KIND_KEYS, asset_kinds
from panel_flowdash.agent.exploration import ExplorationOps
from panel_flowdash.agent.live import LiveDashboardOps
from panel_flowdash.agent.ops import DashboardOps, NotFound, OperationError
from panel_flowdash.agent.yaml_format import FORMAT_VERSION
from panel_flowdash.app import ADMIN_ROUTE, ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    KINDS,
    REPORT_KIND,
    AssetStore,
    MemoryAssetStore,
    Permission,
)
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.editor import export_model
from panel_flowdash.home import MADE_SETTING
from panel_flowdash.project import PROJECT_FILE, load_project
from panel_flowdash.ui.add_to_menu import AddToMenu
from panel_flowdash.ui.chat_dashboards import (
    NEW_DASHBOARD,
    NEW_REPORT,
    AddTargetDialog,
    MakeDashboardDialog,
    _target_groups,
)
from panel_flowdash.ui.chats import CHATS_SECTION_ID
from panel_flowdash.ui.dashboards import DASHBOARDS_SECTION_ID
from panel_flowdash.ui.gallery import ComponentGallery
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
        app.store.create_asset(app._user_id, "Fleet")
        app._refresh_sidebar_dashboards()
        page = app._admin_view(f"{ADMIN_ROUTE}/general")
        form = page.view("general")
        assert all(form._widgets[key].value is True for key in ASSET_KIND_KEYS)
        form._widgets["reports"].value = False
        assert page.save("general")
        assert "general:\n  reports: false\n" in (tmp_path / PROJECT_FILE).read_text()
        # The admin's own session follows at once.
        assert REPORTS_SECTION_ID not in {s.id for s in app.sections}
        assert app._editor.asset_kinds == [DASHBOARD_KIND, CHAT_KIND]
        assert app._editor._dashboard_bar.on_create_report is None

        # Turning dashboards off also hides the Dashboards rail destination and refreshes the drawer and menu bar.
        form._widgets["dashboards"].value = False
        assert page.save("general")
        assert DASHBOARDS_SECTION_ID not in {s.id for s in app.sections}
        assert app._menu_list.items[-1]["items"] == []
        assert [i["label"] for i in app._build_menu_bar_items()] == ["Navigate"]

        app = await make_app(home="explore")
        assert not app._kind_on(REPORT_KIND)
        assert not app._kind_on(DASHBOARD_KIND) and app._kind_on(CHAT_KIND)
        assert app._editor.asset_kinds == [CHAT_KIND]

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
        assert [s.id for s in app.sections] == [
            DASHBOARDS_SECTION_ID,
            CHATS_SECTION_ID,
            REPORTS_SECTION_ID,
        ]
        app = await make_app("  chats: false\n  reports: false\n", home="explore")
        assert [s.id for s in app.sections] == [DASHBOARDS_SECTION_ID]
        app = await make_app("  dashboards: false\n", home="explore")
        assert [s.id for s in app.sections] == [CHATS_SECTION_ID, REPORTS_SECTION_ID]

    async def test_without_dashboards_the_drawer_lists_no_dashboards(self, make_app):
        app = await make_app("  dashboards: false\n")
        app.store.create_asset(app._user_id, "Fleet")
        assert [i["label"] for i in app._get_dashboard_menu_items()] == []

    async def test_command_palette_and_menu_bar_omit_dashboards_when_off(self, make_app):
        app = await make_app("  dashboards: false\n")
        app.store.create_asset(app._user_id, "Fleet")
        assert app._command_palette._dashboard_items() == []
        assert "action:dashboards" not in [i["id"] for i in app._command_palette.items()]
        assert [i["label"] for i in app._build_menu_bar_items()] == ["Navigate"]

        app_on = await make_app("")
        assert [i["label"] for i in app_on._command_palette._dashboard_items()] == ["Fleet"]
        assert "action:dashboards" in [i["id"] for i in app_on._command_palette.items()]
        assert [i["label"] for i in app_on._build_menu_bar_items()] == ["Navigate", "Dashboards"]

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

        dash_off = await make_app("  dashboards: false\n", home="explore")
        assert dash_off._turned_off_at("/dashboards") == DASHBOARD_KIND
        dash_notices = []
        monkeypatch.setattr(dash_off, "_notify", lambda *args, **kwargs: dash_notices.append(args))
        pn.state.location.pathname = "/dashboards"
        await dash_off._show_route()
        assert pn.state.location.pathname == "/"
        assert dash_notices == [("info", "Dashboards are turned off in this app.")]

    async def test_unauthorized_disabled_asset_does_not_reveal_kind(self, make_app, monkeypatch):
        owner_app = await make_app("  reports: false\n", home="explore")
        report = owner_app.store.create_asset("alice", "Private deck", kind=REPORT_KIND)
        report.permission = Permission()
        owner_app.store.save_asset(report)

        monkeypatch.setattr(
            "panel_flowdash.app.resolve_identity", lambda _cfg: Identity(user="bob")
        )
        bob_app = await make_app(
            "  reports: false\n", home="explore", auth_config=AuthConfig(default_allow=False)
        )
        path = f"{ASSET_ROUTE_PREFIX}{report.asset_id}"
        assert bob_app._turned_off_at(path) is None

        notices = []
        monkeypatch.setattr(bob_app, "_notify", lambda *args, **kwargs: notices.append(args))
        pn.state.location.pathname = path
        await bob_app._show_route()
        assert pn.state.location.pathname == path
        assert notices == []

    async def test_permissions_error_fails_closed_before_turned_off_check(
        self, make_app, monkeypatch
    ):
        app = await make_app("  reports: false\n", home="explore")
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        app._permissions_error = "permissions unreadable"

        path = f"{ASSET_ROUTE_PREFIX}{report.asset_id}"
        assert app._turned_off_at("/reports") is None
        assert app._turned_off_at(path) is None

        notices = []
        monkeypatch.setattr(app, "_notify", lambda *args, **kwargs: notices.append(args))
        pn.state.location.pathname = path
        await app._show_route()
        assert pn.state.location.pathname == path
        assert notices == []
        assert "Access is denied" in str(app._page.main[0].object)

    async def test_home_dashboard_falls_back_when_its_kind_is_off(self, make_app):
        app = await make_app("")
        fleet = app.store.create_asset(app._user_id, "Fleet")
        app_off = await make_app("  dashboards: false\n", home_dashboard=fleet.asset_id)
        assert not await app_off._show_home_dashboard(app_off._begin_navigation())
        pn.state.location.pathname = "/"
        await app_off._show_route()
        assert app_off._current_dashboard is None

    async def test_missing_dashboard_view_omits_dashboards_when_off(self, make_app, monkeypatch):
        app = await make_app("  dashboards: false\n")
        app.store.create_asset(app._user_id, "Fleet")
        seen = []
        monkeypatch.setattr(
            app_module,
            "similar_dashboards",
            lambda asset_id, accessible: seen.append(list(accessible)) or [],
        )
        app._missing_dashboard_view("fleet-missing")
        assert seen == [[]]

    async def test_breadcrumb_asset_segment_omits_disabled_kinds(self, make_app):
        app = await make_app("", home="explore")
        fleet = app.store.create_asset(app._user_id, "Fleet")
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        chat = app.store.create_asset(app._user_id, "Turbines?", kind=CHAT_KIND)

        app._load_dashboard_sync(fleet.asset_id)
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{fleet.asset_id}")
        assert [i["label"] for i in app._shell._asset_segment().items] == ["Fleet"]
        app._use_asset_kinds(frozenset({REPORT_KIND, CHAT_KIND}))
        assert app._shell._asset_segment().items == []

        app._use_asset_kinds(frozenset(KINDS))
        app._load_dashboard_sync(report.asset_id)
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{report.asset_id}")
        assert [i["label"] for i in app._shell._asset_segment().items] == ["Board deck"]
        app._use_asset_kinds(frozenset({DASHBOARD_KIND, CHAT_KIND}))
        assert app._shell._asset_segment().items == []

        app._use_asset_kinds(frozenset(KINDS))
        app._load_dashboard_sync(chat.asset_id)
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{chat.asset_id}")
        assert [i["label"] for i in app._shell._asset_segment().items] == ["Turbines?"]
        app._use_asset_kinds(frozenset({DASHBOARD_KIND, REPORT_KIND}))
        assert app._shell._asset_segment().items == []

    async def test_report_source_title_is_hidden_when_dashboards_are_off(self, make_app):
        app = await make_app("")
        fleet = app.store.create_asset(app._user_id, "Fleet")
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        report.source = fleet.asset_id
        app.store.save_asset(report)
        assert app._report_origin_info(report)[:2] == (fleet.asset_id, "Fleet")

        app_off = await make_app("  dashboards: false\n")
        assert app_off._report_origin_info(report) is None

    async def test_creation_duplication_and_import_helpers_refuse_disabled_kinds(
        self, make_app, monkeypatch
    ):
        app = await make_app("")
        fleet = app.store.create_asset(app._user_id, "Fleet")
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        fleet_file = json.dumps(export_model(fleet))
        report_file = json.dumps(export_model(report))

        no_dash = await make_app("  dashboards: false\n")
        notices = []
        monkeypatch.setattr(no_dash, "_notify", lambda *args, **kwargs: notices.append(args))
        assert no_dash._create_new_dashboard("Blocked") is False
        assert no_dash._duplicate_dashboard(fleet.asset_id) is None
        with pytest.raises(PermissionError, match="Dashboards are turned off"):
            no_dash._new_dashboard_from_document({"flowdash": FORMAT_VERSION}, "Template blocked")
        assert no_dash._import_dashboard_file("fleet.json", fleet_file) is None
        assert [m.title for m in no_dash.store.all_assets(DASHBOARD_KIND)] == ["Fleet"]
        assert any("dashboards are turned off" in msg.lower() for _, msg in notices)

        no_rep = await make_app("  reports: false\n")
        rep_notices = []
        monkeypatch.setattr(no_rep, "_notify", lambda *args, **kwargs: rep_notices.append(args))
        assert no_rep._create_new_report("Blocked report") is False
        assert no_rep._duplicate_dashboard(report.asset_id) is None
        assert no_rep._import_dashboard_file("report.json", report_file) is None
        assert [m.title for m in no_rep.store.all_assets(REPORT_KIND)] == ["Board deck"]
        assert any("reports are turned off" in msg.lower() for _, msg in rep_notices)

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

    async def test_browse_resets_stale_kind_filter_when_admin_turns_it_off(self, make_app):
        app = await make_app("", home="explore")
        app.store.create_asset(app._user_id, "Fleet")
        app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        launcher = app._build_launcher()
        launcher.kind = REPORT_KIND
        assert launcher._browser.kind == REPORT_KIND

        page = app._admin_view(f"{ADMIN_ROUTE}/general")
        page.view("general")._widgets["reports"].value = False
        assert page.save("general")
        launcher.refresh()

        assert launcher.kind == "all"
        assert launcher._browser.kind == "all"
        assert [m.title for m in launcher.assets] == ["Fleet"]

    async def test_with_one_kind_left_browse_has_no_chips(self, make_app):
        app = await make_app("  chats: false\n  dashboards: false\n", home="explore")
        launcher = app._build_launcher()
        assert launcher._browser.show_kinds is False
        # Templates make dashboards; a file may still import a report.
        assert [i and i["new"] for i in launcher._new_items()] == [REPORT_KIND, None, "import"]
        launcher.new(DASHBOARD_KIND)
        assert not app._dialog.open

    async def test_import_is_refused_when_both_dashboards_and_reports_are_off(self, make_app):
        app = await make_app("  dashboards: false\n  reports: false\n", home="explore")
        launcher = app._build_launcher()
        launcher.new("import")
        assert not launcher._import_dialog.open


class TestGallery:
    async def test_gallery_hides_and_refuses_disabled_kinds(self, make_app, monkeypatch):
        app = await make_app("  reports: false\n")
        fleet = app.store.create_asset(app._user_id, "Fleet")
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        gallery = ComponentGallery(app)
        await gallery.load()
        cid = next(iter(gallery._entries))

        targets = [t for t in gallery.add_targets() if t is not None]
        assert [t["label"] for t in targets if t.get("asset_id") is None] == ["New dashboard"]
        assert [t["asset_id"] for t in targets if t.get("asset_id") is not None] == [
            fleet.asset_id
        ]

        assert await gallery.add_to_dashboard(cid, None, kind=REPORT_KIND) is None

        notices = []
        monkeypatch.setattr(app, "_notify", lambda *args, **kwargs: notices.append(args))
        pn.state.location.pathname = "/components"
        assert await gallery.add_to_dashboard(cid, report.asset_id) is None
        assert pn.state.location.pathname == "/components"
        assert app._current_dashboard is None
        assert notices == [("info", "Reports are turned off in this app.")]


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

    async def test_dashboard_tools_are_offered_only_with_dashboards(self, make_app):
        pydantic_ai = pytest.importorskip("pydantic_ai")
        from pydantic_ai.messages import ModelResponse, TextPart
        from pydantic_ai.models.function import FunctionModel

        from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset

        seen: list[set[str]] = []

        def model(_messages, info):
            seen.append({tool.name for tool in info.function_tools})
            return ModelResponse(parts=[TextPart("ok")])

        agent = pydantic_ai.Agent(
            FunctionModel(model), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()]
        )
        gated = {"list_dashboards", "list_templates", "new_dashboard_from_template"}

        app_off = await make_app("  dashboards: false\n")
        await agent.run("hi", deps=FlowDashDeps(DashboardOps(app_off._editor)))
        assert seen[-1].isdisjoint(gated)

        app_on = await make_app("")
        await agent.run("hi", deps=FlowDashDeps(DashboardOps(app_on._editor)))
        assert gated <= seen[-1]

    async def test_dashboard_ops_refuse_disabled_dashboards(self, make_app, monkeypatch):
        app = await make_app("  dashboards: false\n")
        own = app.store.create_asset(app._user_id, "Fleet")
        other = app.store.create_asset("bob", "Bob private")
        other.permission = Permission()
        app.store.save_asset(other)

        ops = DashboardOps(app._editor)
        assert ops.list_dashboards() == []
        assert ops.templates() == []
        with pytest.raises(OperationError, match="Dashboards are turned off"):
            ops.get_dashboard(own.asset_id)
        with pytest.raises(OperationError, match="Dashboards are turned off"):
            ops.open_dashboard(own.asset_id)

        # Unauthorized disabled assets still fail with NotFound rather than revealing their kind.
        monkeypatch.setattr(
            "panel_flowdash.app.resolve_identity", lambda _cfg: Identity(user="alice")
        )
        alice_app = await make_app(
            "  dashboards: false\n", auth_config=AuthConfig(default_allow=False)
        )
        alice_ops = DashboardOps(alice_app._editor)
        with pytest.raises(NotFound):
            alice_ops.get_dashboard(other.asset_id)

        live_ops = LiveDashboardOps(app)
        with pytest.raises(OperationError, match="Dashboards are turned off"):
            await live_ops.open_dashboard_async(own.asset_id)
        with pytest.raises(OperationError, match="Dashboards are turned off"):
            live_ops.open_dashboard(own.asset_id)
        assert app._current_dashboard is None

    async def test_exploration_targets_follow_the_kinds_on(self, make_app):
        app = await make_app("  reports: false\n", home="explore")
        ops = ExplorationOps(DashboardOps(app._editor))
        assert ops.target_kinds() == (DASHBOARD_KIND,)
        app._editor.asset_kinds = [CHAT_KIND]
        assert ops.target_kinds() == ()

    async def test_exploration_copy_onto_checks_auth_before_disabled_kind(self, monkeypatch):
        pytest.importorskip("pydantic_ai")
        from tests.test_chat_to_dashboard import _chat

        store = MemoryAssetStore()
        own_report = store.create_asset("alice", "Alice report", kind=REPORT_KIND)
        bob_report = store.create_asset("bob", "Bob private report", kind=REPORT_KIND)
        bob_report.permission = Permission(allow_users=frozenset({"bob"}))
        store.save_asset(bob_report)

        app, run = await _chat(store, monkeypatch, user="alice")
        app._use_asset_kinds(frozenset({DASHBOARD_KIND, CHAT_KIND}))
        ops = app._agent_session.explorations

        # Authorized user gets OperationError naming the disabled kind.
        with pytest.raises(OperationError, match="Reports are turned off"):
            await ops.add_to_other(run, "twice", own_report.asset_id)

        # Unauthorized user gets the same PermissionError as for a nonexistent id, leaking neither existence nor kind.
        with pytest.raises(
            PermissionError,
            match=r"^You may not edit that dashboard, so nothing was added to it\.$",
        ):
            await ops.add_to_other(run, "twice", bob_report.asset_id)

    async def test_exploration_made_dashboards_omits_disabled_kinds(self, make_app):
        app = await make_app("", home="explore")
        fleet = app.store.create_asset(app._user_id, "Fleet")
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        chat = app.store.create_asset(app._user_id, "Question", kind=CHAT_KIND)
        chat.settings[MADE_SETTING] = [fleet.asset_id, report.asset_id]
        app.store.save_asset(chat)
        app._load_dashboard_sync(chat.asset_id)

        ops = ExplorationOps(DashboardOps(app._editor))
        assert [m.title for m in ops.made_dashboards()] == ["Fleet", "Board deck"]
        app._use_asset_kinds(frozenset({DASHBOARD_KIND, CHAT_KIND}))
        assert [m.title for m in ops.made_dashboards()] == ["Fleet"]

    async def test_chat_dialogs_and_explore_bar_follow_target_kinds(self, monkeypatch):
        pytest.importorskip("pydantic_ai")
        from tests.test_chat_to_dashboard import _chat

        store = MemoryAssetStore()
        app, run = await _chat(store, monkeypatch, user="alice")
        ops = app._agent_session.explorations
        feed = app._editor._explore_feed

        # Dashboards off, reports on: bar switches to "Make a report", dialog defaults to report.
        app._use_asset_kinds(frozenset({REPORT_KIND, CHAT_KIND}))
        feed._refresh_chat_bar()
        assert feed._make.visible is True
        assert feed._make.label == "Make a report"

        maker = MakeDashboardDialog(lambda: ops)
        maker.offer()
        assert maker.dialog.open is True
        assert maker.kind.options == {"Report": REPORT_KIND}
        assert maker.kind.value == REPORT_KIND
        assert maker.kind.visible is False
        assert maker.empty.object == "This chat has no answers to make a report from yet."
        maker.dialog.open = False

        # Neither dashboards nor reports on: bar hides Make, neither dialog opens.
        app._use_asset_kinds(frozenset({CHAT_KIND}))
        feed._refresh_chat_bar()
        assert feed._make.visible is False

        maker.offer()
        assert maker.dialog.open is False
        adder = AddTargetDialog(lambda: ops)
        adder.offer(run, "twice", "How windy?")
        assert adder.dialog.open is False
