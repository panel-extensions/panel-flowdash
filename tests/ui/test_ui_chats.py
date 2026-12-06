"""UI tests for chats: the Chats rail destination opens Browse with only chats."""

from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


COMPONENTS = {"Test/note": note}


def _store():
    store = MemoryAssetStore()
    user = resolve_identity().user
    dash = store.create_asset(user, "Fleet overview")
    dash.items = [AssetItem(instance_id="n1", component_id="Test/note", x=0, y=0)]
    store.save_asset(dash)
    chat = store.create_asset(user, "Turbine growth", kind=CHAT_KIND)
    return store, chat


def test_a_chat_shows_under_chats_and_on_browse(page):
    store, chat = _store()
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS),
        store=store,
        notifications=False,
        chats=True,
    )
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes, suffix="/dashboards")

    cards = page.locator(".flowdash-dashboard-card")
    expect(cards.get_by_text("Fleet overview", exact=True)).to_be_visible()
    expect(cards.locator(".title").get_by_text("Turbine growth", exact=True)).to_be_visible()
    page.get_by_role("button", name="Dashboards 1").click()
    expect(cards.locator(".title").get_by_text("Turbine growth", exact=True)).to_have_count(0)

    nav = page.get_by_role("navigation")
    nav.get_by_role("button", name="Chats", exact=True).click()
    # A plain click goes to the Chats page, Browse with only chats, not a menu.
    wait_until(lambda: urlparse(page.url).path == "/chats", page, timeout=10000)
    expect(page.get_by_role("menuitem")).to_have_count(0)
    chat_card = page.locator(".flowdash-chat-card")
    expect(chat_card.locator(".title").get_by_text("Turbine growth", exact=True)).to_be_visible()
    expect(chat_card.get_by_text("Just now")).to_be_visible()
    expect(cards.get_by_text("Fleet overview", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Dashboards 1")).to_have_count(0)

    chat_card.locator(".title").get_by_text("Turbine growth", exact=True).click()
    wait_until(lambda: urlparse(page.url).path == f"/asset/{chat.asset_id}", page, timeout=10000)
    expect(page.locator(".flowdash-explore")).to_be_visible()
