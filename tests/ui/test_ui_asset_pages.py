"""UI tests for the asset pages, Browse, Dashboards, Chats and Reports: one page with its kind fixed by the route."""

import re
from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")

from playwright.sync_api import expect
from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore, register
from panel_flowdash.agent.assistant import create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps
from panel_flowdash.ai import UsageLedger
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.turns import AssetTurn

from .util import serve_component, wait_for_page

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


@register(page=True, component=False, title="About the data", icon="info")
def about(config):
    return "About the data"


WIDTHS = [1440, 390]


def _model():
    async def stream(messages, info):
        yield "ok"

    return FunctionModel(stream_function=stream, model_name="answering")


@pytest.fixture
def ledger(monkeypatch):
    ledger = UsageLedger()
    monkeypatch.setattr(FlowDashApp, "_usage_ledger", lambda self: ledger)
    return ledger


def _store(reports=True):
    me = resolve_identity().user
    store = MemoryAssetStore()
    for title in ("Fleet overview", "Prices", "Turbines by state", "Repowering"):
        store.create_asset(me, title)
    for title in ("How many turbines are there?", "Which state builds the most?"):
        chat = store.create_asset(me, title, kind=CHAT_KIND)
        chat.turns = [AssetTurn(id="t1", actor=me, question=title, summary="There are 12.")]
        store.save_asset(chat)
    if reports:
        store.create_asset(me, "Board deck", kind=REPORT_KIND)
        store.create_asset("maya", "Audit", kind=REPORT_KIND)
    return store


def _serve(page, store, width, path="/?view=browse"):
    page.set_viewport_size({"width": width, "height": 900 if width > 600 else 844})
    routes = FlowDashApp.build_routes(
        registry=normalize_components({"Test/note": note, "Pages/about": about}),
        store=store,
        notifications=False,
        home="explore",
        agent=Agent(_model(), deps_type=FlowDashDeps),
        explore_agent=create_explore_agent(_model()),
    )
    serve_component(page, routes)
    if path != "/":
        route, _, query = path.partition("?")
        page.goto(urlparse(page.url)._replace(path=route or "/", query=query).geturl())
        wait_for_page(page)


def _header(page):
    return page.locator(".flowdash-browse-header")


def _cards(page):
    return page.locator(".flowdash-dashboard-card")


@pytest.mark.parametrize("width", WIDTHS)
def test_browse_has_the_header_toolbar_and_kind_badges(page, ledger, width):
    _serve(page, _store(), width)
    header = _header(page)
    expect(header.locator("h1")).to_have_text("Browse")
    expect(header.locator(".flowdash-browse-count")).to_have_text("8")
    if width > 600:
        expect(header.locator(".flowdash-browse-new")).to_have_text(re.compile("New"))
        expect(header.locator(".flowdash-browse-new-round")).to_be_hidden()
    else:
        expect(header.locator(".flowdash-browse-new")).to_be_hidden()
        expect(header.locator(".flowdash-browse-new-round")).to_be_visible()
    # New on Browse offers every kind, on phones too.
    button = header.locator(
        ".flowdash-browse-new" if width > 600 else ".flowdash-browse-new-round"
    )
    button.click()
    menu = page.get_by_role("menu")
    expect(menu.get_by_role("menuitem")).to_have_text(
        [
            re.compile(f"{label}$")
            for label in ("Chat", "Dashboard", "Report", "From a template", "Import a file")
        ]
    )
    page.keyboard.press("Escape")

    # The toolbar starts at the column's edge with search, under the title.
    title = header.locator("h1").bounding_box()
    search = page.locator(".flowdash-browse-search").bounding_box()
    assert abs(search["x"] - title["x"]) <= 1 and search["y"] > title["y"]
    expect(page.locator(".flowdash-browse-kind")).to_have_count(4)
    expect(page.locator(".flowdash-browse-owner")).to_be_visible()
    # A mixed list badges each card with its kind; owners differ, so cards name theirs.
    expect(_cards(page).first.locator(".badge")).to_be_visible()
    expect(
        page.locator(".flowdash-report-card").filter(has_text="Audit").locator(".who")
    ).to_contain_text("maya")
    for card in _cards(page).all()[:3]:
        assert card.bounding_box()["x"] + card.bounding_box()["width"] <= width


