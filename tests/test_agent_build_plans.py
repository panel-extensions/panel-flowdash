"""Predictable assistant build plans: blank dashboards by default, open-dashboard guards and port-type fit."""

import pytest

pytest.importorskip("pydantic_ai")

from panel_agents import RunState
from panel_agents.adapters.pydantic_ai import AgentRunner
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import FlowDash, MemoryAssetStore, register
from panel_flowdash.agent import DashboardOps, OperationError
from panel_flowdash.agent.assistant import INSTRUCTIONS, create_agent
from panel_flowdash.agent.chrome import TOOL_LABELS
from panel_flowdash.agent.live import LiveDashboardOps
from panel_flowdash.agent.tools import (
    FlowDashDeps,
    approval_policy,
    dashboard_toolset,
    unsaved_instructions,
)
from panel_flowdash.asset_store import Permission

from .test_agent_tools import _app, _resolve, scripted


@register(
    page=False,
    component=True,
    sidebar=True,
    title="Generic Slider",
    provides=[{"key": "selected", "type": "Number"}],
)
def generic_slider(config):
    config.selected = 2023.0
    return "slider"


@register(
    page=False,
    component=True,
    sidebar=True,
    title="Year Control",
    provides=[{"key": "year", "type": "Integer"}],
)
def year_control(config):
    config.year = 2023
    return "year"


@register(
    page=False,
    component=True,
    sidebar=True,
    title="Secret Year",
    provides=[{"key": "year", "type": "Integer"}],
)
def secret_year(config):
    config.year = 2023
    return "secret"


@register(
    page=False,
    component=True,
    title="Year Snapshot",
    requires=[{"key": "year", "type": "Integer", "required": False}],
    provides=[{"key": "rows", "type": "DataFrame"}],
)
def year_snapshot(config):
    return "snapshot"


@register(
    page=False,
    component=True,
    title="Threshold View",
    requires=[{"key": "threshold", "type": "Number", "required": False}],
)
def threshold_view(config):
    return "threshold"


@register(
    page=False,
    component=True,
    title="Custom Sink",
    requires=[{"key": "payload", "type": "CustomPayload", "required": False}],
)
def custom_sink(config):
    return "custom"


TYPED_COMPONENTS = {
    "P/slider": generic_slider,
    "P/year": year_control,
    "P/secret_year": secret_year,
    "P/snapshot": year_snapshot,
    "P/threshold": threshold_view,
    "P/custom": custom_sink,
}


def _parts(messages, kind):
    return [
        part
        for msg in messages
        if isinstance(msg, ModelRequest)
        for part in msg.parts
        if isinstance(part, kind)
    ]


def _live_app(store, monkeypatch, **params):
    app = _app(store, monkeypatch, **params)
    ops = LiveDashboardOps(app)

    async def open_now(asset_id):
        app._load_dashboard_sync(asset_id, edit=True)
        return ops.get_dashboard()

    monkeypatch.setattr(ops, "open_dashboard_async", open_now)
    return app, ops


async def test_instructions_and_tool_docs_define_blank_default_and_port_fit():
    seen = {}

    def respond(messages, info):
        seen["instructions"] = info.instructions or ""
        seen["tools"] = {tool.name: tool.description or "" for tool in info.function_tools}
        return ModelResponse(parts=[TextPart("ok")])

    editor = FlowDash(TYPED_COMPONENTS, notifications=False, include_builtin_components=False)
    try:
        agent = create_agent(FunctionModel(respond))
        await agent.run("Build a new dashboard", deps=FlowDashDeps(DashboardOps(editor)))
    finally:
        editor.dispose()

    instructions = seen["instructions"]
    assert "new_dashboard" in instructions
    assert "clearly fits" in instructions
    assert "Before calling add_node" in instructions
    assert "not number into int" in instructions
    assert "new_dashboard" in seen["tools"]
    assert "Prefer a blank dashboard" in " ".join(seen["tools"]["list_templates"].split())
    assert "clearly fit" in " ".join(seen["tools"]["new_dashboard_from_template"].split())
    assert "Requires an open dashboard" in " ".join(seen["tools"]["add_node"].split())
    assert approval_policy().requires_approval("new_dashboard", {"title": "Clean Electricity"})
    assert TOOL_LABELS["new_dashboard"]({"title": "Clean Electricity"}) == (
        "Start a blank dashboard Clean Electricity"
    )
    assert TOOL_LABELS["new_dashboard"]({}) == "Start a blank dashboard"
    assert "new_dashboard" in INSTRUCTIONS


