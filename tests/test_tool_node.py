"""Tool nodes: binding arguments to inputs, approval per run, the audit log, caps and the cache."""

import asyncio

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("panel_agents")

from panel_agents import ApprovalRule

from panel_flowdash import tool_node
from panel_flowdash.ai import ModelEntry, UsageLedger
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.audit import AuditTrail
from panel_flowdash.editor import FlowDash
from panel_flowdash.model_node import ModelService
from panel_flowdash.tool_node import (
    CONTEXT_KEY,
    NodeTool,
    Tool,
    ToolResult,
    ToolService,
    bind_arguments,
    call_key,
    function_schema,
    register_tool,
)
from tests._helpers.tool_node import ME, TOOL, Calls, Genes, _service, _tools

# Only stops a hang in a wait below; no test comes near it.
pytestmark = pytest.mark.timeout(300)


@pytest.fixture(autouse=True)
def clear_cache():
    tool_node._CACHE.clear()
    tool_node._MCP_TOOLS.clear()
    yield
    tool_node._CACHE.clear()
    tool_node._MCP_TOOLS.clear()


@pytest.fixture
def calls():
    return Calls()


def _editor(service, **config):
    config = {"tool": "count", "arguments": {"data": "{{ data }}"}, **config}
    editor = FlowDash(
        {"Demo/genes": Genes},
        notifications=False,
        include_builtin_components=True,
        context={CONTEXT_KEY: service},
    )
    source = editor.add_component("Demo/genes", position=(0, 0))
    node = editor.add_component(TOOL, config=config, position=(320, 0))
    editor.connect(source, "rows", node, "data")
    return editor, source, node


def _tool(editor, node) -> Tool:
    return editor._component_instances[node]


async def _until(check, run=None):
    """Wait until *check* holds, failing at once if *run* ends before it does.

    There is no deadline to miss on a slow machine: a run that finishes without
    getting there fails the test, and a hang is stopped by the module's timeout.
    """
    while not check():
        if run is not None and run.done():
            run.result()
            pytest.fail("the run finished before the condition held")
        await asyncio.sleep(0.01)


def test_a_placeholder_alone_takes_the_input_itself():
    df = pd.DataFrame({"gene": ["EGFR", "MET"]})
    inputs = {"data": df, "context": "lung", "value": {"n": 3}}
    args, missing = bind_arguments(
        {
            "table": "{{ data }}",
            "genes": "{{ data.gene }}",
            "q": "genes in {{ context }}",
            "n": "{{ value.n }}",
            "k": 5,
        },
        inputs,
    )
    assert args["table"] is df and args["genes"] == ["EGFR", "MET"]
    assert args["q"] == "genes in lung" and args["n"] == 3 and args["k"] == 5
    assert missing == ()


def test_an_mcp_tool_gets_a_table_as_records():
    df = pd.DataFrame({"gene": ["EGFR"], "hr": [1.5]})
    args, _ = bind_arguments({"rows": "{{ data }}"}, {"data": df}, json_only=True)
    assert args == {"rows": [{"gene": "EGFR", "hr": 1.5}]}


def test_an_unconnected_input_is_reported_missing():
    args, missing = bind_arguments({"table": "{{ data }}", "q": "{{ context }}!"}, {})
    assert missing == ("data", "context") and args["table"] is None


def test_the_schema_is_read_from_the_signature_without_ctx():
    def leiden(data: pd.DataFrame, resolution: float = 1.0, ctx=None):
        """Cluster rows."""

    schema = function_schema(leiden)
    assert schema["required"] == ["data"]
    assert schema["properties"]["resolution"] == {"type": "number", "default": 1.0}
    assert "ctx" not in schema["properties"]
    assert "from an input" in schema["properties"]["data"]["description"]


def test_register_tool_adds_a_tool_every_session_offers():
    @register_tool(result="text", approval=True, title="Greet")
    def greet(name: str) -> str:
        """Say hello."""
        return f"hello {name}"

    try:
        info = ToolService().info("greet")
        assert info.title == "Greet" and info.description == "Say hello."
        assert info.approval and info.result == "text"
        assert info.schema["required"] == ["name"]
        with pytest.raises(ValueError, match="mcp_"):
            register_tool(greet, name="mcp_x__greet")
    finally:
        tool_node.unregister_tool("greet")
    assert ToolService().info("greet") is None


def test_the_stored_key_follows_the_tool_and_the_tables_contents():
    df = pd.DataFrame({"a": [1, 2]})
    key = call_key("count", {"data": df})
    assert key == call_key("count", {"data": df.copy()})
    assert key != call_key("count", {"data": df.assign(a=[1, 3])})
    assert key != call_key("other", {"data": df})


def test_arrow_chunk_boundaries_do_not_change_the_stored_key():
    pa = pytest.importorskip("pyarrow")
    rows = pa.table({"n": [1, 2]})
    chunks = pa.concat_tables([rows.slice(0, 1), rows.slice(1)])
    assert call_key("rows", {"data": rows}) == call_key("rows", {"data": chunks})


@pytest.mark.parametrize("backend", ["pandas", "polars", "pyarrow", "narwhals"])
async def test_frame_contents_determine_staleness_in_one_node(backend):
    pytest.importorskip(backend)

    def frame(values):
        return _in_memory_table(backend, {"n": values})

    def rows(data):
        return len(data)

    service = _service({"rows": NodeTool("rows", rows, "Rows")})
    editor, _, node = _editor(service, tool="rows", arguments={"data": "{{ value }}"})
    tool = _tool(editor, node)
    values = [0] * 2001
    tool.value = frame(values)
    assert (await tool.run()).value == len(values)
    tool.value = frame(values)
    assert not tool.stale
    for number in (1, 2):
        values[1000] = number
        tool.value = frame(values)
        assert tool.stale
    assert not tool_node._CACHE


async def test_a_frame_without_a_content_export_can_run_but_has_no_reusable_key():
    pl = pytest.importorskip("polars")
    frame = pl.DataFrame({"n": [object()]}, schema={"n": pl.Object})
    service = _service({"rows": NodeTool("rows", lambda data: len(data), "Rows")})
    editor, _, node = _editor(service, tool="rows", arguments={"data": "{{ value }}"})
    tool = _tool(editor, node)
    tool.value = frame
    assert (await tool.run()).value == 1
    assert not tool.stale
    assert call_key("rows", {"data": frame}, service.scope("rows")) != tool.key()
    tool.value = frame.clone()
    assert tool.stale