@pytest.mark.parametrize("width", WIDTHS)
def test_dashboards_is_the_same_page_with_the_kind_fixed(page, ledger, width):
    _serve(page, _store(), width, "/dashboards")
    header = _header(page)
    expect(header.locator("h1")).to_have_text("Dashboards")
    expect(header.locator(".flowdash-browse-count")).to_have_text("4")
    expect(_cards(page)).to_have_count(4)
    expect(page.locator(".flowdash-browse-kind")).to_have_count(0)
    expect(page.locator(".flowdash-launcher-pages")).to_have_count(0)
    expect(_cards(page).locator(".badge")).to_have_count(0)
    if width > 600:
        trail = page.locator("nav.MuiBreadcrumbs-root")
        expect(trail).not_to_contain_text("Home")
        expect(trail).to_contain_text("Dashboards")
        nav = page.get_by_role("navigation")
        assets = nav.get_by_role("group", name="Assets")
        expect(assets.get_by_role("button")).to_have_text(
            [re.compile("Dashboards$"), re.compile("Chats$"), re.compile("Reports$")]
        )
        expect(header.locator(".flowdash-browse-new")).to_have_text(re.compile("New dashboard$"))

    page.get_by_role("button", name="List view").click()
    rows = page.locator(".flowdash-dashboard-card .card.row")
    expect(rows).to_have_count(4)
    head = page.locator(".flowdash-browse-list-head")
    if width > 600:
        expect(head).to_have_text(re.compile("^NameOwnerLast editedSharing$"))
    else:
        expect(head).to_be_hidden()

    if width > 600:
        header.locator(".flowdash-browse-new-more").click()
        expect(page.get_by_role("menu").get_by_role("menuitem")).to_have_text(
            [re.compile("From a template$"), re.compile("Import a file$")]
        )
        page.keyboard.press("Escape")
        header.locator(".flowdash-browse-new").click()
    else:
        header.locator(".flowdash-browse-new-round").click()
        menu = page.get_by_role("menu")
        expect(menu.get_by_role("menuitem")).to_have_text(
            [
                re.compile("Dashboard$"),
                re.compile("From a template$"),
                re.compile("Import a file$"),
            ]
        )
        menu.get_by_role("menuitem", name="Dashboard").click()
    expect(page.get_by_role("dialog")).to_contain_text("Create dashboard")
    page.keyboard.press("Escape")

    # Opening a dashboard from Dashboards shows Dashboards > <dashboard>, not Home.
    page.get_by_role("button", name="Grid view").click()
    _cards(page).filter(has_text="Fleet overview").locator(".card").click()
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)
    if width > 600:
        trail = page.locator("nav.MuiBreadcrumbs-root")
        expect(trail).not_to_contain_text("Home")
        expect(trail).to_contain_text("Dashboards")
        expect(trail).to_contain_text("Fleet overview")


