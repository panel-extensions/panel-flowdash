"""The assistant's experimental code mode: scripts calling the dashboard tools, run in Monty."""

import asyncio
import json

import pytest
import yaml

pytest.importorskip("pydantic_ai_harness")
pytest.importorskip("pydantic_monty")

from panel_agents import events as ev
from panel_agents.adapters.pydantic_ai import AgentRunner
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import DashboardOps
from panel_flowdash.agent.assistant import create_agent
from panel_flowdash.agent.code_mode import (
    CODE_MODE_TOOLS,
    ScriptApprovals,
    instructions,
    script_result,
    uses_code_mode,
)
from panel_flowdash.agent.steps import REFUSED
from panel_flowdash.agent.tool_calls import ToolText, _noted
from panel_flowdash.agent.tools import TOOLS, FlowDashDeps, approval_policy

from .test_agent_ops import _editor
from .test_agent_tools import _app, scripted

BUILD = """
a = add_node(component="T/number", name="a")
d = add_node(component="T/doubler", name="d")
c = connect(source="a.value", target="d.value")
place_tile(name="d", width=50)
check = await validate_dashboard()
{"nodes": [a["node"], d["node"]], "connected": c["node"], "ok": check["ok"]}
"""


class Scripts:
    """A model sending each script as a run_code call, then answering with the last result.

    It records the tools and instructions of its first request and every
    result run_code returned, a retry prompt included.
    """

    def __init__(self, *scripts):
        self.scripts = scripts
        self.requests = 0
        self.tools: list[str] = []
        self.instructions = ""
        self.results: list = []

    def respond(self, messages, info):
        self.requests += 1
        if self.requests == 1:
            self.tools = [t.name for t in info.function_tools]
            self.instructions = info.instructions or ""
        parts = [
            p
            for m in messages
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, (ToolReturnPart, RetryPromptPart)) and p.tool_name == "run_code"
        ]
        self.results = [
            p.content if isinstance(p, ToolReturnPart) else p.model_response() for p in parts
        ]
        if len(parts) < len(self.scripts):
            code = self.scripts[len(parts)]
            call = ToolCallPart("run_code", {"code": code}, tool_call_id=f"code-{len(parts)}")
            return ModelResponse(parts=[call])
        return ModelResponse(parts=[TextPart("Done.")])

    async def stream(self, messages, info):
        for i, part in enumerate(self.respond(messages, info).parts):
            if isinstance(part, TextPart):
                yield part.content
            else:
                yield {
                    i: DeltaToolCall(
                        name=part.tool_name,
                        json_args=part.args_as_json_str(),
                        tool_call_id=part.tool_call_id,
                    )
                }

    @property
    def model(self):
        return FunctionModel(self.respond, stream_function=self.stream)


@pytest.fixture
def ops():
    editor = _editor(MemoryAssetStore())
    editor.new_dashboard("Mine")
    yield DashboardOps(editor)
    editor.dispose()


def _runner(ops, scripts, policy=None, **code_mode):
    agent = create_agent(scripts.model, catalogue="none", code_mode=code_mode or True)
    runner = AgentRunner(
        agent,
        ops.editor.edit_history.state,
        deps=FlowDashDeps(ops),
        approval_policy=policy or approval_policy(),
    )
    runner.run_kwargs = {"capabilities": [ScriptApprovals(runner)]}
    return runner


def _decide(state, approved):
    asked = []

    def callback(event):
        if isinstance(event, ev.ApprovalRequested):
            asked.append(event)
            asyncio.get_running_loop().call_soon(
                lambda: state.resolve_approval(event.tool_call_id, approved=approved)
            )

    state.subscribe(callback)
    return asked


async def test_one_script_builds_a_small_dashboard_in_one_step(ops):
    scripts = Scripts(BUILD)
    output = await _runner(ops, scripts).run("Double a number")
    assert output == "Done."
    assert scripts.requests == 2
    assert scripts.results == [{"nodes": ["a", "d"], "connected": "d", "ok": True}]
    dashboard = yaml.safe_load(ops.get_dashboard())
    assert list(dashboard["nodes"]) == ["a", "d"]
    assert dashboard["edges"] == [{"from": "a.value", "to": "d.value"}]
    # One request's edits form one turn, as tool calls' do.
    assert len(dashboard["turns"]) == 1


