"""UI tests for the app shell (top bar, navigation rail) and the dashboard bar."""

import json
import re
from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

from panel_flowdash import (
    SidebarAction,
    SidebarItem,
    SidebarSection,
)
from panel_flowdash.ai import UsageLedger
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.shell import RAIL_PREFERENCE
from tests._helpers.ui.shell import COMPONENTS, _overflow, _serve_app, _store_with

from .util import edit_button, serve_component, stable_box, url_path

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# The app re-renders the editor as it loads a dashboard, so a click can reach
# Bokeh as a model it already knows, which only warns; see test_ui.py.
pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]


def _current_crumb(scope):
    """The breadcrumb's current page label."""
    return scope.locator('nav.MuiBreadcrumbs-root [aria-current="page"] .nb-label')


def test_edit_and_done_switch_modes_and_url(page):
    store, (dash,) = _store_with("Plant")
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps)

    page.get_by_text("note tile").wait_for()
    page.get_by_role("button", name="Edit").click()
    page.get_by_role("button", name="Done").wait_for()
    wait_until(lambda: page.url.endswith("?edit=true"), page, timeout=10000)
    assert apps[0]._editor.editable

    page.get_by_role("button", name="Done").click()
    edit_button(page).wait_for()
    wait_until(lambda: "edit=true" not in page.url, page, timeout=10000)
    assert not apps[0]._editor.editable


def test_each_mode_shows_only_its_own_actions_after_a_round_trip(page):
    store, (dash,) = _store_with("Plant")
    model = store.load_asset(resolve_identity().user, dash)
    model.settings = {"description": "Output of the plant"}
    store.save_asset(model)
    _serve_app(page, store, f"/asset/{dash}", [])
    page.get_by_text("note tile").wait_for()
    edit, done = page.get_by_role("button", name="Edit"), page.get_by_role("button", name="Done")
    save = page.get_by_role("button", name="Save", exact=True)
    fullscreen = page.get_by_role("button", name="Full screen")
    # The lead beside the title keeps its own items: the info button in view
    # mode, the save state in edit mode.
    info = page.locator(".fd-description").get_by_role("button", name="About this dashboard")
    saved = page.get_by_text("All changes saved")
    expect(info).to_be_visible()

    for _ in range(2):
        edit.click()
        expect(done).to_be_visible()
        expect(save).to_be_visible()
        expect(saved).to_be_visible()
        expect(info).to_be_hidden()
        expect(edit).to_be_hidden()
        expect(fullscreen).to_be_hidden()

        done.click()
        expect(edit).to_be_visible()
        expect(fullscreen).to_be_visible()
        expect(done).to_be_hidden()
        expect(save).to_be_hidden()
        expect(saved).to_be_hidden()
        expect(info).to_be_visible()


def test_done_with_unsaved_changes_asks_and_discards(page):
    store, (dash,) = _store_with("Plant")
    apps = []
    _serve_app(page, store, f"/asset/{dash}?edit=true", apps)

    expect(page.get_by_text("All changes saved")).to_be_visible()
    apps[0]._editor.add_component("Test/note")
    expect(page.get_by_text("Unsaved changes")).to_be_visible()

    page.get_by_role("button", name="Done").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Leave without saving").click()

    edit_button(page).wait_for()
    wait_until(lambda: len(apps[0]._editor._tile_items) == 1, page, timeout=10000)
    assert not apps[0]._editor.dirty
    assert "edit=true" not in page.url


def test_breadcrumb_switches_dashboards(page):
    store, (plant, depot) = _store_with("Plant", "Depot")
    apps = []
    _serve_app(page, store, f"/asset/{plant}", apps)

    switcher = page.get_by_role("button", name="Plant")
    switcher.click()
    page.get_by_role("menuitem", name="Depot").click()

    wait_until(lambda: url_path(page) == f"/asset/{depot}", page, timeout=10000)
    # Checked on the server: slow runners can take long to repaint the header.
    wait_until(
        lambda: apps[0]._shell.breadcrumb.segments[-1]["label"] == "Depot", page, timeout=20000
    )
    # The breadcrumb names Depot while it loads, so it is loaded a while later.
    wait_until(lambda: apps[0]._current_dashboard.asset_id == depot, page, timeout=20000)


