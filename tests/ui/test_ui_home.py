"""UI tests for Home with ``home="explore"``: the Ask | Browse switch and the Ask landing."""

import asyncio
import re
import threading
from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import DataAction, DataChip, MemoryDashboardStore, register
from panel_flowdash.agent.assistant import create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps
from panel_flowdash.ai import UsageLedger
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.dashboard_store import CHAT_KIND
from panel_flowdash.home import chat_scope

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


COMPONENTS = {"Test/note": note}

CHIPS = [DataChip("duckdb:turbines", "turbines", "Wind"), DataChip("csv:prices", "prices")]


def _model():
    async def stream(messages, info):
        yield "There are 12 turbines."

    return FunctionModel(stream_function=stream, model_name="answering")


def _suggest(chips):
    return [f"What is in {chip.label}?" for chip in chips] or ["What data is there?"]


@pytest.fixture
def ledger(monkeypatch):
    ledger = UsageLedger()
    monkeypatch.setattr(FlowDashApp, "_usage_ledger", lambda self: ledger)
    return ledger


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
    store = MemoryDashboardStore()
    store.create_dashboard(resolve_identity().user, "Fleet overview")
    _serve(
        page,
        store,
        data_chips=lambda _identity: CHIPS,
        add_data=DataAction("Add a file", "/components"),
        suggest_questions=_suggest,
    )

    switch = page.locator(".flowdash-home-switch")
    expect(switch.get_by_role("button", name="Ask")).to_be_visible()
    expect(switch.get_by_role("button", name="Browse")).to_be_visible()
    chips = page.locator(".flowdash-home-chips")
    expect(chips.get_by_text("Wind", exact=True)).to_be_visible()
    expect(chips.get_by_text("turbines", exact=True)).to_be_visible()
    expect(chips.get_by_text("Add a file", exact=True)).to_be_visible()
    suggestions = page.locator(".flowdash-home-suggestions")
    expect(suggestions.get_by_text("What data is there?")).to_be_visible()

    chips.get_by_text("turbines", exact=True).click()
    expect(suggestions.get_by_text("What is in turbines?")).to_be_visible()

    composer = page.locator(".flowdash-home-composer textarea").first
    composer.fill("How many turbines are there?")
    composer.press("Enter")

    wait_until(lambda: urlparse(page.url).path.startswith("/dash/"), page, timeout=10000)
    (chat,) = store.list_dashboards(resolve_identity().user, CHAT_KIND)
    assert chat.title == "How many turbines are there?"
    assert [c.id for c in chat_scope(store._load_any(chat.dashboard_id))] == ["duckdb:turbines"]
    assert urlparse(page.url).path == f"/dash/{chat.dashboard_id}"
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible()
    expect(explore.get_by_text("How many turbines are there?")).to_be_visible(timeout=10000)
    expect(explore.get_by_text("There are 12 turbines.")).to_be_visible(timeout=10000)

    page.get_by_role("navigation").get_by_role("button", name="Chats", exact=True).click()
    expect(page.get_by_role("menuitem", name=re.compile("How many turbines"))).to_be_visible()


def test_browse_is_remembered_and_served_at_both_routes(page, ledger):
    store = MemoryDashboardStore()
    store.create_dashboard(resolve_identity().user, "Fleet overview")
    _serve(page, store)

    expect(page.locator(".flowdash-home-composer")).to_be_visible()
    expect(page.locator(".flowdash-home-chips")).to_be_hidden()
    expect(page.locator(".flowdash-home-suggestions")).to_be_hidden()
    cards = page.locator(".flowdash-dashboard-card")
    expect(cards).to_have_count(0)

    page.locator(".flowdash-home-switch").get_by_role("button", name="Browse").click()
    expect(cards.get_by_text("Fleet overview", exact=True)).to_be_visible()
    wait_until(lambda: ledger.preference(resolve_identity().user, "home") == "browse", page)

    page.reload()
    expect(cards.get_by_text("Fleet overview", exact=True)).to_be_visible()
    expect(page.locator(".flowdash-home-composer")).to_have_count(0)

    for route in ("/browse", "/dashboards"):
        page.goto(urlparse(page.url)._replace(path=route).geturl())
        expect(cards.get_by_text("Fleet overview", exact=True)).to_be_visible()
        expect(page.locator(".flowdash-home-switch")).to_have_count(0)


async def _suggest_slowly(chips):
    await asyncio.sleep(0.3)
    return [f"Async about {chip.label}?" for chip in chips] or ["Async about everything?"]


def test_an_async_suggestion_hook_fills_in_on_load_and_on_chip_changes(page, ledger):
    _serve(
        page,
        MemoryDashboardStore(),
        data_chips=lambda _i: CHIPS,
        suggest_questions=_suggest_slowly,
    )

    suggestions = page.locator(".flowdash-home-suggestions")
    expect(suggestions.get_by_text("Async about everything?")).to_be_visible()

    chips = page.locator(".flowdash-home-chips")
    chips.get_by_text("turbines", exact=True).click()
    expect(suggestions.get_by_text("Async about turbines?")).to_be_visible()
    expect(suggestions.get_by_text("Async about everything?")).to_have_count(0)

    chips.get_by_text("prices", exact=True).click()
    expect(suggestions.get_by_text("Async about prices?")).to_be_visible()
    expect(suggestions.get_by_text("Async about turbines?")).to_be_visible()


def test_a_slow_sync_suggestion_hook_does_not_block_the_page(page, ledger):
    release = threading.Event()

    def suggest(chips):
        if chips:
            release.wait(10)
        return [f"Sync about {chip.label}?" for chip in chips] or ["Sync about everything?"]

    store = MemoryDashboardStore()
    store.create_dashboard(resolve_identity().user, "Fleet overview")
    _serve(page, store, data_chips=lambda _i: CHIPS, suggest_questions=suggest)

    suggestions = page.locator(".flowdash-home-suggestions")
    expect(suggestions.get_by_text("Sync about everything?")).to_be_visible()
    page.locator(".flowdash-home-chips").get_by_text("turbines", exact=True).click()
    expect(suggestions).to_have_css("opacity", "0.6")

    # The hook is still blocked, yet the page answers the switch.
    switch = page.locator(".flowdash-home-switch")
    switch.get_by_role("button", name="Browse").click()
    expect(page.locator(".flowdash-dashboard-card").get_by_text("Fleet overview")).to_be_visible()
    switch.get_by_role("button", name="Ask").click()
    release.set()
    expect(suggestions.get_by_text("Sync about turbines?")).to_be_visible()
    expect(suggestions).to_have_css("opacity", "1")