@pytest.mark.filterwarnings("default:.*LazyFrame")
@pytest.mark.parametrize("kind", ["object", "polars", "narwhals"])
def test_an_address_in_repr_cannot_outlive_the_input_revision(kind):
    """Treat schema warnings as warnings: an exception would itself force a new key."""
    value = object()
    if kind != "object":
        value = pytest.importorskip("polars").DataFrame({"n": [1]}).lazy()
        if kind == "narwhals":
            value = pytest.importorskip("narwhals").from_native(value)
    args = {"data": value}
    assert call_key("rows", args, input_token="a") != call_key("rows", args, input_token="b")


@pytest.mark.parametrize("kind", ["object", "array", "pandas", "polars"])
async def test_identical_repr_does_not_keep_an_old_result_fresh(kind):
    class Reading:
        def __init__(self, number):
            self.number = number

        def __repr__(self):
            return "Reading(...)"

    def value(number):
        if kind == "object":
            return Reading(number)
        values = np.zeros(2001, dtype=int)
        values[1000] = number
        return values if kind == "array" else pytest.importorskip(kind).Series(values)

    def read(data):
        return data.number if kind == "object" else int(data[1000])

    service = _service({"read": NodeTool("read", read, "Read")})
    editor, _, node = _editor(service, tool="read", arguments={"data": "{{ value }}"})
    tool = _tool(editor, node)
    tool.value = value(1)
    assert (await tool.run()).value == 1
    assert not tool.stale
    tool.value = value(2)
    assert tool.stale
    assert (await tool.run()).value == 2


@pytest.mark.parametrize("kind", ["array", "series", "polars"])
async def test_large_inputs_run_in_each_editor(kind):
    def middle(data):
        return int(data[1000, 0] if kind == "polars" else data[1000])

    tools = {"middle": NodeTool("middle", middle, "Middle")}
    for number in (1, 2):
        values = np.zeros(2001, dtype=int)
        values[1000] = number
        if kind == "series":
            values = pd.Series(values)
        elif kind == "polars":
            values = pytest.importorskip("polars").DataFrame({"n": values})
        editor, _, node = _editor(
            _service(tools), tool="middle", arguments={"data": "{{ value }}"}
        )
        tool = _tool(editor, node)
        tool.value = values
        assert tool.result is None
        assert (await tool.run()).value == number
    assert not tool_node._CACHE


@pytest.mark.parametrize(
    "value",
    [
        pd.DataFrame({"n": [1]}),
        pd.Timestamp("2026-01-01"),
        np.float64(1.0),
        (1, 2),
        {1: "number"},
        [float("nan")],
        {"nested": [float("inf")]},
    ],
)
async def test_non_json_inputs_never_share_even_when_equal(value):
    calls = []

    def count(data):
        calls.append(data)
        return len(calls)

    for expected in (1, 2):
        service = _service({"count": NodeTool("count", count, "Count")})
        editor, _, node = _editor(service, arguments={"data": "{{ value }}"})
        tool = _tool(editor, node)
        tool.value = value
        assert (await tool.run()).value == expected


async def test_only_identical_ordered_json_arguments_share_between_editors():
    calls = []

    def count(**kwargs):
        calls.append(kwargs)
        return len(calls)

    async def run(arguments, expected, *, hit=False):
        service = _service({"count": NodeTool("count", count, "Count")})
        editor, _, node = _editor(service, arguments=arguments)
        tool = _tool(editor, node)
        assert tool.result == (expected if hit else None)
        assert (await tool.run()).value == expected

    nested = {"a": None, "b": [True, 1, 2.5]}
    await run({"name": "one", "data": [nested]}, 1)
    await run({"name": "one", "data": [nested.copy()]}, 1, hit=True)
    await run({"data": [nested], "name": "one"}, 2)
    await run({"name": "one", "data": [dict(reversed(nested.items()))]}, 3)
    await run({"name": "one", "data": [[["a", None], ["b", [True, 1, 2.5]]]]}, 4)
    await run({"name": "two", "data": [nested]}, 5)


async def test_context_tools_share_only_for_the_exact_tool_and_model_users():
    calls = []

    def who(ctx):
        calls.append(ctx.person)
        return len(calls)

    async def run(user, person):
        service = _service(
            {"who": NodeTool("who", who, "Who")}, user=user, models=ModelService(user=person)
        )
        editor, _, node = _editor(service, tool="who", arguments={})
        return (await _tool(editor, node).run()).value

    assert await run("alice", "A") == 1
    assert await run("alice", "A") == 1
    assert await run("alice", "a") == 2
    assert await run("alice ", "a") == 3
    assert await run("alice ", None) == 4
    assert await run("alice ", "") == 5


async def test_running_publishes_the_table_and_audits_the_call(calls):
    audited = []
    editor, _source, node = _editor(_service(_tools(calls), audited))
    tool = _tool(editor, node)
    assert tool.__flowdash_preview__() == "Count rows: not run yet."
    result = await tool.run()
    assert result.kind == "table" and list(tool.table["n"]) == [2, 1]
    assert "kind" in tool.text and tool.result is tool.table
    assert calls.args[0]["data"].equals(editor._component_instances[_source].rows())
    assert tool.output["kind"] == "table" and tool.output["value"]["columns"] == ["kind", "n"]
    [entry] = audited
    assert entry["kind"] == "tool_call" and entry["tool"] == "count"
    assert entry["status"] == "success" and entry["source"] == "tool_node"
    assert entry["node"] and entry["args"]["label"] == "n"
    assert "Count rows ran at" in tool._caption.object and f"for {ME}" in tool._caption.object
    assert "Call success" in tool._log.object