@pytest.mark.parametrize("width", WIDTHS)
def test_chats_is_the_same_page_with_the_kind_fixed(page, ledger, width):
    _serve(page, _store(), width, "/chats")
    header = _header(page)
    expect(header.locator("h1")).to_have_text("Chats")
    expect(header.locator(".flowdash-browse-count")).to_have_text("2")
    expect(_cards(page)).to_have_count(2)
    # No kind chips, no owner filter (chats are always yours) and no kind badge or owner row.
    expect(page.locator(".flowdash-browse-kind")).to_have_count(0)
    expect(page.locator(".flowdash-browse-owner")).to_have_count(0)
    expect(page.locator(".flowdash-launcher-pages")).to_have_count(0)
    expect(_cards(page).locator(".badge")).to_have_count(0)
    expect(_cards(page).locator(".who")).to_have_count(0)
    expect(_cards(page).first.locator(".meta")).to_have_text("1 answer · just now")
    # The wide column, as on Browse.
    title = header.locator("h1").bounding_box()
    if width > 600:
        assert title["x"] == pytest.approx(80 + (1440 - 80 - 1280) / 2, abs=1)
        expect(header.locator(".flowdash-browse-new")).to_have_text(re.compile("New chat$"))

    page.get_by_role("button", name="List view").click()
    rows = page.locator(".flowdash-dashboard-card .card.row")
    expect(rows).to_have_count(2)
    head = page.locator(".flowdash-browse-list-head")
    if width > 600:
        expect(head).to_have_text(re.compile("^NameAnswersLast edited$"))
        expect(rows.first.locator(".col-answers")).to_have_text("1")
    else:
        # On phones the header goes with its columns, and the meta moves under the name.
        expect(head).to_be_hidden()
        expect(rows.first.locator(".col-edited")).to_be_hidden()
        expect(rows.first.locator(".sub")).to_have_text("1 answer · just now")

    # New makes a chat, which starts on Home.
    button = header.locator(
        ".flowdash-browse-new" if width > 600 else ".flowdash-browse-new-round"
    )
    button.click()
    wait_until(lambda: urlparse(page.url).path == "/", page, timeout=10000)
    expect(page.locator(".flowdash-home-composer")).to_be_visible()


@pytest.mark.parametrize("width", WIDTHS)
def test_reports_new_makes_a_report_and_its_arrow_imports(page, ledger, width):
    _serve(page, _store(), width, "/reports")
    header = _header(page)
    expect(header.locator("h1")).to_have_text("Reports")
    expect(header.locator(".flowdash-browse-count")).to_have_text("2")
    expect(page.locator(".flowdash-browse-kind")).to_have_count(0)
    expect(page.locator(".flowdash-launcher-pages")).to_have_count(0)
    # Shown because Audit is someone else's, so it can change what is listed.
    expect(page.locator(".flowdash-browse-owner")).to_be_visible()
    expect(_cards(page).locator(".badge")).to_have_count(0)

    page.get_by_role("button", name="List view").click()
    rows = page.locator(".flowdash-dashboard-card .card.row")
    expect(rows).to_have_count(2)
    head = page.locator(".flowdash-browse-list-head")
    if width > 600:
        expect(head).to_have_text(re.compile("^NameOwnerLast editedSharing$"))
    else:
        expect(head).to_be_hidden()

    if width > 600:
        header.locator(".flowdash-browse-new-more").click()
        expect(page.get_by_role("menu").get_by_role("menuitem")).to_have_text(
            [re.compile("Import a file$")]
        )
        page.keyboard.press("Escape")
        header.locator(".flowdash-browse-new").click()
    else:
        header.locator(".flowdash-browse-new-round").click()
        page.get_by_role("menuitem", name="Report").click()
    expect(page.get_by_role("dialog")).to_contain_text("Create report")


@pytest.mark.parametrize("width", WIDTHS)
def test_an_empty_page_keeps_new_in_the_header_and_says_so_without_buttons(page, ledger, width):
    _serve(page, _store(reports=False), width, "/reports")
    empty = page.locator(".flowdash-launcher-empty")
    expect(empty).to_contain_text("No reports yet")
    expect(empty).to_contain_text("Reports you and your team make show up here.")
    expect(empty.get_by_role("button")).to_have_count(0)
    expect(page.locator(".flowdash-browse-toolbar")).to_have_count(0)
    expect(_header(page).locator(".flowdash-browse-count")).to_have_text("0")
    new = _header(page).locator(
        ".flowdash-browse-new" if width > 600 else ".flowdash-browse-new-round"
    )
    expect(new).to_be_visible()


