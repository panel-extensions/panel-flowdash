"""Tests for chats: dashboards of kind "chat", private to their owner and kept out of listings."""

import dataclasses
import json
import sqlite3
import sys
from contextlib import closing

import panel as pn
import pytest

from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.agent.yaml_format import (
    DashboardYAMLError,
    dashboard_from_dict,
    dashboard_to_dict,
    dashboard_to_yaml,
    parse_yaml,
)
from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    AssetModel,
    AssetStore,
    MemoryAssetStore,
    may_view,
)
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.ui.chat_page import READING_WIDTH
from panel_flowdash.ui.chats import CHATS_SECTION_ID
from panel_flowdash.ui.launcher import Launcher, parse_dashboard_file
from tests.test_admin_components_dashboards import ME, _app, _section, sections  # noqa: F401
from tests.test_asset_store import _PRE_SETTINGS_SCHEMA
from tests.test_navigation import FakeLocation, _create_project


def _identity(user, *, groups=()):
    return Identity(user=user, oauth_user=user, groups=frozenset(groups))


@pytest.fixture(params=["sqlite", "memory", "json", "sql"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return AssetStore(tmp_path / "test.db")
    if request.param == "sql":
        from panel_flowdash.sql_store import SQLAssetStore

        return SQLAssetStore(request.getfixturevalue("sql_database"))
    if request.param == "json":
        return JSONFolderAssetStore(tmp_path / "dashboards")
    return MemoryAssetStore()


def _reopened(store, tmp_path):
    if isinstance(store, AssetStore):
        return AssetStore(tmp_path / "test.db")
    if isinstance(store, JSONFolderAssetStore):
        return JSONFolderAssetStore(tmp_path / "dashboards")
    if hasattr(store, "db"):
        return type(store)(store.db)
    return store


class TestModel:
    def test_kind_defaults_to_dashboard_and_is_left_out_of_a_dashboard_dict(self):
        model = AssetModel(asset_id="d", user_id="ana", title="D")
        assert model.kind == DASHBOARD_KIND
        assert "kind" not in model.to_dict()
        assert AssetModel.from_dict(model.to_dict()).kind == DASHBOARD_KIND

    def test_a_chat_round_trips_through_its_dict(self):
        model = AssetModel(asset_id="c", user_id="ana", title="C", kind=CHAT_KIND)
        assert model.to_dict()["kind"] == CHAT_KIND
        assert AssetModel.from_dict(model.to_dict()) == model

    def test_an_unknown_kind_is_refused(self):
        with pytest.raises(ValueError, match="kind"):
            AssetModel.from_dict(
                {"asset_id": "x", "user_id": "ana", "title": "X", "kind": "slides"}
            )


class TestStores:
    def test_a_new_chat_allows_only_its_owner(self, store):
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        assert chat.permission == Permission(allow_users=frozenset({"ana"}))
        assert store.create_asset("ana", "Fleet").permission == Permission()

    def test_every_store_persists_the_kind(self, store, tmp_path):
        chat = store.create_asset("ana", "Turbine growth", kind=CHAT_KIND)
        dash = store.create_asset("ana", "Fleet")
        reopened = _reopened(store, tmp_path)
        assert reopened._load_any(chat.asset_id).kind == CHAT_KIND
        assert reopened._load_any(dash.asset_id).kind == DASHBOARD_KIND

    def test_saving_a_chat_keeps_it_a_chat(self, store, tmp_path):
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        chat.title = "Renamed"
        store.save_asset(chat)
        assert _reopened(store, tmp_path)._load_any(chat.asset_id).kind == CHAT_KIND

    def test_listings_leave_chats_out_unless_asked(self, store):
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        dash = store.create_asset("ana", "Fleet")
        ana = _identity("ana")
        ids = lambda models: {m.asset_id for m in models}
        assert ids(store.list_assets("ana")) == {dash.asset_id}
        assert ids(store.list_assets("ana", kind=CHAT_KIND)) == {chat.asset_id}
        assert ids(store.list_assets("ana", kind=None)) == ids([chat, dash])
        assert ids(store.list_accessible(ana)) == {dash.asset_id}
        assert ids(store.list_accessible(ana, kind=CHAT_KIND)) == {chat.asset_id}
        assert ids(store.all_assets()) == ids([chat, dash])
        assert ids(store.all_assets(DASHBOARD_KIND)) == {dash.asset_id}
        assert ids(store.all_assets(CHAT_KIND)) == {chat.asset_id}

    def test_chat_titles_do_not_clash_with_dashboard_titles(self, store):
        store.create_asset("ana", "Fleet", kind=CHAT_KIND)
        assert not store.title_exists("ana", "Fleet")
        assert store.title_exists("ana", "Fleet", kind=CHAT_KIND)

    def test_a_chat_is_never_found_by_title(self, store):
        store.create_asset("ana", "Fleet", kind=CHAT_KIND)
        assert store.find_by_id_or_title("Fleet") is None
        assert store.find_by_id_or_title("Fleet", _identity("ana")) is None

    def test_a_sqlite_database_written_before_kinds_reads_as_dashboards(self, tmp_path):
        path = tmp_path / "legacy.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(_PRE_SETTINGS_SCHEMA)
            conn.execute(
                "INSERT INTO dashboards (dashboard_id, user_id, title, version, items_json) "
                "VALUES ('old', 'ana', 'Old', 3, '[]')"
            )
        store = AssetStore(path)
        assert store._load_any("old").kind == DASHBOARD_KIND
        assert [m.asset_id for m in store.list_assets("ana")] == ["old"]
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        assert AssetStore(path)._load_any(chat.asset_id).kind == CHAT_KIND

    def test_a_json_file_without_a_kind_reads_as_a_dashboard(self, tmp_path):
        folder = tmp_path / "dashboards"
        folder.mkdir()
        (folder / "old.json").write_text(
            json.dumps({"asset_id": "old", "user_id": "ana", "title": "Old"})
        )
        assert JSONFolderAssetStore(folder)._load_any("old").kind == DASHBOARD_KIND


class TestAccess:
    def test_a_chat_is_private_to_its_owner_whatever_its_permission(self, store):
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        store.set_permission(
            chat.asset_id,
            Permission(allow_users=frozenset({"bo"}), allow_edit_users=frozenset({"bo"})),
        )
        chat = store._load_any(chat.asset_id)
        bo, ana = _identity("bo"), _identity("ana")
        assert not may_view(chat, bo)
        assert may_view(chat, ana)
        assert store.load_for_access(bo, chat.asset_id) is None
        assert store.load_for_access(ana, chat.asset_id) is not None
        assert store.list_accessible(bo, kind=None) == []
        assert not store.can_edit_model(bo, chat)

    def test_admins_neither_open_nor_edit_someone_elses_chat(self, store):
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        admin = _identity("root", groups=("admins",))
        assert store.load_for_access(admin, chat.asset_id) is None
        assert not store.can_edit_model(admin, chat, frozenset({"admins"}))
        # They may still delete or hand it over from Admin > Dashboards.
        assert store.can_administer_model(admin, chat, frozenset({"admins"}))

    def test_a_chat_stays_owner_only_in_a_store_that_drops_its_kind(self):
        class KindlessStore(MemoryAssetStore):
            def save_asset(self, dashboard):
                super().save_asset(dataclasses.replace(dashboard, kind=DASHBOARD_KIND))

        store = KindlessStore()
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        assert store._load_any(chat.asset_id).kind == DASHBOARD_KIND
        assert store.load_for_access(_identity("bo"), chat.asset_id) is None
        assert store.load_for_access(_identity("ana"), chat.asset_id) is not None
        assert store.list_accessible(_identity("bo")) == []

    def test_a_dashboard_is_still_shared_by_default(self, store):
        dash = store.create_asset("ana", "Fleet")
        assert store.load_for_access(_identity("bo"), dash.asset_id) is not None


class TestYAML:
    def test_a_chat_writes_kind_and_reads_back_as_a_chat(self):
        chat = AssetModel(asset_id="c", user_id="ana", title="Q", kind=CHAT_KIND)
        doc = parse_yaml(dashboard_to_yaml(chat))
        assert doc["kind"] == CHAT_KIND
        assert dashboard_from_dict(doc)["kind"] == CHAT_KIND

    def test_a_dashboard_writes_no_kind(self):
        dash = AssetModel(asset_id="d", user_id="ana", title="D")
        assert "kind" not in dashboard_to_dict(dash)
        assert "kind" not in dashboard_from_dict(dashboard_to_dict(dash))

    def test_an_unknown_kind_is_refused(self):
        with pytest.raises(DashboardYAMLError, match="kind"):
            dashboard_from_dict({"flowdash": 1, "kind": "slides"})

    def test_a_chat_file_dropped_on_the_launcher_becomes_a_dashboard(self):
        chat = AssetModel(asset_id="c", user_id="ana", title="Q", kind=CHAT_KIND)
        assert parse_dashboard_file(dashboard_to_yaml(chat), "bo").kind == DASHBOARD_KIND


class TestAgent:
    def test_the_agent_lists_dashboards_not_chats(self):
        from panel_flowdash.editor import FlowDash

        store = MemoryAssetStore()
        dash = store.create_asset("alice", "Fleet")
        store.create_asset("alice", "Q", kind=CHAT_KIND)
        editor = FlowDash(
            components={}, include_builtin_components=False, store=store, user="alice"
        )
        assert [d["id"] for d in DashboardOps(editor).list_dashboards()] == [dash.asset_id]


@pytest.fixture
async def chats_app(tmp_path):
    _create_project(tmp_path)
    sys.path.insert(0, str(tmp_path))
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        store = AssetStore(tmp_path / "test.db")
        instance = FlowDashApp(project_dir=tmp_path, store=store, chats=True)
        await instance._ensure_components_loaded()
        yield instance
    finally:
        pn.state._location = previous
        sys.path.remove(str(tmp_path))


class TestApp:
    def test_plain_flowdash_has_no_chats_section(self, tmp_path):
        _create_project(tmp_path)
        app = FlowDashApp(project_dir=tmp_path, store=MemoryAssetStore())
        assert CHATS_SECTION_ID not in [s.id for s in app.sections]

    async def test_the_chats_section_sits_after_dashboards_and_before_reports(self, chats_app):
        chats_app.store.create_asset(chats_app._user_id, "Earlier", kind=CHAT_KIND)
        chats_app._shell.refresh(CHATS_SECTION_ID)
        assert [s.id for s in chats_app.sections][:3] == [
            "dashboards",
            CHATS_SECTION_ID,
            "reports",
        ]
        keys = [item["key"] for item in chats_app._shell.rail_items()]
        assert keys[:4] == ["home", "dashboards", CHATS_SECTION_ID, "reports"]

    async def test_without_a_model_chats_are_left_out_for_someone_with_none(self, chats_app):
        assert not chats_app._can_ask() and not chats_app.is_admin
        keys = [item["key"] for item in chats_app._shell.rail_items()]
        assert CHATS_SECTION_ID not in keys
        chats_app._is_admin = True
        chats_app._shell.refresh(CHATS_SECTION_ID)
        keys = [item["key"] for item in chats_app._shell.rail_items()]
        assert CHATS_SECTION_ID in keys

    async def test_the_chats_page_is_browse_with_own_chats_newest_first(self, chats_app):
        app = chats_app
        store = app.store
        older = store.create_asset(app._user_id, "Older", kind=CHAT_KIND)
        with closing(sqlite3.connect(store._db_path)) as conn, conn:
            conn.execute(
                "UPDATE assets SET updated_at = datetime('now', '-2 hours') WHERE asset_id = ?",
                (older.asset_id,),
            )
        store.create_asset(app._user_id, "Newer", kind=CHAT_KIND)
        store.create_asset(app._user_id, "Fleet")
        store.create_asset("someone-else", "Theirs", kind=CHAT_KIND)
        page = app._chats_page()
        assert isinstance(page, Launcher)
        assert page.kind == CHAT_KIND and page.fixed_kind
        assert [m.title for m in page.assets] == ["Newer", "Older"]
        assert page._browser.owner_labels == {}

    async def test_the_chats_page_keeps_its_kind_if_the_browser_sends_all(self, chats_app):
        app = chats_app
        app.store.create_asset(app._user_id, "Fleet")
        app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        page = app._chats_page()
        page._browser.kind = "all"
        assert page.kind == CHAT_KIND
        assert [m.title for m in page.assets] == ["Q"]
        page.refresh()
        assert page.kind == CHAT_KIND and page._browser.kind == CHAT_KIND
        assert [m.title for m in page.assets] == ["Q"]

    async def test_clicking_chats_in_the_rail_opens_the_chats_page(self, chats_app):
        app = chats_app
        app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        app._shell.refresh(CHATS_SECTION_ID)
        item = next(i for i in app._shell.rail_items() if i["key"] == CHATS_SECTION_ID)
        assert item["path"] == "/chats" and "items" not in item

    async def test_a_path_below_the_chats_page_is_not_found(self, chats_app):
        page = chats_app._chats_page("nowhere")
        assert not isinstance(page, Launcher)

    async def test_a_chat_opens_on_explore_and_cannot_be_shared(self, chats_app):
        app = chats_app
        chat = app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.asset_id)
        assert app._editor.explore
        assert app._sharing_access(chat.asset_id).shareable is False
        assert not app._save_sharing(chat.asset_id, Permission())
        app._load_dashboard_sync(chat.asset_id, edit=True)
        assert not app._share_button.visible
        dash = app.store.create_asset(app._user_id, "Fleet")
        app._load_dashboard_sync(dash.asset_id)
        assert not app._editor.explore

    async def test_saving_an_open_chat_keeps_it_a_chat(self, chats_app):
        app = chats_app
        chat = app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.asset_id, edit=True)
        assert app._editor.to_model().kind == CHAT_KIND
        app._editor.save()
        assert app.store._load_any(chat.asset_id).kind == CHAT_KIND

    async def test_the_chats_page_renames_and_deletes(self, chats_app):
        app = chats_app
        store = app.store
        store.create_asset(app._user_id, "Fleet")
        chat = store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        page = app._chats_page()
        assert [m.asset_id for m in page.assets] == [chat.asset_id]
        (item,) = page._browser.items
        actions = {entry["label"]: entry["action"] for entry in item["menu"] if entry}
        assert {"Rename", "Delete"} <= set(actions)

        page._browser._handle_msg(
            {"type": "action", "id": chat.asset_id, "action": actions["Rename"]}
        )
        assert app._dialog.open and app._dialog.title == "Rename chat"
        # A chat may share a dashboard's name.
        app._dialog_name_input.value = "Fleet"
        assert app._dialog_valid()
        app._on_dialog_confirm(None)
        assert store._load_any(chat.asset_id).title == "Fleet"
        assert [m.title for m in page.assets] == ["Fleet"]

        page._browser._handle_msg(
            {"type": "action", "id": chat.asset_id, "action": actions["Delete"]}
        )
        assert app._dialog_confirm_button.label == "Delete chat"
        app._dialog_delete_input.value = "Fleet"
        app._on_dialog_confirm(None)
        assert store._load_any(chat.asset_id) is None
        assert page.assets == []

    async def test_the_chats_page_runs_only_actions_its_menu_offers(self, chats_app, monkeypatch):
        app = chats_app
        chat = app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        page = app._chats_page()
        ran = []
        monkeypatch.setattr(app, "_on_dashboard_action", lambda *args: ran.append(args))
        for action in ("Duplicate", "Download as file", "Nonsense"):
            page._browser._handle_msg({"type": "action", "id": chat.asset_id, "action": action})
        assert ran == []
        page._browser._handle_msg({"type": "action", "id": chat.asset_id, "action": "Rename"})
        assert ran == [("Rename", chat.asset_id, "Q")]

    async def test_dashboard_dialogs_are_unchanged(self, chats_app):
        app = chats_app
        dash = app.store.create_asset(app._user_id, "Fleet")
        app._open_rename_dialog(dash.asset_id, "Fleet")
        assert app._dialog.title == "Rename dashboard"
        assert app._dialog_context == {"action": "rename", "asset_id": dash.asset_id}


