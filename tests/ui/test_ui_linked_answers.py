"""UI test: an Explore answer wired from a view and what follows its selection shows both, linked."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from ..test_agent_tools import scripted
from ..test_exploration_linked import LINKED
from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _linked_agent():
    return Agent(
        scripted(
            ("add_node", {"component": "T/number", "name": "n"}),
            ("add_node", {"component": "T/picker", "name": "cells"}),
            ("connect", {"source": "n.value", "target": "cells.value"}),
            ("add_node", {"component": "T/doubler", "name": "summary"}),
            ("connect", {"source": "cells.picked", "target": "summary.value"}),
        ),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


def test_a_view_and_what_follows_its_selection_show_as_linked_cards(page):
    store = MemoryAssetStore()
    chat = store.create_asset(resolve_identity().user, "Cells", kind=CHAT_KIND)
    apps = []

    def factory():
        agent = _linked_agent()
        app = FlowDashApp(
            registry=normalize_components(LINKED),
            store=store,
            notifications=False,
            agent=agent,
            explore_agent=agent,
            chats=True,
            include_builtin_components=False,
        )
        apps.append(app)
        return app

    page.set_viewport_size({"width": 1280, "height": 900})
    serve_component(page, {"/asset/[^/]+": factory}, suffix=f"/asset/{chat.asset_id}")
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    composer = explore.locator("textarea").first
    composer.fill("Map the cells and summarize the ones I pick")
    composer.press("Enter")
    feed = apps[0]._editor.explore_feed
    wait_until(
        lambda: bool(
            feed.runner is not None and feed.runner.state.runs and not feed.runner.state.running
        ),
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )

    notes = explore.locator(".explore-card-note")
    expect(notes.get_by_text("Selecting here updates 'summary'.", exact=True)).to_be_visible()
    expect(
        notes.get_by_text("Follows the selection on 'cells' above.", exact=True)
    ).to_be_visible()
    # The view comes first, as the run placed it, and the source the run added is no card.
    first = notes.get_by_text("Selecting here updates 'summary'.").bounding_box()
    second = notes.get_by_text("Follows the selection on 'cells' above.").bounding_box()
    assert (first["y"], first["x"]) <= (second["y"], second["x"])
    run = feed.runner.run_id
    answers = feed.explorations.answers(apps[0]._editor.dashboard.asset_id, run)
    assert [a.node for a in answers] == ["cells", "summary"]
