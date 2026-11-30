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
from panel_flowdash.app import DASH_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.dashboard_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    DashboardModel,
    DashboardStore,
    MemoryDashboardStore,
    may_view,
)
from panel_flowdash.json_store import JSONFolderDashboardStore
from panel_flowdash.sidebar import SidebarAction
from panel_flowdash.ui.chats import CHATS_SECTION_ID, ChatList
from panel_flowdash.ui.launcher import parse_dashboard_file
from tests.test_admin_components_dashboards import ME, _app, _section, sections  # noqa: F401
from tests.test_dashboard_store import _PRE_SETTINGS_SCHEMA
from tests.test_navigation import FakeLocation, _create_project


def _identity(user, *, groups=()):
    return Identity(user=user, oauth_user=user, groups=frozenset(groups))


@pytest.fixture(params=["sqlite", "memory", "json"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return DashboardStore(tmp_path / "test.db")
    if request.param == "json":
        return JSONFolderDashboardStore(tmp_path / "dashboards")
    return MemoryDashboardStore()


def _reopened(store, tmp_path):
    if isinstance(store, DashboardStore):
        return DashboardStore(tmp_path / "test.db")
    if isinstance(store, JSONFolderDashboardStore):
        return JSONFolderDashboardStore(tmp_path / "dashboards")
    return store


class TestModel:
    def test_kind_defaults_to_dashboard_and_is_left_out_of_a_dashboard_dict(self):
        model = DashboardModel(dashboard_id="d", user_id="ana", title="D")
        assert model.kind == DASHBOARD_KIND
        assert "kind" not in model.to_dict()
        assert DashboardModel.from_dict(model.to_dict()).kind == DASHBOARD_KIND

    def test_a_chat_round_trips_through_its_dict(self):
        model = DashboardModel(dashboard_id="c", user_id="ana", title="C", kind=CHAT_KIND)
        assert model.to_dict()["kind"] == CHAT_KIND
        assert DashboardModel.from_dict(model.to_dict()) == model

    def test_an_unknown_kind_is_refused(self):
        with pytest.raises(ValueError, match="kind"):
            DashboardModel.from_dict(
                {"dashboard_id": "x", "user_id": "ana", "title": "X", "kind": "report"}
            )


class TestStores:
    def test_a_new_chat_allows_only_its_owner(self, store):
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        assert chat.permission == Permission(allow_users=frozenset({"ana"}))
        assert store.create_dashboard("ana", "Fleet").permission == Permission()

    def test_every_store_persists_the_kind(self, store, tmp_path):
        chat = store.create_dashboard("ana", "Turbine growth", kind=CHAT_KIND)
        dash = store.create_dashboard("ana", "Fleet")
        reopened = _reopened(store, tmp_path)
        assert reopened._load_any(chat.dashboard_id).kind == CHAT_KIND
        assert reopened._load_any(dash.dashboard_id).kind == DASHBOARD_KIND

    def test_saving_a_chat_keeps_it_a_chat(self, store, tmp_path):
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        chat.title = "Renamed"
        store.save_dashboard(chat)
        assert _reopened(store, tmp_path)._load_any(chat.dashboard_id).kind == CHAT_KIND

    def test_listings_leave_chats_out_unless_asked(self, store):
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        dash = store.create_dashboard("ana", "Fleet")
        ana = _identity("ana")
        ids = lambda models: {m.dashboard_id for m in models}
        assert ids(store.list_dashboards("ana")) == {dash.dashboard_id}
        assert ids(store.list_dashboards("ana", kind=CHAT_KIND)) == {chat.dashboard_id}
        assert ids(store.list_dashboards("ana", kind=None)) == ids([chat, dash])
        assert ids(store.list_accessible(ana)) == {dash.dashboard_id}
        assert ids(store.list_accessible(ana, kind=CHAT_KIND)) == {chat.dashboard_id}
        assert ids(store.all_dashboards()) == ids([chat, dash])
        assert ids(store.all_dashboards(DASHBOARD_KIND)) == {dash.dashboard_id}
        assert ids(store.all_dashboards(CHAT_KIND)) == {chat.dashboard_id}

    def test_chat_titles_do_not_clash_with_dashboard_titles(self, store):
        store.create_dashboard("ana", "Fleet", kind=CHAT_KIND)
        assert not store.title_exists("ana", "Fleet")
        assert store.title_exists("ana", "Fleet", kind=CHAT_KIND)

    def test_a_chat_is_never_found_by_title(self, store):
        store.create_dashboard("ana", "Fleet", kind=CHAT_KIND)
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
        store = DashboardStore(path)
        assert store._load_any("old").kind == DASHBOARD_KIND
        assert [m.dashboard_id for m in store.list_dashboards("ana")] == ["old"]
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        assert DashboardStore(path)._load_any(chat.dashboard_id).kind == CHAT_KIND

    def test_a_json_file_without_a_kind_reads_as_a_dashboard(self, tmp_path):
        folder = tmp_path / "dashboards"
        folder.mkdir()
        (folder / "old.json").write_text(
            json.dumps({"dashboard_id": "old", "user_id": "ana", "title": "Old"})
        )
        assert JSONFolderDashboardStore(folder)._load_any("old").kind == DASHBOARD_KIND


class TestAccess:
    def test_a_chat_is_private_to_its_owner_whatever_its_permission(self, store):
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        store.set_permission(
            chat.dashboard_id,
            Permission(allow_users=frozenset({"bo"}), allow_edit_users=frozenset({"bo"})),
        )
        chat = store._load_any(chat.dashboard_id)
        bo, ana = _identity("bo"), _identity("ana")
        assert not may_view(chat, bo)
        assert may_view(chat, ana)
        assert store.load_for_access(bo, chat.dashboard_id) is None
        assert store.load_for_access(ana, chat.dashboard_id) is not None
        assert store.list_accessible(bo, kind=None) == []
        assert not store.can_edit_model(bo, chat)

    def test_admins_neither_open_nor_edit_someone_elses_chat(self, store):
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        admin = _identity("root", groups=("admins",))
        assert store.load_for_access(admin, chat.dashboard_id) is None
        assert not store.can_edit_model(admin, chat, frozenset({"admins"}))
        # They may still delete or hand it over from Admin > Dashboards.
        assert store.can_administer_model(admin, chat, frozenset({"admins"}))

    def test_a_chat_stays_owner_only_in_a_store_that_drops_its_kind(self):
        class KindlessStore(MemoryDashboardStore):
            def save_dashboard(self, dashboard):
                super().save_dashboard(dataclasses.replace(dashboard, kind=DASHBOARD_KIND))

        store = KindlessStore()
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        assert store._load_any(chat.dashboard_id).kind == DASHBOARD_KIND
        assert store.load_for_access(_identity("bo"), chat.dashboard_id) is None
        assert store.load_for_access(_identity("ana"), chat.dashboard_id) is not None
        assert store.list_accessible(_identity("bo")) == []

    def test_a_dashboard_is_still_shared_by_default(self, store):
        dash = store.create_dashboard("ana", "Fleet")
        assert store.load_for_access(_identity("bo"), dash.dashboard_id) is not None


class TestYAML:
    def test_a_chat_writes_kind_and_reads_back_as_a_chat(self):
        chat = DashboardModel(dashboard_id="c", user_id="ana", title="Q", kind=CHAT_KIND)
        doc = parse_yaml(dashboard_to_yaml(chat))
        assert doc["kind"] == CHAT_KIND
        assert dashboard_from_dict(doc)["kind"] == CHAT_KIND

    def test_a_dashboard_writes_no_kind(self):
        dash = DashboardModel(dashboard_id="d", user_id="ana", title="D")
        assert "kind" not in dashboard_to_dict(dash)
        assert "kind" not in dashboard_from_dict(dashboard_to_dict(dash))

    def test_an_unknown_kind_is_refused(self):
        with pytest.raises(DashboardYAMLError, match="kind"):
            dashboard_from_dict({"flowdash": 1, "kind": "report"})

    def test_a_chat_file_dropped_on_the_launcher_becomes_a_dashboard(self):
        chat = DashboardModel(dashboard_id="c", user_id="ana", title="Q", kind=CHAT_KIND)
        assert parse_dashboard_file(dashboard_to_yaml(chat), "bo").kind == DASHBOARD_KIND


class TestAgent:
    def test_the_agent_lists_dashboards_not_chats(self):
        from panel_flowdash.editor import FlowDash

        store = MemoryDashboardStore()
        dash = store.create_dashboard("alice", "Fleet")
        store.create_dashboard("alice", "Q", kind=CHAT_KIND)
        editor = FlowDash(
            components={}, include_builtin_components=False, store=store, user="alice"
        )
        assert [d["id"] for d in DashboardOps(editor).list_dashboards()] == [dash.dashboard_id]


@pytest.fixture
async def chats_app(tmp_path):
    _create_project(tmp_path)
    sys.path.insert(0, str(tmp_path))
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        store = DashboardStore(tmp_path / "test.db")
        instance = FlowDashApp(project_dir=tmp_path, store=store, chats=True)
        await instance._ensure_components_loaded()
        yield instance
    finally:
        pn.state._location = previous
        sys.path.remove(str(tmp_path))


class TestApp:
    def test_plain_flowdash_has_no_chats_section(self, tmp_path):
        _create_project(tmp_path)
        app = FlowDashApp(project_dir=tmp_path, store=MemoryDashboardStore())
        assert CHATS_SECTION_ID not in [s.id for s in app.sections]

    async def test_the_chats_section_sits_before_dashboards(self, chats_app):
        assert [s.id for s in chats_app.sections][:2] == [CHATS_SECTION_ID, "dashboards"]
        keys = [item["key"] for item in chats_app._shell.rail_items()]
        assert keys[:3] == ["home", CHATS_SECTION_ID, "dashboards"]

    async def test_the_section_lists_own_chats_newest_first_and_no_dashboards(self, chats_app):
        app = chats_app
        store = app.store
        older = store.create_dashboard(app._user_id, "Older", kind=CHAT_KIND)
        with closing(sqlite3.connect(store._db_path)) as conn, conn:
            conn.execute(
                "UPDATE dashboards SET updated_at = datetime('now', '-2 hours') "
                "WHERE dashboard_id = ?",
                (older.dashboard_id,),
            )
        newer = store.create_dashboard(app._user_id, "Newer", kind=CHAT_KIND)
        store.create_dashboard(app._user_id, "Fleet")
        store.create_dashboard("someone-else", "Theirs", kind=CHAT_KIND)
        section = next(s for s in app.sections if s.id == CHATS_SECTION_ID)
        items = section.items(app._sidebar_context(section))
        assert [(i.title, i.url) for i in items] == [
            ("Newer", f"{DASH_ROUTE_PREFIX}{newer.dashboard_id}"),
            ("Older", f"{DASH_ROUTE_PREFIX}{older.dashboard_id}"),
        ]
        assert [i.subtitle for i in items] == ["just now", "2 hours ago"]
        assert section.new_action == SidebarAction("All chats", "/chats", icon="list")
        dashboards = next(s for s in app.sections if s.id == "dashboards")
        titles = [i.title for i in dashboards.items(app._sidebar_context(dashboards))]
        assert titles == ["Fleet"]

    async def test_a_chat_opens_on_explore_and_cannot_be_shared(self, chats_app):
        app = chats_app
        chat = app.store.create_dashboard(app._user_id, "Q", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.dashboard_id)
        assert app._editor.explore
        assert app._sharing_access(chat.dashboard_id).shareable is False
        assert not app._save_sharing(chat.dashboard_id, Permission())
        app._load_dashboard_sync(chat.dashboard_id, edit=True)
        assert not app._share_button.visible
        dash = app.store.create_dashboard(app._user_id, "Fleet")
        app._load_dashboard_sync(dash.dashboard_id)
        assert not app._editor.explore

    async def test_saving_an_open_chat_keeps_it_a_chat(self, chats_app):
        app = chats_app
        chat = app.store.create_dashboard(app._user_id, "Q", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.dashboard_id, edit=True)
        assert app._editor.to_model().kind == CHAT_KIND
        app._editor.save()
        assert app.store._load_any(chat.dashboard_id).kind == CHAT_KIND

    async def test_the_chats_page_renames_and_deletes(self, chats_app):
        app = chats_app
        store = app.store
        store.create_dashboard(app._user_id, "Fleet")
        chat = store.create_dashboard(app._user_id, "Q", kind=CHAT_KIND)
        page = app._chats_page()
        assert [c.dashboard_id for c in page.chats] == [chat.dashboard_id]
        (item,) = page._list.items
        assert [a["action"] for a in item["actions"]] == ["rename", "delete"]

        page._on_rename(item)
        assert app._dialog.open and app._dialog.title == "Rename chat"
        # A chat may share a dashboard's name.
        app._dialog_name_input.value = "Fleet"
        assert app._dialog_valid()
        app._on_dialog_confirm(None)
        assert store._load_any(chat.dashboard_id).title == "Fleet"
        assert page._list.items[0]["label"] == "Fleet"

        page._on_delete(page._list.items[0])
        assert app._dialog_confirm_button.label == "Delete chat"
        app._dialog_delete_input.value = "Fleet"
        app._on_dialog_confirm(None)
        assert store._load_any(chat.dashboard_id) is None
        assert page.chats == [] and page._empty.visible

    async def test_dashboard_dialogs_are_unchanged(self, chats_app):
        app = chats_app
        dash = app.store.create_dashboard(app._user_id, "Fleet")
        app._open_rename_dialog(dash.dashboard_id, "Fleet")
        assert app._dialog.title == "Rename dashboard"
        assert app._dialog_context == {"action": "rename", "dashboard_id": dash.dashboard_id}


class TestAdmin:
    def test_dashboards_admin_hides_chats_until_asked(self, sections, tmp_path):  # noqa: F811
        store = MemoryDashboardStore()
        dash = store.create_dashboard("ana", "Fleet")
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        app = _app(tmp_path, store=store)
        view = _section(app, "dashboards")
        assert [r.id for r in view._rows] == [dash.dashboard_id]
        view.chats = True
        assert {r.id for r in view._rows} == {dash.dashboard_id, chat.dashboard_id}
        row = next(r for r in view._rows if r.id == chat.dashboard_id)
        assert view._menu_items(row) == []
        assert view.duplicate(chat.dashboard_id) is None

    def test_bulk_sharing_skips_chats(self, sections, tmp_path):  # noqa: F811
        store = MemoryDashboardStore()
        chat = store.create_dashboard("ana", "Q", kind=CHAT_KIND)
        app = _app(tmp_path, store=store)
        view = _section(app, "dashboards")
        before = store._load_any(chat.dashboard_id).permission
        view.share([chat.dashboard_id], "names", ["bo"])
        assert store._load_any(chat.dashboard_id).permission == before


def test_chat_list_is_empty_without_chats(chats_app):
    page = ChatList(chats_app)
    assert page.chats == [] and page._empty.visible
