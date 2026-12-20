"""DashboardOps previews and bulk replaces: generated ids, concurrent edits, bounds and restricted bodies."""

import asyncio
import json

import param
import pytest
import yaml
from panel.viewable import Viewer

from panel_flowdash import FlowDash, MemoryAssetStore, register
from panel_flowdash.agent import DashboardOps, OperationError, OutputUnavailable
from panel_flowdash.agent.preview import _OMITTED
from panel_flowdash.asset_store import AssetEdge, AssetItem
from tests._helpers.editors import COMPONENTS, _editor

CALLS = []


@register(
    page=False, component=True, title="Counted secret", provides=[{"key": "value", "type": "int"}]
)
def counted_secret(config):
    CALLS.append("secret")
    config.value = 1
    return "secret"


@register(page=False, component=True, title="Wide", provides=[{"key": "df", "type": "DataFrame"}])
def wide(config):
    import pandas as pd

    config.df = pd.DataFrame({("c" * 5000) + str(i): ["x" * 1000] * 30 for i in range(60)})
    return "wide"


@register(page=False, component=True, title="Boom", provides=[{"key": "v", "type": "int"}])
def boom(config):
    raise RuntimeError("failed " + "y" * 50_000)


EXTRA = {**COMPONENTS, "T/counted": counted_secret, "T/wide": wide, "T/boom": boom}


def _extra_editor(store=None, **params):
    return FlowDash(
        components=EXTRA,
        include_builtin_components=False,
        notifications=False,
        store=store,
        user="alice",
        authorize_component=lambda e: e.app_id not in ("T/secret", "T/counted"),
        **params,
    )


@pytest.fixture
def generated():
    """A dashboard with generated ids: a restricted source feeding a doubler."""
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Fin")
    model.items = [
        AssetItem("T__counted_a1b2c3", "T/counted"),
        AssetItem("T__doubler_d4e5f6", "T/doubler"),
    ]
    model.edges = [AssetEdge("T__counted_a1b2c3", "value", "T__doubler_d4e5f6", "value")]
    store.save_asset(model)
    editor = _extra_editor(store)
    ops = DashboardOps(editor)
    ops.open_dashboard(model.asset_id)
    return ops


def test_previewing_the_canvas_yaml_matches_previewing_the_canvas(generated):
    CALLS.clear()
    canvas = generated.preview()
    text = generated.preview(generated.get_dashboard())
    assert canvas == text
    assert canvas["nodes"]["counted_a1b2c3"]["status"] == "restricted"
    assert CALLS == []


def test_dropping_the_restricted_connection_is_refused(generated):
    doc = yaml.safe_load(generated.get_dashboard())
    doc["nodes"]["n"] = {"component": "T/number"}
    doc["edges"] = [{"from": "n.value", "to": "doubler_d4e5f6.value"}]
    with pytest.raises(OperationError) as info:
        generated.replace_yaml(yaml.safe_dump(doc), revision=generated.revision())
    message = str(info.value)
    assert "keep {from: counted_a1b2c3, to: doubler_d4e5f6.value}" in message
    assert "already fed by a restricted node" in message
    assert len(generated.editor._tile_items) == 2


def test_hardened_reading_covers_replace_and_preview(generated):
    bomb = "flowdash: 1\nnodes: &a [*a]\n"
    with pytest.raises(OperationError, match="anchors and aliases"):
        generated.replace_yaml(bomb, revision=generated.revision())
    with pytest.raises(OperationError, match="anchors and aliases"):
        generated.preview(bomb)


@pytest.mark.parametrize("nodes", ["[a]", "abc"])
async def test_malformed_nodes_are_refused_before_the_canvas_checks(generated, nodes):
    text = generated.get_dashboard().split("nodes:")[0] + f"nodes: {nodes}\n"
    calls = []
    original = generated._refused_nodes
    generated._refused_nodes = lambda *args: calls.append(args) or original(*args)
    for refuse in (
        lambda: generated.replace_yaml(text),
        lambda: generated.preview(text),
    ):
        with pytest.raises(OperationError, match="nodes: must be a mapping"):
            refuse()
    with pytest.raises(OperationError, match="nodes: must be a mapping"):
        await generated.replace_yaml_async(text)
    with pytest.raises(OperationError, match="nodes: must be a mapping"):
        await generated.preview_async(text)
    assert calls == []


