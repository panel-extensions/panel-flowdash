"""The assistant on a standalone report: it edits the report and never builds a dashboard."""

import asyncio

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import FlowDash, MemoryAssetStore, register
from panel_flowdash.agent import DashboardOps, FlowDashDeps
from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.config_check import CheckWarning
from panel_flowdash.report import turn_outputs

from .test_agent_tools import WITH_FETCH, _app, _resolve, scripted


@register(page=False, component=True, sidebar=True, title="Sidebar control")
def _sidebar_control(config):
    return "control"


@register(
    page=False,
    component=True,
    title="Warn sink",
    requires=[{"key": "table", "type": "str", "required": False}],
    check_config=lambda _cfg, _in: [CheckWarning("missing title")],
)
def _warn_sink(config):
    return "warn"


REPORT_COMPONENTS = {
    **WITH_FETCH,
    "P/control": _sidebar_control,
    "P/warn_sink": _warn_sink,
}


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)


def _seeing(seen):
    """A model that notes the tools and instructions of its request, and answers."""

    def model(messages, info):
        seen["tools"] = {tool.name for tool in info.function_tools}
        seen["instructions"] = info.instructions or ""
        return ModelResponse(parts=[TextPart("ok")])

    async def stream(messages, info):
        model(messages, info)
        yield "ok"

    return FunctionModel(model, stream_function=stream)


def _open(monkeypatch, kind, **agents):
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Notes", kind=kind)
    app = _app(store, monkeypatch, components=REPORT_COMPONENTS, **agents)
    app._load_dashboard_sync(model.asset_id)
    return store, app, app._agent_session


async def test_switching_assets_restores_each_drawer_and_its_model_history(monkeypatch):
    requests = []

    async def stream(messages, info):
        requests.append(str(messages))
        yield "Noted."

    store, app, session = _open(
        monkeypatch, DASHBOARD_KIND, agent=create_agent(FunctionModel(stream_function=stream))
    )
    first = app._current_dashboard.asset_id
    second = store.create_asset("alice", "Weekly", kind=REPORT_KIND).asset_id
    drawer = session.drawer
    await session.runner.run("Dashboard question")
    first_runs = set(drawer.state.runs)
    assert first_runs
    app._load_dashboard_sync(second)
    assert not drawer.state.runs and not drawer.state.items
    await session.runner.run("Report question")
    assert "Dashboard question" not in requests[-1]
    app._load_dashboard_sync(first)
    assert set(drawer.state.runs) == first_runs
    await session.runner.run("Follow up")
    assert "Dashboard question" in requests[-1] and "Report question" not in requests[-1]


async def test_a_pending_approval_is_only_visible_in_its_workspace(monkeypatch):
    agent = create_agent(scripted(("create_asset", {"kind": REPORT_KIND})))
    store, app, session = _open(monkeypatch, DASHBOARD_KIND, agent=agent)
    first = app._current_dashboard.asset_id
    second = store.create_asset("alice", "Weekly", kind=REPORT_KIND).asset_id
    state = session.drawer.state
    waiting = asyncio.Event()
    state.param.watch(lambda e: waiting.set() if e.new else None, "pending_approvals")
    task = asyncio.create_task(session.runner.run("Make a report"))
    await waiting.wait()
    (request,) = state.pending_approvals
    app._load_dashboard_sync(second)
    assert not state.pending_approvals and not session.drawer.open
    app._load_dashboard_sync(first)
    assert state.pending_approvals == [request]
    state.resolve_approval(request.tool_call_id, approved=False)
    await task
    assert not state.pending_approvals


async def test_an_inflight_response_stays_with_its_workspace(monkeypatch):
    started, finish = asyncio.Event(), asyncio.Event()

    async def stream(messages, info):
        started.set()
        await finish.wait()
        yield "Dashboard answer"

    store, app, session = _open(
        monkeypatch, DASHBOARD_KIND, agent=create_agent(FunctionModel(stream_function=stream))
    )
    first = app._current_dashboard.asset_id
    second = store.create_asset("alice", "Weekly", kind=REPORT_KIND).asset_id
    task = asyncio.create_task(session.runner.run("Dashboard question"))
    await started.wait()
    app._load_dashboard_sync(second)
    finish.set()
    await task
    assert not session.drawer.state.items and not session.runner.messages
    app._load_dashboard_sync(first)
    assert session.drawer.state.items and "Dashboard answer" in str(session.runner.messages)