async def test_add_node_without_open_dashboard_refuses_then_blank_create_recovers(monkeypatch):
    store = MemoryAssetStore()
    app, ops = _live_app(store, monkeypatch)
    assert not ops.has_open_dashboard

    agent = Agent(
        scripted(
            ("add_node", {"component": "T/number", "name": "base"}),
            ("new_dashboard", {"title": "Clean Electricity"}),
            ("add_node", {"component": "T/number", "name": "base"}),
        ),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    deps = FlowDashDeps(ops)
    runner = AgentRunner(
        agent,
        app._editor.edit_history.state,
        deps=deps,
        approval_policy=approval_policy(),
    )
    _resolve(runner.state, True)

    deps.start_request("Build Clean Electricity")
    try:
        output = await runner.run("Build Clean Electricity")
    finally:
        deps.end_request()

    assert output == "Done: Added node 'base'."
    failed = [c for c in runner.state.tool_calls.values() if c.status == "failed"]
    assert len(failed) == 1 and failed[0].tool_name == "add_node"
    retry_text = str(failed[0].error)
    assert "No dashboard is open" in retry_text
    assert "new_dashboard" in retry_text
    assert "open_dashboard" in retry_text
    assert "new_dashboard_from_template" in retry_text

    assert app._current_dashboard is not None
    assert app._current_dashboard.title == "Clean Electricity"
    assert [i["instance_id"] for i in app._editor._tile_items] == ["base"]
    assert "Clean Electricity" in unsaved_instructions(deps)


async def test_get_dashboard_without_open_dashboard_guides_without_retry(monkeypatch):
    store = MemoryAssetStore()
    _, ops = _live_app(store, monkeypatch)

    agent = Agent(
        scripted(("get_dashboard", {})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    runner = AgentRunner(
        agent,
        RunState(),
        deps=FlowDashDeps(ops),
        approval_policy=approval_policy(),
    )
    output = await runner.run("What is open?")

    assert "No dashboard is open" in output
    assert "new_dashboard" in output
    assert "open_dashboard" in output
    assert [c.status for c in runner.state.tool_calls.values()] == ["success"]
    returns = _parts(runner.messages, ToolReturnPart)
    assert len(returns) == 1
    assert "No dashboard is open" in str(returns[0].content)


async def test_new_dashboard_guards_approval_limit_unsaved_viewer_and_titles(monkeypatch):
    store = MemoryAssetStore()
    app, ops = _live_app(store, monkeypatch)

    # Denied approval creates nothing.
    agent = Agent(
        scripted(("new_dashboard", {"title": "Rejected"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    runner = AgentRunner(
        agent, RunState(), deps=FlowDashDeps(ops), approval_policy=approval_policy()
    )
    _resolve(runner.state, False)
    await runner.run("Create one")
    assert app._current_dashboard is None
    assert list(store._all_assets()) == []

    # One new dashboard per request (shared across new_dashboard and new_dashboard_from_template).
    agent2 = Agent(
        scripted(
            ("new_dashboard", {"title": "First"}),
            ("new_dashboard", {"title": "Second"}),
        ),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    deps = FlowDashDeps(ops)
    runner2 = AgentRunner(
        agent2, app._editor.edit_history.state, deps=deps, approval_policy=approval_policy()
    )
    _resolve(runner2.state, True)
    deps.start_request("Make two")
    try:
        output = await runner2.run("Make two")
    finally:
        deps.end_request()
    assert "Refused: a request makes at most one new dashboard" in output
    assert len(list(store._all_assets())) == 1

    # Refused when the open dashboard has unsaved changes.
    ops.add_node("T/number")
    with pytest.raises(OperationError, match="unsaved changes"):
        await ops.new_dashboard_async("Another")
    ops.save()

    # Duplicate title gets deduplicated; bad title refused.
    created = await ops.new_dashboard_async("First")
    assert "First 2" in created
    with pytest.raises(OperationError, match="at most"):
        await ops.new_dashboard_async("x" * 300)
    with pytest.raises(OperationError, match="control"):
        await ops.new_dashboard_async("Bad\x00title")

    # Viewer of another user's dashboard cannot create a new dashboard from it.
    theirs = store.create_asset("bob", "Bob's")
    store.set_permission(theirs.asset_id, Permission(allow_users={"alice"}))
    app._load_dashboard_sync(theirs.asset_id, edit=False)
    with pytest.raises(PermissionError, match="only view"):
        await ops.new_dashboard_async("Mine")


async def test_type_mismatch_suggests_compatible_control_and_recovers():
    editor = FlowDash(
        TYPED_COMPONENTS,
        notifications=False,
        include_builtin_components=False,
        authorize_component=lambda entry: entry.app_id != "P/secret_year",
    )
    editor.new_dashboard("Clean Electricity")
    ops = DashboardOps(editor)

    try:
        agent = Agent(
            scripted(
                ("add_node", {"component": "P/snapshot", "name": "snapshot"}),
                ("add_node", {"component": "P/slider", "name": "slider"}),
                ("connect", {"source": "slider.selected", "target": "snapshot.year"}),
                ("remove_node", {"name": "slider"}),
                ("add_node", {"component": "P/year", "name": "year"}),
                ("connect", {"source": "year.year", "target": "snapshot.year"}),
            ),
            deps_type=FlowDashDeps,
            toolsets=[dashboard_toolset()],
        )
        runner = AgentRunner(
            agent,
            editor.edit_history.state,
            deps=FlowDashDeps(ops),
            approval_policy=approval_policy(),
        )
        output = await runner.run("Filter snapshot by year")
        assert output == "Done: Connected year.year to snapshot.year."

        failed = [c for c in runner.state.tool_calls.values() if c.status == "failed"]
        assert len(failed) == 1 and failed[0].tool_name == "connect"
        message = str(failed[0].error)
        assert "Type mismatch" in message
        assert "P/year (year)" in message
        assert "P/secret_year" not in message
        assert "before calling add_node" in message

        assert {i["instance_id"] for i in editor._tile_items} == {"snapshot", "year"}
        assert len(editor.graph.edges) == 1
        edge = editor.graph.edges[0]
        assert (edge["source"], edge["source_port"], edge["target"], edge["target_port"]) == (
            "year",
            "year",
            "snapshot",
            "year",
        )
    finally:
        editor.dispose()


def test_type_mismatch_without_matching_component_and_valid_subtype():
    editor = FlowDash(
        TYPED_COMPONENTS,
        notifications=False,
        include_builtin_components=False,
    )
    editor.new_dashboard("Types")
    ops = DashboardOps(editor)
    try:
        ops.add_node("P/year", name="year")
        ops.add_node("P/threshold", name="threshold")
        ops.add_node("P/custom", name="custom")

        # Integer -> Number is a valid subtype connection.
        ops.connect("year.year", "threshold.threshold")

        # Integer -> CustomPayload has no matching component; still gives the port-check hint.
        with pytest.raises(OperationError) as info:
            ops.connect("year.year", "custom.payload")
        text = str(info.value)
        assert "Type mismatch" in text
        assert "list_components" in text
        assert "before calling add_node" in text
    finally:
        editor.dispose()
