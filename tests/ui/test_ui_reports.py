"""UI tests for standalone reports and Browse: kinds, New, opening a report and making one."""

from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

from panel_flowdash.agent.yaml_format import dashboard_from_dict, parse_yaml
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND, AssetModel, AssetStore
from panel_flowdash.auth import AuthConfig, resolve_identity
from tests._helpers.ui.report import DOC, REPORT

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _user():
    return resolve_identity(AuthConfig()).user


def _plant(store: AssetStore, *, with_report: bool = True) -> AssetModel:
    """Store the Plant dashboard (with or without an embedded report) as the session's user's."""
    created = store.create_asset(_user(), "Plant")
    data = dashboard_from_dict(parse_yaml(DOC + (REPORT if with_report else "")))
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
    expect(page.locator(".fd-output-switch")).to_have_count(0)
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
    expect(page.locator(".fd-output-switch")).to_have_count(0)


def test_create_report_from_dashboard_and_create_dashboard_from_report(page, tmp_path):
    store, routes = _serve(page, tmp_path)
    plant = _plant(store, with_report=False)
    page.set_viewport_size({"width": 1440, "height": 900})
    serve_component(page, routes)

    _titles(page).filter(has_text="Plant").click()
    wait_until(lambda: f"/asset/{plant.asset_id}" in page.url, page)
    expect(page.get_by_text("40 MW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".fd-output-switch")).to_have_count(0)

    # Create a report from the dashboard via the ⋮ menu and dialog.
    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Create report from this dashboard").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Create a report")
    expect(dialog).to_contain_text("its own copy of the dashboard's dataflow")
    expect(dialog.get_by_role("textbox", name="Title")).to_have_value("Plant report")
    dialog.get_by_role("button", name="Create report").click()

    # Stored empty to reserve its id, then saved with its content: wait until it is announced.
    expect(page.locator(".pa-snackbar")).to_contain_text(
        'Created "Plant report" from Plant', timeout=DASHBOARD_LOAD_TIMEOUT
    )
    (report,) = store.list_assets(_user(), REPORT_KIND)
    assert report.title == "Plant report"
    assert report.source == plant.asset_id
    assert {item.instance_id for item in report.items} == {
        item.instance_id for item in plant.items
    }
    wait_until(lambda: f"/asset/{report.asset_id}" in page.url and "edit=true" in page.url, page)
    view = page.locator(".flowdash-report")
    expect(view).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".fd-output-switch")).to_have_count(0)
    expect(page.locator(".fd-sibling-chip")).to_contain_text("Dashboard: Plant")
    expect(view.locator(".fd-report-origin")).to_contain_text("Made from the dashboard")
    expect(view.locator(".fd-report-origin")).to_contain_text("Plant")
    expect(view.locator(".fd-report-origin")).to_contain_text("its own copy of the dataflow")

    # Undo in the snackbar deletes the report and returns to the dashboard.
    page.locator(".pa-snackbar").get_by_role("button", name="Undo").click()
    wait_until(lambda: f"/asset/{plant.asset_id}" in page.url, page)
    wait_until(lambda: store.list_assets(_user(), REPORT_KIND) == [], page)

    # Create the report again and navigate via the sibling chip back and forth.
    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Create report from this dashboard").click()
    page.get_by_role("dialog").get_by_role("button", name="Create report").click()
    expect(page.locator(".fd-sibling-chip")).to_contain_text(
        "Dashboard: Plant", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    (report,) = store.list_assets(_user(), REPORT_KIND)
    wait_until(lambda: f"/asset/{report.asset_id}" in page.url, page)

    page.locator(".fd-sibling-chip").click()
    wait_until(lambda: f"/asset/{plant.asset_id}" in page.url, page)
    expect(page.locator(".fd-sibling-chip")).to_contain_text(
        "Report: Plant report", timeout=DASHBOARD_LOAD_TIMEOUT
    )

    # The report moves to More only when the chip is hidden.
    desktop = page.viewport_size
    page.get_by_role("button", name="More actions").click()
    expect(page.get_by_role("menu")).to_be_visible()
    link = page.get_by_role("menuitem", name="Report: Plant report")
    expect(link).to_have_count(0)
    page.keyboard.press("Escape")
    expect(page.get_by_role("menu")).to_be_hidden()
    page.set_viewport_size({**desktop, "width": 800})
    expect(page.locator(".fd-sibling-chip")).to_be_hidden()
    page.get_by_role("button", name="More actions").click()
    link.click()
    page.set_viewport_size(desktop)
    wait_until(lambda: f"/asset/{report.asset_id}" in page.url, page)
    expect(page.locator(".flowdash-report")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    page.locator(".fd-report-origin-link").click()
    wait_until(lambda: f"/asset/{plant.asset_id}" in page.url, page)
    expect(page.locator(".fd-sibling-chip")).to_contain_text(
        "Report: Plant report", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    page.locator(".fd-sibling-chip").click()
    wait_until(lambda: f"/asset/{report.asset_id}" in page.url, page)
    expect(page.locator(".flowdash-report")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Create dashboard from this report").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Create a dashboard")
    expect(dialog.get_by_role("textbox", name="Title")).to_have_value("Plant report dashboard")
    dialog.get_by_role("button", name="Create dashboard").click()

    expect(page.locator(".pa-snackbar")).to_contain_text(
        'Created "Plant report dashboard" from Plant report', timeout=DASHBOARD_LOAD_TIMEOUT
    )
    new_dash = next(
        d for d in store.list_assets(_user(), DASHBOARD_KIND) if d.asset_id != plant.asset_id
    )
    assert new_dash.source == report.asset_id
    assert {item.instance_id for item in new_dash.items} == {
        item.instance_id for item in report.items
    }
    wait_until(lambda: f"/asset/{new_dash.asset_id}" in page.url and "edit=true" in page.url, page)
    expect(page.locator(".flowdash-tile").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".fd-sibling-chip")).to_contain_text("Report: Plant report")
    expect(page.locator(".fd-output-switch")).to_have_count(0)

    # Also exercise the "An empty report" radio option in the create-report dialog.
    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Create report from this dashboard").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("An empty report").click()
    dialog.get_by_role("button", name="Create report").click()
    expect(page.locator(".pa-snackbar")).to_contain_text(
        "from Plant report dashboard", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    empty_report = next(
        r for r in store.list_assets(_user(), REPORT_KIND) if r.asset_id != report.asset_id
    )
    assert empty_report.report == {"blocks": []}
    assert {item.instance_id for item in empty_report.items} == {
        item.instance_id for item in new_dash.items
    }
    wait_until(lambda: f"/asset/{empty_report.asset_id}" in page.url, page)
    expect(page.locator(".flowdash-report")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


def test_embedded_report_promotes_and_no_toggle_on_desktop_or_phone(page, tmp_path):
    store, routes = _serve(page, tmp_path)
    plant = _plant(store, with_report=True)
    page.set_viewport_size({"width": 1440, "height": 900})
    serve_component(page, routes)

    _titles(page).filter(has_text="Plant").click()
    wait_until(lambda: f"/asset/{plant.asset_id}" in page.url, page)
    expect(page.get_by_text("40 MW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".fd-output-switch")).to_have_count(0)

    # Opening the embedded report from ⋮ promotes it into a report asset and clears the dashboard's.
    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Report", exact=True).click()
    wait_until(
        lambda: (
            len(store.list_assets(_user(), REPORT_KIND)) == 1
            and store._load_any(plant.asset_id).report is None
        ),
        page,
    )
    (promoted,) = store.list_assets(_user(), REPORT_KIND)
    assert promoted.title == "Plant review"
    assert promoted.source == plant.asset_id
    assert store._load_any(plant.asset_id).report is None
    wait_until(lambda: f"/asset/{promoted.asset_id}" in page.url, page)
    expect(page.locator(".flowdash-report")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    # The promoted report opens for reading, not in the editor.
    assert "edit=true" not in page.url
    expect(page.get_by_role("button", name="Edit report")).to_be_visible()

    # At phone width (390 px), there is no toggle in the bar or in the overflow menu.
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(page.url.split("/asset/")[0] + f"/asset/{plant.asset_id}")
    expect(page.get_by_text("40 MW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".fd-output-switch")).to_have_count(0)
    page.get_by_role("button", name="More actions").click()
    expect(page.get_by_role("menuitem", name="Report", exact=True)).to_have_count(0)
    expect(page.get_by_role("menuitem", name="Create report from this dashboard")).to_be_visible()