async def test_a_change_of_input_marks_the_result_stale_until_it_runs_again(calls):
    editor, source, node = _editor(_service(_tools(calls)))
    tool = _tool(editor, node)
    await tool.run()
    editor._component_instances[source].subtype = "a"
    assert tool.stale and tool._stale_bar.visible
    assert tool.__flowdash_preview__().startswith("Stale: inputs changed.")
    await tool.run()
    assert not tool.stale and list(tool.table["n"]) == [2]
    editor._component_instances[source].subtype = "All"
    # A DataFrame has a stored key, but going back cannot retrieve it from the shared cache.
    assert tool.stale and len(calls.args) == 2
    await tool.run()
    assert not tool.stale and list(tool.table["n"]) == [2, 1] and len(calls.args) == 3


async def test_the_result_kind_picks_the_port_the_result_goes_to(calls):
    editor, _source, node = _editor(_service(_tools(calls)))
    tool = _tool(editor, node)
    await tool.run()
    assert tool.table is not None
    tool.result_kind = "text"
    assert tool.table is None and '"kind"' in tool.text


async def test_running_again_calls_the_tool_even_with_a_cached_result(calls):
    def size(kinds):
        calls.args.append(kinds)
        return len(kinds)

    editor, source, node = _editor(
        _service(_tools(calls, size=size)), tool="size", arguments={"kinds": "{{ data.kind }}"}
    )
    tool = _tool(editor, node)
    await tool.run()
    await tool.run()
    assert len(calls.args) == 1
    editor._component_instances[source].subtype = "a"
    await tool.run()
    assert tool.result == 2
    editor._component_instances[source].subtype = "All"
    assert not tool.stale and tool.result == 3 and len(calls.args) == 2
    await tool.run(force=True)
    assert len(calls.args) == 3


async def test_on_change_runs_again_once_the_inputs_settle(calls, monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(asyncio.sleep))
    editor, source, node = _editor(_service(_tools(calls)), refresh="on_change")
    tool = _tool(editor, node)
    await _until(lambda: tool._result is not None)
    editor._component_instances[source].subtype = "b"
    await _until(lambda: not tool.stale and tool.table is not None and len(tool.table) == 1)
    assert len(calls.args) == 2


@pytest.mark.parametrize("refresh", ["manual", "on_change"])
@pytest.mark.parametrize("disconnect", [False, True])
async def test_input_changes_during_tool_call(calls, monkeypatch, refresh, disconnect):
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(asyncio.sleep))
    service = _service(_tools(calls))
    call = service.call
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(*args, **kwargs):
        started.set()
        await release.wait()
        return await call(*args, **kwargs)

    monkeypatch.setattr(service, "call", delayed)
    editor, source, node = _editor(service, refresh=refresh)
    tool = _tool(editor, node)
    task = tool._task if refresh == "on_change" else asyncio.create_task(tool.run())
    await asyncio.wait_for(started.wait(), 3)
    if disconnect:
        editor.disconnect_input(node, "data")
    else:
        editor._component_instances[source].subtype = "b"
    release.set()
    await task
    if disconnect:
        assert tool.key() is None and not tool.stale and tool.table is None
    elif refresh == "manual":
        assert tool.stale and tool.table is None
    else:
        await _until(lambda: tool.table is not None)
        assert len(calls.args) == 2
        assert list(tool.table["kind"]) == ["b"] and not tool.stale


@pytest.mark.parametrize("remove", [False, True])
async def test_tool_refresh_after_held_load_or_removal(calls, monkeypatch, remove):
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(asyncio.sleep))
    editor, _, node = _editor(_service(_tools(calls)), refresh="on_change")
    task = _tool(editor, node)._task
    if remove:
        editor.remove_component(node)
        await asyncio.gather(task, return_exceptions=True)
        assert not calls.args
    else:
        task.cancel()
        with editor.holding_inputs():
            editor.load_model(editor.to_model())
        await editor.settle_held_inputs()
        await _until(lambda: _tool(editor, node).table is not None)
        assert len(calls.args) == 1


def _fast_sleep(sleep):
    async def fast(delay, *args, **kwargs):
        return await sleep(min(delay, 0.01), *args, **kwargs)

    return fast


async def test_a_stored_result_is_published_without_calling(calls):
    editor, _source, node = _editor(_service(_tools(calls)))
    stored = _tool(editor, node)
    await stored.run()
    output = dict(stored.output)
    tool_node._CACHE.clear()
    editor2, _s, node2 = _editor(_service(_tools(calls)), output=output)
    tool = _tool(editor2, node2)
    assert list(tool.table["n"]) == [2, 1] and not tool.stale
    assert len(calls.args) == 1
    assert ToolResult.from_data(output).kept


async def test_a_viewer_sees_the_result_but_cannot_run(calls):
    editor, _source, node = _editor(_service(_tools(calls)))
    editor.read_only = True
    tool = _tool(editor, node)
    assert await tool.run() is None
    assert "Only people who may edit" in tool.message and not calls.args
    assert not tool._run_button.visible


async def _approve_when_asked(tool, run):
    await _until(lambda: tool.waiting and tool._card is not None, run)
    card = tool._card
    card.approve()
    return card


async def test_a_tool_that_needs_approval_waits_for_it_then_runs(calls):
    audited = []
    editor, _source, node = _editor(_service(_tools(calls, approval=True), audited))
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    card = await _approve_when_asked(tool, run)
    assert card.request.tool_name == "count" and card.request.args["label"] == "n"
    assert card._approve.label == "Approve and run"
    result = await run
    assert result is not None and not tool.waiting and not tool._approval_holder.visible
    assert [e["kind"] for e in audited] == ["approval", "tool_call"]
    assert audited[0]["decision"] == "approved" and audited[0]["decided_by"] == ME


def test_a_wired_table_is_shown_by_its_size_not_its_rows():
    df = pd.DataFrame({"gene": [f"G{i}" for i in range(1000)], "hr": range(1000)})
    shown = tool_node.shown_arguments(
        {"data": df, "genes": list(df.gene), "rows": [{"a": 1}] * 3, "n": 2}
    )
    assert shown["data"] == "(a table of 1,000 rows; columns: gene, hr)"
    assert len(shown["genes"]) == 11 and shown["genes"][-1] == "(… 990 more)"
    assert shown["rows"] == [{"a": 1}] * 3 and shown["n"] == 2


