"""UI tests for Home with ``home="explore"``: the Ask landing, with Browse its own rail destination."""

import asyncio
import re
import threading
import time
from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from panel_agents import ModelChoice
from pydantic_ai import Agent

from panel_flowdash import DataAction, DataChip, MemoryAssetStore, register
from panel_flowdash.agent.assistant import create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.home import chat_scope
from panel_flowdash.ui.chat_page import READING_WIDTH
from panel_flowdash.ui.tokens import GUTTER
from tests._helpers.ui.shell import _model

from .util import (
    DASHBOARD_LOAD_TIMEOUT,
    brightness,
    serve_component,
    shown_background,
    wait_for_page,
)

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


COMPONENTS = {"Test/note": note}

CHIPS = [DataChip("duckdb:turbines", "turbines", "Wind"), DataChip("csv:prices", "prices")]


def _suggest(chips):
    return [f"What is in {chip.label}?" for chip in chips] or ["What data is there?"]


def _serve(page, store, **params):
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS),
        store=store,
        notifications=False,
        home="explore",
        agent=Agent(_model(), deps_type=FlowDashDeps),
        explore_agent=create_explore_agent(_model()),
        **params,
    )
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes)


def test_asking_on_home_starts_a_chat_listed_under_chats(page, ledger):
    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    _serve(
        page,
        store,
        data_chips=lambda _identity: CHIPS,
        add_data=DataAction("Add a file", "/components"),
        suggest_questions=_suggest,
    )

    chips = page.locator(".flowdash-home-chips")
    expect(chips.get_by_text("turbines", exact=True)).to_be_visible()
    expect(page.locator("header.MuiAppBar-root").get_by_role("button", name="Ask")).to_have_count(
        0
    )
    expect(chips.get_by_text("Add a file", exact=True)).to_be_visible()
    suggestions = page.locator(".flowdash-home-suggestions")
    expect(suggestions.get_by_text("What data is there?")).to_be_visible()

    chips.get_by_text("turbines", exact=True).click()
    expect(suggestions.get_by_text("What is in turbines?")).to_be_visible()

    composer = page.locator(".flowdash-home-composer textarea").first
    composer.fill("How many turbines are there?")
    composer.press("Enter")

    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)
    (chat,) = store.list_assets(resolve_identity().user, CHAT_KIND)
    assert chat.title == "How many turbines are there?"
    assert [c.id for c in chat_scope(store._load_any(chat.asset_id))] == ["duckdb:turbines"]
    assert urlparse(page.url).path == f"/asset/{chat.asset_id}"
    explore = page.locator(".flowdash-explore")
    # The new chat loads like any dashboard once the route has changed.
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    # The chat bar is titled with the question too, so look for it in the question bubble.
    expect(
        explore.locator(".fd-question").get_by_text("How many turbines are there?")
    ).to_be_visible(timeout=10000)
    expect(explore.get_by_text("There are 12 turbines.")).to_be_visible(timeout=10000)

    page.get_by_role("navigation").get_by_role("button", name="Chats", exact=True).click()
    wait_until(lambda: urlparse(page.url).path == "/chats", page, timeout=10000)
    card = page.locator(".flowdash-chat-card")
    expect(card.locator(".bubble").get_by_text("How many turbines are there?")).to_be_attached()
    expect(card.get_by_text(re.compile(r"^turbines · just now"))).to_be_visible()