# Pages start at "/": the test server resolves bundles loaded after the first
# render relative to the page, which fails below a nested route like /asset/<id>.
def test_rail_navigates_and_marks_the_route(page):
    store, _ = _store_with("Plant")
    _serve_app(page, store, "/")

    page.get_by_role("button", name="Components", exact=True).click()

    wait_until(lambda: url_path(page) == "/components", page, timeout=10000)
    # The rail item and the breadcrumb's current page.
    expect(
        page.locator(".pmui-navigation-rail").get_by_role("button", name="Components", exact=True)
    ).to_have_count(1)
    expect(_current_crumb(page)).to_have_text("Components")
    page.get_by_text("Building blocks for dashboards").wait_for()
    page.get_by_role("button", name="Home", exact=True).last.click()
    wait_until(lambda: url_path(page) == "/", page, timeout=10000)


def test_rail_groups_destinations_into_sections(page):
    store, _ = _store_with("Plant")
    _serve_app(page, store, "/")

    rail = page.locator(".pmui-navigation-rail")
    assets = rail.get_by_role("group", name="Assets")
    expect(assets.get_by_role("button")).to_have_text(
        [re.compile("Dashboards$"), re.compile("Reports$")]
    )
    expect(assets.get_by_role("button", name="Browse")).to_have_count(0)
    data = rail.get_by_role("group", name="Data")
    expect(data.get_by_role("button", name="Components")).to_be_visible()
    expect(rail.get_by_role("group").get_by_role("link", name="Help")).to_have_count(0)
    expect(rail.locator(".pmui-rail-section-divider")).to_have_count(2)


def test_the_launcher_stays_reachable_with_a_home_dashboard(page):
    store, _ = _store_with("Plant", "Depot")
    _serve_app(page, store, "/", home_dashboard="Plant")

    page.get_by_text("note tile").wait_for()
    # Open Browse through the command palette; /browse also redirects here.
    page.locator(".pmui-command-palette-trigger").first.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("combobox").fill("Browse")
    dialog.get_by_role("combobox").press("Enter")

    wait_until(
        lambda: url_path(page) == "/" and urlparse(page.url).query == "view=browse",
        page,
        timeout=10000,
    )
    page.get_by_role("button", name="New", exact=True).wait_for()
    page.get_by_text("Depot").first.wait_for()
    # Dashboards in the command palette opens the Dashboards asset page.
    page.locator(".pmui-command-palette-trigger").first.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("combobox").fill("Dashboards")
    # Enter runs the option selected, once the search has narrowed the list to it.
    expect(dialog.get_by_role("option").first).to_contain_text("Dashboards")
    dialog.get_by_role("combobox").press("Enter")
    wait_until(lambda: url_path(page) == "/dashboards", page, timeout=10000)
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Dashboards")
    page.get_by_role("button", name="Home", exact=True).first.click()
    wait_until(
        lambda: url_path(page) == "/" and urlparse(page.url).query == "", page, timeout=10000
    )
    page.get_by_text("note tile").wait_for()


def test_launcher_has_no_empty_sidebar_toggle(page):
    store, _ = _store_with("Plant")
    _serve_app(page, store, "/")

    page.get_by_role("button", name="Home", exact=True).wait_for()
    expect(page.get_by_role("button", name="Open drawer")).to_have_count(0)
    expect(page.get_by_role("button", name="Close drawer")).to_have_count(0)


