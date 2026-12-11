"""UI tests for the breadcrumb: its links, sibling menus, keyboard, narrow form and the section hook."""

import getpass
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

from panel_flowdash import (
    AssetItem,
    BreadcrumbItem,
    BreadcrumbSegment,
    MemoryAssetStore,
    SidebarSection,
    register,
)
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import PROJECT_FILE

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, stable_box

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


@register(page=True, component=False, title="Overview")
def overview(config):
    return "overview page"


@register(page=True, component=False, title="Forecast")
def forecast(config):
    return "forecast page"


COMPONENTS = {
    "Test/note": note,
    "Analytics/overview": overview,
    "Operations/forecast": forecast,
}

METRICS = ["Carbon intensity", "CO2 emissions", "CO2 per person", "Energy use", "Renewables"]
LONG_SOURCE = "owid_energy_and_emissions_by_country"
LONG_TABLE = "generation_by_source_1990_to_2024"


def _path(page):
    return urlparse(page.url).path


def _trail(page):
    return page.locator("nav.MuiBreadcrumbs-root")


def _current(page):
    """The current segment's label, without its menu's arrow."""
    return _trail(page).locator('[aria-current="page"] .nb-label')


def _store(*titles, kind=None, start=None):
    """A store with an asset per title, the first edited most recently."""
    store = start or MemoryAssetStore()
    user = resolve_identity().user
    ids = []
    now = datetime.now(UTC)
    for i, title in enumerate(titles):
        model = store.create_asset(user, title, **({"kind": kind} if kind else {}))
        model.items = [AssetItem(instance_id="n1", component_id="Test/note", x=0, y=0)]
        store.save_asset(model)
        store._dashboards[model.asset_id].updated_at = now - timedelta(hours=i)
        ids.append(model.asset_id)
    return store, ids


def _data_section():
    """A section like Lumen's Data: pages under it, and a metric or a source's table under those."""

    def view(ctx, subpath):
        return f"data:{subpath or 'tables'}"

    def crumbs(ctx, subpath, query):
        pages = [
            BreadcrumbItem("Tables", "/data", icon="table_chart", meta="2"),
            BreadcrumbItem("Metrics", "/data/metrics", icon="functions", meta=str(len(METRICS))),
        ]
        if subpath.startswith("metrics"):
            trail = [BreadcrumbSegment("Metrics", "/data/metrics", "functions", pages)]
            name = subpath.partition("/")[2]
            if name:
                items = [
                    BreadcrumbItem(m, f"/data/metrics/{m}", icon="functions") for m in METRICS
                ]
                trail.append(BreadcrumbSegment(name, f"/data/metrics/{name}", "functions", items))
            return trail
        trail = [BreadcrumbSegment("Tables", "/data", "table_chart", pages)]
        source = subpath.partition("/")[0]
        if source:
            trail.append(BreadcrumbSegment(source, f"/data/{source}", "storage"))
            table = subpath.partition("/")[2]
            if table:
                trail.append(BreadcrumbSegment(table, f"/data/{subpath}", "table_chart"))
        return trail

    return SidebarSection(
        id="data", label="Data", icon="storage", route="data", view=view, crumbs=crumbs
    )


def _serve(page, store, suffix, width=1440, apps=None, **params):
    page.set_viewport_size({"width": width, "height": 900 if width > 600 else 844})

    def factory():
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            sections=[_data_section()],
            **params,
        )
        if apps is not None:
            apps.append(app)
        return app

    routes = {
        "/": factory,
        "/browse": factory,
        "/dashboards": factory,
        "/chats": factory,
        "/reports": factory,
        "/components": factory,
        "/admin": factory,
        "/admin/[^/]+": factory,
        "/Analytics/overview": factory,
        "/Operations/forecast": factory,
        "/data(/.*)?": factory,
        "/nowhere": factory,
        "/asset/[^/]+": factory,
    }
    serve_component(page, routes, suffix=suffix)
    # Wait for bundled fonts and a layout pass so Roboto finishing later does
    # not resize the header mid-test and close an open folded menu.
    page.evaluate(
        "() => document.fonts.ready.then(() => "
        "new Promise((resolve) => requestAnimationFrame(() => "
        "document.fonts.ready.then(() => resolve(true)))))"
    )


