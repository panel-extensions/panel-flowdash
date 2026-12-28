"""UI test of the agent drawer: chatting with the agent edits the open dashboard."""

import re

import panel as pn
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent, FunctionToolset, RunContext
from pydantic_ai.exceptions import ApprovalRequired

from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.agent.chrome import TOOL_LABELS
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from tests._helpers.agent import responses, scripted
from tests._helpers.ui.escaping import _FOUND
from tests._helpers.ui.shell import COMPONENTS, _serve_app, _store_with

from ..untrusted_payloads import ALL, PAYLOADS
from .util import ask_agent, ask_button, ask_from_palette, choose_dataflow, serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_the_agent_adds_a_component_from_the_drawer(page):
    store, (dash,) = _store_with("Plant")
    agent = Agent(
        scripted(("add_node", {"component": "Test/note"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent)

    page.get_by_text("note tile").first.wait_for()
    chat = ask_agent(page, "Add another note")

    wait_until(lambda: len(apps[0]._editor._tile_items) == 2, page, timeout=20000)
    expect(page.get_by_text("Unsaved changes")).to_be_visible(timeout=20000)
    page.get_by_text(re.compile(r"Done: Added node 'note_[0-9a-f]{6}'\.")).wait_for(timeout=20000)
    assert apps[0]._editor.editable
    assert errors == []

    # Closed, the drawer takes no width: none of its controls is visible (so none can
    # take focus) and the editor's status bar, which spans the main area, reaches the
    # right edge of the window.
    ask_button(page).click()
    expect(chat).to_be_hidden()
    expect(page.get_by_role("button", name="New conversation")).to_be_hidden()
    zoom = page.get_by_text(re.compile(r"^Zoom \d+%$"))
    width = page.viewport_size["width"]
    wait_until(
        lambda: (box := zoom.bounding_box()) and box["x"] + box["width"] > width - 120, page
    )


def test_untrusted_text_reaches_the_drawer_as_text(page):
    # Other people's titles, descriptions and config reach the drawer through
    # tool results, versions and approvals; none of it may run, load or link.
    store, (dash,) = _store_with("Plant " + PAYLOADS["raw_html"] + " " + PAYLOADS["dd_href"])
    model = store._load_any(dash)
    model.description = ALL
    store.save_asset(model)
    agent = Agent(
        responses(
            [("get_dashboard", {}), ("list_dashboards", {})],
            [("set_settings", {"settings": {"description": "new " + ALL}})],
            [("remove_node", {"name": PAYLOADS["raw_html"]})],
            [("save_dashboard", {})],
        ),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    requests = []
    page.on("request", lambda r: requests.append(r.url) if "evil.test" in r.url else None)
    page.route("**/*evil.test*/**", lambda route: route.abort())
    apps = []

    def factory():
        pn.extension("mathjax")
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            agent=agent,
        )
        apps.append(app)
        return app

    serve_component(page, {"/asset/[^/]+": factory}, suffix=f"/asset/{dash}")
    page.get_by_text("note tile").first.wait_for()
    ask_agent(page, "Tidy up " + PAYLOADS["raw_html"])
    session = apps[0]._agent_session
    wait_until(lambda: bool(session.runner.state.pending_approvals), page, timeout=30000)
    for tab in ("chat", "artifacts", "approvals"):
        session.drawer.param.update(tab=tab)
        page.wait_for_timeout(1500)
        found = page.evaluate(_FOUND)
        assert found["math"] == 0, tab
        assert found["images"] == [], tab
        assert not [h for h in found["links"] if not h.startswith("https://evil.test/")], tab
    page.wait_for_timeout(500)
    assert page.evaluate("() => window.__pwned || []") == []
    assert requests == []


def test_the_full_screen_notice_shows_a_tools_description_as_text(page):
    # Third-party tools (MCP servers, a project's own) write their own descriptions.
    store, (dash,) = _store_with("Plant")

    def fetch_report(ctx: RunContext[FlowDashDeps]) -> str:
        if not ctx.tool_call_approved:
            raise ApprovalRequired
        return "ok"

    # Short enough to reach the notice whole.
    fetch_report.__doc__ = "<img src=x onerror=\"window.__pwned=['notice']\"> Fetch. More."
    agent = Agent(
        scripted(("fetch_report", {})), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()]
    )
    agent.tool(fetch_report)
    requests = []
    page.on("request", lambda r: requests.append(r.url) if "evil.test" in r.url else None)
    page.route("**/*evil.test*/**", lambda route: route.abort())
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent)

    page.get_by_text("note tile").first.wait_for()
    # Asked from the command palette, the drawer opens in view mode, which has Full screen.
    ask_from_palette(page, "Fetch the report")
    session = apps[0]._agent_session
    wait_until(lambda: bool(session.runner.state.pending_approvals), page, timeout=30000)
    page.get_by_role("button", name="Full screen").first.click()
    notice = page.get_by_text(re.compile("^Ask is waiting for your approval")).first
    expect(notice).to_be_visible(timeout=10000)
    expect(page.get_by_text("<img src=x").first).to_be_visible()
    page.wait_for_timeout(500)
    assert page.evaluate("() => window.__pwned || []") == []
    assert requests == []


def test_a_refused_step_shows_its_reason_and_the_retry_that_followed(page, monkeypatch):
    def fetch_rows(ctx: RunContext[FlowDashDeps], limit: int) -> str:
        """Fetch rows of the data."""
        return (
            "Not applied: limit must be at most 100. Ask for fewer."
            if limit > 100
            else "Fetched 3 rows."
        )

    monkeypatch.setitem(TOOL_LABELS, "fetch_rows", lambda a: f"Fetch {a.get('limit')} rows")
    agent = Agent(
        scripted(("fetch_rows", {"limit": 500}), ("fetch_rows", {"limit": 100})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset(), FunctionToolset([fetch_rows])],
    )
    store, (dash,) = _store_with("Plant")
    _serve_app(page, store, f"/asset/{dash}", agent=agent)

    page.get_by_text("note tile").first.wait_for()
    ask_agent(page, "Fetch the rows")

    page.get_by_text("Done: Fetched 3 rows.").wait_for(timeout=20000)
    head = page.locator(".pa-log-head").filter(visible=True)
    expect(head).to_contain_text("2 steps")
    expect(head).to_contain_text("1 failed and was fixed")
    # Closed, the refused step stays pinned as one row with its reason and the retry note.
    pinned = page.locator(".pa-log-pinned .pa-row.failed").filter(visible=True)
    expect(pinned).to_have_count(1)
    expect(pinned.locator(".pa-row-label")).to_contain_text("500 rows")
    reason = pinned.locator(".pa-row-error")
    expect(reason).to_have_text("Not applied: limit must be at most 100.")
    expect(pinned).not_to_contain_text("Ask for fewer")
    expect(pinned.locator(".pa-row-note")).to_have_text(
        "Retried in a later step, which succeeded."
    )
    expect(page.get_by_text("Failed", exact=True)).to_have_count(0)
    # Opened, the log lists the retry that followed and succeeded.
    head.click()
    retried = page.locator(".pa-row.success .pa-row-label").filter(visible=True)
    expect(retried).to_have_text(["Fetch 100 rows"])


def test_a_build_on_the_canvas_ends_fitted_at_no_more_than_100_percent(page):
    # A lone node first fitted at React Flow's bound of 200% stayed that large.
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Empty")
    store.save_asset(model)
    agent = Agent(
        scripted(("add_node", {"component": "Test/note", "name": "first"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    _serve_app(page, store, f"/asset/{model.asset_id}?edit=true", apps, agent=agent)
    choose_dataflow(page)
    expect(page.locator(".react-flow").filter(visible=True).first).to_be_visible()
    ask_agent(page, "Add a note")
    page.get_by_text(re.compile(r"Done: Added node 'first'")).wait_for(timeout=20000)
    expect(page.locator(".react-flow__node")).to_have_count(1)
    wait_until(lambda: (apps[0]._editor._flow.viewport or {}).get("zoom") == 1, page)
    expect(page.get_by_text("Zoom 100%")).to_be_visible()