class TestAdmin:
    def test_dashboards_admin_hides_chats_until_asked(self, sections, tmp_path):  # noqa: F811
        store = MemoryAssetStore()
        dash = store.create_asset("ana", "Fleet")
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        app = _app(tmp_path, store=store)
        view = _section(app, "assets")
        assert [r.id for r in view._rows] == [dash.asset_id]
        view.kind = "all"
        assert {r.id for r in view._rows} == {dash.asset_id, chat.asset_id}
        row = next(r for r in view._rows if r.id == chat.asset_id)
        assert view._menu_items(row) == []
        assert view.duplicate(chat.asset_id) is None

    def test_bulk_sharing_skips_chats(self, sections, tmp_path):  # noqa: F811
        store = MemoryAssetStore()
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        app = _app(tmp_path, store=store)
        view = _section(app, "assets")
        before = store._load_any(chat.asset_id).permission
        view.share([chat.asset_id], "names", ["bo"])
        assert store._load_any(chat.asset_id).permission == before


def test_the_chats_page_is_empty_without_chats(chats_app):
    page = chats_app._chats_page()
    assert page.assets == []
    assert page._browser.items == []
    assert page._browser.empty["title"] == "No chats yet"


def test_the_chats_page_starts_empty_beside_other_assets(chats_app):
    chats_app.store.create_asset(chats_app._user_id, "Sales")
    page = chats_app._chats_page()
    browser = page._browser
    assert browser.items == []
    assert browser.empty == {
        "icon": "forum",
        "title": "No chats yet",
        "text": "Questions you ask on Home are kept here as chats.",
    }


