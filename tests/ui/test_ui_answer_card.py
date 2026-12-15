"""UI tests of an answer's card: its title, caption and tabs, Add to… with its snackbar, Refine, and the phone layout."""

import os
import re
from pathlib import Path

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from ..answer_components import (
    CHART_CALLS,
    COMPONENTS,
    FOLLOW_UP_CALLS,
    TABLE_CALLS,
    TABLE_VIEW_CALLS,
    by_question,
)
from ..test_agent_tools import scripted
from .util import (
    AGENT_RUN_TIMEOUT,
    DASHBOARD_LOAD_TIMEOUT,
    ask_button,
    brightness,
    serve_component,
    shown_background,
)

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

#: Set to a directory to keep a screenshot of each screen the tests reach.
SHOTS = os.environ.get("FD_ANSWER_CARD_SHOTS")


def _shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _agent(calls=CHART_CALLS):
    model = by_question(calls) if isinstance(calls, dict) else scripted(*calls)
    return Agent(model, deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])


def _serve(page, store, suffix, apps, calls=CHART_CALLS, **params):
    def factory():
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            agent=_agent(calls),
            explore_agent=_agent(calls),
            **params,
        )
        apps.append(app)
        return app

    serve_component(page, {"/asset/[^/]+": factory, "/": factory}, suffix=suffix)


def _chat(store, title="Capacity"):
    return store.create_asset(resolve_identity().user, title, kind=CHAT_KIND)


def _ask(page, apps, question="How much new capacity came online each year since 2010?"):
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer = explore.locator("textarea").first
    composer.fill(question)
    composer.press("Enter")
    runner = apps[0]._agent_session.explore_runner
    wait_until(
        lambda: bool(runner.state.runs) and not runner.state.running,
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
    card = page.locator(".answer-card").last
    expect(card).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    return card


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_chart_answer_has_a_title_caption_and_chart_data_sql_tabs(page, scheme):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True,
           page_options={"dark_theme": scheme == "dark"})  # fmt: skip
    card = _ask(page, apps)

    expect(card.locator(".pa-answer-card-title")).to_have_text("New capacity by year online")
    expect(card.locator(".pa-answer-card-caption")).to_have_text(
        "13 rows · from turbines · line chart"
    )
    # The card is the answer's home: no node name, no kind chip, no Built from links.
    expect(page.locator(".artifact-cell-kind").filter(visible=True)).to_have_count(0)
    expect(page.get_by_text("Built from:")).to_have_count(0)
    tabs = card.locator(".pa-answer-card-tabs")
    for name in ("Chart", "Data", "SQL"):
        expect(tabs.get_by_role("button", name=name)).to_be_visible()
    _shot(page, f"chart-{scheme}")

    tabs.get_by_role("button", name="Data").click()
    data = card.locator(".pa-answer-card-data")
    expect(data.get_by_text("New capacity (MW)")).to_be_visible()
    expect(data.get_by_text("new_capacity_mw")).to_be_visible()
    expect(data.get_by_text("2010", exact=True)).to_be_visible()
    # The preview shows the first 10 of the 13 rows; Show more reveals the rest.
    foot = data.locator(".pa-answer-table-foot-text")
    expect(foot).to_have_text("Showing 10 of 13 rows")
    expect(data.get_by_text("17,192.4")).to_have_count(0)
    _shot(page, f"data-{scheme}")
    data.get_by_role("button", name="Show more").click()
    expect(data.get_by_text("17,192.4")).to_be_visible()
    expect(foot).to_have_text("13 rows")
    data.get_by_role("button", name="Show less").click()
    expect(foot).to_have_text("Showing 10 of 13 rows")
    expect(data.get_by_text("17,192.4")).to_have_count(0)

    tabs.get_by_role("button", name="SQL").click()
    expect(card.locator(".pa-answer-card-sql")).to_contain_text("GROUP BY p_year")
    expect(card.get_by_role("button", name="Copy SQL")).to_be_visible()
    expect(card.locator(".pa-answer-card-sql-meta")).to_contain_text("on turbines")
    _shot(page, f"sql-{scheme}")

    # The hook "What I did" uses to link a step to the query.
    feed = apps[0]._editor.explore_feed
    ((run, node),) = list(feed._cards)
    feed.answer_card(run, node).show_tab("chart")
    expect(tabs.get_by_role("button", name="Chart")).to_have_attribute("aria-pressed", "true")