@pytest.mark.parametrize(
    ("route", "links", "current"),
    [
        ("/dashboards", [], "Dashboards"),
        ("/chats", [], "Chats"),
        ("/reports", [], "Reports"),
        ("/components", [], "Components"),
        ("/Analytics/overview", [], "Overview"),
        ("/nowhere", [], "Page not found"),
        ("/data", ["Data"], "Tables"),
        ("/data/metrics/Renewables", ["Data", "Metrics"], "Renewables"),
    ],
)
def test_each_route_names_its_place(page, route, links, current):
    store, _ = _store("Plant")
    store, _ = _store("Wind Q&A", kind=CHAT_KIND, start=store)
    _serve(page, store, route, chats=True)

    expect(_current(page)).to_have_text(current)
    # Home is not part of the trail; top-level pages start at their own segment.
    expect(_trail(page).get_by_role("link", name="Home", exact=True)).to_have_count(0)
    # Real ancestor <a href> links (excludes the current segment and pathless static labels).
    ancestor_links = _trail(page).locator('a.nb-segment:not([aria-current="page"]) .nb-label')
    expect(ancestor_links).to_have_text(links)


def test_top_level_menu_switches_between_destinations(page):
    store, (plant,) = _store("Plant")
    store, _ = _store("Wind Q&A", kind=CHAT_KIND, start=store)
    store, _ = _store("Board deck", kind=REPORT_KIND, start=store)
    _serve(page, store, "/dashboards", chats=True)

    trail = _trail(page)
    dashboards = trail.get_by_role("button", name="Dashboards")
    expect(dashboards).to_be_visible()
    dashboards.click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    rows = menu.get_by_role("menuitem")
    expect(rows).to_have_text(
        [
            re.compile("Dashboards$"),
            re.compile("Chats$"),
            re.compile("Reports$"),
            re.compile("Data$"),
            re.compile("Components$"),
            re.compile("Pages$"),
        ]
    )
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Dashboards")
    menu.get_by_role("menuitem", name=re.compile("Reports$")).click()
    wait_until(lambda: _path(page) == "/reports", page, timeout=10000)
    expect(_current(page)).to_have_text("Reports")

    # From a nested asset route, the first segment's chevron switches top-level destinations.
    _serve(page, store, f"/asset/{plant}", chats=True)
    expect(_current(page)).to_have_text("Plant", timeout=DASHBOARD_LOAD_TIMEOUT)
    trail.get_by_role("button", name="Change selection").click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(menu.locator('[aria-current="true"]')).to_contain_text("Dashboards")
    menu.get_by_role("menuitem", name=re.compile("Components$")).click()
    wait_until(lambda: _path(page) == "/components", page, timeout=10000)
    expect(_current(page)).to_have_text("Components")


def test_home_has_no_breadcrumb(page):
    store, _ = _store("Plant")
    _serve(page, store, "/")
    expect(_trail(page)).to_be_hidden()


def test_project_pages_group_siblings_and_navigate_up_on_a_phone(page):
    store, _ = _store("Plant")
    _serve(page, store, "/Analytics/overview", width=1440)

    trail = _trail(page)
    # Pages is a pathless top-level segment without href; no Home prefix precedes it.
    expect(trail.locator('a.nb-segment:not([aria-current="page"]) .nb-label')).to_have_text([])
    expect(trail.locator(".nb-segment .nb-label")).to_have_text(["Pages", "Overview"])
    current = trail.get_by_role("button", name="Overview")
    current.click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(menu.locator(".MuiListSubheader-root")).to_have_text(["Analytics", "Operations"])
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Overview")
    menu.get_by_role("menuitem", name=re.compile("Forecast")).click()
    wait_until(lambda: _path(page) == "/Operations/forecast", page, timeout=10000)
    expect(trail.get_by_role("button", name="Forecast")).to_be_visible()

    # On a phone, the up arrow falls back to Home (Pages has no landing route).
    page.set_viewport_size({"width": 390, "height": 844})
    up = trail.get_by_role("link", name="Up to Pages")
    expect(up).to_be_visible()
    trail.get_by_role("button", name="Forecast").click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(menu.locator('[aria-current="page"]')).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    up.click()
    wait_until(lambda: _path(page) == "/", page, timeout=10000)