def test_rail_collapses_behind_a_menu_button_on_narrow_screens(page):
    page.set_viewport_size({"width": 480, "height": 800})
    store, _ = _store_with("Plant")
    _serve_app(page, store, "/")

    expect(page.get_by_role("button", name="Components", exact=True)).to_be_hidden()
    page.get_by_role("button", name="Open drawer").click()
    page.locator(".MuiListItemButton-root").filter(has_text="Components").click()
    wait_until(lambda: url_path(page) == "/components", page, timeout=10000)
    # Navigating closes the drawer again.
    expect(page.locator(".MuiDrawer-paper.sidebar")).to_be_hidden()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_rail_collapses_from_its_button_and_stays_collapsed(page, monkeypatch, scheme):
    ledger = UsageLedger()
    monkeypatch.setattr(FlowDashApp, "_usage_ledger", lambda self: ledger)
    page.emulate_media(color_scheme=scheme)
    store, _ = _store_with("Plant")
    _serve_app(page, store, "/")

    page.get_by_role("button", name="Components", exact=True).click()
    wait_until(lambda: url_path(page) == "/components", page, timeout=10000)
    rail = page.locator("nav.rail")
    expect(rail).to_have_css("width", "80px")
    header = page.locator(".header")
    expect(header.get_by_role("button", name="Show navigation")).to_have_count(0)

    collapse = rail.get_by_role("button", name="Collapse navigation")
    expect(collapse).to_have_attribute("aria-expanded", "true")
    collapse.click()
    expect(rail).to_have_css("width", "0px")
    expect(rail).to_have_css("visibility", "hidden")
    show = header.get_by_role("button", name="Show navigation")
    expect(show).to_have_attribute("aria-expanded", "false")
    # The breadcrumb and the search stay in the top bar.
    expect(_current_crumb(header)).to_have_text("Components")
    from panel_flowdash.ui.command_palette import PLACEHOLDER

    expect(header.get_by_role("button", name=PLACEHOLDER, exact=True)).to_be_visible()
    wait_until(
        lambda: (
            [p.get("preferences", {}).get(RAIL_PREFERENCE) for p in ledger.people().values()]
            == [False]
        ),
        page,
    )

    page.reload()
    expect(show).to_be_visible()
    expect(rail).to_have_css("width", "0px")
    page.keyboard.press("Control+Backslash")
    expect(rail).to_have_css("width", "80px")
    # While it opens, the rail can still hold the list's entry beside its own.
    components = rail.get_by_role("button", name="Components")
    expect(components).to_have_count(1)
    expect(components).to_be_visible()
    expect(show).to_have_count(0)
    wait_until(
        lambda: (
            [p.get("preferences", {}).get(RAIL_PREFERENCE) for p in ledger.people().values()]
            == [True]
        ),
        page,
    )


def test_the_command_palette_collapses_and_shows_the_rail(page):
    store, _ = _store_with("Plant")
    _serve_app(page, store, "/")
    rail = page.locator("nav.rail")
    expect(rail).to_have_css("width", "80px")

    page.keyboard.press("ControlOrMeta+k")
    page.get_by_role("option").filter(has_text="Collapse navigation").click()
    expect(rail).to_have_css("width", "0px")
    page.keyboard.press("ControlOrMeta+k")
    page.get_by_role("option").filter(has_text="Show navigation").click()
    expect(rail).to_have_css("width", "80px")


def test_standalone_editor_view_mode_offers_edit(page):
    editor = FlowDash(COMPONENTS, notifications=False, editable=False)
    editor.add_component("Test/note")
    serve_component(page, editor)

    edit_button(page).wait_for()
    page.get_by_role("button", name="Edit").click()
    page.get_by_role("button", name="Done").wait_for()
    wait_until(lambda: editor.editable, page, timeout=10000)


def test_save_follows_unsaved_changes(page):
    store, (dash,) = _store_with("Plant")
    editor = FlowDash(
        COMPONENTS,
        notifications=False,
        store=store,
        dashboard=dash,
        user=resolve_identity().user,
        mode="wiring",
    )
    serve_component(page, editor)

    save = page.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    box = stable_box(page.locator(".react-flow__node").first, page)
    page.mouse.move(box["x"] + 20, box["y"] + 8)
    page.mouse.down()
    page.mouse.move(box["x"] + 120, box["y"] + 80, steps=8)
    page.mouse.up()
    expect(save).to_be_enabled()

    save.click()
    expect(page.get_by_text(re.compile(r"Saved \d\d:\d\d"))).to_be_visible()
    expect(save).to_be_disabled()