async def test_a_denied_call_does_not_run_and_says_why(calls):
    audited = []
    editor, _source, node = _editor(_service(_tools(calls, approval=True), audited))
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None, run)
    card = tool._card
    card._reason.value = "Not this week"
    card.deny()
    assert await run is None
    assert not calls.args
    assert tool.message == f"Denied by {ME}: Not this week"
    assert [(e["kind"], e.get("decision") or e.get("status")) for e in audited] == [
        ("approval", "denied"),
        ("tool_call", "denied"),
    ]
    assert "Denied by" in tool._log.object and "Not this week" in tool._log.object


async def test_approving_for_the_dashboard_skips_later_approvals_until_revoked(calls):
    audited = []
    editor, _source, node = _editor(_service(_tools(calls, approval=True), audited))
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None, run)
    tool._standing_button.param.trigger("clicks")
    await run
    assert tool.standing["tool"] == "count" and tool.standing["by"] == ME
    assert audited[0]["standing"] is True
    await tool.run(force=True)
    assert len(calls.args) == 2 and not tool.waiting
    assert audited[-2]["kind"] == "approval" and audited[-2]["by_standing"] == tool.standing["at"]
    assert audited[-2]["decided_by"] == ME
    assert tool._revoke_button.visible
    tool.revoke()
    assert tool.standing is None and audited[-1]["decision"] == "revoked"
    run = asyncio.ensure_future(tool.run(force=True))
    await _until(lambda: tool.waiting, run)
    tool._card.approve()
    await run


async def test_the_apps_approval_rules_apply_to_a_call_with_their_arguments(calls):
    rule = ApprovalRule("count", when=lambda args: args.get("label") == "secret")
    editor, _source, node = _editor(_service(_tools(calls), rules=[rule]))
    tool = _tool(editor, node)
    await tool.run()
    assert len(calls.args) == 1
    tool.arguments = {"data": "{{ data }}", "label": "secret"}
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting, run)
    tool._card.approve()
    await run
    assert len(calls.args) == 2


async def test_someone_the_rule_does_not_name_cannot_approve(calls):
    rule = ApprovalRule("count", approvers={"boss"})
    editor, _source, node = _editor(_service(_tools(calls), rules=[rule]))
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting, run)
    card = tool._card
    assert not card.permitted and card._approve.disabled
    # A standing approval written into the spec does not stand in for the named approvers.
    assert tool._standing_button is None
    with pytest.raises(PermissionError):
        card.state.resolve_approval(card.request.tool_call_id, True, user=ME)
    tool.arguments = {"data": "{{ data }}", "label": "other"}
    assert await run is None and "inputs changed" in tool.message


async def test_a_standing_approval_does_not_skip_a_rule_naming_its_approvers(calls):
    rule = ApprovalRule("count", approvers={ME})
    editor, _source, node = _editor(
        _service(_tools(calls), rules=[rule]), standing={"tool": "count", "by": "someone"}
    )
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting, run)
    tool._card.approve()
    await run
    assert len(calls.args) == 1


async def test_every_run_asks_when_the_node_says_so(calls):
    editor, _source, node = _editor(_service(_tools(calls)), approval="always")
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting, run)
    assert tool.__flowdash_preview__() == "Count rows: waiting for approval."
    tool._card.approve()
    await run
    assert len(calls.args) == 1


async def test_a_call_over_the_time_cap_is_stopped(calls):
    async def slow(data: pd.DataFrame) -> str:
        await asyncio.sleep(5)
        return "done"

    audited = []
    editor, _source, node = _editor(
        _service(_tools(calls, slow=slow), audited), tool="slow", timeout=0.05
    )
    tool = _tool(editor, node)
    assert await tool.run() is None
    assert "longer than the node's cap of 0.05 s" in tool.message
    assert audited[-1]["status"] == "failed"
    assert "fd-tool-error" in tool._note.object


async def test_a_failing_tool_shows_the_error_on_the_node(calls):
    def broken(data: pd.DataFrame) -> str:
        raise RuntimeError("the service is down")

    editor, _source, node = _editor(_service(_tools(calls, broken=broken)), tool="broken")
    tool = _tool(editor, node)
    assert await tool.run() is None
    assert tool.message == "The tool `broken` failed: the service is down"
    assert tool.__flowdash_preview__() == "broken: The tool `broken` failed: the service is down"


async def test_a_tool_calling_models_through_its_context_stops_at_the_cost_cap(calls):
    def summarize(data: pd.DataFrame, ctx) -> str:
        ctx.record_model_call("fn:luna", {"input_tokens": 10, "output_tokens": 5}, 0.04)
        ctx.record_model_call("fn:luna", {"input_tokens": 10, "output_tokens": 5}, 0.04)
        return "summary"

    ledger = UsageLedger()
    models = ModelService(
        entries={"fn:luna": ModelEntry("fn:luna", label="Luna", model="test")},
        ledger=ledger,
        user=ME,
    )
    editor, _source, node = _editor(
        _service(_tools(calls, summarize=summarize), models=models), tool="summarize"
    )
    tool = _tool(editor, node)
    assert await tool.run() is None
    assert tool.message == "The tool spent $0.08, over the node's cap of $0.05 per run."
    assert ledger.spent("fn:luna") == pytest.approx(0.08)
    tool.cost_cap = None
    result = await tool.run(force=True)
    assert result.cost == pytest.approx(0.08) and tool.text == "summary"
    assert "$0.08" in tool._caption.object


async def test_a_required_argument_left_empty_is_refused(calls):
    def greet(name: str) -> str:
        return name

    editor, _source, node = _editor(
        _service(_tools(calls, greet=greet)), tool="greet", arguments={}
    )
    tool = _tool(editor, node)
    assert await tool.run() is None and tool.message == "Set `name`: the tool needs it."


async def test_an_unconnected_wired_argument_is_refused(calls):
    editor, _source, node = _editor(_service(_tools(calls)), arguments={"data": "{{ value }}"})
    tool = _tool(editor, node)
    assert await tool.run() is None and tool.message == "Connect value: an argument takes it."


