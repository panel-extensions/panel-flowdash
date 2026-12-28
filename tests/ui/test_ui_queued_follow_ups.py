"""A follow-up typed while an answer runs waits above the composer, in Explore and in the drawer."""

import asyncio
import re
import threading

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import create_agent
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT, open_assistant

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _gated():
    """A model whose first answer waits for the returned gate; the questions it was asked, in order."""
    gate, asked = threading.Event(), []

    async def stream(messages, info):
        question = messages[-1].parts[-1].content
        asked.append(question)
        if len(asked) == 1:
            await asyncio.to_thread(gate.wait, AGENT_RUN_TIMEOUT / 1000)
        yield f"Answered: {question}"

    return FunctionModel(stream_function=stream, model_name="scripted"), gate, asked


def _queue_edit_and_send(page, scope, composer, runner, gate, asked):
    composer.fill("How many turbines?")
    composer.press("Enter")
    wait_until(lambda: runner.state.running, page, timeout=AGENT_RUN_TIMEOUT)
    composer.fill("And by year?")
    composer.press("Enter")
    stack = scope.locator(".pa-ns").filter(visible=True)
    expect(stack.get_by_text("Next: And by year?")).to_be_visible()
    composer.fill("Then a chart")
    composer.press("Enter")
    expect(stack.get_by_text("Next: Then a chart")).to_be_visible()
    # Removed, a row is never sent.
    stack.get_by_role("button", name="Dismiss: Next: Then a chart").click()
    expect(stack.get_by_text("Next: Then a chart")).to_have_count(0)
    # Edit puts the row's text back in the composer; sending it changes the row in place.
    stack.get_by_role("button", name="Edit").click()
    expect(composer).to_have_value("And by year?")
    composer.fill("And by month?")
    composer.press("Enter")
    expect(stack.get_by_text(re.compile("And by month\\?"))).to_be_visible()
    assert asked == ["How many turbines?"]
    gate.set()
    wait_until(
        lambda: asked == ["How many turbines?", "And by month?"] and not runner.state.running,
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
    expect(scope.get_by_text("Answered: And by month?")).to_be_visible()
    expect(stack.get_by_text(re.compile("And by"))).to_have_count(0)
    assert asked == ["How many turbines?", "And by month?"]


def test_a_follow_up_waits_above_the_explore_composer_and_is_sent_once(page):
    model, gate, asked = _gated()
    agent = Agent(model, name="Explore")
    store = MemoryAssetStore()
    chat = store.create_asset(resolve_identity().user, "Wind ops", kind=CHAT_KIND)
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    try:
        _serve_app(
            page,
            store,
            f"/asset/{chat.asset_id}",
            apps,
            agent=agent,
            explore_agent=agent,
            chats=True,
            agent_palette=False,
        )
        explore = page.locator(".flowdash-explore")
        expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
        composer = explore.locator("textarea").first
        runner = apps[0]._editor.explore_feed.runner
        _queue_edit_and_send(page, explore, composer, runner, gate, asked)
    finally:
        gate.set()


def test_a_follow_up_waits_above_the_drawer_composer_and_is_sent_once(page):
    model, gate, asked = _gated()
    store, (dash,) = _store_with("Plant")
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    try:
        _serve_app(page, store, f"/asset/{dash}", apps, agent=create_agent(model))
        open_assistant(page)
        composer = page.get_by_placeholder(re.compile("^Ask the agent")).filter(visible=True)
        runner = apps[0]._agent_session.runner
        _queue_edit_and_send(page, page, composer, runner, gate, asked)
    finally:
        gate.set()
