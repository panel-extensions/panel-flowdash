"""Predictable assistant build plans: blank dashboards by default, open-dashboard guards and port-type fit."""

import logging
from unittest.mock import patch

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
    unsaved_changes,
    unsaved_instructions,
)
from panel_flowdash.asset_store import Permission
from tests._helpers.agent import _app, _resolve, responses, scripted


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
    title="Year Calculator",
    provides=[{"key": "year", "type": "Integer"}],
)
def year_calculator(config):
    config.year = 2023
    return "calc"


@register(
    page=False,
    component=True,
    title="Metric Source",
    provides=[{"key": "value", "type": "Number"}],
)
def metric_source(config):
    config.value = 2023.0
    return "metric"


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
    "P/year": year_control,
    "P/year_calc": year_calculator,
    "P/metric": metric_source,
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
    assert TOOL_LABELS["new_dashboard"]({"title": " Clean Electricity "}) == (
        "Start a blank dashboard Clean Electricity"
    )
    assert TOOL_LABELS["new_dashboard"]({"title": "   "}) == "Start a blank dashboard"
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


async def test_open_dashboard_read_and_check_tools_guard_when_none_open(monkeypatch):
    store = MemoryAssetStore()
    app, ops = _live_app(store, monkeypatch)

    # Open a dashboard with a node, then leave it so the hidden editor still holds stale state.
    existing = store.create_asset("alice", "Existing")
    app._load_dashboard_sync(existing.asset_id, edit=True)
    ops.add_node("T/number", name="stale")
    app._leave_dashboard()
    assert not ops.has_open_dashboard

    # Direct ops calls refuse open-dashboard reads/checks without inspecting the stale canvas.
    with pytest.raises(OperationError, match="No dashboard is open"):
        ops.get_dashboard()
    with pytest.raises(OperationError, match="No dashboard is open"):
        ops.validate()
    with pytest.raises(OperationError, match="No dashboard is open"):
        ops.preview()
    with pytest.raises(OperationError, match="No dashboard is open"):
        await ops.preview_async()
    with pytest.raises(OperationError, match="No dashboard is open"):
        ops.get_report()
    with pytest.raises(OperationError, match="No dashboard is open"):
        ops.report_text()
    with pytest.raises(OperationError, match="No dashboard is open"):
        await ops.export_report()

    # Explicit YAML validation and preview still work standalone when no dashboard is open.
    standalone_yaml = "flowdash: 1\nnodes:\n  n:\n    component: T/number\n"
    assert ops.validate(standalone_yaml) == []
    previewed = await ops.preview_async(standalone_yaml)
    assert previewed["status"] == "ok" and "n" in previewed["nodes"]
    assert "stale" not in previewed["nodes"]

    # Through the agent toolset, each open-dashboard read/check tool reports _NO_OPEN_DASHBOARD;
    # the report's are not offered without a dashboard that has a report.
    for tool_name in ("validate_dashboard", "preview_dashboard"):
        agent = Agent(
            scripted((tool_name, {}), ("get_dashboard", {})),
            deps_type=FlowDashDeps,
            toolsets=[dashboard_toolset()],
        )
        runner = AgentRunner(
            agent, RunState(), deps=FlowDashDeps(ops), approval_policy=approval_policy()
        )
        await runner.run(f"Check {tool_name}")
        failed = [c for c in runner.state.tool_calls.values() if c.status == "failed"]
        assert len(failed) == 1 and failed[0].tool_name == tool_name
        assert "No dashboard is open" in str(failed[0].error)
        assert "new_dashboard" in str(failed[0].error)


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
            (
                "new_dashboard_from_template",
                {"template": "package:table-explorer", "bindings": {}, "title": "Second"},
            ),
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

    # Also refuses two new_dashboard calls in one request.
    agent3 = Agent(
        scripted(
            ("new_dashboard", {"title": "Third"}),
            ("new_dashboard", {"title": "Fourth"}),
        ),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    deps3 = FlowDashDeps(ops)
    runner3 = AgentRunner(
        agent3, app._editor.edit_history.state, deps=deps3, approval_policy=approval_policy()
    )
    _resolve(runner3.state, True)
    deps3.start_request("Make two blank")
    try:
        output3 = await runner3.run("Make two blank")
    finally:
        deps3.end_request()
    assert "Refused: a request makes at most one new dashboard" in output3
    assert len(list(store._all_assets())) == 2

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


def test_standalone_new_dashboard_guards_and_store():
    # Without a store: creates a blank canvas, guards read_only and dirty.
    editor = FlowDash(TYPED_COMPONENTS, notifications=False, include_builtin_components=False)
    ops = DashboardOps(editor)
    try:
        assert ops.new_dashboard() == "Created blank dashboard 'Untitled' and opened it."
        assert editor.dashboard is not None and editor.dashboard.title == "Untitled"

        editor.read_only = True
        with pytest.raises(PermissionError, match="only view"):
            ops.new_dashboard("Blocked")
        editor.read_only = False

        ops.add_node("P/year")
        assert editor.dirty
        with pytest.raises(OperationError, match="unsaved changes"):
            ops.new_dashboard("Blocked")
    finally:
        editor.dispose()

    # With a store: persists and deduplicates titles.
    store = MemoryAssetStore()
    stored_editor = FlowDash(
        TYPED_COMPONENTS,
        store=store,
        user="alice",
        notifications=False,
        include_builtin_components=False,
    )
    stored_ops = DashboardOps(stored_editor)
    try:
        assert stored_ops.new_dashboard("Overview") == (
            "Created blank dashboard 'Overview' and opened it."
        )
        assert stored_ops.new_dashboard("Overview") == (
            "Created blank dashboard 'Overview 2' and opened it."
        )
        assert sorted(a.title for a in store._all_assets()) == ["Overview", "Overview 2"]
    finally:
        stored_editor.dispose()


async def test_standalone_template_does_not_wipe_canvas_or_leak_asset():
    from tests._helpers.templates import COMPONENTS

    store = MemoryAssetStore()
    editor = FlowDash(
        COMPONENTS,
        store=store,
        user="alice",
        notifications=False,
    )
    ops = DashboardOps(editor)
    try:
        ops.add_node("Data/sales", name="existing_sales")
        assert editor.dashboard is None
        assert [i["instance_id"] for i in editor._tile_items] == ["existing_sales"]

        with pytest.raises(OperationError, match="not empty"):
            await ops.new_dashboard_from_template_async(
                "package:table-explorer", {"data": "Data/sales"}, title="Should Not Create"
            )

        assert [i["instance_id"] for i in editor._tile_items] == ["existing_sales"]
        assert list(store._all_assets()) == []
    finally:
        editor.dispose()


async def test_type_mismatch_suggests_compatible_control_and_recovers():
    editor = FlowDash(
        TYPED_COMPONENTS,
        notifications=False,
        include_builtin_components=True,
        authorize_component=lambda entry: entry.app_id != "P/secret_year",
    )
    editor.new_dashboard("Clean Electricity")
    ops = DashboardOps(editor)

    try:
        agent = Agent(
            scripted(
                ("add_node", {"component": "P/snapshot", "name": "snapshot"}),
                ("add_node", {"component": "Widgets/Slider", "name": "slider"}),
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
        assert "P/year_calc" not in message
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

        # When a non-control source mismatches, non-control producers are suggested too.
        ops.disconnect("year.year", "snapshot.year")
        ops.add_node("P/metric", name="metric")
        with pytest.raises(OperationError) as info:
            ops.connect("metric.value", "snapshot.year")
        non_control_msg = str(info.value)
        assert "P/year (year)" in non_control_msg
        assert "P/year_calc (year)" in non_control_msg
        assert "P/secret_year" not in non_control_msg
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


async def test_save_and_reminder_share_one_review_per_model_step(ops, store):
    deps = FlowDashDeps(ops, surface="assistant")
    deps._created.add(ops.editor.dashboard.asset_id)
    agent = create_agent(responses([("get_dashboard", {})]))
    with patch.object(store, "_load_any", wraps=store._load_any) as load:
        await agent.run("What is on the dashboard?", deps=deps)
    assert load.call_count == 2  # One read per response, including the final answer.


async def test_save_prepare_without_open_dashboard_logs_no_error_and_guards_save(
    monkeypatch, caplog
):
    store = MemoryAssetStore()
    existing = store.create_asset("alice", "Existing")
    app, ops = _live_app(store, monkeypatch)
    assert not ops.has_open_dashboard
    assert unsaved_changes(ops) == []

    def make_runner(model):
        agent = Agent(model, deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
        return AgentRunner(
            agent,
            RunState(flush_interval=0),
            deps=FlowDashDeps(ops),
            approval_policy=approval_policy(),
        )

    # Calling save_dashboard without an open dashboard refuses cleanly and logs no prepare error.
    runner = make_runner(responses([("save_dashboard", {})]))
    _resolve(runner.state, True)
    with caplog.at_level(logging.ERROR):
        await runner.run("Save")
    assert [r for r in caplog.records if r.exc_info] == []
    (failed,) = [c for c in runner.state.tool_calls.values() if c.status == "failed"]
    assert "No dashboard is open" in str(failed.error)

    # Opening, editing and saving in the same response asks for approval again with the diff.
    runner2 = make_runner(
        responses(
            [
                ("open_dashboard", {"dashboard_id": existing.asset_id}),
                ("add_node", {"component": "T/number", "name": "num"}),
                ("save_dashboard", {}),
            ],
            [("save_dashboard", {})],
        )
    )
    _resolve(runner2.state, True)
    with caplog.at_level(logging.ERROR):
        output = await runner2.run("Open, edit and save")
    assert [r for r in caplog.records if r.exc_info] == []
    assert f"Saved dashboard '{existing.asset_id}'" in output
    save_approvals = [
        req for req in runner2.state.approvals.values() if req.tool_name == "save_dashboard"
    ]
    assert len(save_approvals) == 2
    assert "It stores:" not in save_approvals[0].description
    assert "It stores:" in save_approvals[1].description
    assert "num" in save_approvals[1].description
    assert not app._has_unsaved_changes()