def test_home_is_ask_browse_redirects_and_dashboards_opens_its_page(page, ledger):
    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    store.create_asset(resolve_identity().user, "Board deck", kind=REPORT_KIND)
    _serve(page, store)

    expect(page.locator(".flowdash-home-composer")).to_be_visible()
    expect(page.locator(".flowdash-home-switch")).to_be_visible()
    cards = page.locator(".flowdash-dashboard-card")
    expect(cards).to_have_count(0)

    # Browse lives in Home's Ask | Browse switch; the rail has Dashboards, Chats and Reports.
    nav = page.get_by_role("navigation")
    expect(nav.get_by_role("button", name="Browse", exact=True)).to_have_count(0)
    expect(nav.get_by_role("button", name="Home", exact=True)).to_be_visible()
    assets = nav.get_by_role("group", name="Assets")
    expect(assets.get_by_role("button")).to_have_text(
        [re.compile("Dashboards$"), re.compile("Chats$"), re.compile("Reports$")]
    )

    # Legacy /browse bookmark redirects to /?view=browse.
    page.goto(urlparse(page.url)._replace(path="/browse").geturl())
    wait_for_page(page)
    wait_until(
        lambda: urlparse(page.url).path == "/" and urlparse(page.url).query == "view=browse",
        page,
        timeout=10000,
    )
    expect(cards.locator(".title").get_by_text("Fleet overview", exact=True)).to_be_visible()
    expect(cards.locator(".title").get_by_text("Board deck", exact=True)).to_be_visible()
    expect(page.locator(".flowdash-home-composer")).to_have_count(0)

    nav.get_by_role("button", name="Home", exact=True).click()
    wait_until(
        lambda: urlparse(page.url).path == "/" and urlparse(page.url).query == "",
        page,
        timeout=10000,
    )
    expect(page.locator(".flowdash-home-composer")).to_be_visible()

    # /dashboards opens the Dashboards asset page directly (only dashboards, no redirect).
    page.goto(urlparse(page.url)._replace(path="/dashboards").geturl())
    wait_for_page(page)
    wait_until(
        lambda: urlparse(page.url).path == "/dashboards" and urlparse(page.url).query == "",
        page,
        timeout=10000,
    )
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Dashboards")
    expect(cards.locator(".title").get_by_text("Fleet overview", exact=True)).to_be_visible()
    expect(cards.locator(".title").get_by_text("Board deck", exact=True)).to_have_count(0)


@pytest.mark.parametrize("width", [1440, 390])
def test_the_home_switch_shows_browse_and_a_reload_keeps_it(page, ledger, width):
    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    store.create_asset(resolve_identity().user, "Board deck", kind=REPORT_KIND)
    _serve(page, store)
    page.set_viewport_size({"width": width, "height": 844})
    switch = page.locator(".flowdash-home-switch")
    cards = page.locator(".flowdash-dashboard-card")

    switch.get_by_role("button", name="Browse").click()
    expect(cards).to_have_count(2)
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Browse")
    expect(page.locator(".flowdash-browse-kind-report")).to_be_visible()
    expect(page.locator(".flowdash-home-composer")).to_have_count(0)
    wait_until(lambda: urlparse(page.url).query == "view=browse", page, timeout=10000)
    # Home stays the rail's destination and the breadcrumb's root: the switch is no segment.
    expect(page.locator("nav.MuiBreadcrumbs-root")).not_to_contain_text("Browse")
    if width > 600:
        rail = page.get_by_role("navigation").get_by_role("button", name="Home", exact=True)
        expect(rail).to_have_attribute("aria-current", "page")

    page.reload()
    wait_for_page(page)
    expect(cards).to_have_count(2)
    expect(switch.get_by_role("button", name="Browse")).to_have_attribute("aria-pressed", "true")

    switch.get_by_role("button", name="Ask").click()
    expect(page.locator(".flowdash-home-composer")).to_be_visible()
    wait_until(lambda: urlparse(page.url).query == "", page, timeout=10000)
    page.reload()
    wait_for_page(page)
    expect(page.locator(".flowdash-home-composer")).to_be_visible()


async def _suggest_slowly(chips):
    await asyncio.sleep(0.3)
    return [f"Async about {chip.label}?" for chip in chips] or ["Async about everything?"]


def test_an_async_suggestion_hook_fills_in_on_load_and_on_chip_changes(page, ledger):
    _serve(
        page,
        MemoryAssetStore(),
        data_chips=lambda _i: CHIPS,
        suggest_questions=_suggest_slowly,
    )

    suggestions = page.locator(".flowdash-home-suggestions")
    expect(suggestions.get_by_text("Async about everything?")).to_be_visible()

    chips = page.locator(".flowdash-home-chips")
    chips.get_by_text("turbines", exact=True).click()
    expect(suggestions.get_by_text("Async about turbines?")).to_be_visible()
    expect(suggestions.get_by_text("Async about everything?")).to_have_count(0)

    # Adding prices picks both chips, which is all of the data again. The pointer
    # leaves turbines first, as its description tooltip opens over prices.
    page.mouse.move(0, 0)
    expect(page.get_by_role("tooltip")).to_have_count(0)
    chips.get_by_text("prices", exact=True).click()
    expect(suggestions.get_by_text("Async about everything?")).to_be_visible()
    expect(suggestions.get_by_text("Async about turbines?")).to_have_count(0)