def test_the_chats_page_is_the_asset_page_with_the_kind_fixed(chats_app):
    app = chats_app
    chat = app.store.create_asset(app._user_id, "Turbine growth", kind=CHAT_KIND)
    app.store.create_asset(app._user_id, "Sales")
    browser = app._chats_page()._browser
    assert (browser.title, browser.show_kinds, browser.owner_labels) == ("Chats", False, {})
    assert browser.columns == ["answers", "edited"]
    (item,) = browser.items
    assert (item["id"], item["answers"]) == (chat.asset_id, "0")
    # New makes a chat on Home and nothing else; without a model there is no New at all.
    assert [i["new"] for i in browser.new_items if i] == (["chat"] if app._can_ask() else [])
    assert browser.new_label == "New chat" and browser.new_primary == "chat"


class TestChatPage:
    async def test_a_chat_has_its_own_bar_instead_of_the_dashboards(self, chats_app):
        app = chats_app
        chat = app.store.create_asset(app._user_id, "Turbine growth", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.asset_id)
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{chat.asset_id}")
        assert app._editor.is_chat and not app._editor._dashboard_bar.visible
        # Chats (with the top-level menu), then the title, whose menu lists the chats, and none of a dashboard's actions.
        chats, current = app._shell.breadcrumb.segments
        assert (chats["label"], chats["path"]) == ("Chats", "/chats")
        assert app._shell.breadcrumb.items[0]["label"] == "Chats"
        assert {"Dashboards", "Reports", "Components"} <= {
            i["label"] for i in chats["menu"]["items"]
        }
        assert current["label"] == "Turbine growth"
        assert [(i["label"], i["path"]) for i in current["menu"]["items"]] == [
            ("Turbine growth", f"{ASSET_ROUTE_PREFIX}{chat.asset_id}")
        ]
        assert list(app._shell.dashboard_actions) == [] and app._dashboard_header == "chat"
        feed = app._editor.explore_feed
        feed.shown = True
        feed.sync()
        assert feed._chat_bar.title == "Turbine growth"
        assert feed.chat.message_params["max_width"] == READING_WIDTH
        assert feed.chat.column_width == READING_WIDTH
        dash = app.store.create_asset(app._user_id, "Fleet")
        app._load_dashboard_sync(dash.asset_id)
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{dash.asset_id}")
        assert not app._editor.is_chat and app._editor._dashboard_bar.visible
        # A dashboard's Explore keeps its cards' full width.
        feed.sync()
        assert "max_width" not in feed.chat.message_params and feed.chat.column_width is None
        assert [
            (i["label"], i["path"]) for i in app._shell.breadcrumb.segments[-1]["menu"]["items"]
        ] == [("Fleet", f"{ASSET_ROUTE_PREFIX}{dash.asset_id}")]

    async def test_the_chat_bar_renames_and_the_scope_chip_changes_the_scope(self, chats_app):
        from panel_flowdash.agent.step_text import NoticeAction
        from panel_flowdash.home import DataChip, chat_scope

        app = chats_app
        app.data_chips = lambda identity: [{"id": "t", "label": "turbines"}]
        chat = app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.asset_id)
        feed = app._editor.explore_feed
        feed.shown = True
        feed.sync()
        assert [c.id for c in feed.scope_chip.offered] == ["t"]
        assert feed._rename_chat("Turbine growth") is None
        assert app.store._load_any(chat.asset_id).title == "Turbine growth"
        assert feed._chat_bar.title == "Turbine growth"

        feed.scope_chip._picked({"chip": "t"})
        assert [c.id for c in chat_scope(app.store._load_any(chat.asset_id))] == ["t"]
        assert feed.scope_chip.button.label == "turbines"
        # A notice adds what the question needs to the scope and points at the chip.
        action = NoticeAction(
            "Add windfarm", "add_to_scope", {"chip": {"id": "w", "label": "windfarm"}}
        )
        feed._notice_action(action, None)
        assert [c.id for c in chat_scope(app._editor.dashboard)] == ["t", "w"]
        assert feed.scope_chip.highlighted
        assert DataChip("w", "windfarm") in feed.scope_chip.scope

    async def test_the_offered_data_chips_are_read_once_per_chat(self, chats_app):
        app = chats_app
        calls = []

        def chips(identity):
            calls.append(identity)
            return [{"id": "t", "label": "turbines"}]

        app.data_chips = chips
        chat = app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.asset_id)
        feed = app._editor.explore_feed
        feed.shown = True
        for _ in range(5):
            feed.sync()
        assert len(calls) == 1 and [c.id for c in feed.scope_chip.offered] == ["t"]
        other = app.store.create_asset(app._user_id, "R", kind=CHAT_KIND)
        app._load_dashboard_sync(other.asset_id)
        feed.sync()
        feed.sync()
        assert len(calls) == 2

    async def test_a_host_notice_action_gets_the_item_picked_and_the_feed(self, chats_app):
        from panel_flowdash.agent.step_text import (
            NOTICE_ACTIONS,
            NoticeAction,
            register_notice_action,
        )

        app = chats_app
        chat = app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.asset_id)
        feed = app._editor.explore_feed
        handled = []
        register_notice_action(
            "open_table",
            lambda arguments, **context: handled.append((arguments, context)),
        )
        try:
            action = NoticeAction(
                "Open in Data",
                "open_table",
                {"source": "windfarm"},
                menu=({"label": "turbines", "table": "turbines"},),
            )
            feed._notice_action(action, "r1", {"label": "turbines", "table": "turbines"})
        finally:
            NOTICE_ACTIONS.pop("open_table", None)
        ((arguments, context),) = handled
        assert arguments == {"source": "windfarm"}
        assert context == {
            "picked": {"label": "turbines", "table": "turbines"},
            "run_id": "r1",
            "feed": feed,
        }

    async def test_a_scope_notice_highlights_the_scope_chip(self, chats_app):
        app = chats_app
        chat = app.store.create_asset(app._user_id, "Q", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.asset_id)
        feed = app._editor.explore_feed
        feed.shown = True
        feed.sync()
        feed.chat.scope_notice = True
        assert feed.scope_chip.highlighted
        feed.chat.scope_notice = False
        assert not feed.scope_chip.highlighted