async def test_a_tool_the_person_may_not_use_is_refused(calls):
    editor, _source, node = _editor(_service(_tools(calls), authorize=lambda name: False))
    tool = _tool(editor, node)
    assert await tool.run() is None and "may not use the tool `count`" in tool.message
    assert tool.service.offered() == {}


def test_the_arguments_form_is_built_from_the_tools_schema(calls):
    from panel_flowdash.config_choices import Choices
    from panel_flowdash.ui.choice_widgets import form_widgets
    from panel_flowdash.ui.tool_arguments import ToolArguments

    schema = function_schema(calls.count)
    state = Tool(tool="count", arguments={"data": "{{ data }}"})
    widgets = form_widgets(state, ["arguments"], {"arguments": Choices([], schema=schema)})
    assert widgets["arguments"] == {"type": ToolArguments, "schema": schema}

    form = ToolArguments(value={"data": "{{ data }}"}, schema=schema, label="Arguments")
    rows = {row.name: row for row in form._composite[1:]}
    assert set(rows) == {"data", "label"}
    data_wire = rows["data"][0][2]
    assert data_wire.value == "{{ data }}" and rows["data"][2].visible
    assert not rows["data"][1].visible
    label_input = rows["label"][1]
    label_input.value = "count"
    assert form.value == {"data": "{{ data }}", "label": "count"}
    rows["label"][0][2].value = "{{ context }}"
    assert form.value == {"data": "{{ data }}", "label": "{{ context }}"}
    rows["label"][0][2].value = ""
    assert form.value == {"data": "{{ data }}"}


def _mcp_app(store, monkeypatch, **mcp):
    fastmcp = pytest.importorskip("fastmcp")
    pytest.importorskip("pydantic_ai")
    from panel_flowdash.mcp import MCPServerConfig
    from tests._helpers.agent import _app

    posted = []
    server = fastmcp.FastMCP("slack")

    @server.tool
    def post_message(channel: str, text: str) -> str:
        """Post a message to a channel."""
        posted.append((channel, text))
        return f"posted to {channel}"

    @server.tool
    def list_channels() -> list[dict]:
        """List the channels."""
        return [{"name": "#ops", "members": 4}, {"name": "#data", "members": 9}]

    config = MCPServerConfig(name="slack", transport="http", toolset=server, **mcp)
    app = _app(store, monkeypatch, components={"Tools/Tool": Tool}, mcp_servers={"slack": config})
    return app, posted


async def test_an_mcp_tool_runs_on_the_apps_connection_and_waits_for_approval(monkeypatch):
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Shortlist")
    app, posted = _mcp_app(store, monkeypatch, auto_approve=("list_*",))
    app._load_dashboard_sync(model.asset_id)
    service = app._editor.context[CONTEXT_KEY]
    tools = await service.discover()
    assert set(tools) == {"mcp_slack__post_message", "mcp_slack__list_channels"}
    info = tools["mcp_slack__post_message"]
    assert info.title == "slack · post_message" and info.server == "slack"
    assert info.schema["required"] == ["channel", "text"]

    editor = app._editor
    editor.editable = True
    listing = editor.add_component(TOOL, config={"tool": "mcp_slack__list_channels"})
    channels = _tool(editor, listing)
    result = await channels.run()
    assert result.kind == "table" and list(channels.table["name"]) == ["#ops", "#data"]

    poster = editor.add_component(
        TOOL,
        config={
            "tool": "mcp_slack__post_message",
            "arguments": {"channel": "#ops", "text": "{{ context }}"},
        },
    )
    editor.connect(listing, "text", poster, "context")
    post = _tool(editor, poster)
    run = asyncio.ensure_future(post.run())
    await _until(lambda: post.waiting and post._card is not None, run)
    assert post._card.request.args["channel"] == "#ops" and not posted
    post._card.approve()
    await run
    assert posted and posted[0][0] == "#ops" and post.text == "posted to #ops"
    entries = [e for e in app._audit_trail().entries() if e.get("source") == "tool_node"]
    assert [(e["kind"], e["tool"]) for e in entries] == [
        ("tool_call", "mcp_slack__list_channels"),
        ("approval", "mcp_slack__post_message"),
        ("tool_call", "mcp_slack__post_message"),
    ]
    assert entries[1]["decided_by"] == "alice" and entries[1]["asset"] == model.asset_id
    assert "Approved by alice" in post._log.object


async def test_the_apps_tool_authorize_hides_an_mcp_tool(monkeypatch):
    store = MemoryAssetStore()
    app, _posted = _mcp_app(store, monkeypatch)
    app.tool_authorize = lambda identity, name: not name.endswith("post_message")
    service = app._editor.context[CONTEXT_KEY]
    tools = await service.discover()
    assert set(tools) == {"mcp_slack__list_channels"}
    with pytest.raises(tool_node.ToolRefused, match="may not use"):
        await service.call("mcp_slack__post_message", {"channel": "#x", "text": "y"}, timeout=5)


async def test_an_mcp_tool_not_listed_yet_is_listed_before_its_first_call(monkeypatch):
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Channels")
    app, _posted = _mcp_app(store, monkeypatch, auto_approve=("list_*",))
    app._load_dashboard_sync(model.asset_id)
    app._editor.editable = True
    node = app._editor.add_component(TOOL, config={"tool": "mcp_slack__list_channels"})
    tool = _tool(app._editor, node)
    assert tool._info() is None
    result = await tool.run()
    assert result is not None and len(tool.table) == 2
    assert tool._title() == "slack · list_channels"


async def test_a_standing_approval_written_into_the_spec_still_asks(calls):
    audited = []
    forged = {"tool": "count", "by": "alice", "at": "2026-12-06T10:00:00+00:00"}
    editor, _source, node = _editor(
        _service(_tools(calls, approval=True), audited), standing=forged
    )
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None, run)
    assert not calls.args
    tool._card.approve()
    await run
    assert [e.get("decided_by") for e in audited if e["kind"] == "approval"] == [ME]
    assert not any(e.get("by_standing") for e in audited)