def test_a_table_answer_shows_only_data_and_sql_tabs(page):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, calls=TABLE_VIEW_CALLS, chats=True)
    card = _ask(page, apps)

    tabs = card.locator(".pa-answer-card-tabs")
    expect(tabs.get_by_role("button")).to_have_text(["Data", "SQL"])
    expect(tabs.get_by_role("button", name="Data")).to_have_attribute("aria-pressed", "true")
    data = card.locator(".pa-answer-card-data")
    # The table's own column title and sort carry over to the Data tab.
    expect(data.get_by_text("Added (MW)")).to_be_visible()
    expect(data.locator("tbody tr").first.locator("td").first).to_have_text("2022")
    expect(card.locator(".tabulator")).to_have_count(0)
    _shot(page, "table-view")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_answer_card_is_raised_off_the_page_and_its_content_sits_on_it(page, scheme):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True,
           page_options={"dark_theme": scheme == "dark"})  # fmt: skip
    card = _ask(page, apps)

    page_bg = shown_background(page.locator("body"))
    cell = shown_background(page.locator(".artifact-cell", has=card).last)
    # The feed is the page, not a lighter column between the page and its cards:
    # no background of its own and no dark-mode elevation overlay.
    assert shown_background(page.locator(".fd-chat-column")) == page_bg
    feed_card = page.locator(".fd-chat-column .MuiCard-root").first
    assert feed_card.evaluate("el => getComputedStyle(el).backgroundImage") == "none"
    # The chart and the composer sit on the card's surface, not in darker wells.
    assert shown_background(card.locator(".pa-answer-card-body")) == cell
    assert shown_background(page.locator(".fd-chat-column .MuiOutlinedInput-root")) == cell
    if scheme == "dark":
        assert brightness(cell) > brightness(page_bg) + 5
    else:
        assert brightness(cell) == brightness(page_bg) == 255


def test_add_to_opens_a_menu_upwards_then_adds_and_undoes_from_the_snackbar(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    fleet = store.create_asset(user, "Fleet Overview")
    store.create_asset(user, "Board deck", kind=REPORT_KIND)
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    card = _ask(page, apps)

    add = card.get_by_role("button", name="Add to…")
    add.click()
    menu = page.locator(".fd-add-to-menu .MuiPopover-paper")
    expect(menu).to_be_visible()
    for group in ("NEW", "RECENT DASHBOARDS", "RECENT REPORTS"):
        expect(menu.get_by_text(group, exact=True)).to_be_visible()
    expect(menu.get_by_text("Named “New capacity by year online”")).to_be_visible()
    _shot(page, "add-to-menu")
    # It opens upwards, so it does not cover the card's title.
    box, button = menu.bounding_box(), add.bounding_box()
    assert box["y"] < button["y"] and box["y"] + box["height"] <= button["y"] + button["height"]

    menu.get_by_text("Fleet Overview", exact=True).click()
    snackbar = page.locator(".pa-snackbar")
    expect(snackbar).to_contain_text("Added “New capacity by year online” to Fleet Overview")
    _shot(page, "added")
    placed = card.locator(".pa-answer-card-status")
    expect(placed).to_contain_text("On Fleet Overview")
    # A status chip: 22 px, tonal, no outline.
    assert placed.bounding_box()["height"] == 22
    expect(placed).to_have_css("border-top-color", "rgba(0, 0, 0, 0)")
    expect(card.get_by_role("button", name="Add to Fleet Overview")).to_be_visible()
    assert "capacity_chart" in [i.instance_id for i in store._load_any(fleet.asset_id).items]
    _shot(page, "added")

    snackbar.get_by_role("button", name="Undo").click()
    wait_until(lambda: store._load_any(fleet.asset_id).items == [], page, timeout=10000)
    expect(card.locator(".pa-answer-card-status")).to_be_hidden()


def test_refine_puts_the_card_in_the_composer_and_the_follow_up_builds_on_it(page):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    calls = {"2015": FOLLOW_UP_CALLS, "": TABLE_CALLS}
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True, calls=calls)
    card = _ask(page, apps, "Turbines since 2010 by year")
    expect(card.locator(".pa-answer-card-title")).to_have_text("Turbines since 2010 by year")
    # A table answer shows its rows first.
    expect(card.locator(".pa-answer-card-data")).to_contain_text("Year online")

    card.get_by_role("button", name="Refine").click()
    composer = page.locator(".flowdash-explore")
    expect(composer.get_by_text("Turbines since 2010 by year").last).to_be_visible()
    textarea = composer.locator("textarea").first
    textarea.fill("Only since 2015")
    textarea.press("Enter")
    runner = apps[0]._agent_session.explore_runner
    wait_until(lambda: len(runner.state.runs) >= 2 and not runner.state.running, page,
               timeout=AGENT_RUN_TIMEOUT)  # fmt: skip
    follow_up = page.locator(".answer-card").last
    expect(follow_up.locator(".pa-answer-card-builds-on")).to_contain_text(
        "Builds on Turbines since 2010 by year"
    )


