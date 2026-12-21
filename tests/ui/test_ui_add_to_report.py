"""UI tests of adding answers to reports: from a chat's Add to…, and from Ask on an open report."""

from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.auth import resolve_identity
from tests._helpers.agent import scripted
from tests._helpers.ui.shell import _serve_app

from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT, ask_button

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _agent():
    return Agent(
        scripted(("add_node", {"component": "Test/note", "name": "memo"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


def _ask(page, apps, explore, question="Write me a note"):
    composer = explore.locator("textarea").first
    composer.fill(question)
    composer.press("Enter")
    runner = apps[0]._agent_session.explore_runner
    wait_until(
        lambda: bool(runner.state.runs) and not runner.state.running,
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
    return page.locator(".answer-card").last


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_chat_answer_is_added_to_a_new_report_and_opened(page, scheme):
    store = MemoryAssetStore()
    user = resolve_identity().user
    store.create_asset(user, "Fleet overview")
    store.create_asset(user, "Weekly", kind=REPORT_KIND)
    chat = store.create_asset(user, "Notes", kind=CHAT_KIND)
    apps = []
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1280, "height": 800})
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        apps,
        agent=_agent(),
        explore_agent=_agent(),
        chats=True,
        page_options={"dark_theme": scheme == "dark"},
    )
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    card = _ask(page, apps, explore)

    card.get_by_role("button", name="Add to…").click()
    menu = page.locator(".fd-add-to-menu .MuiPopover-paper")
    for group in ("NEW", "RECENT DASHBOARDS", "RECENT REPORTS"):
        expect(menu.get_by_text(group, exact=True)).to_be_visible()
    expect(menu.get_by_text("Weekly", exact=True)).to_be_visible()
    menu.get_by_text("New report", exact=True).click()
    snackbar = page.locator(".pa-snackbar")
    expect(snackbar).to_contain_text(
        "Added “Write me a note” to Write me a note", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    (made,) = [m for m in store.all_assets(REPORT_KIND) if m.title == "Write me a note"]
    assert [i.instance_id for i in made.items] == ["memo"]
    assert [b["node"] for b in made.report["blocks"]] == ["memo"]
    expect(card.locator(".pa-answer-card-status")).to_contain_text("On Write me a note")

    snackbar.get_by_role("button", name="Open").click()
    wait_until(lambda: urlparse(page.url).path == f"/asset/{made.asset_id}", page, timeout=10000)
    expect(page.get_by_text("note tile")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


def test_an_answer_asked_on_a_report_is_added_at_its_end(page):
    store = MemoryAssetStore()
    user = resolve_identity().user
    report = store.create_asset(user, "Weekly", kind=REPORT_KIND)
    report.report = {"blocks": [{"heading": "Notes of the week"}]}
    store.save_asset(report)
    apps = []
    page.set_viewport_size({"width": 1400, "height": 900})
    _serve_app(
        page,
        store,
        f"/asset/{report.asset_id}",
        apps,
        agent=_agent(),
        explore_agent=_agent(),
    )
    expect(page.get_by_role("heading", name="Notes of the week")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    ask = ask_button(page)
    expect(ask).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    ask.click()
    explore = page.locator(".flowdash-explore")
    card = _ask(page, apps, explore)
    expect(card.get_by_role("button", name="Add to this dashboard")).to_have_count(0)
    card.get_by_role("button", name="Add to this report").click()

    editor = apps[0]._editor
    wait_until(
        lambda: (
            [b.get("node") or b.get("heading") for b in (editor.report or {})["blocks"]]
            == ["Notes of the week", "memo"]
        ),
        page,
        timeout=DASHBOARD_LOAD_TIMEOUT,
    )
    assert editor.is_report and editor.surface == "report"
    expect(page.locator(".fd-added-notice")).to_contain_text("Added memo to the report")
    expect(page.locator(".flowdash-report").get_by_text("note tile")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
