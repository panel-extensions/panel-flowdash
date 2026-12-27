import pytest

pytest.importorskip("pydantic_ai")

from panel.tests.util import wait_until
from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from tests._helpers.agent import scripted
from tests._helpers.ui.shell import _serve_app
from tests.ui.util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT

expect = pytest.importorskip("playwright.sync_api").expect


def _note_agent():
    """An agent that answers every question by adding a note named memo."""
    return Agent(
        scripted(("add_node", {"component": "Test/note", "name": "memo"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


def _serve_chat(page, agent, width=1280, store=None, chat=None, **params):
    """Serve the chat *chat* (a new one named Notes by default) and return its feed and apps."""
    if store is None:
        store = MemoryAssetStore()
    if chat is None:
        chat = store.create_asset(resolve_identity().user, "Notes", kind=CHAT_KIND)
    apps = []
    page.set_viewport_size({"width": width, "height": 800})
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        apps,
        agent=agent,
        explore_agent=agent,
        chats=True,
        **params,
    )
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    return explore, apps


def _ask(page, explore, apps, question):
    """Ask *question* in the chat and wait for its run to end."""
    feed = apps[0]._editor.explore_feed
    before = len(feed.runner.state.runs) if feed.runner is not None else 0
    composer = explore.locator("textarea").first
    composer.fill(question)
    composer.press("Enter")
    wait_until(
        lambda: (
            feed.runner is not None
            and len(feed.runner.state.runs) > before
            and not feed.runner.state.running
        ),
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