def test_discard_reloads_the_saved_dashboard(page):
    store, (dash,) = _store_with("Plant")
    editors = []

    # Built in the session, so the editor lays out the session's page dialog.
    def app():
        editor = FlowDash(
            COMPONENTS,
            notifications=False,
            store=store,
            dashboard=dash,
            user=resolve_identity().user,
        )
        editor.add_component("Test/note")
        editors.append(editor)
        return editor

    serve_component(page, app)
    editor = editors[0]

    page.get_by_role("button", name="Discard").click()
    page.get_by_role("dialog").get_by_role("button", name="Discard changes").click()

    wait_until(lambda: len(editor._tile_items) == 1 and not editor.dirty, page, timeout=10000)
    expect(page.get_by_role("button", name="Discard", exact=True)).to_be_disabled()


def test_overflow_downloads_and_clears(page, tmp_path):
    editor = FlowDash(COMPONENTS, notifications=False)
    editor.new_dashboard("Wired pair")
    editor.add_component("Test/note")
    serve_component(page, editor)

    with page.expect_download() as download:
        _overflow(page).click()
        page.get_by_role("menuitem", name=re.compile(r"Download as file$")).click()
    assert download.value.suggested_filename == "Wired_pair.json"
    path = tmp_path / "export.json"
    download.value.save_as(path)
    assert json.loads(path.read_text())["items"][0]["component_id"] == "Test/note"

    _overflow(page).click()
    clear = page.get_by_role("menuitem", name="Clear canvas")
    download_item = page.get_by_role("menuitem", name=re.compile(r"Download as file$"))
    style = "el => getComputedStyle(el).color"
    assert clear.evaluate(style) != download_item.evaluate(style)
    clear.click()
    page.get_by_role("dialog").get_by_role("button", name="Clear canvas").click()
    wait_until(lambda: editor._tile_items == [], page, timeout=10000)


def test_import_file_from_the_overflow_menu(page, tmp_path):
    source = FlowDash(COMPONENTS, notifications=False)
    added = source.add_component("Test/note")
    path = tmp_path / "board.json"
    path.write_text(json.dumps(source.export_dashboard()))
    editors = []

    def app():
        editors.append(FlowDash(COMPONENTS, notifications=False))
        return editors[0]

    serve_component(page, app)
    editor = editors[0]

    _overflow(page).click()
    page.get_by_role("menuitem", name="Import a file").click()
    page.get_by_role("dialog").locator("input[type=file]").set_input_files(path)

    wait_until(
        lambda: [i["instance_id"] for i in editor._tile_items] == [added], page, timeout=10000
    )
    # The import marks the editor dirty once loading, which places the tiles, has finished.
    wait_until(lambda: editor.dirty, page, timeout=10000)


