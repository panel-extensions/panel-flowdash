"""Tool nodes: binding arguments to inputs, approval per run, the audit log, caps and the cache."""

import asyncio
import collections
import datetime as dt
import getpass
import time

import numpy as np
import pandas as pd
import param
import pytest
from panel.viewable import Viewer

pytest.importorskip("panel_agents")

from panel_agents import ApprovalRule

from panel_flowdash import register, tool_node
from panel_flowdash.ai import ModelEntry, UsageLedger
from panel_flowdash.audit import AuditTrail
from panel_flowdash.editor import FlowDash
from panel_flowdash.model_node import ModelService
from panel_flowdash.tool_node import (
    CONTEXT_KEY,
    LOCAL_KEY,
    NodeTool,
    Tool,
    ToolResult,
    ToolService,
    bind_arguments,
    call_key,
    function_schema,
    register_tool,
)

ME = getpass.getuser()
TOOL = "Tools/Tool"


@register(
    page=False, component=True, title="Genes", provides=[{"key": "rows", "type": "DataFrame"}]
)
class Genes(Viewer):
    """Publishes a few genes, all of them or one subtype's."""

    subtype = param.String(default="All")

    @param.output(param.DataFrame)
    @param.depends("subtype")
    def rows(self):
        df = pd.DataFrame({"gene": ["EGFR", "KRAS", "MET"], "kind": ["a", "b", "a"]})
        return df if self.subtype == "All" else df[df.kind == self.subtype]

    def __panel__(self):
        return "genes"


class Calls:
    def __init__(self):
        self.args = []

    def count(self, data: pd.DataFrame, label: str = "n") -> pd.DataFrame:
        """Count the rows of each kind."""
        self.args.append({"data": data, "label": label})
        return data.groupby("kind").size().rename(label).reset_index()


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


def _tools(calls, approval=False, **extra):
    tools = {
        "count": NodeTool(
            "count",
            calls.count,
            "Count rows",
            "Count the rows of each kind.",
            function_schema(calls.count),
            result="table",
            approval=approval,
        )
    }
    for name, func in extra.items():
        tools[name] = NodeTool(name, func, name, "", function_schema(func))
    return tools


def _service(tools, audited=None, rules=(), asset="dash", trail=None, user=ME, **params):
    trail = trail if trail is not None else AuditTrail()

    def audit(kind, **fields):
        entry = trail.record(kind, person=ME, asset={"id": asset}, **fields)
        audited.append(entry)
        return entry

    return ToolService(
        tools=tools,
        approval_rules=lambda: list(rules),
        user=user,
        audit=audit if audited is not None else None,
        history=trail.entries if audited is not None else None,
        asset=lambda: asset,
        **params,
    )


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