@pytest.mark.parametrize("width", WIDTHS)
def test_the_card_menu_has_no_open_and_the_card_opens(page, ledger, width):
    _serve(page, _store(), width)
    page.get_by_role("button", name="More actions for Fleet overview").click()
    menu = page.get_by_role("menu")
    expect(menu.get_by_role("menuitem", name="Rename")).to_be_visible()
    expect(menu.get_by_role("menuitem", name="Open")).to_have_count(0)
    page.keyboard.press("Escape")
    # The ⋮ sits on the title's line.
    card = _cards(page).filter(has_text="Fleet overview")
    title = card.locator(".title").bounding_box()
    kebab = card.get_by_role("button", name="More actions for Fleet overview").bounding_box()
    assert abs((kebab["y"] + kebab["height"] / 2) - (title["y"] + title["height"] / 2)) <= 2

    card.locator(".card").click()
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)


_PAGES_GAP = """() => {
  const deep = (root, sel, acc = []) => {
    root.querySelectorAll(sel).forEach((e) => acc.push(e))
    root.querySelectorAll("*").forEach((e) => e.shadowRoot && deep(e.shadowRoot, sel, acc))
    return acc
  }
  const cards = deep(document, ".flowdash-dashboard-card")
  const pages = deep(document, ".flowdash-launcher-pages")[0]
  return pages.getBoundingClientRect().top - Math.max(...cards.map((c) => c.getBoundingClientRect().bottom))
}"""


def test_the_pages_section_stays_below_the_last_row_of_cards(page, ledger):
    _serve(page, _store(), 1440)
    expect(page.locator(".flowdash-launcher-pages")).to_contain_text("About the data")
    # Widths where the cards wrap into more rows, and the toolbar into two.
    for width in (1440, 1024, 700, 390, 1024):
        page.set_viewport_size({"width": width, "height": 800})
        wait_until(lambda: page.evaluate(_PAGES_GAP) >= 0, page, timeout=5000)
    page.get_by_role("button", name="List view").click()
    expect(page.locator(".card.row")).to_have_count(8)
    page.get_by_role("button", name="Grid view").click()
    expect(page.locator(".card.row")).to_have_count(0)
    wait_until(lambda: page.evaluate(_PAGES_GAP) >= 0, page, timeout=5000)


@pytest.mark.parametrize(
    ("path", "title", "sample", "count"),
    [
        ("/dashboards", "Dashboards", "Fleet overview", 4),
        ("/chats", "Chats", "How many turbines are there?", 2),
        ("/reports", "Reports", "Board deck", 2),
    ],
)
def test_clearing_a_no_match_search_on_a_fixed_kind_page_keeps_its_kind(
    page, ledger, path, title, sample, count
):
    _serve(page, _store(), 1440, path)
    expect(_header(page).locator("h1")).to_have_text(title)
    expect(_cards(page)).to_have_count(count)

    search = page.locator(".flowdash-browse-search input")
    search.fill("zzz-no-match")
    clear = page.locator(".flowdash-browse-clear")
    expect(clear).to_have_text("Clear search")
    expect(_cards(page)).to_have_count(0)

    clear.click()
    expect(_cards(page)).to_have_count(count)
    expect(_cards(page).filter(has_text=sample)).to_have_count(1)

    # Revisit through the rail so the cached Launcher runs refresh().
    nav = page.get_by_role("navigation")
    nav.get_by_role("button", name="Home", exact=True).click()
    expect(page.locator(".flowdash-home-composer")).to_be_visible()
    nav.get_by_role("button", name=title, exact=True).click()
    expect(_header(page).locator("h1")).to_have_text(title)
    expect(_header(page).locator(".flowdash-browse-count")).to_have_text(str(count))
    expect(_cards(page)).to_have_count(count)
    expect(page.locator(".flowdash-browse-kind")).to_have_count(0)
