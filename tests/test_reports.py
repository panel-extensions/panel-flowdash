"""Tests for standalone reports: assets of kind "report", their listings and "Make a standalone report"."""

import datetime as dt
import json
import sqlite3
import sys
from contextlib import closing

import panel as pn
import pytest

from panel_flowdash import auto_layout
from panel_flowdash.agent.yaml_format import (
    dashboard_from_dict,
    dashboard_to_dict,
    dashboard_to_yaml,
    parse_yaml,
)
from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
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
from panel_flowdash.standalone_report import (
    RelatedAsset,
    dashboard_from_report,
    related_assets,
    standalone_report,
    used_nodes,
    with_upstream,
)
from panel_flowdash.turns import AssetTurn
from panel_flowdash.ui.create_copy_dialog import build_create_copy_dialog
from panel_flowdash.ui.launcher import Launcher, parse_dashboard_file
from panel_flowdash.ui.report_view import ReportView
from panel_flowdash.ui.reports import REPORTS_SECTION_ID
from tests._helpers.fakes import FakeLocation
from tests._helpers.projects import _create_project
from tests._helpers.schemas import _PRE_SETTINGS_SCHEMA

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

    def test_the_entire_graph_is_copied_with_provenance(self):
        fleet = _fleet()
        blocks = [{"heading": "Summary"}, {"node": "by_state"}, {"turn": "t3"}]
        report = standalone_report(fleet, blocks, asset_id="r1", user_id="bo", title="Review")
        assert report.kind == REPORT_KIND
        assert report.source == "fleet"
        assert (report.asset_id, report.user_id, report.title) == ("r1", "bo", "Review")
        assert {item.instance_id for item in report.items} == {
            item.instance_id for item in fleet.items
        }
        assert {(e.source, e.target) for e in report.edges} == {
            (e.source, e.target) for e in fleet.edges
        }
        src_by_id = {item.instance_id: item for item in fleet.items}
        for item in report.items:
            orig = src_by_id[item.instance_id]
            assert item.uid != orig.uid
            assert item.copied_from == {"asset": "fleet", "uid": orig.uid}
        assert report.tile_layout == []
        assert [(g.id, g.nodes) for g in report.groups] == [(g.id, g.nodes) for g in fleet.groups]
        assert set(report.parameters) == {"company", "unused"}
        assert report.filters == [{"column": "state", "exclude": ["by_state", "other"]}]
        assert [turn.id for turn in report.turns] == ["t1", "t2", "t3"]
        assert report.settings == {"description": "The fleet"}
        assert report.permission == Permission()
        assert report.report == {"blocks": blocks}

    def test_the_document_keeps_what_was_cloned(self):
        fleet = _fleet()
        report = standalone_report(
            fleet, fleet.report["blocks"], asset_id="r1", user_id="ana", title="Fleet review"
        )
        assert {item.instance_id for item in report.items} == {
            item.instance_id for item in fleet.items
        }
        assert [(g.id, g.nodes) for g in report.groups] == [
            ("trend", ["by_year"]),
            ("spare", ["other"]),
        ]
        assert report.report["blocks"] == fleet.report["blocks"]
        # The source is left alone.
        assert len(fleet.items) == 5 and fleet.groups[0].nodes == ["by_year"]

    def test_an_empty_report_still_copies_the_whole_graph(self):
        fleet = _fleet()
        report = standalone_report(fleet, [], asset_id="r1", user_id="bo", title="Blank")
        assert report.report == {"blocks": []}
        assert {item.instance_id for item in report.items} == {
            item.instance_id for item in fleet.items
        }

    def test_dashboard_from_report_copies_whole_graph_and_lays_out_block_tiles(self):
        fleet = _fleet()
        report = standalone_report(
            fleet,
            [{"heading": "Summary"}, {"node": "by_state"}, {"group": "spare"}],
            asset_id="r1",
            user_id="ana",
            title="Fleet report",
        )
        dash = dashboard_from_report(report, asset_id="d2", user_id="bo", title="From report")
        assert dash.kind == DASHBOARD_KIND
        assert dash.source == "r1"
        assert dash.user_id == "bo"
        assert dash.permission == Permission()
        assert dash.report is None
        assert {item.instance_id for item in dash.items} == {
            item.instance_id for item in report.items
        }
        assert {(e.source, e.target) for e in dash.edges} == {
            (e.source, e.target) for e in report.edges
        }
        rep_by_id = {item.instance_id: item for item in report.items}
        for item in dash.items:
            orig = rep_by_id[item.instance_id]
            assert item.uid != orig.uid
            assert item.copied_from == {"asset": "r1", "uid": orig.uid}
        visible = {e["instance_id"] for e in dash.tile_layout if e.get("visible", True)}
        hidden = {e["instance_id"] for e in dash.tile_layout if e.get("visible") is False}
        assert visible == {"by_state", "other"}
        assert hidden == {"pick", "by_year", "lonely"}

    def test_empty_dashboard_from_report_hides_all_tiles_and_keeps_graph(self):
        fleet = _fleet()
        report = standalone_report(
            fleet, [{"node": "by_state"}], asset_id="r1", user_id="ana", title="Fleet report"
        )
        dash = dashboard_from_report(
            report, asset_id="d2", user_id="bo", title="Blank dash", empty=True
        )
        assert {item.instance_id for item in dash.items} == {
            item.instance_id for item in report.items
        }
        assert all(entry.get("visible") is False for entry in dash.tile_layout)
        assert len(dash.tile_layout) == len(dash.items)

    def test_related_assets_finds_source_and_copied_from_links(self):
        fleet = _fleet()
        rep = standalone_report(
            fleet, [{"node": "by_state"}], asset_id="r1", user_id="ana", title="Q3 review"
        )
        # Another asset linked only via copied_from (no source field).
        extra = AssetModel(
            asset_id="d3",
            user_id="ana",
            title="Derived dash",
            items=[
                AssetItem(
                    instance_id="by_state",
                    component_id=CHART,
                    copied_from={"asset": fleet.asset_id, "uid": fleet.items[1].uid},
                )
            ],
        )
        rel_from_dash = related_assets(fleet, [fleet, rep, extra])
        assert [(r.asset_id, r.label, r.relation) for r in rel_from_dash] == [
            ("r1", "Report: Q3 review", "derived"),
            ("d3", "Dashboard: Derived dash", "copied_to"),
        ]
        rel_from_rep = related_assets(rep, [fleet, rep, extra])
        assert [(r.asset_id, r.label, r.relation) for r in rel_from_rep] == [
            ("fleet", "Dashboard: Fleet", "source"),
        ]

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
        assert {item.instance_id for item in stored.items} == {
            item.instance_id for item in fleet.items
        }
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


