"""Lineage across assets: what each asset reads, what uses each thing, and how the app shows it."""

from __future__ import annotations

import asyncio
import gc
import getpass
import time
import weakref

import panel as pn
import pytest

from panel_flowdash import lineage as lineage_module
from panel_flowdash.admin.sources import SourcesAdmin
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    REPORT_KIND,
    AssetEdge,
    AssetItem,
    AssetModel,
    MemoryAssetStore,
)
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.lineage import (
    DataRead,
    LineageIndex,
    invalidate as store_changed,
    lineage_index,
)
from panel_flowdash.project import PROJECT_FILE
from panel_flowdash.sources import SourceRequest
from panel_flowdash.ui.lineage import asset_lineage_markup, used_by_icons, what_breaks_markup
from tests._helpers.stores import all_stores

from .fake_sources import PASSWORD, FakeRegistry

ME = getpass.getuser()


def _table(iid, source, table=None, component="Table"):
    config = {"source": source, **({"table": table} if table else {})}
    return AssetItem(iid, component, config=config)


async def _until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


def _project(store=None):
    """Two dashboards on one source, a report made from one, and two people's chats."""
    store = MemoryAssetStore() if store is None else store
    store.save_asset(
        AssetModel(
            "sales",
            "ana",
            "Sales",
            items=[
                _table("orders", "warehouse", "orders"),
                AssetItem("revenue_chart", "Chart"),
                AssetItem("note", "Markdown"),
            ],
            edges=[AssetEdge("orders", "table", "revenue_chart", "data")],
        )
    )
    store.save_asset(
        AssetModel(
            "ops",
            "bob",
            "Operations",
            items=[_table("events", "warehouse", "events"), _table("whole", "files")],
        )
    )
    store.save_asset(
        AssetModel(
            "sales-report",
            "ana",
            "Sales report",
            kind=REPORT_KIND,
            source="sales",
            items=[_table("orders", "warehouse", "orders")],
        )
    )
    for owner, chat_id in (("ana", "ana-chat"), ("bob", "bob-chat")):
        store.save_asset(
            AssetModel(
                chat_id,
                owner,
                f"{owner.title()}'s questions",
                kind=CHAT_KIND,
                items=[_table("answer", "warehouse", "orders")],
                settings={"added_answers": {"run-1": {"answer": "sales"}}},
            )
        )
    return store


@pytest.fixture
def store(store):
    return _project(store)


@pytest.fixture
def index(store):
    return LineageIndex(store)


class TestReads:
    def test_an_asset_reads_its_sources_tables_and_components(self, index):
        reads = index.reads("sales")
        assert reads.sources == ("warehouse",)
        assert reads.tables == (("warehouse", "orders"),)
        assert reads.components == ("Chart", "Markdown", "Table")
        assert reads.made_from is None

    def test_nodes_downstream_of_a_table_use_it_too(self, index):
        reads = index.reads("sales")
        assert reads.nodes[("table", ("warehouse", "orders"))] == ("orders", "revenue_chart")

    def test_a_whole_source_counts_without_a_table(self, index):
        reads = index.reads("ops")
        assert reads.sources == ("files", "warehouse")
        assert reads.tables == (("warehouse", "events"),)

    def test_a_report_names_the_dashboard_it_was_made_from(self, index):
        assert index.reads("sales-report").made_from == "sales"

    def test_a_dashboard_names_the_chats_that_added_answers_to_it(self, index):
        assert index.reads("sales").fed_by == ("ana-chat", "bob-chat")

    def test_an_unknown_asset_reads_nothing(self, index):
        assert index.reads("missing") is None