async def test_a_standing_approval_counts_only_on_the_dashboard_it_was_granted_on(calls):
    trail, audited = AuditTrail(), []
    editor, _source, node = _editor(_service(_tools(calls, approval=True), audited, trail=trail))
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None, run)
    tool._standing_button.param.trigger("clicks")
    await run
    standing = dict(tool.standing)

    other, _source, other_node = _editor(
        _service(_tools(calls, approval=True), [], asset="other", trail=trail), standing=standing
    )
    copied = _tool(other, other_node)
    run = asyncio.ensure_future(copied.run(force=True))
    await _until(lambda: copied.waiting, run)
    copied._drop_approval()
    assert await run is None and len(calls.args) == 1


@pytest.mark.parametrize("edit", ["add_node", "set_config"])
def test_the_agent_cannot_write_a_standing_approval(calls, edit):
    from panel_flowdash.agent.ops import DashboardOps, OperationError

    editor, _source, node = _editor(_service(_tools(calls, approval=True)))
    editor.editable = True
    ops = DashboardOps(editor)
    standing = {"standing": {"tool": "count", "by": "alice"}}
    with pytest.raises(OperationError, match="set by the app"):
        if edit == "add_node":
            ops.add_node(TOOL, {"tool": "count", **standing})
        else:
            ops.set_config(ops._names()[node], standing)
    assert _tool(editor, node).standing is None


@pytest.mark.parametrize("policy", ["viewer", "always", "rule"])
async def test_cache_hit_requires_run_rights_and_approval(calls, policy):
    rules = [ApprovalRule("count")] if policy == "rule" else []
    service = _service(_tools(calls), rules=rules)
    config = {"approval": "always"} if policy == "always" else {}
    editor, _, node = _editor(service, arguments={"data": "{{ data.kind }}"}, **config)
    tool = _tool(editor, node)
    editor.read_only = policy == "viewer"
    tool_node._CACHE.put(
        service.shared_key(tool.tool, tool._bind()[0]),
        ToolResult(
            tool="count", key=tool.key(), kind="text", at="2026-12-06T10:00:00", value="cached"
        ),
    )
    tool._check()
    assert tool._result is None
    if policy == "viewer":
        assert await tool.run() is None
        assert "Only people who may edit" in tool.message
    else:
        run = asyncio.create_task(tool.run())
        await _until(lambda: tool.waiting, run)
        assert tool.waiting
        tool._drop_approval()
        assert await run is None
    assert tool._result is None and not calls.args


async def test_cached_mcp_results_are_not_shared_between_projects():
    def node(project_key, user="alice"):
        from panel_flowdash.mcp import MCPServerConfig

        server = MCPServerConfig(name="db", url="https://db.example.org", auto_approve=("query",))
        service = ToolService(
            tools={}, project_key=project_key, user=user, mcp_servers=lambda: [server]
        )
        editor = FlowDash(
            notifications=False, include_builtin_components=True, context={CONTEXT_KEY: service}
        )
        instance = editor.add_component(
            TOOL, config={"tool": "mcp_db__query", "arguments": {"sql": "select 1"}}
        )
        return _tool(editor, instance)

    first = node("project-a")
    key = first.key()
    tool_node._CACHE.put(
        first.service.shared_key(first.tool, first.arguments),
        ToolResult(
            tool="mcp_db__query", key=key, kind="text", at="2026-12-06T10:00:00", value="a's rows"
        ),
    )
    assert node("project-a", "bob").text == ""
    second = node("project-b")
    assert second.key() != key
    assert second._result is None and second.text == ""
    assert node("project-a").text == "a's rows"


async def test_a_figure_that_is_text_is_shown_as_text(calls):
    def markup() -> str:
        return "<img src=x onerror=alert(1)>"

    editor, _source, node = _editor(
        _service(_tools(calls, markup=markup)), tool="markup", arguments={}, result_kind="figure"
    )
    tool = _tool(editor, node)
    await tool.run()
    assert tool.figure is None
    shown = tool._body[0].object
    assert "<img" not in shown and "&lt;img" in shown


async def test_the_run_log_lists_only_this_dashboards_entries(calls):
    trail = AuditTrail()
    trail.record(
        "approval",
        person="bob",
        asset={"id": "other"},
        source="tool_node",
        node="Tool_1",
        tool="count",
        decision="denied",
        decided_by="bob",
        reason="elsewhere",
    )
    audited = []
    editor, _source, node = _editor(_service(_tools(calls), audited, trail=trail))
    tool = _tool(editor, node)
    reads = []
    history = tool.service.history
    tool.service.history = lambda limit: reads.append(limit) or history(limit)
    tool._log_entries = None
    tool._node_name = lambda: "Tool_1"
    await tool.run()
    await tool.run(force=True)
    assert "elsewhere" not in tool._log.object
    assert tool._log.object.count("Call success") == 2
    assert len(reads) == 1


async def test_when_shown_runs_once_the_tile_is_on_screen(calls):
    editor, _source, node = _editor(_service(_tools(calls)), refresh="when_shown")
    tool = _tool(editor, node)
    await asyncio.sleep(0.05)
    assert not calls.args
    tool._shown.shown = True
    await _until(lambda: tool._result is not None)
    assert len(calls.args) == 1


def test_an_argument_cannot_read_a_private_attribute():
    class Thing:
        _secret = "s3cret"

    with pytest.raises(tool_node.ToolRefused):
        bind_arguments({"x": "{{ value._secret }}"}, {"value": Thing()})


async def test_an_mcp_server_withdrawn_from_nodes_is_not_offered(monkeypatch):
    app, _posted = _mcp_app(MemoryAssetStore(), monkeypatch, offered_to=("assistant",))
    service = app._editor.context[CONTEXT_KEY]
    assert await service.discover() == {}


async def _approve_standing(tool):
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None, run)
    tool._standing_button.param.trigger("clicks")
    await run


async def test_a_standing_approval_counts_only_for_the_person_who_gave_it(calls):
    trail = AuditTrail()
    editor, source, node = _editor(
        _service(_tools(calls, approval=True), [], trail=trail), refresh="when_shown"
    )
    tool = _tool(editor, node)
    await _approve_standing(tool)

    # Someone else running the node is asked: the tool would run with their account.
    bob = _service(_tools(calls, approval=True), [], trail=trail, user="bob")
    editor.context[CONTEXT_KEY] = bob
    _tool(editor, source).subtype = "a"
    tool._shown.shown = True
    await _until(lambda: tool.waiting and tool._card is not None)
    assert len(calls.args) == 1
    tool._drop_approval()