def test_a_slow_sync_suggestion_hook_does_not_block_the_page(page, ledger):
    release = threading.Event()

    def suggest(chips):
        if chips:
            release.wait(10)
        return [f"Sync about {chip.label}?" for chip in chips] or ["Sync about everything?"]

    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    _serve(page, store, data_chips=lambda _i: CHIPS, suggest_questions=suggest)

    suggestions = page.locator(".flowdash-home-suggestions")
    expect(suggestions.get_by_text("Sync about everything?")).to_be_visible()
    page.locator(".flowdash-home-chips").get_by_text("turbines", exact=True).click()
    expect(suggestions).to_have_css("opacity", "0.6")

    # The hook is still blocked, yet the page answers the rail.
    nav = page.get_by_role("navigation")
    nav.get_by_role("button", name="Reports", exact=True).click()
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Reports")
    nav.get_by_role("button", name="Home", exact=True).click()
    release.set()
    expect(suggestions.get_by_text("Sync about turbines?")).to_be_visible()
    expect(suggestions).to_have_css("opacity", "1")


def _suggest_with_columns(_chips):
    return [
        {"text": "Which manufacturers built the most turbines?", "columns": ["t_manu"]},
        {"text": "How has capacity changed by year?", "columns": ["p_year", "t_cap"]},
    ]


def _landing(page, store, **params):
    _serve(
        page,
        store,
        data_chips=lambda _i: [
            DataChip("turbines", "turbines", detail="2 tables"),
            DataChip("windfarm", "windfarm", detail="1 table"),
        ],
        suggest_questions=_suggest_with_columns,
        data_overview=lambda _i: "turbines: 72,357 rows",
        agent_models=[ModelChoice("test", model=_model()), "openai:b"],
        **params,
    )


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_landing_holds_the_chips_and_picker_in_the_composer(page, ledger, scheme):
    page.emulate_media(color_scheme=scheme)
    store = MemoryAssetStore()
    store.create_asset(
        resolve_identity().user, "Which states have the most turbines?", kind=CHAT_KIND
    )
    _landing(page, store)

    expect(page.get_by_text("What do you want to know?")).to_be_visible()
    composer = page.locator(".flowdash-home-composer")
    expect(composer.get_by_text("turbines · 2 tables")).to_be_visible()
    expect(composer.get_by_text("windfarm · 1 table")).to_be_visible()
    expect(composer.get_by_role("button", name=re.compile("^Model:"))).to_be_visible()
    # The page's reading column, with a gutter either side.
    ask = page.locator(".flowdash-home-ask").bounding_box()
    assert abs(ask["width"] - (READING_WIDTH + 2 * GUTTER["wide"])) <= 1

    suggestions = page.locator(".flowdash-home-suggestions")
    card = suggestions.get_by_role("button", name=re.compile("most turbines"))
    expect(card).to_be_visible()
    expect(card.get_by_text("t_manu")).to_be_visible()
    expect(suggestions.get_by_text("p_year · t_cap")).to_be_visible()

    expect(page.locator(".flowdash-home-recent").get_by_text("Which states have")).to_be_visible()
    expect(
        page.locator(".flowdash-home-data").get_by_text("turbines: 72,357 rows")
    ).to_be_visible()

    # The composer, the suggestions and Your data are cards, lighter than the page in
    # dark mode. Their backgrounds ease in after the scheme is applied on load.
    page_bg = shown_background(page.locator("body"))
    raised = [
        composer.locator(".MuiOutlinedInput-root").first,
        card,
        page.locator(".flowdash-home-data .MuiPaper-root").first,
    ]
    first = raised[0]
    wait_until(lambda: all(shown_background(s) == shown_background(first) for s in raised), page)
    lift = brightness(shown_background(first)) - brightness(page_bg)
    assert lift > 5 if scheme == "dark" else lift == 0

    card.click()
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)
    # The question starts a run; let it answer so the server does not stop under it.
    expect(page.locator(".flowdash-explore").get_by_text("There are 12 turbines.")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )


def test_on_a_phone_the_composer_wraps_and_your_data_is_left_out(page, ledger):
    _landing(page, MemoryAssetStore())
    expect(
        page.locator(".flowdash-home-data").get_by_text("turbines: 72,357 rows")
    ).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})

    composer = page.locator(".flowdash-home-composer")
    chip = composer.get_by_text("windfarm · 1 table")
    picker = composer.get_by_role("button", name=re.compile("^Model:"))
    expect(chip).to_be_visible()
    expect(page.locator(".flowdash-home-data").get_by_text("turbines: 72,357 rows")).to_be_hidden()
    wait_until(
        lambda: (
            picker.bounding_box()["y"] > chip.bounding_box()["y"] + chip.bounding_box()["height"]
        ),
        page,
    )
    box = composer.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390


LUAD = [
    DataChip(f"luad:{name}", name, "luad", detail=f"{i * 60} rows", description=f"About {name}")
    for i, name in enumerate(
        "cells cluster_markers clusters genes samples patients pathways mutations "
        "expression spatial qc_metrics".split(),
        start=1,
    )
]
ATLAS = [DataChip(f"atlas:{name}", name, "atlas", detail="660 rows") for name in "abc"]


def _sources(page, store=None, **params):
    _serve(
        page,
        store or MemoryAssetStore(),
        data_chips=lambda _i: [*LUAD, *ATLAS, DataChip("csv:prices", "prices", detail="12 rows")],
        add_data=DataAction("Add data", "/components"),
        **params,
    )