async def test_async_replace_refuses_edits_made_while_importing(monkeypatch):
    editor = _editor()
    editor.new_dashboard("Mine")
    ops = DashboardOps(editor)
    ops.add_node("T/number")
    text = ops.get_dashboard()
    original = editor.ensure_components_loaded_async

    async def slow(ids):
        await asyncio.sleep(0.1)
        await original(ids)

    monkeypatch.setattr(editor, "ensure_components_loaded_async", slow)

    async def user_edit():
        await asyncio.sleep(0.02)
        editor.add_component("T/doubler")

    task = asyncio.ensure_future(user_edit())
    with pytest.raises(OperationError, match="changed since this YAML was read"):
        await ops.replace_yaml_async(text)
    await task
    assert [i["component_id"] for i in editor._tile_items] == ["T/number", "T/doubler"]


async def test_async_replace_times_out(monkeypatch):
    editor = _editor()
    editor.new_dashboard("Mine")
    ops = DashboardOps(editor)

    async def stuck(ids):
        await asyncio.sleep(1)

    monkeypatch.setattr(editor, "ensure_components_loaded_async", stuck)
    with pytest.raises(OperationError, match="longer than"):
        await ops.replace_yaml_async(ops.get_dashboard(), timeout=0.05)


def test_the_report_and_its_messages_stay_small():
    editor = _extra_editor()
    editor.new_dashboard("x")
    report = DashboardOps(editor).preview(
        "flowdash: 1\nnodes:\n  w: {component: T/wide}\n  b: {component: T/boom}\n"
    )
    assert len(json.dumps(report, default=str)) < 25_000
    assert all(len(n.get("message", "")) <= 201 for n in report["nodes"].values())


def test_an_overlong_report_drops_the_oldest_samples_and_keeps_the_newest():
    editor = _extra_editor()
    editor.new_dashboard("x")
    nodes = "".join(f"  w{i}: {{component: T/wide}}\n" for i in range(4))
    report = DashboardOps(editor).preview(f"flowdash: 1\nnodes:\n{nodes}", rows=20)
    outputs = {name: node["outputs"] for name, node in report["nodes"].items()}
    assert list(outputs) == ["w0", "w1", "w2", "w3"]
    assert isinstance(outputs["w3"], dict) and "df" in outputs["w3"]
    assert isinstance(outputs["w0"], str) and outputs["w0"].startswith("omitted")
    kept = [name for name, value in outputs.items() if isinstance(value, dict)]
    assert kept == list(outputs)[-len(kept) :]


def test_an_overlong_report_keeps_the_sample_of_the_node_the_yaml_adds():
    editor = _extra_editor()
    editor.new_dashboard("x")
    ops = DashboardOps(editor)
    old = "".join(f"  w{i}: {{component: T/wide}}\n" for i in range(3))
    revision = ops.get_dashboard().splitlines()[0]
    ops.replace_yaml(f"{revision}\nflowdash: 1\nnodes:\n{old}")
    report = ops.preview(f"flowdash: 1\nnodes:\n  fresh: {{component: T/wide}}\n{old}", rows=20)
    outputs = {name: node["outputs"] for name, node in report["nodes"].items()}
    assert next(iter(outputs)) == "fresh"
    assert isinstance(outputs["fresh"], dict) and "df" in outputs["fresh"]
    assert isinstance(outputs["w0"], str) and outputs["w0"].startswith("omitted")


def test_preview_keeps_the_hosts_unknown_component_rule():
    editor = _editor(import_unknown_components=False)
    editor.new_dashboard("x")
    assert DashboardOps(editor)._scratch_editor().import_unknown_components is False


def test_a_new_draft_previews_on_its_own(generated):
    report = generated.preview("flowdash: 1\nnodes:\n  n: {component: T/number}\n")
    assert report["status"] == "ok" and list(report["nodes"]) == ["n"]


@pytest.mark.parametrize("secret_id", ["secret", "T__counted_a1b2c3"])
def test_connect_refuses_an_input_a_restricted_node_feeds(secret_id):
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Fin")
    model.items = [AssetItem(secret_id, "T/counted"), AssetItem("double", "T/doubler")]
    model.edges = [AssetEdge(secret_id, "value", "double", "value")]
    store.save_asset(model)
    ops = DashboardOps(_extra_editor(store))
    ops.open_dashboard(model.asset_id)
    number = ops.add_node("T/number")
    with pytest.raises(OperationError, match="already fed by a component you do not have"):
        ops.connect(f"{number}.value", "double.value")
    assert ops.editor.graph.edges == []
    assert not [i for i in ops.validate() if i.severity == "error"]


class Reciprocal(Viewer):
    """A Viewer whose output fails once its input is zero."""

    value = param.Number(default=1)

    @param.output(param.Number)
    @param.depends("value")
    def inverse(self):
        return 1 / self.value

    def __panel__(self):
        return str(self.value)