def test_on_a_phone_add_to_opens_a_sheet_and_the_tabs_move_into_the_menu(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    store.create_asset(user, "Fleet Overview")
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 390, "height": 844})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    card = _ask(page, apps)
    expect(card.locator(".pa-answer-card-tabs")).to_be_hidden()
    expect(card.locator(".pa-answer-card-copy")).to_be_hidden()
    card.get_by_role("button", name="More").click()
    menu = page.get_by_role("menu")
    expect(menu.get_by_role("menuitem", name="Show SQL")).to_be_visible()
    for name in ("Show chart", "Show data", "Copy data", "Download CSV"):
        expect(menu.get_by_role("menuitem", name=name)).to_be_visible()
    menu.get_by_role("menuitem", name="Show SQL").click()
    expect(card.locator(".pa-answer-card-sql")).to_be_visible()

    card.get_by_role("button", name="Add to…").click()
    sheet = page.locator(".fd-add-to-sheet")
    expect(sheet.get_by_text("New dashboard", exact=True)).to_be_visible()
    expect(sheet.get_by_text("Fleet Overview", exact=True)).to_be_visible()
    _shot(page, "phone-sheet")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_ask_docked_on_a_dashboard_adds_to_this_dashboard(page, scheme):
    store = MemoryAssetStore()
    user = resolve_identity().user
    fleet = store.create_asset(user, "Fleet Overview")
    store.create_asset(user, "Turbine health")
    apps = []
    warnings = []
    page.on("console", lambda msg: warnings.append(msg.text) if msg.type == "warning" else None)
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{fleet.asset_id}", apps,
           page_options={"dark_theme": scheme == "dark"})  # fmt: skip
    ask = ask_button(page)
    expect(ask).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    ask.click()
    expect(page.locator(".explore-dock-title")).to_have_text("Ask about Fleet Overview")
    card = _ask(page, apps)
    add = card.get_by_role("button", name="Add to this dashboard")
    expect(add).to_be_visible()
    # Hovering it shows where the tile lands.
    add.hover()
    slot = page.locator(".explore-drop-slot")
    expect(slot).to_contain_text("New capacity by year online goes here")
    _shot(page, f"docked-{scheme}")
    page.mouse.move(5, 5)
    expect(slot).to_have_count(0)
    # The editor rebuilding its workspace keeps the slot below the tiles.
    editor = apps[0]._editor
    editor.preview = not editor.preview
    editor.preview = not editor.preview
    add.hover()
    expect(slot).to_contain_text("New capacity by year online goes here")
    page.mouse.move(5, 5)
    expect(slot).to_have_count(0)
    caret = card.get_by_role("button", name="Other dashboards and reports")
    caret.click()
    menu = page.locator(".fd-add-to-menu .MuiPopover-paper")
    expect(menu).to_be_visible()
    box, button = menu.bounding_box(), caret.bounding_box()
    assert box["y"] < button["y"] and box["y"] + box["height"] <= button["y"] + button["height"]
    assert box["x"] <= button["x"] + button["width"] and button["x"] <= box["x"] + box["width"]
    assert not any("no trigger button found" in w for w in warnings)
    menu.locator(".fd-add-to-search input").press("Escape")
    expect(menu).to_be_hidden()
    expect(caret).to_be_focused()
    # Hover preview still works once SlotBridge shares the overlay row with AddToPicker.
    add.hover()
    expect(slot).to_contain_text("New capacity by year online goes here")
    page.mouse.move(5, 5)
    expect(slot).to_have_count(0)
    caret.click()
    expect(menu).to_be_visible()
    menu.get_by_text("Turbine health", exact=True).click()
    expect(page.locator(".pa-snackbar")).to_contain_text(
        "Added “New capacity by year online” to Turbine health"
    )
    page.locator(".pa-snackbar").get_by_role("button", name="Dismiss").click()
    add.click()
    wait_until(lambda: "capacity_chart" in [i["instance_id"] for i in editor._tile_items], page,
               timeout=DASHBOARD_LOAD_TIMEOUT)  # fmt: skip