async def test_the_model_sees_run_code_beside_the_tools_that_stay_tool_calls(ops):
    scripts = Scripts()
    await _runner(ops, scripts).run("Hello")
    assert "run_code" in scripts.tools
    assert not set(scripts.tools) & set(CODE_MODE_TOOLS)
    for name in ("save_dashboard", "delete_dashboard", "share_dashboard", "new_dashboard"):
        assert name in scripts.tools
    assert "Work in code mode" in scripts.instructions
    assert "def add_node(" in scripts.instructions
    assert "class EditResult" in scripts.instructions


async def test_edits_return_what_the_config_check_found(ops):
    scripts = Scripts('add_node(component="T/scaled", config={"factor": 3}, name="s")')
    await _runner(ops, scripts).run("Add one")
    (result,) = scripts.results
    assert result == {"message": "Added node 's'.", "node": "s", "problems": [], "warnings": []}


async def test_a_failed_call_raises_in_the_script_and_the_edits_before_it_stay(ops):
    code = """
add_node(component="T/number", name="a")
try:
    connect(source="a.nope", target="a.value")
except Exception as e:
    caught = str(e)
connect(source="a.nope", target="a.value")
"""
    scripts = Scripts(code, "caught")
    await _runner(ops, scripts).run("Wire it")
    failed, caught = scripts.results
    assert "has no output 'nope'" in failed
    assert "has no output 'nope'" in caught
    assert "a:" in ops.get_dashboard()


async def test_reads_return_their_data_beside_the_fenced_message(ops):
    code = """
add_node(component="T/number", name="a")
p = await preview_dashboard()
v = await validate_dashboard()
d = await list_dashboards()
[p["message"], sorted(p["preview"]), v["issues"], [x["title"] for x in d["dashboards"]]]
"""
    scripts = Scripts(code)
    await _runner(ops, scripts).run("Read it")
    ((message, preview, issues, dashboards),) = scripts.results
    assert message.startswith("The preview") and "<data-" in message
    assert preview and issues == [] and dashboards == ["Mine"]


def test_text_added_to_a_tool_result_keeps_its_data():
    added = ToolText("Added.", node="a") + " It is shown."
    noted = _noted(added, "Copied it.")
    assert noted == "Added. It is shown. Copied it."
    assert noted.data == {"node": "a"}


def test_every_dashboard_tool_is_either_a_script_function_or_a_tool_call():
    tool_calls = {
        "add_web_table",
        "ask_in_report",
        "copy_nodes",
        "create_asset",
        "delete_dashboard",
        "edit_report",
        "export_report",
        "get_report",
        "list_templates",
        "move_nodes",
        "new_dashboard",
        "new_dashboard_from_template",
        "replace_dashboard",
        "report_text",
        "run_pending",
        "save_dashboard",
        "search_web_tables",
        "set_report",
        "share_dashboard",
        "view_dashboard",
    }
    assert not tool_calls & set(CODE_MODE_TOOLS)
    assert tool_calls | set(CODE_MODE_TOOLS) == {func.__name__ for func in TOOLS}


def test_the_instructions_name_only_what_the_run_offers():
    assert "lay out the tiles" in instructions(CODE_MODE_TOOLS)
    text = instructions(("get_dashboard", "add_node", "connect"))
    assert "add the nodes, connect them." in text
    assert "tiles" not in text and "validate" not in text


async def test_a_refusal_stops_a_script():
    assert script_result(ToolText("Added.", node="a")) == {"message": "Added.", "node": "a"}
    with pytest.raises(RuntimeError, match="Refused: not yours"):
        script_result(f"{REFUSED} not yours")