def test_a_chat_sits_under_chats_and_lists_only_chats(page):
    store, _ = _store("Plant")
    store, (wind_chat, solar_chat) = _store("Wind Q&A", "Solar Q&A", kind=CHAT_KIND, start=store)
    _serve(page, store, f"/asset/{solar_chat}", chats=True)

    current = _trail(page).get_by_role("button", name="Solar Q&A")
    expect(current).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    chats_link = _trail(page).get_by_role("link", name="Chats", exact=True)
    expect(chats_link).to_have_attribute("href", re.compile(r"/chats$"))
    current.click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    rows = menu.get_by_role("menuitem")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("Wind Q&A")
    expect(rows.nth(1)).to_contain_text("Solar Q&A")
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Solar Q&A")
    rows.first.click()
    wait_until(lambda: _path(page) == f"/asset/{wind_chat}", page, timeout=10000)
    expect(_trail(page).get_by_role("button", name="Wind Q&A")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )


def test_admin_route_lists_sections_by_group(page, tmp_path):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    store, _ = _store("Plant")
    _serve(page, store, "/admin/theme", project_dir=tmp_path)

    trail = _trail(page)
    expect(trail.get_by_role("link", name="Admin", exact=True)).to_have_attribute(
        "href", re.compile(r"/admin$")
    )
    current = trail.get_by_role("button", name="Theme")
    expect(current).to_be_visible()
    current.click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(menu.locator(".MuiListSubheader-root")).to_contain_text(["App"])
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Theme")
    menu.get_by_role("menuitem", name=re.compile("General")).click()
    wait_until(lambda: _path(page) == "/admin/general", page, timeout=10000)
    expect(trail.get_by_role("button", name="General")).to_be_visible()


def test_a_report_sits_under_reports_whose_label_goes_there(page):
    store, (_q3, board) = _store("Q3 Review", "Board deck", kind=REPORT_KIND)
    _serve(page, store, f"/asset/{board}")

    current = _trail(page).get_by_role("button", name="Board deck")
    expect(current).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    reports = _trail(page).get_by_role("link", name="Reports", exact=True)
    expect(reports).to_have_attribute("href", re.compile(r"/reports$"))
    reports.click()
    wait_until(lambda: _path(page) == "/reports", page, timeout=10000)
    expect(_current(page)).to_have_text("Reports")


def test_the_current_segment_lists_its_siblings_newest_first(page):
    store, (depot, plant) = _store("Depot", "Plant")
    _serve(page, store, f"/asset/{plant}")

    current = _trail(page).get_by_role("button", name="Plant")
    expect(current).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    # A dashboard sits under Dashboards, not Home or Browse.
    expect(_trail(page).get_by_text("Home")).to_have_count(0)
    expect(_trail(page).get_by_text("Browse")).to_have_count(0)
    dashboards = _trail(page).get_by_role("link", name="Dashboards", exact=True)
    expect(dashboards).to_have_attribute("href", re.compile(r"/dashboards$"))
    current.click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    rows = menu.get_by_role("menuitem")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("Depot")
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Plant")
    # Each row is a link, so it opens in a new tab with a modifier.
    expect(rows.first).to_have_attribute("href", re.compile(f"/asset/{depot}$"))
    rows.first.click()
    wait_until(lambda: _path(page) == f"/asset/{depot}", page, timeout=10000)
    expect(_trail(page).get_by_role("button", name="Depot")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )


def test_the_keyboard_moves_along_the_trail_and_through_a_menu(page):
    store, (depot, plant) = _store("Depot", "Plant")
    _serve(page, store, f"/asset/{plant}")

    current = _trail(page).get_by_role("button", name="Plant")
    expect(current).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    current.focus()
    # One tab stop: the other segments are reached with the arrows.
    dashboards = _trail(page).get_by_role("link", name="Dashboards", exact=True)
    expect(dashboards).to_have_attribute("tabindex", "-1")
    page.keyboard.press("ArrowLeft")
    expect(dashboards).to_be_focused()
    expect(dashboards).to_have_attribute("tabindex", "0")
    page.keyboard.press("ArrowRight")
    expect(current).to_be_focused()

    page.keyboard.press("ArrowDown")
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(menu.locator('[aria-current="page"]')).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(current).to_be_focused()

    page.keyboard.press("ArrowDown")
    expect(menu).to_be_visible()
    expect(menu.locator('[aria-current="page"]')).to_be_focused()
    # The current row is focused first; type-ahead jumps to Depot.
    page.keyboard.press("d")
    expect(menu.get_by_role("menuitem", name=re.compile("Depot"))).to_be_focused()
    page.keyboard.press("End")
    expect(menu.get_by_role("menuitem", name=re.compile("Plant"))).to_be_focused()
    page.keyboard.press("Home")
    expect(menu.get_by_role("menuitem", name=re.compile("Depot"))).to_be_focused()
    page.keyboard.press("Enter")
    wait_until(lambda: _path(page) == f"/asset/{depot}", page, timeout=10000)


def test_left_and_right_move_between_menus_like_a_menubar(page):
    store, _ = _store("Plant")
    _serve(page, store, "/data/metrics/Renewables")

    current = _trail(page).get_by_role("button", name="Renewables")
    expect(current).to_be_visible()
    current.click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Renewables")
    expect(menu.locator('[aria-current="page"]')).to_be_focused()
    page.keyboard.press("ArrowLeft")
    expect(menu.locator('[aria-current="true"]')).to_contain_text("Metrics")
    expect(menu.get_by_role("menuitem", name=re.compile("Tables"))).to_contain_text("2")
    expect(menu.locator('[aria-current="true"]')).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Renewables")


def test_a_long_menu_opens_with_search(page):
    titles = [f"Dashboard {name}" for name in "ABCDEFGHIJ"]
    store, ids = _store(*titles)
    _serve(page, store, f"/asset/{ids[0]}")

    _trail(page).get_by_role("button", name="Dashboard A").click()
    search = page.get_by_role("searchbox", name="Search")
    expect(search).to_be_focused()
    page.keyboard.type("dashboard c")
    menu = page.get_by_role("menu")
    expect(menu.get_by_role("menuitem")).to_have_count(1)
    expect(page.get_by_text("1 of 10")).to_be_visible()
    expect(menu.locator("b")).to_have_text("Dashboard C")
    page.keyboard.press("Enter")
    wait_until(lambda: _path(page) == f"/asset/{ids[2]}", page, timeout=10000)


