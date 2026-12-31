"""UI tests for an approval in a chat, docked above its input, and Admin's Audit section."""

import getpass
import json
import os
import pathlib

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")
fastmcp = pytest.importorskip("fastmcp")

from pydantic_ai import Agent
from pydantic_ai.models.function import DeltaToolCall, DeltaToolCalls, FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.audit import AUDIT_FILE
from panel_flowdash.auth import resolve_identity
from panel_flowdash.mcp import MCPServerConfig
from panel_flowdash.project import PROJECT_FILE
from tests._helpers.ui.admin import _serve as _serve_admin
from tests._helpers.ui.shell import _serve_app

from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

SHOTS = os.environ.get("FLOWDASH_APPROVAL_SHOTS")


def _slack():
    posted = []
    server = fastmcp.FastMCP("slack")

    @server.tool
    def post_message(channel: str, text: str) -> str:
        """Post a message to a Slack channel."""
        posted.append(channel)
        return "posted"

    return server, posted


def _posting_agent():
    async def stream(messages, info):
        if len(messages) == 1:
            yield DeltaToolCalls(
                {
                    0: DeltaToolCall(
                        name="mcp_slack__post_message",
                        json_args=json.dumps({"channel": "#wind-ops", "text": "Peak in 2020."}),
                        tool_call_id="post-1",
                    )
                }
            )
        else:
            yield "Posted it."

    return Agent(FunctionModel(stream_function=stream, model_name="scripted"), name="Explore")


@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_mcp_call_waits_on_an_approval_card_in_the_chat(page, scheme, width):
    server, posted = _slack()
    store = MemoryAssetStore()
    chat = store.create_asset(resolve_identity().user, "Wind ops", kind=CHAT_KIND)
    apps = []
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    agent = _posting_agent()
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        apps,
        agent=agent,
        explore_agent=agent,
        chats=True,
        agent_palette=False,
        mcp_servers={"slack": MCPServerConfig(name="slack", transport="http", toolset=server)},
        page_options={"dark_theme": scheme == "dark"},
    )
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer = explore.locator("textarea").first
    composer.fill("Post this to #wind-ops")
    composer.press("Enter")
    runner = apps[0]._editor.explore_feed.runner
    wait_until(lambda: bool(runner.state.pending_approvals), page, timeout=AGENT_RUN_TIMEOUT)

    dock = explore.locator(".pending-dock")
    card = dock.locator(".fd-chat-approval")
    expect(card).to_be_visible()
    expect(card.get_by_text("slack · post_message")).to_be_visible()
    expect(card.get_by_text("#wind-ops").first).to_be_visible()

    box = card.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
    approve = dock.get_by_role("button", name="Approve", exact=True)
    expect(approve).to_be_in_viewport()
    expect(dock.get_by_role("button", name="Deny", exact=True)).to_be_visible()
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, f"explore-{width}-{scheme}.png"))
    # The composer holds the reason sent with the decision.
    reason = explore.get_by_placeholder("Reason (optional), sent with your decision")
    reason.fill("The team should see it")
    approve.click()

    wait_until(
        lambda: posted == ["#wind-ops"] and not runner.state.running,
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
    expect(explore.get_by_text("Posted it.")).to_be_visible()
    expect(card).to_have_count(0)
    expect(reason).to_have_count(0)
    (request,) = runner.state.approvals.values()
    assert (request.status, request.reason) == ("approved", "The team should see it")
    kinds = [e["kind"] for e in apps[0]._audit_trail().entries()]
    assert "approval" in kinds and "tool_call" in kinds


def test_a_denied_call_shows_in_what_i_did(page):
    server, posted = _slack()
    store = MemoryAssetStore()
    user = resolve_identity().user
    chat = store.create_asset(user, "Wind ops", kind=CHAT_KIND)
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    agent = _posting_agent()
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        apps,
        agent=agent,
        explore_agent=agent,
        chats=True,
        agent_palette=False,
        mcp_servers={"slack": MCPServerConfig(name="slack", transport="http", toolset=server)},
    )
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer = explore.locator("textarea").first
    composer.fill("Post this to #wind-ops")
    composer.press("Enter")
    runner = apps[0]._editor.explore_feed.runner
    wait_until(lambda: bool(runner.state.pending_approvals), page, timeout=AGENT_RUN_TIMEOUT)
    explore.locator(".pending-dock").get_by_role("button", name="Deny", exact=True).click()
    wait_until(lambda: not runner.state.running, page, timeout=AGENT_RUN_TIMEOUT)
    (request,) = runner.state.approvals.values()
    assert (request.status, request.user) == ("denied", user)
    assert posted == []
    # "What I did" keeps the step that did not run in sight, and says who denied it.
    denied = explore.locator(".pa-log-pinned .pa-row.denied")
    expect(denied.locator(".pa-row-error")).to_have_text(f"Denied by {user}")


def _write_log(tmp_path):
    path = tmp_path / AUDIT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [
        {"time": "2026-12-04T09:00:00+00:00", "kind": "tool_call", "person": "ada",
         "asset": "d1", "asset_title": "Fleet Overview", "asset_kind": "dashboard",
         "tool": "run_sql", "status": "success"},
        {"time": "2026-12-04T09:01:00+00:00", "kind": "approval", "person": "bob",
         "asset": "c1", "asset_title": "Wind ops", "asset_kind": "chat",
         "tool": "mcp_slack__post_message", "decision": "denied", "decided_by": "bob"},
        {"time": "2026-12-04T09:02:00+00:00", "kind": "data_access", "person": "ada",
         "asset": "d1", "asset_title": "Fleet Overview", "asset_kind": "dashboard",
         "source": "warehouse", "table": "orders"},
    ]  # fmt: skip
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))


def test_admin_audit_lists_filters_and_exports_the_log(page, tmp_path):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    _write_log(tmp_path)
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve_admin(page, tmp_path, suffix="/admin/audit")
    table = page.locator(".flowdash-admin-audit")
    expect(table).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    rows = table.locator(".flowdash-admin-row")
    expect(rows).to_have_count(3)
    # Newest first.
    expect(rows.first).to_contain_text("warehouse · orders")
    expect(rows.nth(1)).to_contain_text("denied by bob")
    expect(page.get_by_text("3 entries")).to_be_visible()

    page.locator(".flowdash-audit-person").get_by_role("combobox").click()
    page.get_by_role("option", name="bob", exact=True).click()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("mcp_slack__post_message")

    with page.expect_download() as download:
        page.get_by_role("button", name="Export CSV").click()
    lines = pathlib.Path(download.value.path()).read_text().splitlines()
    assert lines[0].startswith("time,kind,person,asset")
    assert len(lines) == 2 and ",bob," in lines[1]


def test_admin_audit_is_not_offered_to_someone_not_an_admin(page, tmp_path):
    _write_log(tmp_path)
    _serve_admin(page, tmp_path, suffix="/admin/audit", admin=False)
    expect(page.get_by_text("You don't have access to Admin")).to_be_visible()
    expect(page.locator(".flowdash-admin-audit")).to_have_count(0)
    expect(page.get_by_text("Fleet Overview")).to_have_count(0)
