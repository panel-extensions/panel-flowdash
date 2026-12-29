"""UI tests for the agent's Move to… proposal, decided in the dock above the assistant's chat input."""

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


def _proposing(page, tool="move_nodes", scheme="light"):
    store, (plant,) = _store_with("Plant")
    notes = store.create_asset(resolve_identity().user, "Notes").asset_id
    agent = Agent(
        scripted((tool, {"nodes": ["n1"], "target": "Notes"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    page.emulate_media(color_scheme=scheme)
    _serve_app(
        page,
        store,
        f"/asset/{plant}",
        apps,
        agent=agent,
        page_options={"dark_theme": scheme == "dark"},
    )
    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Move the note to Notes")
    chat.press("Enter")
    state = apps[0]._agent_session.runner.state
    wait_until(lambda: bool(state.pending_approvals), page, timeout=AGENT_RUN_TIMEOUT)
    dock = page.locator(".pending-dock").filter(visible=True)
    card = dock.locator(".fd-move-proposal")
    expect(card).to_be_visible()
    return store, plant, notes, apps, dock


def _ids(store, asset_id):
    return [item.instance_id for item in store.get_asset(asset_id).nodes()]


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_confirming_the_agents_proposal_moves_the_nodes(page, scheme):
    store, plant, notes, apps, dock = _proposing(page, scheme=scheme)

    expect(dock).to_contain_text("Move to Notes?")
    expect(dock).to_contain_text("1 node moves to Notes.")
    assert _ids(store, notes) == []
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, f"drawer-{scheme}.png"))
    dock.get_by_role("button", name="Confirm").click()

    state = apps[0]._agent_session.runner.state
    wait_until(lambda: _ids(store, notes) == ["n1"], page, timeout=AGENT_RUN_TIMEOUT)
    wait_until(lambda: not state.running, page, timeout=AGENT_RUN_TIMEOUT)
    assert _ids(store, plant) == []


def test_change_opens_the_dialog_prefilled(page):
    store, _plant, notes, _apps, dock = _proposing(page, "copy_nodes")

    dock.get_by_role("button", name="Change").click()

    dialog = page.locator(".fd-move-dialog").get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator(".fd-move-target input")).to_have_value("Notes (dashboard)")
    expect(dialog.locator(".fd-move-confirm button")).to_have_text("Copy")
    assert _ids(store, notes) == []


def test_a_reason_typed_in_the_composer_reaches_the_resolved_approval(page):
    store, _plant, notes, apps, dock = _proposing(page)
    state = apps[0]._agent_session.runner.state

    page.locator("textarea").filter(visible=True).first.fill("Keep it here")
    dock.get_by_role("button", name="Cancel").click()

    wait_until(lambda: not state.pending_approvals, page, timeout=AGENT_RUN_TIMEOUT)
    request = next(iter(state.approvals.values()))
    assert request.status == "denied" and "Keep it here" in (request.reason or "")
    assert _ids(store, notes) == []
