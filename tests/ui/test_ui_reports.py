"""UI tests for standalone reports and Browse: kinds, New, opening a report and making one."""

from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

from panel_flowdash.agent.yaml_format import dashboard_from_dict, parse_yaml
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND, AssetModel, AssetStore
from panel_flowdash.auth import AuthConfig, resolve_identity

from .test_ui_report import DOC, REPORT
from .util import DASHBOARD_LOAD_TIMEOUT, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _user():
    return resolve_identity(AuthConfig()).user


def _plant(store: AssetStore) -> AssetModel:
    """Store the Plant dashboard, with its report, as the session's user's."""
    created = store.create_asset(_user(), "Plant")
    data = dashboard_from_dict(parse_yaml(DOC + REPORT))
    model = AssetModel.from_dict(
        {**data, "asset_id": created.asset_id, "user_id": _user(), "revision": created.revision}
    )
    store.save_asset(model)
    return model


def _serve(page, tmp_path, **params):
    store = AssetStore(tmp_path / "reports.db")
    routes = FlowDashApp.build_routes(tmp_path, store=store, notifications=False, **params)
    return store, routes


def _titles(page):
    return page.locator(".flowdash-dashboard-card .title")


def test_browse_filters_by_kind_and_lists_each_kind(page, tmp_path):
    store, routes = _serve(page, tmp_path)
    _plant(store)
    store.create_asset(_user(), "Board deck", kind=REPORT_KIND)
    store.create_asset("maya", "Audit", kind=REPORT_KIND)
    serve_component(page, routes)

    expect(page.get_by_role("button", name="All 3")).to_be_visible()
    expect(page.locator(".flowdash-report-card")).to_have_count(2)
    expect(page.locator(".flowdash-dashboard-card .badge").first).to_be_visible()

    page.get_by_role("button", name="Reports 2").click()
    expect(_titles(page)).to_have_count(2)
    page.get_by_role("button", name="Last edited").click()
    page.get_by_role("menuitem", name="Name").click()
    expect(_titles(page)).to_have_text(["Audit", "Board deck"])

    page.get_by_role("button", name="Anyone").click()
    page.get_by_role("menuitem", name="Me", exact=True).click()
    expect(_titles(page)).to_have_text(["Board deck"])

    page.get_by_role("button", name="Dashboards 1").click()
    expect(_titles(page)).to_have_text(["Plant"])

    page.get_by_role("button", name="All 3").click()
    page.get_by_role("button", name="List view").click()
    rows = page.locator(".flowdash-dashboard-card .card.row")
    expect(rows).to_have_count(2)
    expect(rows.filter(has_text="Board deck")).to_contain_text("Report")
    expect(page.locator(".flowdash-browse-list-head")).to_contain_text("Sharing")

    page.get_by_placeholder("Search").fill("plant")
    page.get_by_role("button", name="Me", exact=True).click()
    page.get_by_role("menuitem", name="Anyone").click()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("Plant")


def test_new_report_opens_the_report_editor_without_a_tile_grid(page, tmp_path):
    store, routes = _serve(page, tmp_path)
    serve_component(page, routes)

    page.get_by_role("button", name="New", exact=True).click()
    page.get_by_role("menuitem", name="Report").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Create report")
    dialog.get_by_role("textbox", name="Name", exact=True).fill("Board deck")
    dialog.get_by_role("button", name="Create").click()

    wait_until(lambda: len(store.list_assets(_user(), REPORT_KIND)) == 1, page)
    (report,) = store.list_assets(_user(), REPORT_KIND)
    wait_until(lambda: f"/asset/{report.asset_id}" in page.url, page)
    expect(page.locator(".flowdash-report")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".fd-output-switch")).to_be_hidden()
    expect(page.get_by_role("button", name="Show the dataflow beside")).to_be_enabled()
    expect(page.get_by_role("button", name="Dataflow", exact=True)).to_be_visible()


def test_a_report_opens_from_the_reports_rail_item(page, tmp_path):
    store, routes = _serve(page, tmp_path)
    plant = _plant(store)
    report = store.create_asset(_user(), "Board deck", kind=REPORT_KIND)
    report.items = plant.items
    report.edges = plant.edges
    report.report = {"blocks": [{"heading": "Output"}, {"node": "output"}]}
    store.save_asset(report)
    serve_component(page, routes)

    page.get_by_role("button", name="Reports", exact=True).click()
    # A plain click opens the Reports page rather than a menu.
    wait_until(lambda: urlparse(page.url).path == "/reports", page)
    expect(page.get_by_role("menuitem")).to_have_count(0)
    page.locator(".flowdash-report-card .title").get_by_text("Board deck", exact=True).click()

    wait_until(lambda: f"/asset/{report.asset_id}" in page.url, page)
    view = page.locator(".flowdash-report")
    expect(view).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(view.get_by_text("40 MW")).to_be_visible()
    expect(page.locator(".fd-output-switch")).to_be_hidden()


def test_make_a_standalone_report_from_a_dashboards_report(page, tmp_path):
    store, routes = _serve(page, tmp_path)
    plant = _plant(store)
    serve_component(page, routes)

    _titles(page).filter(has_text="Plant").click()
    wait_until(lambda: f"/asset/{plant.asset_id}" in page.url, page)
    expect(page.get_by_text("40 MW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    page.get_by_role("button", name="Report", exact=True).click()
    expect(page.locator(".flowdash-report")).to_be_visible()

    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Make a standalone report").click()

    # The report is created empty and saved with its blocks after, so wait for the save.
    wait_until(
        lambda: [r.source for r in store.list_assets(_user(), REPORT_KIND)] == [plant.asset_id],
        page,
    )
    (report,) = store.list_assets(_user(), REPORT_KIND)
    assert report.title == "Plant review"
    assert report.source == plant.asset_id
    assert {item.instance_id for item in report.items} == {
        item.instance_id for item in plant.items
    }
    wait_until(lambda: f"/asset/{report.asset_id}" in page.url, page)
    view = page.locator(".flowdash-report")
    expect(view).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(view).to_contain_text("Plant review")
    expect(page.locator(".fd-output-switch")).to_be_hidden()

    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="From Plant").click()
    wait_until(lambda: f"/asset/{plant.asset_id}" in page.url, page)