@pytest.mark.parametrize(
    "source,target", [(REPORT_KIND, DASHBOARD_KIND), (DASHBOARD_KIND, REPORT_KIND)]
)
async def test_declining_a_handover_keeps_the_workspace(monkeypatch, source, target):
    agent = create_agent(scripted(("create_asset", {"kind": target, "from_current": False})))
    store, app, session = _open(monkeypatch, source, agent=agent)
    _resolve(session.runner.state, False)
    await session.runner.run("Start a new asset")
    assert session.runner.state.approvals
    assert not store.list_assets("alice", kind=target)
    assert app._current_dashboard.kind == source


async def test_what_a_report_session_builds_is_shown_in_the_report(monkeypatch):
    # Asked for a chart, the agent adds a source and a view, as on a dashboard.
    agent = create_agent(
        scripted(
            ("add_node", {"component": "P/srca", "name": "rows"}),
            ("add_node", {"component": "P/sink", "name": "table"}),
            ("connect", {"source": "rows.text", "target": "table.table"}),
        )
    )
    store, app, session = _open(monkeypatch, REPORT_KIND, agent=agent)
    await session.runner.run("Show the rows")
    calls = list(session.runner.state.tool_calls.values())
    assert [c.error for c in calls] == [None, None, None]
    editor = app._editor
    ids = {node: iid for iid, node in session.ops._names().items()}
    # The view is in the report; the source stays on the Dataflow canvas.
    assert [block.get("node") for block in editor.report["blocks"]] == [ids["table"]]
    assert "The report shows it" in str(calls[1].result)
    assert "The report shows it" not in str(calls[0].result)
    # Still the one report, and no dashboard was made.
    assert editor.dashboard.kind == REPORT_KIND
    assert [m.kind for m in store.list_assets("alice", kind=None)] == [REPORT_KIND]


@pytest.mark.parametrize("kind", [REPORT_KIND, DASHBOARD_KIND])
async def test_the_agent_is_told_it_edits_a_report_and_has_no_tile_tools(monkeypatch, kind):
    seen = {}
    _, _, session = _open(monkeypatch, kind, agent=create_agent(_seeing(seen)))
    await session.runner.run("Hi")
    report = kind == REPORT_KIND
    assert ("The open asset is the report 'Notes'" in seen["instructions"]) is report
    assert ("place_tile" in seen["tools"]) is not report
    assert ("arrange_tiles" in seen["tools"]) is not report
    assert "add_node" in seen["tools"]
    # A dashboard without a report of its own is not offered the report's tools.
    assert ({"edit_report", "set_report"} <= seen["tools"]) is report


async def test_an_explore_agent_is_not_told_about_the_report(monkeypatch):
    seen = {}
    _, _, session = _open(
        monkeypatch,
        REPORT_KIND,
        agent=create_agent("test"),
        explore_agent=create_explore_agent(_seeing(seen)),
    )
    await session.explore_runner.run("How many rows?")
    assert "The open report is 'Notes'" in seen["instructions"]
    assert "The open asset is the report" not in seen["instructions"]


async def test_answering_a_pending_question_in_a_report_does_not_duplicate_blocks(monkeypatch):
    pending = []
    agent = create_agent(
        scripted(
            ("run_pending", lambda _results: {"turn": pending[0]}),
            ("add_node", {"component": "P/srca", "name": "rows"}),
            ("add_node", {"component": "P/sink", "name": "table"}),
            ("connect", {"source": "rows.text", "target": "table.table"}),
        )
    )
    _, app, session = _open(monkeypatch, REPORT_KIND, agent=agent)
    turn = app._editor.ask_in_report("Show me the table?")
    pending.append(turn)

    _resolve(session.runner.state, True)
    await session.runner.run("Answer the pending question")
    calls = list(session.runner.state.tool_calls.values())
    assert [c.error for c in calls] == [None, None, None, None]
    editor = app._editor
    ids = {node: iid for iid, node in session.ops._names().items()}
    assert editor.report["blocks"] == [{"turn": turn}]
    assert turn_outputs(editor, turn) == [ids["table"]]
    assert "new last block" not in str(calls[2].result)