class TestUsedBy:
    def test_a_table_is_used_by_every_asset_reading_it_with_its_nodes(self, index):
        uses = {u.asset_id: u for u in index.used_by_table("warehouse", "orders").uses}
        assert set(uses) == {"sales", "sales-report", "ana-chat", "bob-chat"}
        assert uses["sales"].nodes == ("orders", "revenue_chart")
        assert uses["sales-report"].kind == REPORT_KIND

    def test_a_source_is_used_by_the_assets_reading_any_of_its_tables(self, index):
        ids = {u.asset_id for u in index.used_by_source("warehouse").uses}
        assert ids == {"sales", "ops", "sales-report", "ana-chat", "bob-chat"}
        assert [u.asset_id for u in index.used_by_source("files").uses] == ["ops"]

    def test_a_table_nobody_reads_has_no_dependents(self, index):
        assert not index.used_by_table("warehouse", "returns")
        assert len(index.used_by_source("nowhere")) == 0

    def test_a_component_is_used_by_the_assets_placing_it(self, index):
        uses = index.used_by_component("Chart").uses
        assert [(u.asset_id, u.nodes) for u in uses] == [("sales", ("revenue_chart",))]

    def test_a_component_saved_under_a_former_id_counts_for_the_current_one(self, store):
        index = LineageIndex(store, aliases={"Chart": "LineChart"})
        assert [u.asset_id for u in index.used_by_component("LineChart").uses] == ["sales"]
        assert [u.asset_id for u in index.used_by_component("Chart").uses] == ["sales"]

    def test_an_asset_is_used_by_reports_made_from_it_and_chats_adding_to_it(self, index):
        uses = {u.asset_id: u.kind for u in index.used_by_asset("sales").uses}
        assert uses == {"sales-report": REPORT_KIND, "ana-chat": CHAT_KIND, "bob-chat": CHAT_KIND}

    def test_usage_maps_list_every_table_source_and_component(self, index):
        assert ("warehouse", "events") in index.table_usage()
        assert set(index.source_usage()) == {"warehouse", "files"}
        assert "Markdown" in index.component_usage()

    def test_an_unknown_kind_is_refused(self, index):
        with pytest.raises(ValueError):
            index.dependents("column", "x")


class TestVisibility:
    def test_chats_are_named_only_to_their_owner(self, index):
        dependents = index.used_by_asset("sales")
        shown, hidden = dependents.visible_to(Identity(user="ana"))
        assert {u.asset_id for u in shown} == {"sales-report", "ana-chat"}
        assert hidden == 1

    def test_with_a_store_assets_the_person_may_not_open_are_counted(self, store, index):
        store.set_permission("sales-report", Permission(allow_users=frozenset({"ana"})))
        shown, hidden = index.used_by_asset("sales").visible_to(
            Identity(user="carol"), store=store
        )
        assert shown == []
        assert hidden == 3


