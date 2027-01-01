"""Ask in a workspace, including the handover to another kind of asset."""

import re

import pytest

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai.models.function import FunctionModel

from panel_flowdash.agent import create_agent
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.auth import resolve_identity
from tests._helpers.agent import scripted
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import AGENT_RUN_TIMEOUT, SHOTS, _shot, ask_button, open_assistant

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@pytest.mark.parametrize("route", ["/", "/dashboards", "/components"])
def test_no_workspace_ask_on_non_asset_routes(page, route):
    store, _ = _store_with("Plant")
    _serve_app(page, store, route, agent=create_agent("test"))
    header = page.locator("header.MuiAppBar-root")
    expect(header).to_be_visible(timeout=20000)
    expect(header.get_by_role("button", name=re.compile("Ask|Assistant"))).to_have_count(0)


@pytest.mark.parametrize(
    "source,target", [(DASHBOARD_KIND, REPORT_KIND), (REPORT_KIND, DASHBOARD_KIND)]
)
@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_ask_switches_mode_and_waits_for_approval_before_leaving(
    page, source, target, width, scheme
):
    def shot(mode):
        if SHOTS:
            page.wait_for_timeout(500)  # Let the overlay finish opening for the screenshot.
            _shot(page, f"{source}-{mode}-{width}-{scheme}")

    page.set_viewport_size({"width": width, "height": 900})
    store, (dash,) = _store_with("Plant")
    user = resolve_identity().user
    if source == REPORT_KIND:
        report = store.create_asset(user, "Weekly", kind=REPORT_KIND)
        report.report = {"blocks": [{"heading": "Notes of the week"}]}
        store.save_asset(report)
        dash = report.asset_id
    agent = create_agent(scripted(("create_asset", {"kind": target, "title": "Summary"})))
    apps = []
    _serve_app(
        page,
        store,
        f"/asset/{dash}",
        apps,
        agent=agent,
        page_options={"dark_theme": scheme == "dark"},
    )
    if width < 600:
        page.get_by_role("button", name="More actions").first.click()
        page.get_by_role("menuitem", name="Ask", exact=True).click()
    else:
        ask = ask_button(page)
        expect(ask).to_have_accessible_name(f"Ask about this {source}", timeout=20000)
        ask.click()
    bar = page.locator(".fd-ask-mode").filter(visible=True)
    expect(bar.get_by_text(f"This {source}")).to_be_visible()
    expect(bar.get_by_role("button", name="Explore")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_placeholder(f"Ask a question about this {source}…")).to_be_visible()
    shot("explore")
    bar.get_by_role("button", name="Edit").click()
    expect(bar.get_by_role("button", name="Edit")).to_have_attribute("aria-pressed", "true")
    chat = page.get_by_placeholder(re.compile("^Ask the agent")).filter(visible=True)
    chat.fill(f"Make a {target} from this {source}")
    chat.press("Enter")
    expect(
        page.get_by_text(
            f"Create a new {target} and navigate away from this {source}.", exact=False
        ).first
    ).to_be_visible(timeout=20000)
    shot("approval")
    assert not any(a.title == "Summary" for a in store.list_assets(user, kind=target))
    page.get_by_role("button", name="Approve", exact=True).first.click()
    expect(page).not_to_have_url(re.compile(f"/asset/{dash}"), timeout=20000)
    (created,) = [a for a in store.list_assets(user, kind=target) if a.title == "Summary"]
    expect(page).to_have_url(re.compile(f"/asset/{created.asset_id}"))
    # The source's conversation stays behind; its hidden drawer may still hold it.
    sent = page.get_by_text(f"Make a {target} from this {source}", exact=True)
    expect(sent.filter(visible=True)).to_have_count(0)
    # The sent question is not kept as the source's draft, which would refill its input on return.
    (app,) = apps
    text, _, _ = app._agent_session._drafts[dash]
    assert text == ""
    page.go_back()
    expect(page).to_have_url(re.compile(f"/asset/{dash}"), timeout=20000)
    if width < 600:
        page.get_by_role("button", name="More actions").first.click()
        page.get_by_role("menuitem", name="Ask", exact=True).click()
    else:
        ask_button(page).click()
    bar.get_by_role("button", name="Edit").click()
    expect(chat).to_be_visible()
    expect(chat).to_have_value("")
    shot("returned")


def test_ask_returns_to_explore_without_submitting_the_edit_draft(page):
    store, (dash,) = _store_with("Plant")
    _serve_app(page, store, f"/asset/{dash}", agent=create_agent("test"))
    open_assistant(page)
    bar = page.locator(".fd-ask-mode").filter(visible=True)
    prompt = page.get_by_placeholder(re.compile("^Ask the agent")).filter(visible=True)
    prompt.fill("Add a new view")
    bar.get_by_role("button", name="Explore").click()
    question = page.get_by_placeholder("Ask a question about this dashboard…")
    expect(question).to_be_visible()
    expect(question).to_have_value("")
    expect(prompt).not_to_be_visible()
    bar.get_by_role("button", name="Edit").click()
    expect(prompt).to_have_value("Add a new view")


def test_a_failed_request_shows_its_error_in_the_drawer(page):
    store, (dash,) = _store_with("Plant")

    async def stream(messages, info):
        raise RuntimeError("the provider refused the request")
        yield ""

    agent = create_agent(FunctionModel(stream_function=stream))
    _serve_app(page, store, f"/asset/{dash}", agent=agent)
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("What does this dashboard show?")
    chat.press("Enter")
    expect(page.get_by_text(re.compile("the provider refused the request"))).to_be_visible(
        timeout=20000
    )
    expect(chat).to_be_enabled()


def test_the_drawer_shows_what_i_did_with_a_refused_step_as_one_row(page):
    store, (dash,) = _store_with("Plant")
    agent = create_agent(
        scripted(
            ("add_node", {"component": "Test/note", "name": "memo"}),
            ("remove_node", {"name": "missing_tile"}),
        )
    )
    _serve_app(page, store, f"/asset/{dash}", agent=agent)
    open_assistant(page)
    composer = page.get_by_placeholder(re.compile("^Ask the agent")).filter(visible=True)
    composer.fill("Add a memo and remove missing_tile")
    composer.press("Enter")

    head = page.locator(".pa-log-head").filter(visible=True)
    expect(head).to_contain_text("Worked for", timeout=AGENT_RUN_TIMEOUT)
    expect(head).to_contain_text("2 steps · added note")
    expect(head).to_contain_text("1 failed")
    # Closed, the refused step stays in sight as one row with its reason, not a card of its own.
    pinned = page.locator(".pa-log-pinned .pa-row.failed")
    expect(pinned.locator(".pa-row-label")).to_have_text("Couldn't remove missing_tile")
    expect(pinned.locator(".pa-row-error")).to_contain_text("No node 'missing_tile'")
    expect(page.get_by_text("Failed", exact=True)).to_have_count(0)