def _centre(locator) -> float:
    box = locator.bounding_box()
    return box["y"] + box["height"] / 2


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_source_chip_picks_some_of_its_tables(page, ledger, scheme):
    page.emulate_media(color_scheme=scheme)
    store = MemoryAssetStore()
    _sources(page, store)
    page.set_viewport_size({"width": 1440, "height": 900})

    composer = page.locator(".flowdash-home-composer")
    luad = composer.locator(".flowdash-home-source").filter(has_text="luad")
    expect(luad).to_have_text(re.compile("luad · 11 tables"))
    expect(composer.locator(".flowdash-home-source").filter(has_text="atlas")).to_have_text(
        re.compile("atlas · 3 tables")
    )
    expect(composer.get_by_text("prices · 12 rows")).to_be_visible()
    expect(composer.locator(".flowdash-home-chip-group")).to_have_count(0)

    luad.click()
    tables = page.locator(".flowdash-home-source-tables")
    expect(tables.get_by_text("cluster_markers", exact=True)).to_be_visible()
    expect(page.locator(".flowdash-home-source-search input")).to_be_visible()
    tables.get_by_text("All tables").click()
    for name in ("cells", "genes", "samples"):
        tables.get_by_text(name, exact=True).click()
    expect(luad).to_have_text(re.compile("luad · 3 of 11 tables"))
    page.locator(".flowdash-home-source-search input").fill("clu")
    expect(tables.get_by_text("cells", exact=True)).to_have_count(0)
    expect(tables.get_by_text("clusters", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(tables).to_be_hidden()

    composer.locator("textarea").first.fill("Which genes mark the clusters?")
    composer.locator("textarea").first.press("Enter")
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)
    (chat,) = store.list_assets(resolve_identity().user, CHAT_KIND)
    assert [c.id for c in chat_scope(store._load_any(chat.asset_id))] == [
        "luad:cells",
        "luad:genes",
        "luad:samples",
        "atlas:a",
        "atlas:b",
        "atlas:c",
        "csv:prices",
    ]
    explore = page.locator(".flowdash-explore")
    expect(explore.get_by_text("There are 12 turbines.")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )


def test_picking_a_table_keeps_the_source_menu_and_its_items_in_place(page, ledger):
    _sources(page)
    page.set_viewport_size({"width": 1440, "height": 900})
    luad = page.locator(".flowdash-home-composer .flowdash-home-source").filter(has_text="luad")
    luad.click()
    tables = page.locator(".flowdash-home-source-tables")
    expect(tables.get_by_text("cells", exact=True)).to_be_visible()
    boxes = []

    def opened():
        boxes.append(tables.bounding_box())
        return len(boxes) > 1 and boxes[-1] == boxes[-2]

    wait_until(opened, page)
    # Remember the menu's nodes, then sample the menu every frame while a table is picked.
    tables.evaluate(
        """menu => {
            const frames = [];
            window.flkMenu = {menu, items: [...menu.querySelectorAll('li')], frames};
            const sample = () => {
                const {x, y, width, height} = menu.getBoundingClientRect();
                frames.push({connected: menu.isConnected, x, y, width, height});
                if (frames.length < 30) requestAnimationFrame(sample);
            };
            requestAnimationFrame(sample);
        }"""
    )
    tables.get_by_text("cells", exact=True).click()
    expect(luad).to_have_text(re.compile("luad · 10 of 11 tables"))
    wait_until(lambda: page.evaluate("window.flkMenu.frames.length") >= 30, page, timeout=15000)

    same_menu, same_items, frames = tables.evaluate(
        """menu => {
            const {items, frames} = window.flkMenu;
            const now = [...menu.querySelectorAll('li')];
            return [
                menu === window.flkMenu.menu,
                now.length === items.length && now.every((li, i) => li === items[i]),
                frames,
            ];
        }"""
    )
    assert same_menu and same_items
    assert frames[0]["connected"] and frames[0]["width"] > 0
    assert all(frame == frames[0] for frame in frames)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_send_button_sits_on_the_footer_row(page, ledger, scheme):
    page.emulate_media(color_scheme=scheme)
    _sources(page, agent_models=["test", "openai:b"])
    page.set_viewport_size({"width": 1440, "height": 900})

    composer = page.locator(".flowdash-home-composer")
    chip = composer.locator(".flowdash-home-source").first
    picker = composer.get_by_role("button", name=re.compile("^Model:"))
    send = composer.get_by_role("button", name="Send message")
    expect(chip).to_be_visible()
    expect(picker).to_be_visible()
    wait_until(lambda: abs(_centre(send) - _centre(picker)) <= 1.5, page)
    assert abs(_centre(send) - _centre(chip)) <= 4
    assert picker.bounding_box()["x"] < send.bounding_box()["x"]
    edge = composer.bounding_box()
    assert (
        edge["y"] + edge["height"] - (send.bounding_box()["y"] + send.bounding_box()["height"])
        < 16
    )


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_composer_footer_is_scope_chips_and_the_model_pill(page, ledger, scheme):
    page.emulate_media(color_scheme=scheme)
    _sources(page, agent_models=["test", "openai:b"])
    page.set_viewport_size({"width": 1440, "height": 900})

    composer = page.locator(".flowdash-home-composer")
    source = composer.locator(".flowdash-home-source .MuiChip-root").first
    table = composer.locator(".flowdash-home-chip .MuiChip-root").first
    add = composer.locator(".flowdash-home-add-data .MuiChip-root").first
    picker = composer.get_by_role("button", name=re.compile("^Model:"))
    expect(picker).to_be_visible()

    def look(locator):
        return locator.evaluate(
            "el => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();"
            " return [r.height, s.backgroundColor, parseFloat(s.borderTopLeftRadius)] }"
        )

    # The data chips and the model pill share one tonal neutral background.
    wait_until(lambda: len({look(chip)[1] for chip in (source, table, picker)}) == 1, page)
    for height, _, radius in [look(chip) for chip in (source, table, picker, add)]:
        assert abs(height - 28) <= 1
        assert radius >= 14
    assert look(add)[1] in ("rgba(0, 0, 0, 0)", "transparent")


def test_on_a_phone_the_source_chips_wrap_above_the_send_button(page, ledger):
    _sources(page, agent_models=["test", "openai:b"])
    page.set_viewport_size({"width": 390, "height": 844})

    composer = page.locator(".flowdash-home-composer")
    chip = composer.locator(".flowdash-home-source").first
    picker = composer.get_by_role("button", name=re.compile("^Model:"))
    send = composer.get_by_role("button", name="Send message")
    expect(chip).to_be_visible()
    wait_until(lambda: abs(_centre(send) - _centre(picker)) <= 2, page)
    assert _centre(send) > _centre(chip)
    box = composer.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    chip.click()
    popover = page.locator(".flowdash-home-source-tables")
    expect(popover).to_be_visible()
    pbox = popover.bounding_box()
    assert pbox["x"] >= 0 and pbox["x"] + pbox["width"] <= 390


def _no_model(page, store):
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS),
        store=store,
        notifications=False,
        home="explore",
        explore_agent=False,
        data_chips=lambda _identity: CHIPS,
        suggest_questions=_suggest,
    )
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes)