@pytest.mark.parametrize("approved", [True, False])
async def test_a_call_needing_approval_waits_for_the_user_in_the_middle_of_a_script(
    ops, approved, caplog
):
    code = """
add_node(component="T/number", name="a")
try:
    s = add_node(component="T/scaled", name="s")["node"]
except Exception as e:
    s = str(e)
add_node(component="T/doubler", name="d")
s
"""
    scripts = Scripts(code)
    policy = approval_policy(sensitive_components=["T/scaled"], ops=ops)
    runner = _runner(ops, scripts, policy)
    asked = _decide(runner.state, approved)
    await runner.run("Build it")
    assert [(e.tool_name, e.args) for e in asked] == [
        ("add_node", {"component": "T/scaled", "config": None, "name": "s", "description": None})
    ]
    # panel-agents warns when it gives up waiting for the stream to report a request.
    assert "did not report deferred tool calls" not in caplog.text
    (result,) = scripts.results
    text = ops.get_dashboard()
    assert "  d:" in text and "  a:" in text
    if approved:
        assert result == "s" and "  s:" in text
    else:
        assert "denied" in result and "  s:" not in text


async def test_an_approval_the_model_asks_for_itself_is_left_to_the_event_stream(ops):
    agent = create_agent(scripted(("save_dashboard", {})), catalogue="none", code_mode=True)
    runner = AgentRunner(
        agent,
        ops.editor.edit_history.state,
        deps=FlowDashDeps(ops),
        approval_policy=approval_policy(),
    )
    runner.run_kwargs = {"capabilities": [ScriptApprovals(runner)]}
    asked = _decide(runner.state, False)
    await runner.run("Save")
    assert [e.tool_name for e in asked] == ["save_dashboard"]


async def test_a_script_running_too_long_is_stopped(ops):
    scripts = Scripts("while True:\n    pass", "1")
    runner = _runner(ops, scripts, resource_limits={"max_duration_seconds": 0.5})
    assert await runner.run("Spin") == "Done."
    stopped, after = scripts.results
    assert "TimeoutError: feed time limit exceeded" in stopped
    assert after == 1


async def test_a_script_using_too_much_memory_is_stopped(ops):
    scripts = Scripts("x = [0] * 50_000_000\nlen(x)")
    runner = _runner(ops, scripts, resource_limits={"max_memory": 16 * 1024 * 1024})
    assert await runner.run("Grow") == "Done."
    (stopped,) = scripts.results
    assert "MemoryError: memory limit exceeded" in stopped


@pytest.mark.parametrize(
    ("code", "refusal"),
    [
        ("open('/etc/hosts').read()", "PermissionError"),
        ("import pathlib\npathlib.Path('/etc/hosts').read_text()", "PermissionError"),
        ("import os\nos.environ['HOME']", "'os.environ' is not supported"),
        ("import os\nos.getenv('HOME')", "'os.getenv' is not supported"),
        ("import socket", "Cannot resolve imported module `socket`"),
        ("import urllib.request", "Cannot resolve imported module `urllib.request`"),
        ("import subprocess", "Cannot resolve imported module `subprocess`"),
    ],
)
async def test_a_script_cannot_reach_files_the_environment_or_the_network(ops, code, refusal):
    scripts = Scripts(code)
    await _runner(ops, scripts).run("Escape")
    (result,) = scripts.results
    assert refusal in result


async def test_tool_calls_read_the_same_text_without_code_mode(ops):
    agent = create_agent(scripted(("add_node", {"component": "T/number", "name": "a"})))
    runner = AgentRunner(agent, ops.editor.edit_history.state, deps=FlowDashDeps(ops))
    output = await runner.run("Add one")
    assert output == "Done: Added node 'a'."
    assert not uses_code_mode(agent)
    assert uses_code_mode(create_agent(scripted(), code_mode=True))
    result = json.loads(json.dumps(ToolText("Added.", node="a")))
    assert result == "Added."


async def test_the_app_option_gives_the_assistant_code_mode(monkeypatch):
    monkeypatch.setenv("FLOWDASH_AGENT_MODEL", "test")
    store = MemoryAssetStore()
    app = _app(store, monkeypatch, agent_code_mode=True)
    session = app._agent_session
    assert uses_code_mode(session.runner.agent)
    assert not uses_code_mode(_app(store, monkeypatch)._agent_session.runner.agent)