class TestCache:
    def _counting(self, store):
        calls = []

        def reads(model):
            calls.append(model.asset_id)
            return []

        return LineageIndex(store, reads), calls

    def test_it_is_built_once_until_the_store_changes(self, store):
        index, calls = self._counting(store)
        index.used_by_source("warehouse")
        index.used_by_table("warehouse", "orders")
        assert len(calls) == 5

    def test_a_save_rebuilds_only_the_asset_it_changed(self, store):
        index, calls = self._counting(store)
        index.assets()
        calls.clear()
        model = store._load_any("ops")
        model.items.append(AssetItem("more", "Chart"))
        store.save_asset(model)
        index.assets()
        assert calls == ["ops"]

    @all_stores
    def test_a_save_shows_at_once(self, store):
        index = LineageIndex(store)
        assert not index.used_by_table("warehouse", "returns")
        model = store._load_any("ops")
        model.items.append(_table("returns", "warehouse", "returns"))
        store.save_asset(model)
        assert [u.asset_id for u in index.used_by_table("warehouse", "returns").uses] == ["ops"]

    @all_stores
    def test_a_delete_a_rename_and_a_new_owner_show_at_once(self, store):
        index = LineageIndex(store)
        store.rename_asset("bob", "ops", "Ops daily")
        assert [u.title for u in index.used_by_source("files").uses] == ["Ops daily"]
        store.set_owner("ops", "cy")
        assert [u.owner for u in index.used_by_source("files").uses] == ["cy"]
        store.delete_asset("cy", "ops")
        assert not index.used_by_source("files")

    def test_a_change_re_reads_only_that_asset(self, store, monkeypatch):
        index = LineageIndex(store)
        index.assets()
        listed = []
        monkeypatch.setattr(store, "all_assets", lambda *a, **k: listed.append(1) or [])
        model = store._load_any("ops")
        model.items.append(_table("returns", "warehouse", "returns"))
        store.save_asset(model)
        store.rename_asset("ana", "sales", "Sales daily")
        assert index.used_by_table("warehouse", "returns")
        assert "Sales daily" in [u.title for u in index.used_by_source("warehouse").uses]
        assert len(index.assets()) == 5
        assert listed == []

    def test_a_change_naming_no_asset_reads_them_all_again(self, store, monkeypatch):
        index = LineageIndex(store)
        index.assets()
        listed = []
        all_assets = store.all_assets
        monkeypatch.setattr(store, "all_assets", lambda *a, **k: listed.append(1) or all_assets())
        store_changed(store)
        index.assets()
        assert listed == [1]

    def test_a_subclass_overriding_save_still_invalidates(self):
        class Recording(MemoryAssetStore):
            def save_asset(self, dashboard):
                return super().save_asset(dashboard)

        store = Recording()
        index = LineageIndex(store)
        assert not index.used_by_source("warehouse")
        store.save_asset(AssetModel("a", "ana", "A", items=[_table("t", "warehouse")]))
        assert index.used_by_source("warehouse")

    def test_sessions_share_one_index_per_store_and_hook(self, store):
        assert lineage_index(store) is lineage_index(store)
        assert lineage_index(store) is not lineage_index(store, lambda model: [])

    def test_a_hook_made_per_session_does_not_keep_the_session_alive(self, store):
        class Session:
            def reads(self, model):
                return []

        session = Session()
        closure = lambda model, session=session: []
        lineage_index(store, session.reads)
        lineage_index(store, closure)
        alive = weakref.ref(session)
        del session, closure
        gc.collect()
        assert alive() is None
        assert len(lineage_module._indexes[store]) == 0

    def test_a_failed_listing_is_not_cached_as_empty(self, store, monkeypatch):
        index = LineageIndex(store)
        real_all_assets = store.all_assets
        fail = True

        def flaky():
            if fail:
                raise RuntimeError("store unavailable")
            return real_all_assets()

        monkeypatch.setattr(store, "all_assets", flaky)
        assert index.used_by_source("warehouse").uses == ()
        fail = False
        assert len(index.used_by_source("warehouse").uses) == 5

    def test_a_failed_listing_keeps_the_previous_index(self, store, monkeypatch):
        index = LineageIndex(store)
        assert len(index.used_by_source("warehouse").uses) == 5
        index.invalidate()
        monkeypatch.setattr(
            store, "all_assets", lambda: (_ for _ in ()).throw(RuntimeError("store unavailable"))
        )
        assert len(index.used_by_source("warehouse").uses) == 5


class TestHook:
    def test_a_host_hook_replaces_the_config_reads(self, store):
        def reads(model):
            if model.asset_id == "sales":
                return [
                    DataRead("lake", "orders", "orders"),
                    ("lake", "customers", "note"),
                    ("lake", "regions"),
                    "archive",
                ]
            return []

        index = LineageIndex(store, reads)
        reads_ = index.reads("sales")
        assert reads_.sources == ("archive", "lake")
        assert reads_.tables == (("lake", "customers"), ("lake", "orders"), ("lake", "regions"))
        assert reads_.nodes[("table", ("lake", "regions"))] == ()
        assert not index.used_by_source("warehouse")

    def test_a_failing_hook_reads_nothing_and_is_logged(self, store, caplog):
        def reads(model):
            raise RuntimeError("no SQL parser")

        index = LineageIndex(store, reads)
        assert index.reads("sales").sources == ()
        assert index.reads("sales").components == ("Chart", "Markdown", "Table")
        assert "Could not read what the asset" in caplog.text