def test_custom_sidebar_section_in_rail_and_narrow_drawer(page):
    store, _ = _store_with("Plant")
    report_titles = {"weekly": "Weekly Summary", "monthly": "Monthly KPI"}

    def list_reports(_ctx):
        return [
            SidebarItem(
                title=report_titles["weekly"],
                url="/reports/weekly",
                subtitle="Owner: alice",
            ),
            SidebarItem(
                title=report_titles["monthly"],
                url="/reports/monthly",
                subtitle="Updated today",
            ),
            SidebarItem(title="Q1 view", url="/reports/view?id=q1", subtitle="Query 1"),
            SidebarItem(title="Q2 view", url="/reports/view?id=q2", subtitle="Query 2"),
            *[
                SidebarItem(title=title, url=f"/reports/{slug}")
                for slug, title in report_titles.items()
                if slug not in ("weekly", "monthly")
            ],
        ]

    def report_view(_ctx, subpath):
        import panel as pn

        if subpath == "view":
            search = pn.state.location.search if pn.state.location is not None else ""
            return pn.pane.Markdown(f"Report viewer ({search})")
        if not subpath:
            return pn.pane.Markdown("All reports index")
        return pn.pane.Markdown(f"{report_titles.get(subpath, subpath)} body")

    def create_report(ctx):
        report_titles["q3"] = "Q3 Forecast"
        ctx.refresh()
        ctx.navigate("/reports/q3")

    reports = SidebarSection(
        id="reports",
        label="Reports",
        icon="assessment",
        order=10,
        route="reports",
        view=report_view,
        items=list_reports,
        new_action=SidebarAction(label="New report", action=create_report),
    )
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS),
        store=store,
        notifications=False,
        sections=[reports],
    )
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes, suffix="/")

    nav = page.get_by_role("navigation")
    header = page.locator("header.MuiAppBar-root")

    # Section routes never appear in Pages.
    expect(nav.get_by_role("button", name="Pages", exact=True)).to_have_count(0)

    # Desktop rail shows Reports, opens its menu and navigates with active highlight and crumbs.
    reports_button = nav.get_by_role("button", name="Reports", exact=True)
    expect(reports_button).to_be_visible()
    reports_button.click()
    expect(page.get_by_role("menuitem", name="Weekly Summary")).to_be_visible()
    expect(page.get_by_role("menuitem", name="Monthly KPI")).to_be_visible()
    expect(page.get_by_role("menuitem", name="New report")).to_be_visible()

    page.get_by_role("menuitem", name="Weekly Summary").click()
    wait_until(lambda: url_path(page) == "/reports/weekly", page, timeout=10000)
    page.get_by_text("Weekly Summary body").wait_for()
    expect(header.get_by_role("link", name="Reports", exact=True)).to_be_visible()
    expect(header.get_by_role("button", name="Weekly Summary", exact=True)).to_be_visible()
    # The active rail destination is marked and gets the tinted pill behind its icon.
    expect(reports_button).to_have_attribute("aria-current", "page")
    wait_until(
        lambda: reports_button.locator(".pmui-rail-pill").evaluate(
            "el => getComputedStyle(el).backgroundColor !== 'rgba(0, 0, 0, 0)'"
        ),
        page,
        timeout=10000,
    )

    # Reloading a section route directly serves the section view with crumbs intact.
    page.reload()
    page.wait_for_function(
        "() => window.Bokeh?.documents?.length > 0 && Bokeh.documents.every((d) => d.is_idle)",
        timeout=30000,
    )
    page.locator("#loader").wait_for(state="hidden", timeout=30000)
    page.get_by_text("Weekly Summary body").wait_for(timeout=15000)
    expect(header.get_by_role("link", name="Reports", exact=True)).to_be_visible()
    expect(header.get_by_role("button", name="Weekly Summary", exact=True)).to_be_visible()

    # An item added outside this session appears when the rail menu opens.
    report_titles["ext"] = "Shared External"
    reports_button.click()
    expect(page.get_by_role("menuitem", name="Shared External")).to_be_visible(timeout=10000)

    # "+ New" creates an item, refreshes the section and navigates to it.
    page.get_by_role("menuitem", name="New report").click()
    wait_until(lambda: url_path(page) == "/reports/q3", page, timeout=10000)
    page.get_by_text("Q3 Forecast body").wait_for()

    # Query-string items highlight distinctly and show the right crumb.
    reports_button.click()
    page.get_by_role("menuitem", name="Q2 view").click()
    wait_until(lambda: page.url.endswith("/reports/view?id=q2"), page, timeout=10000)
    page.get_by_text("Report viewer (?id=q2)").wait_for()
    expect(header.get_by_role("button", name="Q2 view", exact=True)).to_be_visible()

    # At 390 px the section moves into the drawer, highlights only Q2 view, and navigates.
    page.set_viewport_size({"width": 390, "height": 844})
    expect(reports_button).to_be_hidden()
    page.get_by_role("button", name="Open drawer").click()
    drawer = page.locator(".MuiDrawer-paper.sidebar")
    reports_row = drawer.get_by_role("button", name="Reports", exact=True).and_(
        drawer.locator(".MuiListItemButton-root")
    )
    expect(reports_row).to_be_visible()
    expect(
        drawer.locator(".MuiListItemButton-root")
        .filter(has_text="Weekly Summary")
        .filter(has_text="Owner: alice")
    ).to_be_visible()
    expect(drawer.get_by_text("Q3 Forecast")).to_be_visible()
    expect(drawer.get_by_text("New report")).to_be_visible()
    q1_row = drawer.locator(".MuiListItemButton-root").filter(has_text="Q1 view")
    q2_row = drawer.locator(".MuiListItemButton-root").filter(has_text="Q2 view")
    expect(q2_row).to_have_class(re.compile(r"Mui-selected"))
    expect(q1_row).not_to_have_class(re.compile(r"Mui-selected"))

    drawer.locator(".MuiListItemButton-root").filter(has_text="Monthly KPI").click()
    wait_until(lambda: url_path(page) == "/reports/monthly", page, timeout=10000)
    page.get_by_text("Monthly KPI body").wait_for()
    expect(drawer).to_be_hidden()