async def test_a_standing_approval_lapses_once_the_call_is_edited(calls):
    editor, _source, node = _editor(_service(_tools(calls, approval=True), []))
    tool = _tool(editor, node)
    await _approve_standing(tool)
    tool.arguments = {"data": "{{ data }}", "label": "other"}
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting, run)
    tool._drop_approval()
    assert await run is None and len(calls.args) == 1
    # The call approved, with new inputs reaching its arguments, runs without asking.
    tool.arguments = {"data": "{{ data }}"}
    editor._component_instances[_source].subtype = "a"
    await tool.run(force=True)
    assert len(calls.args) == 2 and not tool.waiting


async def test_a_node_asking_every_run_offers_no_standing_approval(calls):
    audited = []
    editor, _source, node = _editor(_service(_tools(calls), audited), approval="always")
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None, run)
    assert tool._standing_button is None and len(tool._approval_holder) == 1
    tool._card.request._flowdash_standing = True
    tool._card.approve()
    await run
    assert tool.standing is None and not audited[0].get("standing")


async def test_a_host_tools_cached_result_is_not_reused_for_someone_else(calls):
    editor, _source, node = _editor(_service(_tools(calls)))
    await _tool(editor, node).run()
    other, _source, other_node = _editor(_service(_tools(calls), user="bob"))
    result = await _tool(other, other_node).run()
    assert len(calls.args) == 2 and result.by == "bob"


async def test_discovery_does_not_connect_to_an_mcp_server_the_person_may_not_use(monkeypatch):
    from panel_flowdash.auth import Permission

    app, _posted = _mcp_app(
        MemoryAssetStore(), monkeypatch, access=Permission.from_spec(allow_groups=["ops"])
    )
    service = app._editor.context[CONTEXT_KEY]
    connected = []
    connect = service.connect
    service.connect = lambda config: connected.append(config.name) or connect(config)
    assert await service.discover() == {}
    assert connected == [] and service.info("mcp_slack__post_message") is None


class _Listed:
    def __init__(self):
        self.name = "create_issue"
        self.description = "Open an issue."
        self.inputSchema = {"type": "object", "properties": {"title": {"type": "string"}}}


class _Connection:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def list_tools(self):
        return [_Listed()]


def _not_connected(config):
    raise RuntimeError(f"Connect {config.name} to use its tools.")


async def test_an_oauth_servers_tools_are_listed_for_each_person_alone():
    from panel_flowdash.mcp import MCPServerConfig, OAuthConfig

    config = MCPServerConfig(
        name="github", transport="http", url="https://mcp.invalid/mcp", auth=OAuthConfig()
    )
    alice = ToolService(
        tools={}, mcp_servers=lambda: [config], connect=lambda c: _Connection(), user="alice"
    )
    bob = ToolService(tools={}, mcp_servers=lambda: [config], connect=_not_connected, user="bob")
    assert set(await alice.discover()) == {"mcp_github__create_issue"}
    assert await bob.discover() == {} and bob.info("mcp_github__create_issue") is None


async def test_a_shared_mcp_servers_tools_are_listed_once_for_everyone():
    from panel_flowdash.mcp import MCPServerConfig

    config = MCPServerConfig(name="github", transport="http", url="https://mcp.invalid/mcp")
    alice = ToolService(
        tools={}, mcp_servers=lambda: [config], connect=lambda c: _Connection(), user="alice"
    )
    bob = ToolService(tools={}, mcp_servers=lambda: [config], connect=_not_connected, user="bob")
    await alice.discover()
    assert set(await bob.discover()) == {"mcp_github__create_issue"}


async def test_a_standing_approval_lapses_once_an_input_is_rewired(calls):
    editor, source, node = _editor(_service(_tools(calls, approval=True), []))
    tool = _tool(editor, node)
    await _approve_standing(tool)
    await tool.run(force=True)
    assert len(calls.args) == 2

    other = editor.add_component("Demo/genes", position=(0, 200))
    editor.disconnect(source, "rows", node, "data")
    editor.connect(other, "rows", node, "data")
    assert not tool._standing_for("count") and not tool._revoke_button.visible
    run = asyncio.ensure_future(tool.run(force=True))
    await _until(lambda: tool.waiting, run)
    tool._drop_approval()
    assert await run is None and len(calls.args) == 2

    # Wired back as approved, it runs without asking again.
    editor.disconnect(other, "rows", node, "data")
    editor.connect(source, "rows", node, "data")
    await tool.run(force=True)
    assert len(calls.args) == 3 and not tool.waiting


async def test_a_standing_approval_lapses_once_the_node_runs_by_itself(calls):
    editor, _source, node = _editor(_service(_tools(calls, approval=True), []))
    tool = _tool(editor, node)
    await _approve_standing(tool)
    tool.refresh = "when_shown"
    run = asyncio.ensure_future(tool.run(force=True))
    await _until(lambda: tool.waiting, run)
    tool._drop_approval()
    assert await run is None and len(calls.args) == 1


async def test_a_standing_approval_from_before_it_covered_the_call_asks_again(calls):
    trail, audited = AuditTrail(), []
    service = _service(_tools(calls, approval=True), audited, trail=trail)
    editor, _source, node = _editor(service)
    tool = _tool(editor, node)
    entry = service.audit(
        "approval",
        source="tool_node",
        node=tool._node_name(),
        tool="count",
        decision="approved",
        decided_by=ME,
        standing=True,
    )
    tool.standing = {"tool": "count", "by": ME, "at": entry["time"]}
    assert not tool._revoke_button.visible
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting, run)
    tool._drop_approval()
    assert await run is None and not calls.args


async def test_no_one_signed_in_gets_no_standing_approval(calls):
    trail, audited = AuditTrail(), []
    service = _service(_tools(calls, approval=True), audited, trail=trail, user=None)
    editor, _source, node = _editor(service)
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None, run)
    assert tool._standing_button is None
    tool._card.request._flowdash_standing = True
    tool._card.approve()
    await run
    assert tool.standing is None and not audited[0].get("standing")

    # Nor does a grant recorded for no one count for the next anonymous session.
    entry = service.audit(
        "approval",
        source="tool_node",
        node=tool._node_name(),
        tool="count",
        decision="approved",
        decided_by=None,
        standing=True,
        config=tool._call_config(),
    )
    tool.standing = {"tool": "count", "by": None, "at": entry["time"], "config": entry["config"]}
    assert tool._standing_grant(service) is None