async def _until(check, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not check():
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


def test_the_cache_key_follows_the_tool_and_the_tables_contents():
    df = pd.DataFrame({"a": [1, 2]})
    key = call_key("count", {"data": df})
    assert key == call_key("count", {"data": df.copy()})
    assert key != call_key("count", {"data": df.assign(a=[1, 3])})
    assert key != call_key("other", {"data": df})


def _value_node(func, value, per_user=False, argument="{{ value }}", **service):
    """Return a Tool node calling *func* on *value*, in an editor of its own."""
    tools = {
        "probe": NodeTool("probe", func, "probe", "", function_schema(func), per_user=per_user)
    }
    editor, _source, node = _editor(
        ToolService(tools=tools, **service), tool="probe", arguments={"x": argument}
    )
    tool = _tool(editor, node)
    tool.value = value
    return tool


def _changed(values, make):
    changed = list(values)
    changed[len(changed) // 2] = -1
    return lambda: make(list(values)), lambda: make(changed)


def _polars(make):
    def build():
        return make(pytest.importorskip("polars"))

    return build


def _arrow_table(values):
    def build():
        return pytest.importorskip("pyarrow").table({"a": values})

    return build


def _eager_queryable(values):
    def build():
        from panel_flowdash.queryable import NarwhalsQueryable

        return NarwhalsQueryable(pd.DataFrame({"a": values}))

    return build


#: Values the cache key encodes exactly: for each, two makers of values that differ.
_SHAREABLE = {
    "scalars": (lambda: [1, 1.5, "a", None, True], lambda: [1, 1.5, "a", None, 1]),
    "bytes": (lambda: b"ab", lambda: b"ac"),
    "tuple": (lambda: {"a": (1, 2)}, lambda: {"a": [1, 2]}),
    "ordered-dict": (
        lambda: collections.OrderedDict(a=1, b=2),
        lambda: collections.OrderedDict(b=2, a=1),
    ),
    "date": (lambda: dt.date(2024, 1, 2), lambda: dt.date(2024, 1, 3)),
    "datetime": (lambda: dt.datetime(2024, 1, 2, 3), lambda: dt.datetime(2024, 1, 2, 4)),
    "numpy-scalar": (lambda: np.int64(8), lambda: np.int32(8)),
    "array": _changed(range(5000), np.array),
    "datetime64-array": (
        lambda: np.array(["2024-01-01"], dtype="M8[s]"),
        lambda: np.array(["2024-01-01"], dtype="M8[ms]"),
    ),
    "series": _changed(range(5000), pd.Series),
    "float-series": _changed(range(5000), lambda v: pd.Series(v, name="n").astype(float)),
    "frame": (lambda: pd.DataFrame({"a": [1, 2]}), lambda: pd.DataFrame({"b": [1, 2]})),
    "strings": (lambda: pd.DataFrame({"s": ["a", None]}), lambda: pd.DataFrame({"s": ["a", "b"]})),
    "string-dtype": (
        lambda: pd.Series(["a", None], dtype="string"),
        lambda: pd.Series(["a", None], dtype=pd.StringDtype(na_value=np.nan)),
    ),
    "nullable-int": (
        lambda: pd.Series([2**53, None], dtype="Int64"),
        lambda: pd.Series([2**53 + 1, None], dtype="Int64"),
    ),
    "nullable-float": (
        lambda: pd.Series([1.5, None], dtype="Float64"),
        lambda: pd.Series([1.5, 0], dtype="Float64"),
    ),
    "boolean": (
        lambda: pd.Series([True, None], dtype="boolean"),
        lambda: pd.Series([True, False], dtype="boolean"),
    ),
    "zone": (
        lambda: pd.Series(pd.date_range("2024-01-01", periods=2, tz="Europe/Berlin")),
        lambda: pd.Series(
            pd.date_range("2024-01-01", periods=2, tz="Europe/Berlin").tz_convert("Europe/Paris")
        ),
    ),
    "utc": (
        lambda: pd.Series(pd.date_range("2024-01-01", periods=2, tz="UTC")),
        lambda: pd.Series(pd.date_range("2024-01-01", periods=2)),
    ),
    "frequency": (
        lambda: pd.Series([1], index=pd.date_range("2024-01-01", periods=1, freq="D")),
        lambda: pd.Series([1], index=pd.date_range("2024-01-01", periods=1, freq="h")),
    ),
    "polars-frame": _changed(range(5000), lambda v: _polars(lambda pl: pl.DataFrame({"a": v}))()),
    "polars-series": _changed(range(5000), lambda v: _polars(lambda pl: pl.Series("a", v))()),
    "arrow-table": (_arrow_table([1, 2]), _arrow_table([1, 3])),
    "eager-queryable": (_eager_queryable([1, 2]), _eager_queryable([1, 3])),
    "dict-order": (lambda: {"a": 1, "b": 2}, lambda: {"b": 2, "a": 1}),
    "nested-dict-order": (lambda: [{"a": 1, "b": 2}], lambda: [{"b": 2, "a": 1}]),
}


@pytest.mark.parametrize("name", list(_SHAREABLE))
async def test_equal_values_share_a_result_and_different_ones_dont(calls, name):
    same, other = _SHAREABLE[name]

    def probe(x) -> str:
        calls.args.append(x)
        return f"call {len(calls.args)}"

    for make in (same, other):
        key = call_key("t", {"x": make()})
        assert not key.startswith(LOCAL_KEY) and key == call_key("t", {"x": make()})
    assert call_key("t", {"x": same()}) != call_key("t", {"x": other()})
    assert (await _value_node(probe, same(), user="alice").run()).value == "call 1"
    assert (await _value_node(probe, same(), user="alice").run()).value == "call 1"
    assert (await _value_node(probe, other(), user="alice").run()).value == "call 2"


class Length(float):
    def __new__(cls, value, unit):
        self = super().__new__(cls, value)
        self.unit = unit
        return self


class Box:
    def __init__(self, value):
        self.value = value


def _cst(hours):
    zone = dt.timezone(dt.timedelta(hours=hours), "CST")
    return dt.datetime(2024, 1, 1, 12, tzinfo=dt.UTC).astimezone(zone)


def _lazy(values):
    def build():
        from panel_flowdash.queryable import NarwhalsQueryable

        return NarwhalsQueryable(pytest.importorskip("polars").DataFrame({"a": values}).lazy())

    return build


def _days(**kwargs):
    freq = pd.offsets.CustomBusinessDay(**kwargs)
    return pd.Series([1], index=pd.date_range("2024-01-05", periods=1, freq=freq))


def _with_attrs(unit):
    frame = pd.DataFrame({"a": [1]})
    frame.attrs["unit"] = unit
    return frame


def _object_with_metadata(unit):
    dtype = np.dtype("O", metadata={"unit": unit})
    return pd.Series(np.array(["a"], dtype=dtype), dtype=dtype)


#: Values the cache key can't encode exactly: two makers of values a lossy
#: encoding could confuse, and what tells them apart.
_UNSHAREABLE = {
    "period": (
        lambda: pd.Series(pd.period_range("2024-01", periods=2, freq="M")),
        lambda: pd.Series(pd.period_range("2024-01", periods=2, freq="Q")),
        str,
    ),
    "interval": (
        lambda: pd.Series(pd.interval_range(0, 2)),
        lambda: pd.Series(pd.interval_range(0, 2, closed="left")),
        str,
    ),
    "sparse": (
        lambda: pd.Series(pd.arrays.SparseArray([0, 1])),
        lambda: pd.Series(pd.arrays.SparseArray([0, 1], fill_value=1)),
        lambda x: str(x.dtype),
    ),
    "categorical": (
        lambda: pd.Series(pd.Categorical(["a", "b"], ordered=True)),
        lambda: pd.Series(pd.Categorical(["a", "b"], ordered=False)),
        lambda x: str(x.cat.ordered),
    ),
    "multiindex": (
        lambda: pd.Series([1], index=pd.MultiIndex(levels=[[2**53], ["a"]], codes=[[0], [0]])),
        lambda: pd.Series([1], index=pd.MultiIndex(levels=[[2**53 + 1], ["a"]], codes=[[0], [0]])),
        lambda x: str(x.index.levels[0][0]),
    ),
    "business-days": (
        lambda: _days(),
        lambda: _days(holidays=["2024-01-08"]),
        lambda x: str(x.index.shift(1)[0].date()),
    ),
    "fixed-offset-zone": (
        lambda: pd.Series([_cst(-6)]),
        lambda: pd.Series([_cst(8)]),
        lambda x: x.iloc[0].isoformat(),
    ),
    "aware-datetime": (lambda: _cst(-6), lambda: _cst(8), lambda x: x.isoformat()),
    "float-subclass": (lambda: Length(1, "m"), lambda: Length(1, "km"), lambda x: x.unit),
    "dtype-metadata": (
        lambda: np.array([1], dtype=np.dtype("i8", metadata={"unit": "m"})),
        lambda: np.array([1], dtype=np.dtype("i8", metadata={"unit": "km"})),
        lambda x: x.dtype.metadata["unit"],
    ),
    "object-dtype-metadata": (
        lambda: _object_with_metadata("m"),
        lambda: _object_with_metadata("km"),
        lambda x: x.dtype.metadata["unit"],
    ),
    "attrs": (lambda: _with_attrs("m"), lambda: _with_attrs("km"), lambda x: x.attrs["unit"]),
    "object": (lambda: Box("m"), lambda: Box("km"), lambda x: x.value),
    "set": (lambda: {1, 2}, lambda: {1, 3}, lambda x: str(sorted(x))),
    "lazy-queryable": (_lazy([1]), _lazy([2]), lambda x: str(x.to_native().collect()["a"][0])),
}


@pytest.mark.parametrize("name", list(_UNSHAREABLE))
async def test_values_the_key_cant_encode_run_every_time(calls, name):
    first, second, show = _UNSHAREABLE[name]

    def probe(x) -> str:
        calls.args.append(x)
        return show(x)

    tool = _value_node(probe, first(), user="alice")
    assert tool.key().startswith(LOCAL_KEY) and tool.key() == tool.key()
    assert (await tool.run()).value == show(first()) and not tool.stale
    assert (await _value_node(probe, second(), user="alice").run()).value == show(second())
    assert (await _value_node(probe, first(), user="alice").run()).value == show(first())
    assert len(calls.args) == 3


@pytest.mark.parametrize("column", ["period", "interval", "sparse", "categorical"])
async def test_a_selected_column_of_any_dtype_runs(calls, column):
    make, _second, _show = _UNSHAREABLE[column]

    def probe(x) -> str:
        calls.args.append(x)
        return str(len(x))

    tool = _value_node(probe, pd.DataFrame({"m": make()}), argument="{{ value.m }}", user="a")
    assert tool.key() == tool.key()
    assert (await tool.run()).value == "2" and len(calls.args) == 1 and not tool.stale


async def test_a_local_result_follows_changes_made_in_place(calls):
    def probe(x) -> str:
        calls.args.append(x)
        return str(x["n"].sum())

    value = pd.DataFrame({"n": [10, 20], "m": pd.period_range("2024-01", periods=2, freq="M")})
    tool = _value_node(probe, value, user="alice")
    assert (await tool.run()).value == "30"
    value.loc[0, "n"] = 100
    tool.param.trigger("value")
    assert tool.stale
    assert (await tool.run()).value == "120" and not tool.stale and len(calls.args) == 2


class Restless:
    """Prints differently every time, or not at all."""

    def __init__(self, fails=False):
        self.fails = fails

    def __repr__(self):
        if self.fails:
            raise RuntimeError("no repr")
        return str(time.monotonic_ns())


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("projected", [False, True])
async def test_how_an_input_prints_does_not_decide_whether_it_runs(calls, fails, projected):
    def probe(x) -> str:
        calls.args.append(x)
        return "ran"

    value = Restless(fails)
    if projected:
        tool = _value_node(probe, pd.DataFrame({"m": [value]}), argument="{{ value.m }}", user="a")
    else:
        tool = _value_node(probe, value, user="a")
    assert tool.key() == tool.key()
    assert (await tool.run()).value == "ran" and len(calls.args) == 1 and not tool.stale


async def test_replacing_a_local_input_while_it_waits_for_approval_cancels_the_call(calls):
    def total(x) -> str:
        calls.args.append(x)
        return str(x.sum())

    tool = _value_node(total, np.ma.array([1, 2], mask=[0, 1]), user="a")
    tool.approval = "always"
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None)
    card = tool._card
    tool.value = np.ma.array([1, 2], mask=[1, 0])
    card.approve()
    assert await run is None and not calls.args
    assert tool.result is None and tool._approval is None


@pytest.mark.parametrize("replace", ["replace", "trigger"])
async def test_replacing_a_local_input_after_a_run_makes_it_stale(calls, replace):
    def shown(x) -> str:
        calls.args.append(x)
        return x.iloc[0].isoformat()

    tool = _value_node(shown, pd.Series([_cst(-6)]), user="a")
    assert (await tool.run()).value.endswith("-06:00") and not tool.stale
    if replace == "replace":
        tool.value = pd.Series([_cst(8)])
    else:
        tool.param.trigger("value")
    assert tool.stale
    assert (await tool.run()).value.endswith("+08:00" if replace == "replace" else "-06:00")
    assert not tool.stale and len(calls.args) == 2


def test_a_local_key_is_never_cached():
    key = call_key("t", {"x": object()})
    assert key.startswith(LOCAL_KEY)
    tool_node.remember(ToolResult(tool="t", key=key, kind="text", at="", value="rows"))
    assert tool_node.cached(key) is None


async def test_a_tool_taking_ctx_answers_for_its_own_person_and_dashboard(calls):
    def summarize(data: pd.DataFrame, ctx) -> str:
        calls.args.append(ctx)
        return f"{ctx.person} on {ctx.asset['id']}"

    def node(person, asset, user=None):
        models = ModelService(user=person, asset=lambda: {"id": asset})
        service = ToolService(tools=_tools(calls, summarize=summarize), models=models, user=user)
        editor, _source, node = _editor(service, tool="summarize")
        return _tool(editor, node)

    # The person comes from the session's models only, as when no tool user is configured.
    alice = node("alice", "one")
    assert (await alice.run()).value == "alice on one"
    assert tool_node._CACHE == {}
    bob = node("bob", "one")
    assert bob.key() != alice.key()
    assert (await bob.run()).value == "bob on one" and bob.text == "bob on one"
    # The same person on another dashboard isn't served the first dashboard's result.
    assert (await node("alice", "two", user="alice").run()).value == "alice on two"
    assert len(calls.args) == 3


async def test_output_copied_from_another_dashboard_is_stale_after_a_run(calls):
    def summarize(data: pd.DataFrame, ctx) -> str:
        calls.args.append(ctx)
        return ctx.asset["id"]

    def node(asset):
        models = ModelService(user="alice", asset=lambda: {"id": asset})
        service = ToolService(tools=_tools(calls, summarize=summarize), models=models)
        editor, _source, node = _editor(service, tool="summarize")
        return _tool(editor, node)

    one, two = node("one"), node("two")
    assert (await one.run()).value == "one" and (await two.run()).value == "two"
    two.output = dict(one.output)
    assert two.text == "one" and two.stale


async def test_a_restored_local_result_is_stale_until_this_node_runs(calls):
    def probe(x) -> str:
        calls.args.append(x)
        return x.value

    box = Box("first")
    saved = _value_node(probe, box, user="alice")
    await saved.run()
    assert saved.output["key"].startswith(LOCAL_KEY) and not saved.stale
    box.value = "second"
    restored = _value_node(probe, box, user="alice")
    restored.output = dict(saved.output)
    assert restored.text == "first" and restored.stale
    assert (await restored.run(force=True)).value == "second" and not restored.stale
    # The node's own run stays current while its inputs are unchanged.
    restored._check()
    assert not restored.stale


def test_a_tool_registered_per_user_is_scoped_to_the_user():
    def rows(n: int) -> int:
        return n

    try:
        register_tool(rows, per_user=True)
        assert ToolService(user="a").scope("rows") != ToolService(user="b").scope("rows")
        assert ToolService(models=ModelService(user="a")).scope("rows") == ToolService(
            user="a"
        ).scope("rows")
        assert ToolService(user="a").shares("rows") and not ToolService().shares("rows")
        assert call_key("rows", {"n": 1}, "", ToolService().shares("rows")).startswith(LOCAL_KEY)
        register_tool(rows)
        assert ToolService(user="a").scope("rows") != ToolService(user="b").scope("rows")
        assert ToolService().shares("rows")
    finally:
        tool_node.unregister_tool("rows")


@pytest.mark.parametrize(
    "first, second, shared",
    [
        ({"user": "alice"}, {"user": "alice"}, True),
        ({"models": ModelService(user="alice")}, {"user": "alice"}, True),
        ({"user": "anonymous"}, {"user": "anonymous"}, False),
        ({"user": ""}, {"user": ""}, False),
        ({"user": "Guest"}, {"user": "Guest"}, False),
        ({}, {}, False),
        (
            {"user": "alice", "models": ModelService(user="bob")},
            {"user": "alice", "models": ModelService(user="carol")},
            False,
        ),
    ],
)
async def test_per_user_results_are_shared_only_between_sessions_of_a_known_person(
    calls, first, second, shared
):
    def probe(x: int) -> str:
        calls.args.append(x)
        return f"call {len(calls.args)}"

    assert (await _value_node(probe, 1, per_user=True, **first).run()).value == "call 1"
    result = await _value_node(probe, 1, per_user=True, **second).run()
    assert result.value == ("call 1" if shared else "call 2")


@pytest.mark.parametrize("per_user", [False, True])
@pytest.mark.parametrize(
    "first, second",
    [
        (
            {"user": "alice", "models": ModelService(user="shared-model")},
            {"user": "bob", "models": ModelService(user="shared-model")},
        ),
        ({"user": "alice"}, {"user": "alice "}),
    ],
    ids=["conflicting-models-user", "untrimmed-id"],
)
async def test_results_are_not_shared_between_callers_named_differently(
    calls, first, second, per_user
):
    def probe(x: int) -> str:
        calls.args.append(x)
        return f"call {len(calls.args)}"

    await _value_node(probe, 1, per_user=per_user, **first).run()
    result = await _value_node(probe, 1, per_user=per_user, **second).run()
    assert result.value == "call 2" and result.by == second["user"]


async def test_a_restored_ctx_result_is_stale_for_another_person_and_dashboard(calls):
    def summarize(data: pd.DataFrame, ctx) -> str:
        calls.args.append(ctx)
        return f"{ctx.person} on {ctx.asset['id']}"

    def node(person, asset, output=None):
        models = ModelService(user=person, asset=lambda: {"id": asset})
        service = ToolService(tools=_tools(calls, summarize=summarize), models=models, user="u")
        config = {"tool": "summarize", **({"output": output} if output else {})}
        editor, _source, node = _editor(service, **config)
        return _tool(editor, node)

    alice = node("alice", "one")
    await alice.run()
    bob = node("bob", "two", output=dict(alice.output))
    assert bob.text == "alice on one" and bob.stale
    assert (await bob.run()).value == "bob on two"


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
    # The first call's result is cached, so going back reuses it without calling.
    assert not tool.stale and len(calls.args) == 2


async def test_the_result_kind_picks_the_port_the_result_goes_to(calls):
    editor, _source, node = _editor(_service(_tools(calls)))
    tool = _tool(editor, node)
    await tool.run()
    assert tool.table is not None
    tool.result_kind = "text"
    assert tool.table is None and '"kind"' in tool.text


async def test_running_again_calls_the_tool_even_with_a_cached_result(calls):
    editor, _source, node = _editor(_service(_tools(calls)))
    tool = _tool(editor, node)
    await tool.run()
    await tool.run()
    assert len(calls.args) == 1
    await tool.run(force=True)
    assert len(calls.args) == 2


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


async def _approve_when_asked(tool):
    await _until(lambda: tool.waiting and tool._card is not None)
    card = tool._card
    card.approve()
    return card


async def test_a_tool_that_needs_approval_waits_for_it_then_runs(calls):
    audited = []
    editor, _source, node = _editor(_service(_tools(calls, approval=True), audited))
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    card = await _approve_when_asked(tool)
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
    await _until(lambda: tool.waiting and tool._card is not None)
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
    await _until(lambda: tool.waiting and tool._card is not None)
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
    await _until(lambda: tool.waiting)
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
    await _until(lambda: tool.waiting)
    tool._card.approve()
    await run
    assert len(calls.args) == 2


async def test_someone_the_rule_does_not_name_cannot_approve(calls):
    rule = ApprovalRule("count", approvers={"boss"})
    editor, _source, node = _editor(_service(_tools(calls), rules=[rule]))
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting)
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
    await _until(lambda: tool.waiting)
    tool._card.approve()
    await run
    assert len(calls.args) == 1


