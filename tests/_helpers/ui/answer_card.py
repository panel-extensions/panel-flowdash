import os
from pathlib import Path

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from tests._helpers.agent import scripted
from tests.answer_components import CHART_CALLS, COMPONENTS, by_question
from tests.ui.util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT, serve_component

expect = pytest.importorskip("playwright.sync_api").expect


#: Set to a directory to keep a screenshot of each screen the tests reach.
SHOTS = os.environ.get("FD_ANSWER_CARD_SHOTS")


def _shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _agent(calls=CHART_CALLS):
    model = by_question(calls) if isinstance(calls, dict) else scripted(*calls)
    return Agent(model, deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])


def _serve(page, store, suffix, apps, calls=CHART_CALLS, **params):
    params.setdefault("include_builtin_components", False)

    def factory():
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            agent=_agent(calls),
            explore_agent=_agent(calls),
            **params,
        )
        apps.append(app)
        return app

    serve_component(page, {"/asset/[^/]+": factory, "/": factory}, suffix=suffix)


def _chat(store, title="Capacity"):
    return store.create_asset(resolve_identity().user, title, kind=CHAT_KIND)


def _ask(page, question="How much new capacity came online each year since 2010?"):
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer = explore.locator("textarea").first
    composer.fill(question)
    composer.press("Enter")
    card = page.locator(".pa-answer-card-inner")
    expect(card).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    return card