def test_without_a_model_earlier_chats_stay_readable_under_chats(page, ledger):
    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    store.create_asset(
        resolve_identity().user, "Which manufacturers built the most?", kind=CHAT_KIND
    )
    _no_model(page, store)

    cards = page.locator(".flowdash-dashboard-card")
    expect(cards.get_by_text("Fleet overview", exact=True)).to_be_visible()
    expect(page.locator(".flowdash-home-composer")).to_have_count(0)
    expect(page.locator(".flowdash-home-setup")).to_have_count(0)
    page.get_by_role("navigation").get_by_role("button", name="Chats", exact=True).click()
    wait_until(lambda: urlparse(page.url).path == "/chats", page, timeout=10000)
    page.locator(".flowdash-chat-card .title").get_by_text(
        "Which manufacturers built the most?"
    ).click()
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)


_HIT_BY_A_CLICK = """(el) => {
    const r = el.getBoundingClientRect();
    const [x, y] = [r.x + r.width / 2, r.y + r.height / 2];
    let root = document, hit = null;
    while (root) {
        const next = root.elementFromPoint(x, y);
        if (!next || next === hit) break;
        hit = next;
        root = next.shadowRoot;
    }
    return el.contains(hit);
}"""


def test_the_page_being_left_takes_no_clicks_until_the_next_one_shows(page, ledger, monkeypatch):
    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    store.create_asset(
        resolve_identity().user, "Which manufacturers built the most?", kind=CHAT_KIND
    )
    chats_page = FlowDashApp._chats_page

    def slow_chats_page(self, *args, **kwargs):
        # A click on Browse's chat card while the server builds /chats
        # would reach it after the card was replaced, and be lost.
        time.sleep(1.5)
        return chats_page(self, *args, **kwargs)

    monkeypatch.setattr(FlowDashApp, "_chats_page", slow_chats_page)
    _no_model(page, store)

    browse_card = page.locator(".flowdash-dashboard-card").get_by_text(
        "Fleet overview", exact=True
    )
    expect(browse_card).to_be_visible()
    page.get_by_role("navigation").get_by_role("button", name="Chats", exact=True).click()
    wait_until(lambda: urlparse(page.url).path == "/chats", page, timeout=10000)
    assert browse_card.count() == 1
    assert not browse_card.evaluate(_HIT_BY_A_CLICK)

    page.locator(".flowdash-chat-card .title").get_by_text(
        "Which manufacturers built the most?"
    ).click()
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)
    expect(browse_card).to_have_count(0)


def test_without_a_model_or_chats_home_is_browse_and_chats_leave_the_rail(page, ledger):
    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    _no_model(page, store)

    expect(page.locator(".flowdash-dashboard-card").get_by_text("Fleet overview")).to_be_visible()
    expect(page.locator(".flowdash-home-composer")).to_have_count(0)
    nav = page.get_by_role("navigation")
    expect(nav.get_by_role("button", name="Home", exact=True)).to_be_visible()
    expect(nav.get_by_role("button", name="Chats", exact=True)).to_have_count(0)


def test_without_a_model_an_admin_is_offered_to_set_one_up(page, ledger, monkeypatch):
    monkeypatch.setattr("panel_flowdash.app.is_admin", lambda *args: True)
    monkeypatch.setattr(FlowDashApp, "_project_is_new", lambda self: False)
    _no_model(page, MemoryAssetStore())

    setup = page.locator(".flowdash-home-setup")
    expect(setup.get_by_text("Set up a model to start asking")).to_be_visible()
    expect(page.locator(".flowdash-home-composer")).to_have_count(0)
    setup.get_by_role("button", name="Set up a model").click()
    wait_until(lambda: urlparse(page.url).path == "/admin/ai", page, timeout=10000)