async def test_revoking_is_offered_only_to_the_person_whose_approval_it_is(calls):
    trail = AuditTrail()
    editor, _source, node = _editor(_service(_tools(calls, approval=True), [], trail=trail))
    tool = _tool(editor, node)
    await _approve_standing(tool)
    assert tool._revoke_button.visible
    editor.context[CONTEXT_KEY] = _service(
        _tools(calls, approval=True), [], trail=trail, user="bob"
    )
    tool._update_view()
    assert not tool._revoke_button.visible


async def test_an_oauth_servers_tools_are_not_listed_for_no_one():
    from panel_flowdash.mcp import MCPServerConfig, OAuthConfig

    config = MCPServerConfig(
        name="github", transport="http", url="https://mcp.invalid/mcp", auth=OAuthConfig()
    )
    connected = []

    def connect(c):
        connected.append(c.name)
        return _Connection()

    first = ToolService(tools={}, mcp_servers=lambda: [config], connect=connect, user=None)
    second = ToolService(tools={}, mcp_servers=lambda: [config], connect=connect, user="")
    assert await first.discover() == {} and await second.discover() == {}
    assert connected == [] and not tool_node._MCP_TOOLS


def test_clearing_a_servers_check_forgets_its_listed_tools():
    from panel_flowdash.mcp import clear_mcp_check

    infos = {"mcp_gh__create_issue": tool_node.ToolInfo("mcp_gh__create_issue", "gh")}
    for user in ("alice", "carol"):
        tool_node._MCP_TOOLS[("", "gh", user)] = dict(infos)
    tool_node._MCP_TOOLS[("elsewhere", "gh", "alice")] = dict(infos)

    clear_mcp_check("gh", user="alice")
    assert set(tool_node._MCP_TOOLS) == {("", "gh", "carol"), ("elsewhere", "gh", "alice")}
    clear_mcp_check("gh")
    assert set(tool_node._MCP_TOOLS) == {("elsewhere", "gh", "alice")}


async def test_a_failed_listing_logs_no_credentials(caplog):
    from panel_flowdash.mcp import MCPServerConfig

    config = MCPServerConfig(name="github", transport="http", url="https://mcp.invalid/mcp")
    secret = "ghp_" + "a1B2c3D4e5" * 4

    def connect(c):
        raise RuntimeError(f"401 for Authorization: Bearer {secret}")

    service = ToolService(tools={}, mcp_servers=lambda: [config], connect=connect)
    with caplog.at_level("WARNING", logger=tool_node.logger.name):
        assert await service.discover() == {}
    assert "github" in caplog.text and secret not in caplog.text


def _in_memory_table(backend: str, data: dict):
    if backend == "narwhals":
        return pytest.importorskip("narwhals").from_native(pd.DataFrame(data))
    module = pytest.importorskip(backend)
    return module.table(data) if backend == "pyarrow" else module.DataFrame(data)


@pytest.mark.parametrize("backend", ["pandas", "polars", "pyarrow", "narwhals"])
def test_an_in_memory_table_of_any_backend_is_sent_shown_and_stored_as_rows(backend):
    frame = _in_memory_table(backend, {"n": [1, 2]})
    assert tool_node._json_ready({"data": frame}) == {"data": [{"n": 1}, {"n": 2}]}
    assert tool_node.shown_arguments({"data": frame}) == {
        "data": "(a table of 2 rows; columns: n)"
    }
    assert tool_node.result_kind(frame) == "table"
    result = ToolResult(tool="t", key="k", kind="table", at="now", value=frame)
    assert result.to_data()["value"] == {"columns": ["n"], "index": [0, 1], "data": [[1], [2]]}

    service = _service({"rows": NodeTool("rows", len, "Rows")})
    editor, _, node = _editor(service, tool="rows", arguments={"data": "{{ value }}"})
    tool = _tool(editor, node)
    tool._use(result)
    assert isinstance(tool.table, pd.DataFrame)
    assert tool.table["n"].tolist() == [1, 2]
    assert tool._body_objects()


@pytest.mark.parametrize(
    "tool_name",
    ["big", "dated", "long_text"],
)
async def test_a_fresh_run_keeps_its_value_and_dtypes_past_the_output_echo(tool_name):
    big = pd.DataFrame({"n": range(tool_node._MAX_STORED_ROWS + 500)})
    dated = pd.DataFrame(
        {"when": pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-03"]), "n": [1, 2, 3]}
    )
    long_text = "x" * (tool_node._MAX_STORED_TEXT + 10)
    service = _service(
        {
            "big": NodeTool("big", lambda: big, "Big"),
            "dated": NodeTool("dated", lambda: dated, "Dated"),
            "long_text": NodeTool("long_text", lambda: long_text, "Long text"),
        }
    )

    editor, _, node = _editor(service, tool=tool_name, arguments={})
    tool = _tool(editor, node)
    result = await tool.run()
    assert tool._result.value is result.value
    if tool_name == "big":
        assert tool.table is big
        assert tool.result is big
        assert len(tool.table) == len(big)
    elif tool_name == "dated":
        assert tool.table is dated
        assert pd.api.types.is_datetime64_any_dtype(tool.table["when"])
    else:
        assert tool._result.value == long_text
        assert tool.result == result.value


async def test_a_cache_hit_keeps_its_value_past_the_output_echo():
    big = pd.DataFrame({"n": range(tool_node._MAX_STORED_ROWS + 500)})
    service = _service({"big": NodeTool("big", lambda: big, "Big")})
    editor, _, node = _editor(service, tool="big", arguments={})
    tool = _tool(editor, node)
    result = await tool.run()

    editor2, _, node2 = _editor(service, tool="big", arguments={})
    tool2 = _tool(editor2, node2)
    tool2._use(result)
    assert tool2._result.value is big
    assert tool2.table is big
