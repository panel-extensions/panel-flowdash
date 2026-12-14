"""UI tests for the loading state a navigation shows from the click on, while the server builds the next page."""

import time
from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

from panel_flowdash import DataChip, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.navigation_progress import NavigationProgress

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

HOLD = 2


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


# Records, in the browser, how long after the next click the page being left
# was hidden with the progress bar showing in its place.
_TIME_THE_NEXT_CLICK = """() => {
    const find = (selector, root = document) => {
        const hit = root.querySelector(selector);
        if (hit) return hit;
        for (const el of root.querySelectorAll("*")) {
            const inner = el.shadowRoot && find(selector, el.shadowRoot);
            if (inner) return inner;
        }
        return null;
    };
    const content = find(".main-content");
    window.__navigation = {};
    document.addEventListener("click", () => {
        const start = performance.now();
        const tick = () => {
            const bar = find(".fd-nav-progress.active .fd-nav-bar");
            if (getComputedStyle(content).visibility === "hidden" && bar && bar.offsetHeight > 0) {
                window.__navigation.hidden = performance.now() - start;
                return;
            }
            if (performance.now() - start < 1000) requestAnimationFrame(tick);
        };
        tick();
        requestAnimationFrame(tick);
    }, {capture: true, once: true});
}"""


@pytest.fixture
def store():
    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    store.create_asset(
        resolve_identity().user, "Which manufacturers built the most?", kind=CHAT_KIND
    )
    return store


def _hold_chats(monkeypatch, seconds):
    """Hold the server for *seconds* while it builds /chats."""
    chats_page = FlowDashApp._chats_page

    def slow_chats_page(self, *args, **kwargs):
        time.sleep(seconds)
        return chats_page(self, *args, **kwargs)

    monkeypatch.setattr(FlowDashApp, "_chats_page", slow_chats_page)


@pytest.fixture
def slow_chats(monkeypatch):
    _hold_chats(monkeypatch, HOLD)


def _serve(page, store):
    routes = FlowDashApp.build_routes(
        registry=normalize_components({"Test/note": note}),
        store=store,
        notifications=False,
        home="explore",
        explore_agent=False,
        data_chips=lambda _identity: [DataChip("duckdb:turbines", "turbines", "Wind")],
        suggest_questions=lambda chips: ["What data is there?"],
    )
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes)
    page.locator(".fd-nav-progress").wait_for(state="attached")


def _browse_card(page):
    return page.locator(".flowdash-dashboard-card").get_by_text("Fleet overview", exact=True)


def _chats_rail_item(page):
    return page.locator(".pmui-rail-item").get_by_text("Chats", exact=True)


def test_the_page_being_left_hides_at_once_and_the_next_one_shows_loading(page, store, slow_chats):
    _serve(page, store)
    expect(_browse_card(page)).to_be_visible()
    progress = page.locator(".fd-nav-progress")
    expect(progress).to_be_hidden()

    page.evaluate(_TIME_THE_NEXT_CLICK)
    _chats_rail_item(page).click()
    wait_until(lambda: page.evaluate("window.__navigation.hidden") is not None, page, timeout=2000)
    assert page.evaluate("window.__navigation.hidden") < 100
    expect(_browse_card(page)).to_be_hidden()
    expect(page.locator(".fd-nav-bar")).to_be_visible()
    # The rail stays in reach while the next page loads.
    expect(_chats_rail_item(page)).to_be_visible()

    # After a moment, while the server still builds the page, a spinner says it is loading.
    expect(progress.get_by_text("Loading…")).to_be_visible(timeout=HOLD * 1000)

    chat_card = page.locator(".flowdash-chat-card .title").get_by_text(
        "Which manufacturers built the most?"
    )
    expect(chat_card).to_be_visible(timeout=10000)
    expect(progress).to_be_hidden()
    assert urlparse(page.url).path == "/chats"


# Records how long after the next popstate the loading state started.
_TIME_THE_NEXT_POPSTATE = """() => {
    const find = (selector, root = document) => {
        const hit = root.querySelector(selector);
        if (hit) return hit;
        for (const el of root.querySelectorAll("*")) {
            const inner = el.shadowRoot && find(selector, el.shadowRoot);
            if (inner) return inner;
        }
        return null;
    };
    const progress = find(".fd-nav-progress");
    window.__navigation = {};
    window.addEventListener("popstate", () => {
        const start = performance.now();
        new MutationObserver((_records, observer) => {
            if (progress.classList.contains("active")) {
                window.__navigation.started = performance.now() - start;
                observer.disconnect();
            }
        }).observe(progress, {attributes: true, attributeFilter: ["class"]});
    }, {once: true});
}"""


def test_back_starts_the_loading_state_without_waiting_for_the_server(page, store):
    _serve(page, store)
    _chats_rail_item(page).click()
    chat_card = page.locator(".flowdash-chat-card .title").get_by_text(
        "Which manufacturers built the most?"
    )
    expect(chat_card).to_be_visible(timeout=10000)
    chat_card.click()
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=10000)

    page.evaluate(_TIME_THE_NEXT_POPSTATE)
    page.go_back()
    wait_until(
        lambda: page.evaluate("window.__navigation.started") is not None, page, timeout=2000
    )
    assert page.evaluate("window.__navigation.started") < 100
    # The server ends it once it handled the URL change.
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=10000)


def test_a_stalled_navigation_says_so_and_retries(page, store, monkeypatch):
    _hold_chats(monkeypatch, 2 * HOLD)
    monkeypatch.setattr(NavigationProgress.param.slow_after, "default", 1000)
    _serve(page, store)
    _chats_rail_item(page).click()

    slow = page.get_by_text("Still loading. The server is slow to respond.")
    expect(slow).to_be_visible(timeout=2 * HOLD * 1000)
    page.locator(".fd-nav-progress").get_by_role("button", name="Retry").click()
    expect(slow).to_be_hidden()

    chat_card = page.locator(".flowdash-chat-card .title").get_by_text(
        "Which manufacturers built the most?"
    )
    expect(chat_card).to_be_visible(timeout=6 * HOLD * 1000)
    expect(page.locator(".fd-nav-progress")).to_be_hidden()
    assert urlparse(page.url).path == "/chats"