async def test_every_run_asks_when_the_node_says_so(calls):
    editor, _source, node = _editor(_service(_tools(calls)), approval="always")
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting)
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

    from .test_agent_tools import _app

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
    from panel_flowdash.asset_store import MemoryAssetStore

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
    await _until(lambda: post.waiting and post._card is not None)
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
    from panel_flowdash.asset_store import MemoryAssetStore

    store = MemoryAssetStore()
    app, _posted = _mcp_app(store, monkeypatch)
    app.tool_authorize = lambda identity, name: not name.endswith("post_message")
    service = app._editor.context[CONTEXT_KEY]
    tools = await service.discover()
    assert set(tools) == {"mcp_slack__list_channels"}
    with pytest.raises(tool_node.ToolRefused, match="may not use"):
        await service.call("mcp_slack__post_message", {"channel": "#x", "text": "y"}, timeout=5)


async def test_an_mcp_tool_not_listed_yet_is_listed_before_its_first_call(monkeypatch):
    from panel_flowdash.asset_store import MemoryAssetStore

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
    await _until(lambda: tool.waiting and tool._card is not None)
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
    await _until(lambda: tool.waiting and tool._card is not None)
    tool._standing_button.param.trigger("clicks")
    await run
    standing = dict(tool.standing)

    other, _source, other_node = _editor(
        _service(_tools(calls, approval=True), [], asset="other", trail=trail), standing=standing
    )
    copied = _tool(other, other_node)
    run = asyncio.ensure_future(copied.run(force=True))
    await _until(lambda: copied.waiting)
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
    editor, _, node = _editor(service, **config)
    tool = _tool(editor, node)
    editor.read_only = policy == "viewer"
    tool_node.remember(
        ToolResult(
            tool="count", key=tool.key(), kind="text", at="2026-12-06T10:00:00", value="cached"
        )
    )
    tool._check()
    assert tool._result is None
    if policy == "viewer":
        assert await tool.run() is None
        assert "Only people who may edit" in tool.message
    else:
        run = asyncio.create_task(tool.run())
        await _until(lambda: tool.waiting or run.done())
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
    tool_node.remember(
        ToolResult(
            tool="mcp_db__query", key=key, kind="text", at="2026-12-06T10:00:00", value="a's rows"
        )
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
    from panel_flowdash.asset_store import MemoryAssetStore

    app, _posted = _mcp_app(MemoryAssetStore(), monkeypatch, offered_to=("assistant",))
    service = app._editor.context[CONTEXT_KEY]
    assert await service.discover() == {}


async def _approve_standing(tool):
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None)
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
    await _until(lambda: tool.waiting)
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
    await _until(lambda: tool.waiting and tool._card is not None)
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
    from panel_flowdash.asset_store import MemoryAssetStore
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
    await _until(lambda: tool.waiting)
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
    await _until(lambda: tool.waiting)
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
    await _until(lambda: tool.waiting)
    tool._drop_approval()
    assert await run is None and not calls.args


async def test_no_one_signed_in_gets_no_standing_approval(calls):
    trail, audited = AuditTrail(), []
    service = _service(_tools(calls, approval=True), audited, trail=trail, user=None)
    editor, _source, node = _editor(service)
    tool = _tool(editor, node)
    run = asyncio.ensure_future(tool.run())
    await _until(lambda: tool.waiting and tool._card is not None)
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
