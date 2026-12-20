"""Each agent run has a profile, which decides the tools it is offered: chat, explore, or editing a dashboard, a report or a place in one."""

from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent, FunctionToolset, RunContext
from pydantic_ai.messages import ModelResponse, TextPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.agent.extensions import (
    PROFILES,
    AgentTools,
    ExtensionTools,
    as_profiles,
)
from panel_flowdash.agent.ops import ReportInsertion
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
from tests._helpers.agent import responses, scripted
from tests._helpers.agent_report_session import _open, _seeing

ALL = {func.__name__ for func in TOOLS}
UNAVAILABLE = {"view_dashboard", "search_web_tables", "add_web_table"}

REPORT_TOOLS_SET = set(REPORT_TOOLS)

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
    | {"remove_node", "disconnect", "group_nodes", "get_report", "report_text", "edit_report"},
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
    with pytest.raises(ValueError, match="at least one profile"):
        offered_in()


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


def test_agent_tools_validate_and_order_profiles():
    assert as_profiles(["report_insert", "chat", "chat"]) == ("chat", "report_insert")
    assert AgentTools(surfaces="explore").surfaces == ("explore",)
    assert AgentTools().surfaces == PROFILES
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
            AgentTools(_toolset("chatting"), surfaces=("chat",)),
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
    assert offered("chat") == {"everywhere", "chatting"}
    assert offered("explore") == {"everywhere", "asking"}
    # for_run still accepts "assistant" from SURFACES in place of a run profile.
    assert offered("assistant") == offered("dashboard_edit")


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


@pytest.mark.parametrize("kind", [DASHBOARD_KIND, REPORT_KIND])
async def test_dashboard_and_component_reads_run_in_one_step_with_compact_results(
    monkeypatch, kind
):
    model = responses(
        [
            ("get_dashboard", {}),
            ("list_components", {"components": ["T/number", "T/doubler"]}),
        ]
    )
    _, _, session = _open(monkeypatch, kind, agent=create_agent(model, catalogue="compact"))
    runner = session.runner
    await runner.run("What can I connect?")
    assert not runner.error
    assert sum(isinstance(m, ModelResponse) for m in runner.messages) == 2
    reads = [p for m in runner.messages for p in m.parts if isinstance(p, ToolReturnPart)]
    assert [r.tool_name for r in reads] == ["get_dashboard", "list_components"]
    assert "T/number" in reads[1].content and "T/doubler" in reads[1].content
    assert "doubled" in reads[1].content and "\n" not in reads[1].content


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
    assert seen["tools"] == (ALL - OTHER_ASSETS - REPORT_TOOLS_SET - UNAVAILABLE) | PALETTE
    app._editor.surface = "report"
    await session.runner.run("Hi")
    assert seen["tools"] == (ALL - OTHER_ASSETS - UNAVAILABLE) | PALETTE
    await session.explore_runner.run("How many?")
    assert seen["tools"] == ASKING


async def test_a_report_session_offers_the_report_tools_and_no_others(monkeypatch):
    seen = {}
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=create_agent(_seeing(seen)))
    await session.runner.run("Hi")
    assert seen["tools"] == (MATRIX["report_edit"] - UNAVAILABLE) | PALETTE


@pytest.mark.parametrize("insert", [False, True])
async def test_report_instructions_keep_graph_guidance_but_not_dashboard_layout(
    monkeypatch, insert
):
    seen = {}
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=create_agent(_seeing(seen)))
    runner = session.insert_runner if insert else session.runner
    await runner.run("Make a chart")
    instructions = seen["instructions"]
    assert "input and output port types" in instructions
    assert "run preview_dashboard and fix nodes that failed" in instructions
    assert "snake_case" in instructions
    assert not any(
        tool in instructions
        for tool in (
            "place_tile",
            "layout.tiles",
            "arrange_tiles",
            "replace_dashboard",
            "validate_dashboard",
        )
    )


async def test_inserting_into_a_report_offers_no_lifecycle_or_palette_tools(monkeypatch):
    seen = {}
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=create_agent(_seeing(seen)))
    session.ops.report_insert = ReportInsertion(index=0)
    try:
        await session.runner.run("A paragraph on the trend")
    finally:
        del session.ops.report_insert
    assert seen["tools"] == MATRIX["report_insert"]
    assert "list_commands" not in seen["instructions"]
    await session.runner.run("Hi")
    assert PALETTE <= seen["tools"]