class TestMarkup:
    def test_what_breaks_lists_titles_nodes_and_hidden_chats(self, index):
        uses = index.used_by_table("warehouse", "orders").uses[:2]
        markup = what_breaks_markup(list(uses), 2, "These stop working.")
        assert "Used by 4" in markup
        assert "orders, revenue_chart" in markup
        assert "and 2 other private chats" in markup
        assert "These stop working." in markup

    def test_what_breaks_escapes_titles(self, store):
        store.save_asset(AssetModel("x", "ana", "<b>x</b>", items=[_table("t", "evil")]))
        markup = what_breaks_markup(LineageIndex(store).used_by_source("evil").uses)
        assert "&lt;b&gt;x&lt;/b&gt;" in markup and "<b>x</b>" not in markup

    def test_nothing_reads_as_no_markup(self):
        assert what_breaks_markup([], 0, "Gone.") == ""

    def test_the_used_by_cell_counts_by_kind(self, index):
        uses = [u for u in index.used_by_source("warehouse").uses if u.kind != CHAT_KIND]
        cells = used_by_icons(uses, hidden=2)
        assert [(c["icon"], c["label"]) for c in cells] == [
            ("dashboard", "2"),
            ("description", "1"),
            ("chat_bubble_outline", "2"),
        ]
        assert cells[0]["title"] == "Dashboards: Operations, Sales"
        assert used_by_icons([])["off"] is True

    def test_an_assets_info_says_what_it_reads_and_what_uses_it(self, index):
        markup = asset_lineage_markup(
            index, "sales", Identity(user="ana"), component_titles={"Chart": "Line chart"}
        )
        assert "Reads data from" in markup and "warehouse" in markup and "orders" in markup
        assert "Line chart" in markup and "revenue_chart" in markup
        assert "Ana&#x27;s questions" in markup
        assert "answers from 1 other chat" in markup
        assert "Sales report" in markup
        assert "Bob&#x27;s questions" not in markup


@pytest.fixture
def make_app(tmp_path):
    from tests._helpers.fakes import FakeLocation
    from tests._helpers.projects import project_package

    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        with project_package(tmp_path) as (project_dir, package):

            async def make(store, **params):
                app = FlowDashApp(project_dir=project_dir, package=package, store=store, **params)
                await app._ensure_components_loaded()
                app._notify = lambda *args, **kwargs: None
                return app

            yield make
    finally:
        pn.state._location = previous