def test_a_step_that_ran_sql_opens_the_cards_sql_tab(page):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    card = _ask(page, apps)
    tabs = card.locator(".pa-answer-card-tabs")
    expect(tabs.get_by_role("button", name="Chart")).to_have_attribute("aria-pressed", "true")

    page.locator(".pa-step-list-summary button").click()
    page.locator(".pa-step-link button").first.click()

    expect(tabs.get_by_role("button", name="SQL")).to_have_attribute("aria-pressed", "true")
    expect(card.locator(".pa-answer-card-sql")).to_contain_text("GROUP BY p_year")


def test_a_tall_add_to_menu_scrolls_its_list_and_keeps_the_search_in_view(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    for i in range(8):
        store.create_asset(user, f"Dashboard {i}")
    for i in range(4):
        store.create_asset(user, f"Report {i}", kind=REPORT_KIND)
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 1280, "height": 620})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    card = _ask(page, apps)

    card.get_by_role("button", name="Add to…").click()
    menu = page.locator(".fd-add-to-menu .MuiPopover-paper")
    expect(menu).to_be_visible()
    search = menu.locator(".fd-add-to-search input")
    expect(search).to_be_visible()
    box, field = menu.bounding_box(), search.bounding_box()
    # The search sits inside the visible menu, at its foot, not scrolled out of it.
    assert box["y"] <= field["y"] and field["y"] + field["height"] <= box["y"] + box["height"] + 1
    # The list scrolls on its own instead.
    scrolls = menu.evaluate(
        """el => {
          const walk = (root) => [...root.querySelectorAll('*')].some(n =>
            (n.scrollHeight > n.clientHeight + 4 && getComputedStyle(n).overflowY === 'auto')
            || (n.shadowRoot && walk(n.shadowRoot)));
          return walk(el);
        }"""
    )
    assert scrolls
    search.fill("Report 3")
    expect(menu.get_by_text("Report 3", exact=True)).to_be_visible()


def test_copy_and_download_fetch_the_rows_when_clicked(page):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    card = _ask(page, apps)

    card.get_by_role("button", name="Copy data").click()
    wait_until(
        # Windows' clipboard hands text back with CRLF line endings.
        lambda: (
            page.evaluate("navigator.clipboard.readText()")
            .replace("\r\n", "\n")
            .startswith("year_online\tnew_capacity_mw\n2010\t5214.5")
        ),
        page,
    )
    with page.expect_download() as info:
        card.get_by_role("button", name="Download CSV").click()
    download = info.value
    assert download.suggested_filename.endswith(".csv")
    text = Path(download.path()).read_text()
    assert text.startswith("year_online,new_capacity_mw\n2010,5214.5")
    assert len(text.splitlines()) == 14


def test_add_to_filters_in_the_page_and_picks_from_the_keyboard(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    dashboards = [store.create_asset(user, f"Dashboard {i}") for i in range(8)]
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    card = _ask(page, apps)

    card.get_by_role("button", name="Add to…").click()
    menu = page.locator(".fd-add-to-menu .MuiPopover-paper")
    search = menu.locator(".fd-add-to-search input")
    # The search takes the focus, so typing filters at once.
    expect(search).to_be_focused()
    expect(menu.locator(".fd-add-to-recent-dashboards [role=option]")).to_have_count(3)
    search.press_sequentially("dashboard 6")
    expect(menu.get_by_text("New dashboard", exact=True)).to_have_count(0)
    expect(menu.locator("[role=option]")).to_have_count(1)
    search.press("ArrowDown")
    expect(menu.locator("[role=option][aria-selected=true]")).to_have_text(
        re.compile("Dashboard 6")
    )
    search.press("Enter")
    expect(menu).to_be_hidden()
    expect(page.locator(".pa-snackbar")).to_contain_text("to Dashboard 6")
    placed = store._load_any(dashboards[6].asset_id).items
    assert "capacity_chart" in [i.instance_id for i in placed]

    card.get_by_role("button", name="Other dashboards and reports").click()
    expect(search).to_have_value("")
    search.press("Escape")
    expect(menu).to_be_hidden()