async def test_an_insertion_waiting_on_the_runner_offers_no_palette(monkeypatch):
    # The runner holds an inline insertion until the request starts, after the run's
    # toolsets are chosen.
    seen = {}
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=create_agent(_seeing(seen)))
    session.runner.report_insert = ReportInsertion(index=0)
    try:
        await session.runner.run("A paragraph on the trend")
    finally:
        del session.runner.report_insert
    assert not PALETTE & seen["tools"]


async def test_the_report_note_names_only_a_writer_the_run_offers(monkeypatch):
    seen = {}
    agent = create_agent(_seeing(seen), tools=("get_dashboard", "set_report"))
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=agent)
    await session.runner.run("Hi")
    assert "about it with set_report" in seen["instructions"]
    session.ops.report_insert = ReportInsertion(index=0)
    try:
        await session.runner.run("A paragraph")
    finally:
        del session.ops.report_insert
    assert "set_report" not in seen["instructions"]
    assert "You are editing this report" not in seen["instructions"]


async def test_the_explore_agent_on_a_report_is_not_told_to_edit_it(monkeypatch):
    seen = {}
    _, _, session = _open(
        monkeypatch,
        REPORT_KIND,
        agent=create_agent(_seeing({})),
        explore_agent=create_agent(_seeing(seen), name="Explore"),
    )
    await session.explore_runner.run("How many?")
    assert "edit_report" not in seen["tools"]
    assert "You are editing this report" not in seen["instructions"]


async def test_a_dashboard_with_a_report_of_its_own_offers_the_report_tools(monkeypatch):
    seen = {}
    _, app, session = _open(monkeypatch, DASHBOARD_KIND, agent=create_agent(_seeing(seen)))
    app._editor.set_report({"blocks": [{"text": "Notes"}]})
    assert app._editor.surface != "report"
    await session.runner.run("Hi")
    assert REPORT_TOOLS_SET <= seen["tools"]


async def test_a_chat_offers_its_profiles_extension_tools(monkeypatch):
    seen = {}
    _, _, session = _open(
        monkeypatch,
        CHAT_KIND,
        agent=create_agent(_seeing({})),
        explore_agent=create_explore_agent(_seeing(seen)),
        agent_toolsets=[
            AgentTools(_toolset("chatting"), surfaces=("chat",)),
            AgentTools(_toolset("editing"), surfaces=("dashboard_edit",)),
        ],
    )
    assert session.explore_runner.deps.profile == "chat"
    await session.explore_runner.run("How many?")
    assert "chatting" in seen["tools"] and "editing" not in seen["tools"]


async def test_the_report_assistant_cannot_build_a_dashboard(monkeypatch):
    # T534: asked for a dashboard while editing a report, the assistant had
    # new_dashboard and built one, leaving the report.
    seen = {}
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=create_agent(_seeing(seen)))
    await session.runner.run("Build me a dashboard of the rows")
    assert not seen["tools"] & OTHER_ASSETS
    assert not any(name in seen["instructions"] for name in OTHER_ASSETS)
    assert "create_asset(kind='dashboard')" in seen["instructions"]

    agent = create_agent(scripted(("new_dashboard", {"title": "Rows"})))
    store, app, session = _open(monkeypatch, REPORT_KIND, agent=agent)
    await session.runner.run("Build me a dashboard of the rows")
    (call,) = session.runner.state.tool_calls.values()
    assert call.status == "failed" and "Unknown tool name: 'new_dashboard'" in str(call.error)
    assert app._editor.dashboard.kind == REPORT_KIND
    assert [m.kind for m in store.list_assets("alice", kind=None)] == [REPORT_KIND]


async def test_the_dashboard_assistant_offers_a_report_handover_instead_of_navigation(monkeypatch):
    seen = {}
    _, _, session = _open(monkeypatch, DASHBOARD_KIND, agent=create_agent(_seeing(seen)))
    await session.runner.run("Hi")
    assert not OTHER_ASSETS & seen["tools"]
    assert "create_asset(kind='report')" in seen["instructions"]
    assert "new_dashboard" not in seen["instructions"]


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
