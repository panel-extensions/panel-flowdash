"""UI tests for the agent's Move to… proposal, confirmed in a card inline in the assistant's chat."""

import os
import re

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.auth import resolve_identity
from tests._helpers.agent import scripted
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import AGENT_RUN_TIMEOUT, open_assistant

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

SHOTS = os.environ.get("FLOWDASH_MOVE_SHOTS")


def _proposing(page, tool="move_nodes"):
    store, (plant,) = _store_with("Plant")
    notes = store.create_asset(resolve_identity().user, "Notes").asset_id
    agent = Agent(
        scripted((tool, {"nodes": ["n1"], "target": "Notes"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    _serve_app(page, store, f"/asset/{plant}", apps, agent=agent)
    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Move the note to Notes")
    chat.press("Enter")
    state = apps[0]._agent_session.runner.state
    wait_until(lambda: bool(state.pending_approvals), page, timeout=AGENT_RUN_TIMEOUT)
    card = page.locator(".fd-move-proposal")
    expect(card).to_be_visible()
    return store, plant, notes, apps, card


def _ids(store, asset_id):
    return [item.instance_id for item in store.get_asset(asset_id).nodes()]


def test_confirming_the_agents_proposal_moves_the_nodes(page):
    store, plant, notes, apps, card = _proposing(page)

    expect(card).to_contain_text("Move to Notes?")
    expect(card).to_contain_text("1 node moves to Notes.")
    assert _ids(store, notes) == []
    if SHOTS:
        card.screenshot(path=os.path.join(SHOTS, "agent-proposal.png"))
    card.get_by_role("button", name="Confirm").click()

    state = apps[0]._agent_session.runner.state
    wait_until(lambda: _ids(store, notes) == ["n1"], page, timeout=AGENT_RUN_TIMEOUT)
    wait_until(lambda: not state.running, page, timeout=AGENT_RUN_TIMEOUT)
    assert _ids(store, plant) == []


def test_change_opens_the_dialog_prefilled(page):
    store, _plant, notes, _apps, card = _proposing(page, "copy_nodes")

    card.get_by_role("button", name="Change").click()

    dialog = page.locator(".fd-move-dialog").get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator(".fd-move-target input")).to_have_value("Notes (dashboard)")
    expect(dialog.locator(".fd-move-confirm button")).to_have_text("Copy")
    assert _ids(store, notes) == []