def _undo_copy(app):
    undo = next(b for b in app._snackbar._actions_row.objects if b.label == "Undo")
    undo.clicks += 1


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
    async def test_the_reports_section_opens_reports(self, app):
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
        assert routes["/"]()._is_route("/reports")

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
        assert not hasattr(bar, "output_toggle")
        editor.surface = "workspace"
        assert editor.surface == "report"
        actions = {i["action"] for i in bar._overflow_items() if i}
        assert {"create_dashboard", "download"} <= actions
        assert "create_report" not in actions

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
        assert not hasattr(app._editor._dashboard_bar, "output_toggle")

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

    async def test_create_report_from_dashboard_copies_whole_graph_and_navigates_to_edit(
        self, app
    ):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        bar = app._editor._dashboard_bar
        items = [i for i in bar._overflow_items() if i]
        assert items[0]["action"] == "create_report"
        assert items[0]["label"] == "Create report from this dashboard"
        model = app._make_standalone_report()
        assert model is not None
        (report,) = app.store.list_assets(app._user_id, REPORT_KIND)
        assert report.title == "Fleet report"
        assert report.source == fleet.asset_id
        assert {item.instance_id for item in report.items} == {
            item.instance_id for item in fleet.items
        }
        assert report.tile_layout == []
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{report.asset_id}"
        assert pn.state.location.search == "?edit=true"
        assert app._snackbar.visible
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
        assert model.title == "Fleet report"
        node_blocks = [b["node"] for b in model.report["blocks"] if "node" in b]
        assert "by_state" in node_blocks and "other" not in node_blocks
        # Whole graph is copied even when only one node is in the derived blocks.
        assert {item.instance_id for item in model.items} == {
            item.instance_id for item in fleet.items
        }

    async def test_create_dashboard_from_report_copies_whole_graph_and_opens_layout(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._make_standalone_report(title="Q3 review")
        app._load_dashboard_sync(report.asset_id)
        bar = app._editor._dashboard_bar
        items = [i for i in bar._overflow_items() if i]
        assert items[0]["action"] == "create_dashboard"
        assert items[0]["label"] == "Create dashboard from this report"
        dash = app._create_dashboard_from_report(title="Q3 dashboard")
        assert dash is not None
        assert dash.kind == DASHBOARD_KIND
        assert dash.source == report.asset_id
        assert {item.instance_id for item in dash.items} == {
            item.instance_id for item in report.items
        }
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"
        assert pn.state.location.search == "?edit=true"
        app._load_dashboard_sync(dash.asset_id, edit=True)
        assert app._editor.editable and app._editor.mode == "dashboard"

    async def test_undo_created_copy_deletes_asset_and_returns_to_source(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._make_standalone_report(title="Temp report")
        assert app.store._load_any(report.asset_id) is not None
        _undo_copy(app)
        assert app.store._load_any(report.asset_id) is None
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{fleet.asset_id}"

    async def test_copy_does_not_overwrite_or_delete_a_reused_json_slug(
        self, app, tmp_path, monkeypatch
    ):
        app.store = JSONFolderAssetStore(tmp_path / "json")
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        create = app.store.create_asset

        def replace(owner, title, *, kind):
            original = create(owner, title, kind=kind)
            app.store.delete_asset(owner, original.asset_id)
            create(owner, title, kind=kind)
            return original

        monkeypatch.setattr(app.store, "create_asset", replace)
        assert app._make_standalone_report(title="Review") is None
        (replacement,) = app.store.list_assets(app._user_id, REPORT_KIND)
        assert replacement.title == "Review" and replacement.source is None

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
        assert bar.may_copy == app._can_copy_dashboard
        app._load_dashboard_sync(fleet.asset_id)
        bar.may_copy = lambda model: False
        bar.sync()
        assert "create_report" not in {i["action"] for i in bar._overflow_items() if i}

    async def test_a_standalone_report_links_back_to_its_dashboard(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._make_standalone_report()
        app._load_dashboard_sync(report.asset_id, edit=True)
        bar = app._editor._dashboard_bar
        assert bar.sibling_chip.visible
        assert bar.sibling_chip.label == "Dashboard: Fleet"
        (link,) = [
            i
            for i in bar._overflow_items()
            if i and i["action"] == f"open_sibling:{fleet.asset_id}"
        ]
        assert link["label"] == "Dashboard: Fleet"
        bar._on_overflow(link)
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{fleet.asset_id}"
        # Breadcrumb sibling menu also lists Related siblings.
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{report.asset_id}")
        seg = app._shell._asset_segment()
        related_items = [i for i in seg.items if i.get("group") == "Related"]
        assert [i["label"] for i in related_items] == ["Dashboard: Fleet"]

    async def test_report_rebuilds_and_breadcrumb_reuse_the_related_lookups(
        self, app, monkeypatch
    ):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._make_standalone_report(title="Fleet report")
        app._load_dashboard_sync(report.asset_id)
        origin_calls = []
        provider = app._editor._report_origin
        app._editor._report_origin = lambda model: origin_calls.append(1) or provider(model)
        related_calls = []
        related = app._related_assets
        monkeypatch.setattr(
            app, "_related_assets", lambda *a, **kw: related_calls.append(1) or related(*a, **kw)
        )
        view = ReportView(editor=app._editor)
        for _ in range(3):
            view._sync_origin()
        assert len(origin_calls) == 1
        assert view._origin_row.visible
        assert view._origin_link.label == "Fleet"

        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{report.asset_id}")
        seg = app._shell._asset_segment()
        assert [i["label"] for i in seg.items if i.get("group") == "Related"] == [
            "Dashboard: Fleet"
        ]
        assert related_calls == []

        app._editor._dashboard_bar.refresh_related()
        view._sync_origin()
        assert len(origin_calls) == 2

    async def test_dashboard_moves_the_report_link_to_the_menu_when_the_chip_is_hidden(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._make_standalone_report(title="Q3 fleet review")
        app._load_dashboard_sync(fleet.asset_id)
        bar = app._editor._dashboard_bar
        assert bar.sibling_chip.visible
        assert bar.sibling_chip.label == "Report: Q3 fleet review"
        action = f"open_sibling:{report.asset_id}"
        bar.breakpoint = "md"
        assert action not in {i["action"] for i in bar.overflow.items if i}
        bar.breakpoint = "sm"
        (link,) = [i for i in bar.overflow.items if i and i["action"] == action]
        assert link["label"] == "Report: Q3 fleet review"

    async def test_embedded_report_is_promoted_for_editors_and_read_only_for_viewers(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        bar = app._editor._dashboard_bar
        assert "embedded_report" in {i["action"] for i in bar._overflow_items() if i}
        # Viewer sees the embedded report read-only without modifying the dashboard.
        orig_can_edit = app._can_edit_dashboard
        app._can_edit_dashboard = lambda _a: False
        try:
            assert app._open_embedded_report() is None
            assert app._editor.surface == "report"
            assert app.store._load_any(fleet.asset_id).report is not None
            assert app.store.list_assets(app._user_id, REPORT_KIND) == []
        finally:
            app._can_edit_dashboard = orig_can_edit
        # Editor promotes the embedded report and clears it from the dashboard in one undoable edit.
        app._load_dashboard_sync(fleet.asset_id)
        promoted = app._open_embedded_report()
        assert promoted is not None
        assert promoted.kind == REPORT_KIND
        assert promoted.title == "Fleet review"
        assert promoted.source == fleet.asset_id
        assert promoted.report["blocks"] == fleet.report["blocks"]
        assert app.store._load_any(fleet.asset_id).report is None
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{promoted.asset_id}"
        assert pn.state.location.search == "?edit=true"
        # Undo restores the embedded report on the dashboard and removes the promoted report.
        _undo_copy(app)
        assert app.store._load_any(promoted.asset_id) is None
        assert app.store._load_any(fleet.asset_id).report == fleet.report

    async def test_undo_uses_the_source_title_at_the_time_of_promotion(self, app, monkeypatch):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        save = app._editor.save

        def rename_then_save():
            app.store.rename_asset(fleet.user_id, fleet.asset_id, "Renamed")
            return save()

        monkeypatch.setattr(app._editor, "save", rename_then_save)
        promoted = app._open_embedded_report()
        _undo_copy(app)
        restored = app.store._load_any(fleet.asset_id)
        assert restored.title == "Renamed" and restored.report == fleet.report
        assert app.store._load_any(promoted.asset_id) is None

    async def test_command_palette_offers_create_report_and_create_dashboard(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        ids = {item["id"] for item in app._command_palette.items()}
        assert "action:create_report" in ids
        assert "action:create_dashboard" not in ids
        report = app._make_standalone_report(title="Fleet report")
        app._load_dashboard_sync(report.asset_id)
        ids = {item["id"] for item in app._command_palette.items()}
        assert "action:create_dashboard" in ids
        assert "action:create_report" not in ids

    def test_create_copy_dialog_validates_and_submits_mode(self):
        fleet = _fleet()
        created = []
        closed = []
        parts = build_create_copy_dialog(
            fleet,
            REPORT_KIND,
            default_title="Fleet report",
            validate_title=lambda t: "Title cannot be empty." if not t else None,
            on_create=lambda title, empty: created.append((title, empty)),
            on_close=lambda: closed.append(True),
        )
        assert parts.dialog_title == "Create a report"
        assert parts.title_input.value == "Fleet report"
        assert parts.start_with.value == "seeded"
        assert not parts.create_button.disabled
        parts.title_input._process_events({"value_input": ""})
        assert parts.create_button.disabled
        parts.title_input._process_events({"value_input": "Q3 review"})
        assert not parts.create_button.disabled
        parts.start_with.value = "empty"
        parts.create_button.clicks += 1
        assert created == [("Q3 review", True)]
        assert closed == [True]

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
        assert f"open_sibling:{source.asset_id}" not in {i["action"] for i in items if i}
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

    async def test_promoted_report_keeps_the_dashboards_owner_and_audience(self, app, monkeypatch):
        monkeypatch.setattr(app, "_default_allow", lambda: False)
        fleet = _save_fleet(app)
        app.store.set_owner(fleet.asset_id, "ana")
        stored = app.store._load_any(fleet.asset_id)
        stored.permission = Permission(
            allow_groups=frozenset({"sales"}), allow_edit_users=frozenset({"bob"})
        )
        app.store.save_asset(stored)

        def act_as(user, groups=()):
            app._identity = Identity(user=user, oauth_user=user, groups=frozenset(groups))
            app._user_id = user

        act_as("bob")
        app._load_dashboard_sync(fleet.asset_id)
        promoted = app._open_embedded_report()
        assert promoted is not None
        assert promoted.user_id == "ana"
        assert promoted.permission == stored.permission
        assert app.store._load_any(fleet.asset_id).report is None

        for user, groups in (("carol", {"sales"}), ("ana", ())):
            act_as(user, groups)
            dashboard = app.store.load_for_access(
                app._identity, fleet.asset_id, default_allow=False
            )
            assert [r.asset_id for r in app._related_assets(dashboard)] == [promoted.asset_id]
            assert (
                app.store.load_for_access(app._identity, promoted.asset_id, default_allow=False)
                is not None
            )
        act_as("dave")
        assert (
            app.store.load_for_access(app._identity, promoted.asset_id, default_allow=False)
            is None
        )

    @pytest.mark.parametrize("change", ["source", "report", "dirty", "delete_failed"])
    async def test_undo_promotion_keeps_intervening_edits(self, app, monkeypatch, change):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._open_embedded_report()
        if change == "dirty":
            app._editor.dirty = True
        elif change == "delete_failed":
            monkeypatch.setattr(app.store, "delete_asset_unless_discussed", lambda *a, **kw: False)
        else:
            edited = app.store._load_any(fleet.asset_id if change == "source" else report.asset_id)
            edited.report = {"blocks": [], "title": "Newer"}
            app.store.save_asset(edited)
        _undo_copy(app)
        current = app.store._load_any(report.asset_id)
        assert current is not None
        assert current.report == (edited.report if change == "report" else report.report)
        assert app.store._load_any(fleet.asset_id).report == (
            edited.report if change == "source" else None
        )
        if change == "dirty":
            assert app._editor.dirty

    async def test_undo_promoted_report_preserves_copy_on_restore_failure_or_revoked_edit(
        self, app
    ):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        promoted = app._open_embedded_report()
        assert promoted is not None
        assert app.store._load_any(fleet.asset_id).report is None

        # Revoked edit access on the source dashboard fails closed without deleting the report.
        orig_can_edit = app._can_edit_dashboard
        app._can_edit_dashboard = lambda asset: asset.asset_id != fleet.asset_id
        try:
            _undo_copy(app)
            assert app.store._load_any(promoted.asset_id) is not None
            assert app.store._load_any(fleet.asset_id).report is None
        finally:
            app._can_edit_dashboard = orig_can_edit

        # A store save failure while restoring the source dashboard also keeps the report intact.
        orig_save = app.store.save_asset

        def _failing_save(model):
            if model.asset_id == fleet.asset_id:
                raise RuntimeError("conflict on source")
            return orig_save(model)

        app.store.save_asset = _failing_save
        try:
            _undo_copy(app)
            assert app.store._load_any(promoted.asset_id) is not None
            assert app.store._load_any(fleet.asset_id).report is None
        finally:
            app.store.save_asset = orig_save

    async def test_promote_embedded_report_rolls_back_editor_when_save_fails(self, app):
        fleet = _save_fleet(app)
        expected_report = dict(fleet.report)
        app._load_dashboard_sync(fleet.asset_id, edit=True)
        assert app._editor.report == expected_report
        assert not app._editor.dirty

        orig_editor_save = app._editor.save

        def _failing_editor_save(*args, **kwargs):
            raise RuntimeError("conflict saving dashboard")

        app._editor.save = _failing_editor_save
        try:
            assert app._promote_embedded_report() is None
        finally:
            app._editor.save = orig_editor_save

        assert app.store.list_assets(app._user_id, REPORT_KIND) == []
        assert app._editor.report == expected_report
        assert not app._editor.dirty
        assert app.store._load_any(fleet.asset_id).report == expected_report

    async def test_unsaved_changes_confirm_before_create_dialog_and_promotion(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id, edit=True)
        app._editor.settings.description = "Unsaved draft note"
        app._editor.dirty = True

        # Opening Create report while dirty pauses on the unsaved-changes dialog.
        assert app._open_create_report_dialog() is None
        assert app._unsaved_dialog.open
        assert app.store.list_assets(app._user_id, REPORT_KIND) == []
        # Clicking "Keep editing" drops the pending action and keeps the dirty edit.
        app._unsaved_view.stay_button.clicks += 1
        assert not app._unsaved_dialog.open
        assert app._editor.dirty
        assert app.store.list_assets(app._user_id, REPORT_KIND) == []

        # Opening the embedded report while dirty also confirms first; "Leave without saving"
        # discards the unrelated canvas edit before clearing report and saving.
        assert app._open_embedded_report() is None
        assert app._unsaved_dialog.open
        app._unsaved_view.leave_button.clicks += 1
        (promoted,) = app.store.list_assets(app._user_id, REPORT_KIND)
        assert promoted.source == fleet.asset_id
        saved_fleet = app.store._load_any(fleet.asset_id)
        assert saved_fleet.report is None
        assert saved_fleet.settings.get("description") != "Unsaved draft note"

    async def test_dashboard_bar_sync_does_not_rescan_related_assets(self, app):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._make_standalone_report(title="Q3 review")
        bar = app._editor._dashboard_bar
        related_calls = 0
        orig_related = bar.related_assets

        def _counting_related(model):
            nonlocal related_calls
            related_calls += 1
            return orig_related(model)

        bar.related_assets = _counting_related
        related_calls = 0

        app._load_dashboard_sync(report.asset_id)
        assert related_calls == 1

        # Repeated bar syncs reuse cached related siblings without scanning the store.
        bar.sync()
        bar.sync()
        assert related_calls == 1

        # Explicit refresh re-queries once.
        bar.refresh_related()
        assert related_calls == 2

    async def test_report_origin_uses_created_at_not_updated_at(self, app, tmp_path):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._make_standalone_report(title="Q3 review")
        loaded = app.store._load_any(report.asset_id)
        assert loaded.created_at is not None

        # Simulate a later edit on a different day: origin keeps created_at, not updated_at.
        created_day = dt.datetime(2026, 3, 5, 10, 0, tzinfo=dt.UTC)
        later_day = dt.datetime(2026, 4, 20, 15, 0, tzinfo=dt.UTC)
        loaded.created_at = created_day
        loaded.updated_at = later_day
        assert app._report_origin_info(loaded) == (fleet.asset_id, fleet.title, "Mar 5")

        # SQLiteAssetStore populates created_at from the table and preserves it across saves.
        sqlite_store = AssetStore(db_path=str(tmp_path / "created.db"))
        row = sqlite_store.create_asset("alice", "SQLite report", kind=REPORT_KIND)
        first = sqlite_store._load_any(row.asset_id)
        assert first.created_at is not None
        first.title = "SQLite report v2"
        sqlite_store.save_asset(first)
        second = sqlite_store._load_any(row.asset_id)
        assert second.created_at == first.created_at

        # JSONFolderAssetStore has no creation timestamp, so created_at is None and date is empty.
        json_store = JSONFolderAssetStore(tmp_path / "json_store")
        jrow = json_store.create_asset("alice", "JSON report", kind=REPORT_KIND)
        jloaded = json_store._load_any(jrow.asset_id)
        assert jloaded.created_at is None
        jloaded.source = fleet.asset_id
        assert app._report_origin_info(jloaded) == (fleet.asset_id, fleet.title, "")

    async def test_menu_items_skip_copy_and_duplicate_for_chats_and_disabled_kinds(self, app):
        chat = app.store.create_asset(app._user_id, "My chat", kind=CHAT_KIND)
        app._load_dashboard_sync(chat.asset_id)
        bar = app._editor._dashboard_bar
        chat_actions = {i["action"] for i in bar._overflow_items() if i}
        assert "create_report" not in chat_actions
        assert "create_dashboard" not in chat_actions
        assert "duplicate" not in chat_actions

        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        assert "duplicate" in {i["action"] for i in bar._overflow_items() if i}
        app._use_asset_kinds(frozenset({REPORT_KIND}))
        assert "duplicate" not in {i["action"] for i in bar._overflow_items() if i}
        assert app._duplicate_current_asset() is None

    async def test_disabling_dashboard_kind_hides_create_dashboard_and_excludes_from_related(
        self, app
    ):
        fleet = _save_fleet(app)
        app._load_dashboard_sync(fleet.asset_id)
        report = app._make_standalone_report(title="Q3 review")
        app._load_dashboard_sync(report.asset_id)
        bar = app._editor._dashboard_bar
        assert bar.sibling_chip.visible
        assert "create_dashboard" in {i["action"] for i in bar._overflow_items() if i}
        assert "action:create_dashboard" in {i["id"] for i in app._command_palette.items()}

        app._use_asset_kinds(frozenset({REPORT_KIND}))
        assert "create_dashboard" not in {i["action"] for i in bar._overflow_items() if i}
        assert "action:create_dashboard" not in {i["id"] for i in app._command_palette.items()}
        assert app._create_dashboard_from_report(title="Blocked") is None
        assert app._related_assets(report) == []
        assert not bar.sibling_chip.visible

    async def test_private_sibling_report_is_hidden_from_related(self, app, monkeypatch):
        monkeypatch.setattr(app, "_default_allow", lambda: False)
        fleet = _save_fleet(app)
        stored = app.store._load_any(fleet.asset_id)
        stored.report = None
        app.store.save_asset(stored)

        # Another user's private report referencing fleet must not leak to the current user.
        private_report = app.store.create_asset("bob", "Secret review", kind=REPORT_KIND)
        private_report.source = fleet.asset_id
        private_report.permission = Permission(allow_users=frozenset({"bob"}))
        app.store.save_asset(private_report)

        app._load_dashboard_sync(fleet.asset_id)
        assert app._related_assets(stored) == []
        bar = app._editor._dashboard_bar
        assert not bar.sibling_chip.visible
        app._shell.sync(f"{ASSET_ROUTE_PREFIX}{fleet.asset_id}")
        seg = app._shell._asset_segment()
        assert [i for i in seg.items if i.get("group") == "Related"] == []

    def test_related_subtitle_dates_a_derived_asset_by_when_it_was_made(self):
        rel = RelatedAsset(
            asset_id="r1",
            title="Q3 review",
            kind=REPORT_KIND,
            relation="derived",
            updated_at=dt.datetime(2026, 12, 20),
            created_at=dt.datetime(2026, 3, 5),
        )
        assert rel.subtitle(DASHBOARD_KIND) == "Report · made from this dashboard · Mar 5"

    def test_dashboard_from_report_with_tile_boxes_keeps_controls_hides_data_and_arranges(self):
        source = AssetModel(
            asset_id="rep1",
            user_id="alice",
            title="Metrics report",
            kind=REPORT_KIND,
            items=[
                AssetItem(instance_id="raw", component_id="Data/source"),
                AssetItem(instance_id="region", component_id=SELECTOR),
                AssetItem(instance_id="rev_chart", component_id=CHART),
                AssetItem(instance_id="unused_chart", component_id=CHART),
            ],
            edges=[
                AssetEdge(
                    source="raw", source_port="data", target="rev_chart", target_port="data"
                ),
                AssetEdge(
                    source="region", source_port="value", target="rev_chart", target_port="region"
                ),
            ],
            report={"blocks": [{"node": "rev_chart"}]},
        )
        tile_boxes = {
            "raw": auto_layout.TileBox(id="raw", kind="data"),
            "region": auto_layout.TileBox(
                id="region", kind="control", default_size={"width": 260, "height": 90}
            ),
            "rev_chart": auto_layout.TileBox(
                id="rev_chart", kind="chart", default_size={"width": 600, "height": 360}
            ),
            "unused_chart": auto_layout.TileBox(
                id="unused_chart", kind="chart", default_size={"width": 600, "height": 360}
            ),
        }
        dash = dashboard_from_report(
            source,
            asset_id="dash1",
            user_id="alice",
            title="Metrics dashboard",
            tile_boxes=tile_boxes,
            reference_width=1200,
        )
        by_id = {entry["instance_id"]: entry for entry in dash.tile_layout}
        # Block node and control node are laid out visibly with positive arrange_tiles dimensions.
        assert by_id["rev_chart"].get("visible", True) is True
        assert by_id["region"].get("visible", True) is True
        assert by_id["rev_chart"]["width"] > 0 and by_id["rev_chart"]["height"] > 0
        assert by_id["region"]["width"] > 0 and by_id["region"]["height"] > 0
        # Data node and unreferenced chart stay in the graph but start hidden on the tile grid.
        assert by_id["raw"]["visible"] is False
        assert by_id["unused_chart"]["visible"] is False
        assert {item.instance_id for item in dash.items} == {
            "raw",
            "region",
            "rev_chart",
            "unused_chart",
        }
