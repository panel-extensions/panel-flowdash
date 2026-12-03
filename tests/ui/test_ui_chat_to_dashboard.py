"""UI tests for a chat's answers going to dashboards."""

from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND
from panel_flowdash.auth import resolve_identity

from ..test_agent_tools import scripted
from .test_ui_shell import _serve_app
from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_a_chat_answer_is_added_to_a_new_dashboard_and_opened(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    store.create_asset(user, "Fleet overview")
    chat = store.create_asset(user, "Notes", kind=CHAT_KIND)
    agent = Agent(
        scripted(("add_node", {"component": "Test/note", "name": "memo"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    page.set_viewport_size({"width": 1280, "height": 800})
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        apps,
        agent=agent,
        explore_agent=agent,
        chats=True,
    )

    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer = explore.locator("textarea").first
    composer.fill("Write me a note")
    composer.press("Enter")
    feed = apps[0]._editor.explore_feed
    wait_until(
        lambda: (
            feed.runner is not None
            and bool(feed.runner.state.runs)
            and not feed.runner.state.running
        ),
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
    expect(explore.locator(".explore-make-dashboard")).to_be_visible()

    card = page.locator(".artifact-cell", has_text="memo")
    card.get_by_role("button", name="Add to…").click()
    dialog = page.locator(".fd-add-target-dialog")
    picker = dialog.get_by_role("combobox")
    expect(picker).to_have_text("New dashboard")
    picker.click()
    expect(page.get_by_role("option", name="Fleet overview")).to_be_visible()
    expect(page.get_by_role("option", name="New report")).to_be_visible()
    page.get_by_role("option", name="New dashboard").click()
    title = dialog.get_by_label("Title")
    expect(title).to_have_value("Write me a note")
    title.fill("Memo board")
    dialog.get_by_role("button", name="Add").click()
    expect(dialog.get_by_text("Added memo to Memo board.")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    (made,) = [m for m in store.all_assets(DASHBOARD_KIND) if m.title == "Memo board"]
    assert [i.instance_id for i in made.items] == ["memo"]
    # The chat keeps its answer, and the card offers to open where it went.
    assert [i.instance_id for i in store._load_any(chat.asset_id).items] == ["memo"]
    expect(card.get_by_role("button", name="Open dashboard")).to_be_visible()

    dialog.get_by_role("button", name="Open dashboard").click()
    wait_until(lambda: urlparse(page.url).path == f"/asset/{made.asset_id}", page, timeout=10000)
    expect(page.get_by_text("note tile")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


def test_a_reloaded_chat_shows_its_answer_and_adds_it_to_a_new_dashboard(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    chat = store.create_asset(user, "Notes", kind=CHAT_KIND)
    agent = Agent(
        scripted(("add_node", {"component": "Test/note", "name": "memo"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    page.set_viewport_size({"width": 1280, "height": 800})
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        apps,
        agent=agent,
        explore_agent=agent,
        chats=True,
    )
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer = explore.locator("textarea").first
    composer.fill("Write me a note")
    composer.press("Enter")
    feed = apps[0]._editor.explore_feed
    wait_until(
        lambda: (
            feed.runner is not None
            and bool(feed.runner.state.runs)
            and not feed.runner.state.running
        ),
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
    wait_until(lambda: bool(store._load_any(chat.asset_id).items), page, timeout=10000)

    page.reload()
    explore = page.locator(".flowdash-explore")
    expect(explore.get_by_text("Write me a note")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    card = page.locator(".artifact-cell", has_text="memo")
    expect(card.get_by_text("note tile")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    card.get_by_role("button", name="Add to…").click()
    dialog = page.locator(".fd-add-target-dialog")
    expect(dialog.get_by_label("Title")).to_have_value("Write me a note")
    dialog.get_by_role("button", name="Add").click()
    expect(dialog.get_by_text("Added memo to Write me a note.")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    (made,) = store.all_assets(DASHBOARD_KIND)
    assert [i.instance_id for i in made.items] == ["memo"]
