"""Tests for standalone reports: assets of kind "report", their listings and "Make a standalone report"."""

import json
import sqlite3
import sys
from contextlib import closing

import panel as pn
import pytest

from panel_flowdash.agent.yaml_format import (
    dashboard_from_dict,
    dashboard_to_dict,
    dashboard_to_yaml,
    parse_yaml,
)
from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import (
    DASHBOARD_KIND,
    REPORT_KIND,
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
    MemoryAssetStore,
)
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.groups import DashboardGroup
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.parameters import DashboardParameter
from panel_flowdash.standalone_report import standalone_report, used_nodes, with_upstream
from panel_flowdash.turns import AssetTurn
from panel_flowdash.ui.launcher import Launcher, parse_dashboard_file
from panel_flowdash.ui.reports import REPORTS_SECTION_ID
from tests.test_asset_store import _PRE_SETTINGS_SCHEMA
from tests.test_navigation import FakeLocation, _create_project

SELECTOR = "Analytics/selector"
CHART = "Analytics/chart"
AT = "2026-12-01T10:00:00Z"


@pytest.fixture(params=["sqlite", "memory", "json"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return AssetStore(tmp_path / "test.db")
    if request.param == "json":
        return JSONFolderAssetStore(tmp_path / "assets")
    return MemoryAssetStore()


def _reopened(store, tmp_path):
    if isinstance(store, AssetStore):
        return AssetStore(tmp_path / "test.db")
    if isinstance(store, JSONFolderAssetStore):
        return JSONFolderAssetStore(tmp_path / "assets")
    return store


class TestStores:
    def test_a_new_report_starts_with_an_empty_document(self, store, tmp_path):
        report = store.create_asset("ana", "Board deck", kind=REPORT_KIND)
        assert report.kind == REPORT_KIND
        assert report.report == {"blocks": []}
        stored = _reopened(store, tmp_path)._load_any(report.asset_id)
        assert stored.kind == REPORT_KIND
        assert stored.report == {"blocks": []}
        assert stored.tile_layout == []

    def test_the_source_link_is_kept_by_every_store(self, store, tmp_path):
        report = store.create_asset("ana", "Board deck", kind=REPORT_KIND)
        report.source = "fleet"
        store.save_asset(report)
        assert _reopened(store, tmp_path)._load_any(report.asset_id).source == "fleet"
        dashboard = store.create_asset("ana", "Fleet")
        assert _reopened(store, tmp_path)._load_any(dashboard.asset_id).source is None

    def test_listings_keep_reports_apart(self, store):
        store.create_asset("ana", "Fleet")
        report = store.create_asset("ana", "Fleet", kind=REPORT_KIND)
        assert [m.title for m in store.list_assets("ana")] == ["Fleet"]
        assert [m.asset_id for m in store.list_assets("ana", REPORT_KIND)] == [report.asset_id]
        identity = Identity(user="ana", oauth_user="ana")
        assert [m.kind for m in store.list_accessible(identity)] == [DASHBOARD_KIND]
        assert [m.kind for m in store.list_accessible(identity, kind=REPORT_KIND)] == [REPORT_KIND]
        assert store.title_exists("ana", "Fleet", kind=REPORT_KIND)
        assert not store.title_exists("ana", "Board deck", kind=REPORT_KIND)

    def test_a_report_is_shared_like_a_dashboard(self, store):
        report = store.create_asset("ana", "Board deck", kind=REPORT_KIND)
        bo = Identity(user="bo", oauth_user="bo")
        assert [m.asset_id for m in store.list_accessible(bo, kind=REPORT_KIND)] == [
            report.asset_id
        ]
        report.permission = Permission(allow_users=frozenset({"ana"}))
        store.save_asset(report)
        assert store.list_accessible(bo, kind=REPORT_KIND) == []

    def test_an_old_sqlite_database_gains_the_source_column(self, tmp_path):
        path = tmp_path / "legacy.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(_PRE_SETTINGS_SCHEMA)
            conn.execute(
                "INSERT INTO dashboards (dashboard_id, user_id, title, version, items_json) "
                "VALUES ('old', 'ana', 'Old', 3, '[]')"
            )
        store = AssetStore(path)
        assert store._load_any("old").source is None
        report = store.create_asset("ana", "R", kind=REPORT_KIND)
        report.source = "old"
        store.save_asset(report)
        assert AssetStore(path)._load_any(report.asset_id).source == "old"


class TestFiles:
    def test_a_report_round_trips_through_its_dict(self):
        model = AssetModel(
            asset_id="r", user_id="ana", title="R", kind=REPORT_KIND, source="fleet"
        )
        data = model.to_dict()
        assert data["kind"] == REPORT_KIND and data["source"] == "fleet"
        assert AssetModel.from_dict(data) == model

    def test_a_report_round_trips_through_the_yaml_format(self):
        model = AssetModel(
            asset_id="r", user_id="ana", title="R", kind=REPORT_KIND, report={"blocks": []}
        )
        assert dashboard_to_dict(model)["kind"] == REPORT_KIND
        assert dashboard_from_dict(parse_yaml(dashboard_to_yaml(model)))["kind"] == REPORT_KIND

    def test_an_imported_report_file_stays_a_report(self):
        model = AssetModel(
            asset_id="r", user_id="ana", title="R", kind=REPORT_KIND, report={"blocks": []}
        )
        assert parse_dashboard_file(dashboard_to_yaml(model), "bo").kind == REPORT_KIND

    @pytest.mark.parametrize("to_text", [dashboard_to_yaml, lambda m: json.dumps(m.to_dict())])
    def test_an_imported_report_drops_its_link_to_another_projects_dashboard(self, to_text):
        model = AssetModel(
            asset_id="r",
            user_id="ana",
            title="R",
            kind=REPORT_KIND,
            report={"blocks": []},
            source="fleet",
        )
        assert parse_dashboard_file(to_text(model), "bo").source is None


def _fleet() -> AssetModel:
    """A dashboard: a selector feeding two charts, and another selector feeding a third."""
    return AssetModel(
        asset_id="fleet",
        user_id="ana",
        title="Fleet",
        items=[
            AssetItem(instance_id="pick", component_id=SELECTOR, origin="t1"),
            AssetItem(instance_id="by_state", component_id=CHART, origin="t1"),
            AssetItem(instance_id="by_year", component_id=CHART, origin="t2"),
            AssetItem(instance_id="other", component_id=CHART),
            AssetItem(instance_id="lonely", component_id=SELECTOR),
        ],
        edges=[
            AssetEdge("pick", "company", "by_state", "company"),
            AssetEdge("pick", "company", "by_year", "company"),
            AssetEdge("lonely", "company", "other", "company"),
        ],
        tile_layout=[{"instance_id": "by_state", "width": 50}],
        groups=[
            DashboardGroup(id="trend", nodes=["by_year"]),
            DashboardGroup(id="spare", nodes=["other"]),
        ],
        turns=[
            AssetTurn(id="t1", actor="agent", at=AT, question="By state?"),
            AssetTurn(id="t2", actor="agent", at=AT),
            AssetTurn(id="t3", actor="user", at=AT),
        ],
        parameters={
            "company": DashboardParameter(node="pick", field="ref", type="string"),
            "unused": DashboardParameter(node="lonely", field="ref", type="string"),
        },
        filters=[{"column": "state", "exclude": ["by_state", "other"]}],
        settings={"description": "The fleet"},
        report={
            "title": "Fleet review",
            "blocks": [
                {"heading": "Summary"},
                {"text": "Most turbines: {{ by_state.company }}"},
                {"node": "by_state"},
                {"group": "spare"},
            ],
        },
        permission=Permission(allow_users=frozenset({"bo"})),
    )


class TestStandaloneClone:
    def test_used_nodes_follow_every_kind_of_block(self):
        fleet = _fleet()
        assert used_nodes(fleet, [{"node": "by_state"}]) == {"by_state"}
        assert used_nodes(fleet, [{"group": "spare"}]) == {"other"}
        assert used_nodes(fleet, [{"turn": "t2"}]) == {"by_year"}
        assert used_nodes(fleet, [{"text": "{{ by_year.company }} and {{ gone.x }}"}]) == {
            "by_year"
        }
        assert used_nodes(fleet, [{"heading": "Hi"}, {"node": "missing"}]) == set()

    def test_upstream_nodes_are_followed_through_every_edge(self):
        fleet = _fleet()
        assert with_upstream(fleet, {"by_state"}) == {"by_state", "pick"}
        assert with_upstream(fleet, {"other"}) == {"other", "lonely"}
        assert with_upstream(fleet, {"pick"}) == {"pick"}

    def test_only_the_used_nodes_and_their_upstream_are_cloned(self):
        fleet = _fleet()
        blocks = [{"heading": "Summary"}, {"node": "by_state"}, {"turn": "t3"}]
        report = standalone_report(fleet, blocks, asset_id="r1", user_id="bo", title="Review")
        assert report.kind == REPORT_KIND
        assert report.source == "fleet"
        assert (report.asset_id, report.user_id, report.title) == ("r1", "bo", "Review")
        assert [item.instance_id for item in report.items] == ["pick", "by_state"]
        assert [(e.source, e.target) for e in report.edges] == [("pick", "by_state")]
        assert report.tile_layout == []
        assert report.groups == []
        assert list(report.parameters) == ["company"]
        assert report.filters == [{"column": "state", "exclude": ["by_state"]}]
        assert [turn.id for turn in report.turns] == ["t1", "t3"]
        assert report.settings == {"description": "The fleet"}
        assert report.permission == Permission()
        assert report.report == {"blocks": blocks}

    def test_the_document_keeps_what_was_cloned(self):
        fleet = _fleet()
        report = standalone_report(
            fleet, fleet.report["blocks"], asset_id="r1", user_id="ana", title="Fleet review"
        )
        assert {item.instance_id for item in report.items} == {
            "pick",
            "by_state",
            "other",
            "lonely",
        }
        assert [(g.id, g.nodes) for g in report.groups] == [("spare", ["other"])]
        assert report.report["blocks"] == fleet.report["blocks"]
        # The source is left alone.
        assert len(fleet.items) == 5 and fleet.groups[0].nodes == ["by_year"]

    def test_the_clone_saves_and_reloads_in_every_store(self, store, tmp_path):
        fleet = _fleet()
        created = store.create_asset("ana", "Fleet review", kind=REPORT_KIND)
        report = standalone_report(
            fleet,
            [{"node": "by_state"}],
            asset_id=created.asset_id,
            user_id="ana",
            title=created.title,
        )
        report.revision = created.revision
        store.save_asset(report)
        stored = _reopened(store, tmp_path)._load_any(created.asset_id)
        assert stored.kind == REPORT_KIND and stored.source == "fleet"
        assert [item.instance_id for item in stored.items] == ["pick", "by_state"]
        assert stored.report == {"blocks": [{"node": "by_state"}]}


@pytest.fixture
async def app(tmp_path):
    _create_project(tmp_path)
    sys.path.insert(0, str(tmp_path))
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        instance = FlowDashApp(
            project_dir=tmp_path, store=AssetStore(tmp_path / "test.db"), notifications=False
        )
        await instance._ensure_components_loaded()
        instance._load_page_layout = lambda: None
        yield instance
    finally:
        pn.state._location = previous
        sys.path.remove(str(tmp_path))


def _save_fleet(app) -> AssetModel:
    created = app.store.create_asset(app._user_id, "Fleet")
    fleet = _fleet()
    fleet.asset_id, fleet.user_id, fleet.revision = (
        created.asset_id,
        app._user_id,
        created.revision,
    )
    fleet.permission = Permission()
    app.store.save_asset(fleet)
    return fleet


class TestApp:
    async def test_the_reports_section_follows_dashboards_and_opens_reports(self, app):
        assert [s.id for s in app.sections] == ["dashboards", REPORTS_SECTION_ID]
        section = app.sections[1]
        assert (section.label, section.icon, section.route) == (
            "Reports",
            "description",
            "reports",
        )
        items = {item["key"]: item for item in app._shell.rail_items()}
        keys = list(items)
        assert keys.index(REPORTS_SECTION_ID) == keys.index("dashboards") + 1
        # A plain click goes to the Reports page rather than opening a menu.
        assert items[REPORTS_SECTION_ID]["path"] == "/reports"
        assert "items" not in items[REPORTS_SECTION_ID]

    async def test_the_reports_route_is_served(self, tmp_path):
        _create_project(tmp_path)
        routes = FlowDashApp.build_routes(tmp_path, store=MemoryAssetStore())
        assert "/reports" in routes

    async def test_the_reports_page_is_browse_with_only_reports(self, app):
        app.store.create_asset(app._user_id, "Fleet")
        app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        page = app._reports_page()
        assert isinstance(page, Launcher)
        assert page.kind == REPORT_KIND
        assert [m.title for m in page.assets] == ["Board deck"]
        assert page._browser.show_kinds is False
        assert app._reports_page() is page
        page._browser.kind = "all"
        assert page.kind == REPORT_KIND
        assert [m.title for m in page.assets] == ["Board deck"]
        page.refresh()
        assert page.kind == REPORT_KIND and page._browser.kind == REPORT_KIND
        assert [m.title for m in page.assets] == ["Board deck"]

    async def test_the_reports_page_starts_empty_and_offers_a_report_first(self, app):
        app.store.create_asset(app._user_id, "Fleet")
        page = app._reports_page()
        browser = page._browser
        assert browser.items == []
        assert browser.empty == {
            "icon": "description",
            "title": "No reports yet",
            "text": "Reports you and your team make show up here.",
        }
        # New makes a report; its arrow imports one. Templates make dashboards, so they stay off.
        assert (browser.title, browser.new_label, browser.new_primary) == (
            "Reports",
            "New report",
            REPORT_KIND,
        )
        assert [i and i["new"] for i in page._new_items()] == [REPORT_KIND, None, "import"]
        assert browser.columns == ["owner", "edited", "sharing"]
        assert not browser.show_kinds

    async def test_creating_a_report_opens_its_editor(self, app):
        app._open_create_dialog(REPORT_KIND)
        assert app._dialog_context == {"action": "create", "kind": "report"}
        app._dialog_name_input._process_events({"value_input": "Board deck"})
        app._on_dialog_confirm(None)
        (report,) = app.store.list_assets(app._user_id, REPORT_KIND)
        assert report.title == "Board deck"
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{report.asset_id}"
        app._load_dashboard_sync(report.asset_id, edit=True)
        editor = app._editor
        assert editor.is_report and editor.editable
        assert editor.surface == "report"

    async def test_a_report_name_may_repeat_a_dashboard_name_but_not_a_report_name(self, app):
        app.store.create_asset(app._user_id, "Fleet")
        app._open_create_dialog(REPORT_KIND)
        assert app._validate_dashboard_name("Fleet") is None
        app.store.create_asset(app._user_id, "Deck", kind=REPORT_KIND)
        assert app._validate_dashboard_name("Deck") == "A report with this name already exists."

    async def test_a_report_shows_its_document_and_no_tile_grid(self, app):
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        app._load_dashboard_sync(report.asset_id)
        editor = app._editor
        bar = editor._dashboard_bar
        assert editor.surface == "report"
        assert bar.output_toggle.visible is False
        editor.surface = "workspace"
        assert editor.surface == "report"
        assert {i["action"] for i in bar._overflow_items() if i} >= {"download"}
        assert "standalone_report" not in {i["action"] for i in bar._overflow_items() if i}

        app._load_dashboard_sync(report.asset_id, edit=True)
        assert editor.surface == "report"
        assert "split" not in bar.mode_tabs.options.values()
        bar._choose_tab("wiring")
        assert (editor.surface, editor.mode) == ("workspace", "wiring")
        bar._choose_tab("dashboard")
        assert editor.surface == "report"

    async def test_saving_a_report_keeps_its_kind_source_and_no_layout(self, app):
        fleet = _save_fleet(app)
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        report.items = [AssetItem(instance_id="pick", component_id=SELECTOR)]
        report.source = fleet.asset_id
        app.store.save_asset(report)
        app._load_dashboard_sync(report.asset_id, edit=True)
        app._editor.save()
        stored = app.store._load_any(report.asset_id)
        assert stored.kind == REPORT_KIND and stored.source == fleet.asset_id
        assert stored.tile_layout == []
        assert [item.instance_id for item in stored.items] == ["pick"]

    async def test_opening_a_dashboard_after_a_report_shows_its_tiles(self, app):
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        dash = app.store.create_asset(app._user_id, "Fleet")
        app._load_dashboard_sync(report.asset_id)
        app._load_dashboard_sync(dash.asset_id)
        app._editor.surface = "workspace"
        assert app._editor.surface == "workspace"
        assert app._editor._dashboard_bar.output_toggle.visible is True

    async def test_the_breadcrumb_and_rail_put_a_report_under_reports(self, app):
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{report.asset_id}"
        app._load_dashboard_sync(report.asset_id)
        crumbs = app._shell.crumbs()
        assert [(c.label, c.path) for c in crumbs] == [
            ("Reports", "/reports"),
            ("Board deck", None),
        ]
        assert app._shell._active() == REPORTS_SECTION_ID

    async def test_make_a_standalone_report_from_a_dashboards_report(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        editor = app._editor
        bar = editor._dashboard_bar
        assert "standalone_report" not in {i["action"] for i in bar._overflow_items() if i}
        editor.surface = "report"
        bar.sync()
        actions = {i["action"] for i in bar._overflow_items() if i}
        assert "standalone_report" in actions
        bar._on_overflow({"action": "standalone_report"})
        (report,) = app.store.list_assets(app._user_id, REPORT_KIND)
        assert report.title == "Fleet review"
        assert report.source == fleet.asset_id
        assert {item.instance_id for item in report.items} == {
            "pick",
            "by_state",
            "other",
            "lonely",
        }
        assert report.tile_layout == []
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{report.asset_id}"
        # The dashboard is unchanged.
        assert len(app.store._load_any(fleet.asset_id).items) == 5

    async def test_a_derived_report_becomes_its_blocks(self, app):
        fleet = _save_fleet(app)
        stored = app.store._load_any(fleet.asset_id)
        stored.report = None
        stored.groups = []
        stored.tile_layout = [
            {"instance_id": "by_state", "width": 50},
            {"instance_id": "by_year", "visible": False},
            {"instance_id": "other", "visible": False},
            {"instance_id": "lonely", "visible": False},
        ]
        app.store.save_asset(stored)
        app._load_dashboard_sync(fleet.asset_id)
        model = app._make_standalone_report()
        assert model is not None
        assert model.title == "Fleet"
        node_blocks = [b["node"] for b in model.report["blocks"] if "node" in b]
        assert "by_state" in node_blocks and "other" not in node_blocks
        assert {item.instance_id for item in model.items} >= {"pick", "by_state"}
        assert "other" not in {item.instance_id for item in model.items}

    async def test_a_viewer_who_may_not_copy_cannot_make_one(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        app._can_copy_dashboard = lambda model: False
        assert app._make_standalone_report() is None
        assert app.store.list_assets(app._user_id, REPORT_KIND) == []

    async def test_duplicating_a_report_keeps_it_a_report(self, app):
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        report.source = "fleet"
        app.store.save_asset(report)
        copy = app._duplicate_dashboard(report.asset_id)
        assert copy.kind == REPORT_KIND
        assert copy.title == "Board deck copy"
        assert copy.source is None
        assert app._duplicate_dashboard(report.asset_id).title == "Board deck copy 2"

    async def test_make_a_standalone_report_is_only_offered_when_the_viewer_may_copy(self, app):
        fleet = _save_fleet(app)
        bar = app._editor._dashboard_bar
        assert bar.may_make_standalone_report == app._can_copy_dashboard
        app._load_dashboard_sync(fleet.asset_id)
        app._editor.surface = "report"
        bar.may_make_standalone_report = lambda model: False
        bar.sync()
        assert "standalone_report" not in {i["action"] for i in bar._overflow_items() if i}

    async def test_a_standalone_report_links_back_to_its_dashboard(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        app._editor.surface = "report"
        report = app._make_standalone_report()
        app._load_dashboard_sync(report.asset_id, edit=True)
        bar = app._editor._dashboard_bar
        (link,) = [i for i in bar._overflow_items() if i and i["action"] == "open_source"]
        assert link["label"] == "From Fleet"
        bar._on_overflow(link)
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{fleet.asset_id}"

    @pytest.mark.parametrize("gone", [True, False])
    async def test_the_link_is_hidden_when_the_dashboard_is_gone_or_not_readable(self, app, gone):
        source = app.store.create_asset("zed", "Secret plans")
        if gone:
            app.store.delete_asset("zed", source.asset_id)
        else:
            source.permission = Permission(allow_users=frozenset({"zed"}))
            app.store.save_asset(source)
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        report.source = source.asset_id
        app.store.save_asset(report)
        app._load_dashboard_sync(report.asset_id, edit=True)
        items = app._editor._dashboard_bar._overflow_items()
        assert "open_source" not in {i["action"] for i in items if i}
        assert not any("Secret plans" in i["label"] for i in items if i)

    async def test_deleting_a_report_says_report(self, app):
        report = app.store.create_asset(app._user_id, "Board deck", kind=REPORT_KIND)
        app._open_delete_dialog(report.asset_id, report.title)
        assert app._dialog_context == {
            "action": "delete",
            "asset_id": report.asset_id,
            "kind": REPORT_KIND,
        }
        assert app._dialog_confirm_button.label == "Delete report"
        app._open_rename_dialog(report.asset_id, report.title)
        assert app._dialog.title == "Rename report"