@register(page=False, component=True, title="Zero", provides=[{"key": "value", "type": "float"}])
def zero(config):
    config.value = 0
    return "zero"


FAILING = (
    "flowdash: 1\nnodes:\n  z: {component: T/zero}\n  r: {component: T/reciprocal}\n"
    "  s: {component: T/reciprocal}\n  ok: {component: T/reciprocal}\nedges:\n"
    "  - {from: z.value, to: r.value}\n  - {from: r.inverse, to: s.value}\n"
)


@pytest.fixture
def failing():
    editor = FlowDash(
        {"T/zero": zero, "T/reciprocal": Reciprocal},
        include_builtin_components=False,
        notifications=False,
        propagate_failures=True,
    )
    editor.new_dashboard("Failing")
    yield DashboardOps(editor)
    editor.dispose()


@pytest.mark.failures
def test_preview_marks_a_node_whose_output_failed(failing):
    report = failing.preview(FAILING)
    nodes = report["nodes"]
    assert report["status"] == "failed"
    assert nodes["r"]["status"] == "failed"
    assert nodes["r"]["message"] == "output 'inverse' failed: ZeroDivisionError: division by zero"
    assert nodes["r"]["outputs"]["inverse"]["type"] == "failure"
    assert nodes["s"]["status"] == "failed"
    assert nodes["s"]["message"].startswith("input 'value' failed upstream")
    assert nodes["z"]["status"] == nodes["ok"]["status"] == "ok"


@pytest.mark.failures
def test_preview_without_samples_still_marks_a_failed_output(failing):
    from panel_flowdash.agent.preview import preview_editor

    failing.replace_yaml(FAILING, revision=failing.revision())
    report = preview_editor(failing.editor, failing._names(), samples=False)
    assert report["nodes"]["r"]["status"] == "failed"
    assert "outputs" not in report["nodes"]["r"]


@pytest.mark.failures
def test_replacing_warns_about_the_node_that_failed_not_those_it_feeds(failing):
    issues = failing.replace_yaml(FAILING, revision=failing.revision())
    (failed,) = [i for i in issues if i.message.startswith("The node failed")]
    assert failed.severity == "warning"
    assert str(failed) == (
        "nodes.r: The node failed: output 'inverse' failed: ZeroDivisionError: division by zero"
    )


@pytest.mark.failures
async def test_replacing_async_warns_about_failed_nodes(failing):
    issues = await failing.replace_yaml_async(FAILING, revision=failing.revision())
    assert [i.path for i in issues if i.message.startswith("The node failed")] == ["nodes.r"]


class Broken(Viewer):
    """A Viewer whose output fails with its default config, on its very first run."""

    divisor = param.Number(default=0)

    @param.output(param.Number)
    @param.depends("divisor")
    def ratio(self):
        return 1 / self.divisor

    def __panel__(self):
        return "broken"


def _plain_editor(**params):
    editor = FlowDash(
        {"T/zero": zero, "T/reciprocal": Reciprocal, "T/broken": Broken},
        include_builtin_components=False,
        notifications=False,
        **params,
    )
    editor.new_dashboard("Plain")
    return DashboardOps(editor)


BROKEN = "flowdash: 1\nnodes:\n  b: {component: T/broken}\n  ok: {component: T/reciprocal}\n"


@pytest.mark.parametrize("propagate", [False, pytest.param(True, marks=pytest.mark.failures)])
def test_an_output_failing_on_its_first_run_is_reported(propagate):
    ops = _plain_editor(propagate_failures=propagate)
    report = ops.preview(BROKEN)
    reason = report["nodes"]["b"]["message"]
    assert reason.startswith("output 'ratio' failed: ZeroDivisionError: ")
    assert report["status"] == "failed"
    assert report["nodes"]["b"] == {
        "component": "T/broken",
        "status": "failed",
        "message": reason,
        "outputs": {"ratio": {"type": None, "value": None}},
    }
    assert report["nodes"]["ok"]["status"] == "ok"
    issues = ops.replace_yaml(BROKEN, revision=ops.revision())
    assert [str(i) for i in issues] == [f"nodes.b: The node failed: {reason}"]
    with pytest.raises(OutputUnavailable, match="'b' has failed") as info:
        ops.node_output("b.ratio")
    assert info.value.status == "failed"
    assert ops.node_output("ok.inverse") == 1