def test_plain_dashboard_ops_sync_add_node_shows_only_views_in_report():
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Notes", kind=REPORT_KIND)
    editor = FlowDash(
        components=REPORT_COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        store=store,
        user="alice",
    )
    try:
        editor.load_model(model)
        ops = DashboardOps(editor)
        ops.add_node("P/srca", name="rows")
        assert not ops.last_report_block
        ops.add_node("T/query", name="filtered")
        assert not ops.last_report_block
        ops.add_node("P/control", name="picker")
        assert not ops.last_report_block
        ops.add_node("P/sink", name="table")
        assert ops.last_report_block
        ids = {node: iid for iid, node in ops._names().items()}
        assert [block.get("node") for block in editor.report["blocks"]] == [ids["table"]]
    finally:
        editor.dispose()


async def test_plain_dashboard_ops_agent_adds_view_block_in_report():
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Notes", kind=REPORT_KIND)
    editor = FlowDash(
        components=REPORT_COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        store=store,
        user="alice",
    )
    try:
        editor.load_model(model)
        ops = DashboardOps(editor)
        agent = create_agent(
            scripted(
                ("add_node", {"component": "P/srca", "name": "rows"}),
                ("add_node", {"component": "T/query", "name": "filtered"}),
                ("add_node", {"component": "P/sink", "name": "table"}),
            )
        )
        await agent.run("Show the rows", deps=FlowDashDeps(ops))
        ids = {node: iid for iid, node in ops._names().items()}
        assert [block.get("node") for block in editor.report["blocks"]] == [ids["table"]]
    finally:
        editor.dispose()


async def test_explore_ops_leaves_its_scratch_report_untouched(monkeypatch):
    explore_agent = create_explore_agent(
        scripted(("add_node", {"component": "P/sink", "name": "table"}))
    )
    _, app, session = _open(
        monkeypatch,
        REPORT_KIND,
        agent=create_agent("test"),
        explore_agent=explore_agent,
    )
    await session.explore_runner.run("Show the table")
    calls = list(session.explore_runner.state.tool_calls.values())
    assert [c.error for c in calls] == [None]
    assert session.explorations.editor.is_report
    assert (session.explorations.editor.report or {}).get("blocks", []) == []
    assert (app._editor.report or {}).get("blocks", []) == []
    assert "The report shows it" not in str(calls[0].result)


async def test_set_report_only_agent_names_set_report_not_edit_report():
    seen = {}
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Notes", kind=REPORT_KIND)
    editor = FlowDash(store=store, user="alice", notifications=False)
    try:
        editor.load_model(model)
        agent = create_agent(
            _seeing(seen),
            tools=("set_report",),
            default_instructions=False,
            catalogue="none",
        )
        await agent.run("Hi", deps=FlowDashDeps(DashboardOps(editor)))
    finally:
        editor.dispose()
    assert "The open asset is the report 'Notes'" in seen["instructions"]
    assert "write\nabout it with set_report." in seen["instructions"]
    assert "add_node" not in seen["instructions"]


async def test_warning_without_trailing_period_punctuates_report_block_note(monkeypatch):
    agent = create_agent(scripted(("add_node", {"component": "P/warn_sink", "name": "table"})))
    _, _, session = _open(monkeypatch, REPORT_KIND, agent=agent)
    await session.runner.run("Add a table")
    (call,) = session.runner.state.tool_calls.values()
    assert call.error is None
    assert (
        "missing title. The report shows it in a new last block; move it with edit_report."
        in str(call.result)
    )
