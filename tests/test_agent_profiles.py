"""Each agent run has a profile, which decides the tools it is offered: chat, explore, or editing a dashboard, a report or a place in one."""

from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent, FunctionToolset, RunContext
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.agent.extensions import (
    PROFILES,
    AgentTools,
    ExtensionTools,
    as_profiles,
    surface_of,
)
from panel_flowdash.agent.tools import (
    PROFILE_TOOLS,
    REPORT_TOOLS,
    TOOLS,
    dashboard_toolset,
    offered_in,
    profile_tools,
    run_profile,
)
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND

from .test_agent_report_session import _open, _seeing
from .test_agent_tools import scripted

ALL = {func.__name__ for func in TOOLS}

ASKING = {
    "list_components",
    "get_dashboard",
    "preview_dashboard",
    "add_node",
    "set_config",
    "connect",
    "set_transform",
}

# The FlowDash tools each profile offers, as the assistant modes' tool availability matrix has them.
# The Explore view and chats may also remove and disconnect their own nodes, as an
# exploration allows, though the default Explore agent offers neither.
EXPLORING = ASKING | {"remove_node", "disconnect"}

MATRIX = {
    "chat": EXPLORING,
    "explore": EXPLORING,
    "dashboard_edit": ALL,
    "report_edit": ALL
    - {
        "validate_dashboard",
        "place_tile",
        "arrange_tiles",
        "add_filter",
        "remove_filter",
        "replace_dashboard",
        "list_dashboards",
        "open_dashboard",
        "new_dashboard",
        "list_templates",
        "new_dashboard_from_template",
    },
    "report_insert": ASKING
    | {"remove_node", "disconnect", "get_report", "report_text", "edit_report"},
}

PALETTE = {"list_commands", "run_command"}

# Opening or creating another asset, which a report's agent must not do (T534).
OTHER_ASSETS = {
    "list_dashboards",
    "open_dashboard",
    "new_dashboard",
    "list_templates",
    "new_dashboard_from_template",
}


@pytest.mark.parametrize("profile", PROFILES)
def test_each_profile_offers_the_tools_of_the_matrix(profile):
    assert set(profile_tools(profile)) == MATRIX[profile]
    # In the order of TOOLS, as dashboard_toolset offers them.
    order = [func.__name__ for func in TOOLS]
    assert list(PROFILE_TOOLS[profile]) == sorted(PROFILE_TOOLS[profile], key=order.index)


def test_an_unknown_profile_is_refused():
    with pytest.raises(ValueError, match="report_insert"):
        profile_tools("assistant")
    with pytest.raises(ValueError, match="Unknown agent profile"):
        offered_in("drawer")


def _ops(kind=None, *, exploring=False, inserting=False):
    editor = SimpleNamespace(
        dashboard=SimpleNamespace(kind=kind, title="T") if kind else None,
        is_report=kind == REPORT_KIND,
    )
    ops = SimpleNamespace(editor=editor)
    if inserting:
        ops.report_insert = object()
    return SimpleNamespace(dashboard=ops, editor=None) if exploring else ops


@pytest.mark.parametrize(
    ("ops", "surface", "profile"),
    [
        (_ops(DASHBOARD_KIND), "assistant", "dashboard_edit"),
        (_ops(), "assistant", "dashboard_edit"),
        (_ops(REPORT_KIND), "assistant", "report_edit"),
        (_ops(REPORT_KIND, inserting=True), "assistant", "report_insert"),
        (_ops(DASHBOARD_KIND, exploring=True), "explore", "explore"),
        (_ops(REPORT_KIND, exploring=True), "explore", "explore"),
        (_ops(CHAT_KIND, exploring=True), "explore", "chat"),
        # Without a surface, an exploration's ops are the Explore agent's.
        (_ops(CHAT_KIND, exploring=True), None, "chat"),
        (_ops(REPORT_KIND), None, "report_edit"),
        # A profile given as the surface is the profile.
        (_ops(DASHBOARD_KIND), "report_insert", "report_insert"),
    ],
)
def test_the_profile_of_a_run_follows_the_agent_and_the_open_asset(ops, surface, profile):
    assert run_profile(ops, surface) == profile


def test_the_former_surfaces_stand_for_their_profiles():
    assert as_profiles("assistant") == ("dashboard_edit", "report_edit", "report_insert")
    assert as_profiles(["explore"]) == ("chat", "explore")
    assert as_profiles(["report_insert", "chat"]) == ("chat", "report_insert")
    assert AgentTools(surfaces=("assistant", "explore")).surfaces == PROFILES
    assert AgentTools().surfaces == PROFILES
    assert surface_of("report_insert") == "assistant" and surface_of("chat") == "explore"
    with pytest.raises(ValueError, match="surfaces must be among"):
        AgentTools(surfaces=("drawer",))


def _toolset(name):
    def tool() -> str:
        return "ok"

    tool.__name__ = name
    return FunctionToolset([tool])


