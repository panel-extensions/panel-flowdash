"""UI tests for a chat's answers going to dashboards."""

from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryAssetStore
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND
from panel_flowdash.auth import resolve_identity
from tests._helpers.ui.chat import _ask, _note_agent, _serve_chat

from .util import DASHBOARD_LOAD_TIMEOUT

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_a_chat_answer_is_added_to_a_new_dashboard_and_opened(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    store.create_asset(user, "Fleet overview")
    chat = store.create_asset(user, "Notes", kind=CHAT_KIND)
    explore, apps = _serve_chat(page, _note_agent(), store=store, chat=chat)
    _ask(page, explore, apps, "Write me a note")
    expect(explore.locator(".explore-make-dashboard")).to_be_visible()

    card = page.locator(".answer-card").last
    card.get_by_role("button", name="Add to…").click()
    menu = page.locator(".fd-add-to-menu .MuiPopover-paper")
    expect(menu.get_by_text("Fleet overview", exact=True)).to_be_visible()
    expect(menu.get_by_text("New report", exact=True)).to_be_visible()
    menu.get_by_text("New dashboard", exact=True).click()
    snackbar = page.locator(".pa-snackbar")
    expect(snackbar).to_contain_text(
        "Added “Write me a note” to Write me a note", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    (made,) = [m for m in store.all_assets(DASHBOARD_KIND) if m.title == "Write me a note"]
    assert [i.instance_id for i in made.items] == ["memo"]
    # The chat keeps its answer, and the card says where it went.
    assert [i.instance_id for i in store._load_any(chat.asset_id).items] == ["memo"]
    expect(card.locator(".pa-answer-card-status")).to_contain_text("On Write me a note")
    expect(card.get_by_role("button", name="Add to Write me a note")).to_be_visible()

    snackbar.get_by_role("button", name="Open").click()
    wait_until(lambda: urlparse(page.url).path == f"/asset/{made.asset_id}", page, timeout=10000)
    expect(page.get_by_text("note tile")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


def test_a_reloaded_chat_shows_its_answer_and_adds_it_to_a_new_dashboard(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    chat = store.create_asset(user, "Notes", kind=CHAT_KIND)
    explore, apps = _serve_chat(page, _note_agent(), store=store, chat=chat)
    _ask(page, explore, apps, "Write me a note")
    wait_until(lambda: bool(store._load_any(chat.asset_id).items), page, timeout=10000)

    page.reload()
    explore = page.locator(".flowdash-explore")
    expect(explore.get_by_text("Write me a note").first).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    card = page.locator(".answer-card").last
    expect(card.get_by_text("note tile")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    card.get_by_role("button", name="Add to…").click()
    page.locator(".fd-add-to-menu .MuiPopover-paper").get_by_text(
        "New dashboard", exact=True
    ).click()
    expect(page.locator(".pa-snackbar")).to_contain_text(
        "Added “Write me a note” to Write me a note", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    (made,) = store.all_assets(DASHBOARD_KIND)
    assert [i.instance_id for i in made.items] == ["memo"]