def test_edit_mode_keeps_the_trail_compact_and_marks_the_editing_row(page):
    store, (plant, depot) = _store("Plant", "Depot")
    _serve(page, store, f"/asset/{plant}?edit=true")

    expect(page.get_by_role("button", name="Done")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    up = _trail(page).get_by_role("link", name="Up to Dashboards")
    expect(up).to_be_visible()
    expect(up).to_have_attribute("href", re.compile(r"/dashboards$"))
    _trail(page).get_by_role("button", name="Plant").click()
    menu = page.get_by_role("menu")
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Editing")
    # Another dashboard opens in view mode: autosave has kept this one.
    menu.get_by_role("menuitem", name=re.compile("Depot")).click()
    wait_until(lambda: _path(page) == f"/asset/{depot}", page, timeout=10000)
    expect(page.get_by_role("button", name="Edit")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    assert "edit=true" not in page.url


def test_kiosk_has_no_breadcrumb(page):
    store, (plant,) = _store("Plant")
    _serve(page, store, f"/asset/{plant}?kiosk=1")

    expect(page.get_by_text("note tile").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(_trail(page)).to_be_hidden()


def test_a_phone_shows_the_parent_and_opens_the_menu(page):
    store, (plant, depot) = _store("Plant", "Depot")
    _serve(page, store, f"/asset/{plant}", width=390)

    current = _trail(page).get_by_role("button", name="Plant")
    expect(current).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    up = _trail(page).get_by_role("link", name="Up to Dashboards")
    expect(up).to_be_visible()
    # The logo gives way to the way up.
    expect(page.locator("header .logo").first).to_be_hidden()

    current.click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(menu.locator('[aria-current="page"]')).to_contain_text("Plant")
    menu.get_by_role("menuitem", name=re.compile("Depot")).click()
    wait_until(lambda: _path(page) == f"/asset/{depot}", page, timeout=10000)

    _trail(page).get_by_role("link", name="Up to Dashboards").click()
    wait_until(lambda: _path(page) == "/dashboards", page, timeout=10000)
    # On the top-level page itself, there is no back arrow; the segment opens the top-level menu.
    expect(_trail(page).locator(".nb-up")).to_have_count(0)
    expect(_trail(page).get_by_role("button", name="Dashboards")).to_be_visible()


def test_a_phone_back_arrow_goes_to_kind_page_for_reports_and_chats(page):
    store, (_q3, board) = _store("Q3 Review", "Board deck", kind=REPORT_KIND)
    store, (_wind, solar) = _store("Wind Q&A", "Solar Q&A", kind=CHAT_KIND, start=store)

    _serve(page, store, f"/asset/{board}", width=390, chats=True)
    expect(_trail(page).get_by_role("button", name="Board deck")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    _trail(page).get_by_role("link", name="Up to Reports").click()
    wait_until(lambda: _path(page) == "/reports", page, timeout=10000)

    _serve(page, store, f"/asset/{solar}", width=390, chats=True)
    expect(_trail(page).get_by_role("button", name="Solar Q&A")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    _trail(page).get_by_role("link", name="Up to Chats").click()
    wait_until(lambda: _path(page) == "/chats", page, timeout=10000)


def test_a_long_trail_gives_way_in_steps(page):
    store, _ = _store("Plant")
    _serve(page, store, f"/data/{LONG_SOURCE}/{LONG_TABLE}", width=1440)

    trail = _trail(page)
    expect(_current(page)).to_have_text(LONG_TABLE)
    expect(trail.get_by_role("link", name=LONG_SOURCE)).to_be_visible()
    expect(trail).to_have_attribute("data-level", "0")

    # Narrower: the middle segments shorten to 8 characters, then fold into one.
    page.set_viewport_size({"width": 760, "height": 900})
    fold = trail.get_by_role("button", name="Show path")
    expect(fold).to_be_visible()
    fold.click()
    path = page.get_by_role("menu").get_by_role("menuitem")
    expect(path.locator("p")).to_have_text(["Tables", LONG_SOURCE])
    path.nth(0).click()
    wait_until(lambda: _path(page) == "/data", page, timeout=10000)

    page.set_viewport_size({"width": 1440, "height": 900})
    expect(_current(page)).to_have_text("Tables")
    current = stable_box(_current(page), page)
    assert current["width"] >= 40


def test_the_ladder_steps_back_up_when_a_sibling_shrinks(page):
    store, _ = _store("Plant")
    _serve(page, store, f"/data/{LONG_SOURCE}/{LONG_TABLE}", width=1440)

    trail = _trail(page)
    expect(trail).to_have_attribute("data-level", "0")

    # Widen a sibling in the top bar without resizing the viewport so the trail folds.
    trail.evaluate(
        """(nav) => {
          const host = nav.getRootNode().host
          let row = host.parentElement
          while (row && getComputedStyle(row).display === "contents") row = row.parentElement
          let sibling = row.lastElementChild
          while (sibling && getComputedStyle(sibling).display === "contents") sibling = sibling.firstElementChild
          sibling.dataset.prevMinWidth = sibling.style.minWidth || ""
          sibling.style.minWidth = "900px"
        }"""
    )
    expect(trail.get_by_role("button", name="Show path")).to_be_visible()
    folded_level = int(trail.get_attribute("data-level"))
    assert folded_level >= 2

    # Narrow the sibling back at the same viewport: the trail must step back up.
    trail.evaluate(
        """(nav) => {
          const host = nav.getRootNode().host
          let row = host.parentElement
          while (row && getComputedStyle(row).display === "contents") row = row.parentElement
          let sibling = row.lastElementChild
          while (sibling && getComputedStyle(sibling).display === "contents") sibling = sibling.firstElementChild
          sibling.style.minWidth = sibling.dataset.prevMinWidth
        }"""
    )
    expect(trail).to_have_attribute("data-level", "0")
    expect(trail.get_by_role("link", name=LONG_SOURCE)).to_be_visible()