class TestApp:
    async def test_the_app_shares_its_lineage_with_hosts(self, make_app):
        store = _project()
        app = await make_app(store)
        assert app.lineage is lineage_index(store, None, app.lineage.aliases)
        assert [u.asset_id for u in app.lineage.used_by_source("files").uses] == ["ops"]

    async def test_the_app_passes_its_reads_hook(self, make_app):
        def reads(model):
            return [("lake", "t")] if model.asset_id == "ops" else []

        app = await make_app(_project(), lineage_reads=reads)
        assert [u.asset_id for u in app.lineage.used_by_table("lake", "t").uses] == ["ops"]

    async def test_deleting_an_asset_lists_what_uses_it(self, make_app):
        store = _project()
        for model in store.all_assets():
            model.user_id = ME
            store.save_asset(model)
        app = await make_app(store)
        app._open_delete_dialog("sales", "Sales")
        breaks = app._dialog_breaks
        await _until(lambda: breaks.visible)
        assert "Sales report" in breaks.object
        assert "lose their link back to it" in breaks.object

    async def test_renaming_says_dependents_follow_the_new_name(self, make_app):
        store = _project()
        app = await make_app(store)
        app._open_rename_dialog("sales", "Sales")
        await _until(lambda: "follow the new name" in app._dialog_breaks.object)

    async def test_an_asset_nothing_uses_shows_no_list(self, make_app):
        store = _project()
        app = await make_app(store)
        app._open_delete_dialog("ops", "Operations")
        await asyncio.sleep(0.2)
        assert not app._dialog_breaks.visible
        app._open_delete_dialog("sales", "Sales")
        app._open_create_dialog()
        await asyncio.sleep(0.2)
        assert not app._dialog_breaks.visible

    async def test_deleting_in_admin_assets_lists_what_else_uses_them(self, tmp_path):
        from tests._helpers.admin import _app, _section

        app = _app(tmp_path, store=_project())
        view = _section(app, "assets")
        view.refresh()
        view.select("sales")
        view.ask("delete")
        breaks = view._dialog_breaks
        await _until(lambda: breaks.visible)
        assert "Sales report" in breaks.object
        view.select("sales-report")
        view.ask("delete")
        await asyncio.sleep(0.2)
        assert "Sales report" not in breaks.object


class TestSourcesAdmin:
    @pytest.fixture(autouse=True)
    def secret_env(self, monkeypatch):
        from panel_flowdash.secret_store import KEY_ENV, fernet_key

        pytest.importorskip("cryptography")
        monkeypatch.setenv(KEY_ENV, fernet_key())
        monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))

    def _view(self, tmp_path, registry):
        (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n")
        app = FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=_project(),
            notifications=False,
            include_builtin_components=False,
            source_registry=registry,
        )
        registry.connect(
            SourceRequest("warehouse", "warehouse", {"host": "db", "password": PASSWORD}, ME)
        )
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        return view

    def test_each_source_says_what_uses_it(self, tmp_path):
        view = self._view(tmp_path, FakeRegistry())
        row = next(r for r in view._table.object if r["id"] == "warehouse")
        assert [(c["icon"], c["label"]) for c in row["used"]] == [
            ("dashboard", "2"),
            ("description", "1"),
            ("chat_bubble_outline", "2"),
        ]

    def test_disconnecting_lists_the_assets_and_what_the_host_says(self, tmp_path):
        view = self._view(tmp_path, FakeRegistry(used=["Nightly export", "Sales"]))
        view.ask_disconnect("warehouse")
        markup = view._used_by.object
        assert view._used_by.visible
        assert "Sales report" in markup and "Operations" in markup
        assert "Nightly export" in markup
        assert markup.count(">Sales<") == 1
        assert "other private chats" in markup


class TestInfoPopup:
    async def test_the_info_popup_says_what_the_open_asset_reads(self, make_app):
        store = _project()
        for model in store.all_assets():
            model.user_id = ME
            store.save_asset(model)
        app = await make_app(store)
        await asyncio.sleep(0.2)
        editor = app._editor
        editor.load("sales")
        editor.editable = False
        bar = editor._dashboard_bar
        bar.sync()
        assert bar.info in bar.lead.objects
        await bar.toggle_info()
        assert bar.info_popup.open
        assert "Reads data from" in bar._lineage.object
        assert "Sales report" in bar._lineage.object
        await bar.toggle_info()
        assert not bar.info_popup.open

    async def test_without_a_lineage_hook_the_bar_offers_no_info(self, make_app):
        app = await make_app(_project())
        bar = app._editor._dashboard_bar
        bar.lineage = None
        app._editor.load("ops")
        app._editor.editable = False
        bar.sync()
        assert bar.info not in bar.lead.objects


def test_an_empty_assets_info_says_so(store):
    store.save_asset(AssetModel("empty", "ana", "Blank"))
    markup = asset_lineage_markup(LineageIndex(store), "empty", Identity(user="ana"))
    assert "reads no data and nothing uses it yet" in markup