def test_rail_menu_refreshes_its_section_once_after_resizes_and_keyboard(page):
    store, _ = _store_with("Plant")
    calls = [0]
    apps = []

    def list_reports(_ctx):
        calls[0] += 1
        return [SidebarItem(title="Weekly Summary", url="/reports/weekly")]

    reports = SidebarSection(
        id="reports",
        label="Reports",
        icon="assessment",
        order=10,
        route="reports",
        view=lambda _ctx, subpath: f"Report: {subpath}",
        items=list_reports,
    )
    _serve_app(page, store, "/", apps=apps, sections=[reports])

    page.set_viewport_size({"width": 1280, "height": 800})
    rail = page.locator(".pmui-navigation-rail")
    reports_button = rail.get_by_role("button", name="Reports", exact=True)
    expect(reports_button).to_be_visible()

    # Cross the 600 px breakpoint three times so the rail and the observer re-render repeatedly.
    for _ in range(3):
        page.set_viewport_size({"width": 390, "height": 844})
        expect(reports_button).to_be_hidden()
        wait_until(lambda: apps[0]._shell.narrow, page, timeout=10000)
        page.set_viewport_size({"width": 1280, "height": 800})
        expect(reports_button).to_be_visible()
        wait_until(lambda: not apps[0]._shell.narrow, page, timeout=10000)

    # Opening the rail menu by click must invoke items() exactly once.
    before_click = calls[0]
    reports_button.click()
    expect(page.get_by_role("menuitem", name="Weekly Summary")).to_be_visible()
    wait_until(lambda: calls[0] >= before_click + 1, page, timeout=10000)
    page.wait_for_function("() => Bokeh.documents.every((d) => d.is_idle)", timeout=10000)
    assert calls[0] == before_click + 1

    # Close menu, then open with Enter: must also invoke items() exactly once.
    page.keyboard.press("Escape")
    expect(page.get_by_role("menuitem", name="Weekly Summary")).to_be_hidden()
    before_enter = calls[0]
    reports_button.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("menuitem", name="Weekly Summary")).to_be_visible()
    wait_until(lambda: calls[0] >= before_enter + 1, page, timeout=10000)
    page.wait_for_function("() => Bokeh.documents.every((d) => d.is_idle)", timeout=10000)
    assert calls[0] == before_enter + 1

    # Opening the sidebar on desktop (not the narrow drawer) must not refresh sections.
    page.keyboard.press("Escape")
    expect(page.get_by_role("menuitem", name="Weekly Summary")).to_be_hidden()
    before_sidebar = calls[0]
    apps[0]._page.sidebar_open = True
    page.wait_for_function("() => Bokeh.documents.every((d) => d.is_idle)", timeout=10000)
    assert calls[0] == before_sidebar