def test_an_output_that_recovers_is_no_longer_failed():
    ops = _plain_editor()
    ops.replace_yaml(BROKEN, revision=ops.revision())
    broken = ops.editor._component_instances[ops._instance("b")]
    broken.divisor = 4
    assert ops.preview()["nodes"]["b"]["status"] == "ok"
    assert ops.node_output("b.ratio") == 0.25
    broken.divisor = 0
    assert ops.preview()["nodes"]["b"]["status"] == "failed"
    with pytest.raises(OutputUnavailable):
        ops.node_output("b.ratio")


def test_replacing_a_healthy_dashboard_adds_no_failure_warnings():
    ops = _plain_editor()
    text = "flowdash: 1\nnodes:\n  ok: {component: T/reciprocal}\n"
    assert ops.replace_yaml(text, revision=ops.revision()) == []


class Pending(Viewer):
    """A Viewer whose output has no value until its input is set, by raising ``param.Skip``."""

    value = param.Number(default=None, allow_None=True)

    @param.output(param.Number)
    @param.depends("value")
    def doubled(self):
        if self.value is None:
            raise param.Skip
        return self.value * 2

    def __panel__(self):
        return "pending"


class AsyncPending(Pending):
    @param.output(param.Number)
    @param.depends("value")
    async def doubled(self):
        if self.value is None:
            raise param.Skip
        return self.value * 2


@pytest.mark.parametrize("component", [Pending, AsyncPending])
async def test_an_output_skipping_its_value_is_not_a_failure(component):
    editor = FlowDash(
        {"T/pending": component}, include_builtin_components=False, notifications=False
    )
    editor.new_dashboard("Pending")
    ops = DashboardOps(editor)
    text = "flowdash: 1\nnodes:\n  p: {component: T/pending}\n"
    assert (await ops.preview_async(text))["nodes"]["p"]["status"] == "ok"
    assert await ops.replace_yaml_async(text, revision=ops.revision()) == []
    instance = editor._component_instances[ops._instance("p")]
    instance.value = 2
    instance.value = None
    await asyncio.sleep(0.05)
    assert ops.preview()["nodes"]["p"]["status"] == "ok"
    editor.dispose()


def test_preview_reads_samples_only_while_they_fit():
    import pandas as pd

    from .test_queryable import QueryableSource, TrackingQueryable

    editor = FlowDash(
        {"T/source": QueryableSource}, include_builtin_components=False, notifications=False
    )
    editor.new_dashboard("Wide")
    ops = DashboardOps(editor)
    queries = []
    for i in range(12):
        query = TrackingQueryable(pd.DataFrame({f"c{j}": range(5) for j in range(100)}))
        source = editor.add_component("T/source", instance_id=f"s{i}")
        editor._component_instances[source].data = query
        queries.append(query)
    editor.end_turn()
    for query in queries:
        query.log.clear()
    report = ops.preview()
    reads = [i for i, query in enumerate(queries) if ("to_frame", 5) in query.log]
    sampled = [name for name, node in report["nodes"].items() if isinstance(node["outputs"], dict)]
    assert len(report["nodes"]) == 12
    assert all(node["status"] == "ok" for node in report["nodes"].values())
    # The newest first, and one read past the last sample that fits.
    kept = len(sampled)
    assert 1 < kept < 12 and sampled == [f"s{i}" for i in range(12 - kept, 12)]
    assert reads == list(range(11 - kept, 12))
    assert len(json.dumps(report)) < 21_000
    columns = report["nodes"]["s11"]["outputs"]["data"]
    assert len(columns["columns"]) == 50 and columns["columns_not_shown"] == 50
    editor.dispose()


def test_cached_schemas_only_take_the_room_samples_leave():
    import pandas as pd

    from .test_queryable import QueryableSource

    editor = FlowDash(
        {"T/source": QueryableSource}, include_builtin_components=False, notifications=False
    )
    editor.new_dashboard("Schemas")
    ops = DashboardOps(editor)
    wide = pd.DataFrame({f"a_rather_long_column_name_{'x' * 120}_{j}": [1] for j in range(50)})
    sources = [editor.add_component("T/source", instance_id=f"s{i}") for i in range(4)]
    for source in sources:
        editor._component_instances[source].data = wide
    editor.end_turn()
    for source in sources:
        editor._component_instances[source].data = None
    items = {item["instance_id"]: item for item in editor._tile_items}
    assert all(items[source].get("output_schema") for source in sources)
    report = ops.preview()
    assert len(json.dumps(report)) <= 20_500
    assert all(node["outputs"] != _OMITTED for node in report["nodes"].values())
    with_schema = [name for name, node in report["nodes"].items() if "output_schema" in node]
    assert with_schema and with_schema == [f"s{i}" for i in range(4 - len(with_schema), 4)]
    editor.dispose()