def test_extension_tools_are_offered_to_runs_of_their_profiles():
    extensions = ExtensionTools(
        [
            AgentTools(_toolset("on_dashboards"), surfaces=("dashboard_edit",)),
            AgentTools(_toolset("on_reports"), surfaces=("report_edit", "report_insert")),
            AgentTools(_toolset("everywhere")),
            AgentTools(_toolset("asking"), surfaces="explore"),
        ]
    )
    agent = create_agent("test")

    def offered(profile):
        return {
            name
            for toolset in extensions.for_run(profile, agent)
            for name in toolset.wrapped.tools
        }

    assert offered("dashboard_edit") == {"on_dashboards", "everywhere"}
    assert offered("report_insert") == {"on_reports", "everywhere"}
    assert offered("chat") == {"everywhere", "asking"}
    # A former surface stands for its first profile.
    assert offered("assistant") == offered("dashboard_edit")
    assert offered("explore") == offered("chat")


async def test_a_hosts_tool_can_be_offered_in_some_profiles_only(monkeypatch):
    def add_filter_control(ctx: RunContext) -> str:
        """Add a filter control."""
        return "ok"

    def add_kpi(ctx: RunContext) -> str:
        """Add a KPI."""
        return "ok"

    host = FunctionToolset()
    host.add_function(add_filter_control, prepare=offered_in("dashboard_edit"))
    host.add_function(add_kpi)
    seen = {}
    for kind in (DASHBOARD_KIND, REPORT_KIND):
        _, _, session = _open(
            monkeypatch, kind, agent=create_agent(_seeing(seen), toolsets=[host])
        )
        await session.runner.run("Hi")
        assert "add_kpi" in seen["tools"]
        assert ("add_filter_control" in seen["tools"]) is (kind == DASHBOARD_KIND)


async def test_a_session_offers_each_profile_its_tools(monkeypatch):
    seen = {}
    _, app, session = _open(
        monkeypatch,
        DASHBOARD_KIND,
        agent=create_agent(_seeing(seen)),
        explore_agent=create_explore_agent(_seeing(seen)),
    )
    # view_dashboard needs a browser showing the asset, which these runs have not.
    await session.runner.run("Hi")
    assert seen["tools"] == (ALL - REPORT_TOOLS_SET - {"view_dashboard"}) | PALETTE
    app._editor.surface = "report"
    await session.runner.run("Hi")
    assert seen["tools"] == (ALL - {"view_dashboard"}) | PALETTE
    await session.explore_runner.run("How many?")
    assert seen["tools"] == ASKING


REPORT_TOOLS_SET = set(REPORT_TOOLS)


async def test_a_report_session_offers_the_report_tools_and_no_others(monkeypatch):
    seen = {}
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=create_agent(_seeing(seen)))
    await session.runner.run("Hi")
    assert seen["tools"] == (MATRIX["report_edit"] - {"view_dashboard"}) | PALETTE


async def test_inserting_into_a_report_offers_no_lifecycle_or_palette_tools(monkeypatch):
    seen = {}
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=create_agent(_seeing(seen)))
    session.ops.report_insert = object()
    try:
        await session.runner.run("A paragraph on the trend")
    finally:
        del session.ops.report_insert
    assert seen["tools"] == MATRIX["report_insert"]
    assert "list_commands" not in seen["instructions"]
    await session.runner.run("Hi")
    assert PALETTE <= seen["tools"]


async def test_the_report_assistant_cannot_build_a_dashboard(monkeypatch):
    # T534: asked for a dashboard while editing a report, the assistant had
    # new_dashboard and built one, leaving the report.
    seen = {}
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=create_agent(_seeing(seen)))
    await session.runner.run("Build me a dashboard of the rows")
    assert not seen["tools"] & OTHER_ASSETS
    assert not any(name in seen["instructions"] for name in OTHER_ASSETS)
    assert "you cannot start one from a report" in seen["instructions"]

    agent = create_agent(scripted(("new_dashboard", {"title": "Rows"})))
    store, app, session = _open(monkeypatch, REPORT_KIND, agent=agent)
    await session.runner.run("Build me a dashboard of the rows")
    (call,) = session.runner.state.tool_calls.values()
    assert call.status == "failed" and "Unknown tool name: 'new_dashboard'" in str(call.error)
    assert app._editor.dashboard.kind == REPORT_KIND
    assert [m.kind for m in store.list_assets("alice", kind=None)] == [REPORT_KIND]


async def test_the_dashboard_assistant_can_still_build_a_dashboard(monkeypatch):
    seen = {}
    _, _, session = _open(monkeypatch, DASHBOARD_KIND, agent=create_agent(_seeing(seen)))
    await session.runner.run("Hi")
    assert OTHER_ASSETS <= seen["tools"]
    assert "new_dashboard" in seen["instructions"]


async def test_a_run_without_flowdash_deps_is_offered_every_tool():
    seen = {}

    def respond(messages, info):
        seen["tools"] = {tool.name for tool in info.function_tools}
        return ModelResponse(parts=[TextPart("ok")])

    agent = Agent(
        FunctionModel(respond), toolsets=[dashboard_toolset(["get_report", "add_filter"])]
    )
    await agent.run("Hi", deps=SimpleNamespace(ops=None))
    assert seen["tools"] == {"get_report", "add_filter"}