def test_external_ctx_navigate_opens_one_popup_without_leaving_app(page):
    store, _ = _store_with("Plant")
    external_url = "http://127.0.0.1:9/x"
    reports = SidebarSection(
        id="reports",
        label="Reports",
        icon="assessment",
        order=10,
        route="reports",
        view=lambda _ctx, subpath: f"Report: {subpath}",
        items=lambda _ctx: [SidebarItem(title="Weekly Summary", url="/reports/weekly")],
        new_action=SidebarAction(
            label="Open external",
            action=lambda ctx: ctx.navigate(external_url),
        ),
    )
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS),
        store=store,
        notifications=False,
        sections=[reports],
    )
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes, suffix="/components")

    nav = page.get_by_role("navigation")
    page.get_by_text("Building blocks for dashboards").wait_for()

    popups = []
    page.on("popup", lambda p: popups.append(p))

    nav.get_by_role("button", name="Reports", exact=True).click()
    with page.expect_popup(timeout=10000) as popup_info:
        page.get_by_role("menuitem", name="Open external").click()
    popup = popup_info.value

    page.wait_for_function("() => Bokeh.documents.every((d) => d.is_idle)", timeout=10000)
    page.wait_for_timeout(300)
    assert len(popups) == 1
    assert url_path(page) == "/components"
    expect(page.get_by_text("Building blocks for dashboards")).to_be_visible()
    popup.close()


@pytest.mark.parametrize("nav_variant", ["rail", "left"])
def test_a_section_page_updated_in_place_stays_mounted_across_its_paths(page, nav_variant):
    import weakref

    import panel as pn

    store, _ = _store_with("Plant")
    labels = ["Tables", "Metrics", "Sources"]
    pages = weakref.WeakKeyDictionary()

    def data_view(ctx, path):
        # Like Lumen's Data page: one page per session with its own nav, updated for each path.
        label = (path or "tables").capitalize()
        if ctx.app not in pages:
            nav = pn.ui.MenuList(
                items=[{"label": name, "url": f"/data/{name.lower()}"} for name in labels],
                css_classes=["data-nav"],
                width=200,
            )
            nav.on_click(lambda item, ctx=ctx: ctx.navigate(item["url"]))
            content = pn.Column(css_classes=["data-content"])
            pages[ctx.app] = (nav, content, pn.Row(nav, content))
        nav, content, row = pages[ctx.app]
        nav.active = labels.index(label)
        content[:] = [pn.ui.Typography(f"{label} page", variant="h5")]
        return row

    data = SidebarSection(id="data", label="Data", icon="storage", route="data", view=data_view)
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS),
        store=store,
        notifications=False,
        sections=[data],
        nav_variant=nav_variant,
    )
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes, suffix="/data/tables")

    nav = page.locator(".data-nav")
    expect(page.get_by_text("Tables page")).to_be_visible()
    # Watch every frame: a remount takes the nav out of the document for a frame or more.
    nav.evaluate(
        """el => {
            window.dataNav = el;
            window.navLostFrames = 0;
            const watch = () => {
                if (!window.dataNav.isConnected) window.navLostFrames += 1;
                requestAnimationFrame(watch);
            };
            requestAnimationFrame(watch);
        }"""
    )
    for label in ["Metrics", "Sources", "Tables"]:
        nav.locator(".MuiListItemButton-root").filter(has_text=label).click()
        wait_until(lambda label=label: url_path(page) == f"/data/{label.lower()}", page)
        expect(page.get_by_text(f"{label} page")).to_be_visible()
    page.wait_for_timeout(1200)
    assert page.evaluate("window.navLostFrames") == 0
    assert nav.evaluate("el => el === window.dataNav")
