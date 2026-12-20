"""Reading the nodes of a dashboard, their config and their live outputs through the operations API."""

from unittest.mock import patch

import pandas as pd
import param
import pytest
import yaml

from panel_flowdash import FlowDash, MemoryAssetStore, register
from panel_flowdash.agent import DashboardOps, OperationError, OutputUnavailable
from panel_flowdash.asset_store import AssetEdge, AssetItem

from .test_agent_ops import (
    COMPONENTS,
    _editor,
    store,  # noqa: F401
)
from .test_editor import FAILING_COMPONENTS


class Holder(param.Parameterized):
    rows = param.Integer(default=2)


@register(
    page=False,
    component=True,
    title="Frame",
    config_schema=Holder,
    provides=[{"key": "df", "type": "DataFrame"}, {"key": "nothing", "type": "str"}],
)
def frame(config, instance_config):
    config.df = pd.DataFrame({"a": list(range(instance_config.rows))})
    config.nothing = None
    return "frame"


@register(
    page=False,
    component=True,
    title="Fetch",
    aliases=["Old/fetch"],
    provides=[{"key": "out", "type": "str"}],
)
def fetch(config):
    return "fetch"


@register(
    page=False,
    component=True,
    title="Needs",
    provides=[{"key": "out", "type": "int"}],
    requires=[{"key": "x", "type": "int"}],
)
def needs(config):
    return "needs"


@register(
    page=False,
    component=True,
    title="Renamed",
    aliases=["Old/renamed"],
    port_aliases={"source": "table", "rows": "out"},
    provides=[{"key": "out", "type": "int"}],
    requires=[{"key": "table", "type": "int", "required": False}],
)
def renamed(config):
    return "renamed"


@pytest.fixture
def ops():
    editor = FlowDash(
        components={**COMPONENTS, "T/frame": frame, "T/needs": needs},
        include_builtin_components=False,
        notifications=False,
        user="alice",
    )
    editor.new_dashboard("Mine")
    ops = DashboardOps(editor)
    ops.add_node("T/number", name="base")
    ops.add_node("T/doubler", name="twice")
    ops.connect("base.value", "twice.value")
    ops.add_node("T/frame", {"rows": 3}, name="frame")
    ops.add_node("T/needs", name="waits")
    yield ops
    editor.dispose()


def _opened(store, **params):  # noqa: F811
    editor = _editor(store, **params)
    (model,) = store._all_assets()
    ops = DashboardOps(editor)
    ops.open_dashboard(model.asset_id)
    return ops


def test_nodes_in_placement_order(ops):
    nodes = ops.nodes()
    assert [(n["name"], n["component"]) for n in nodes] == [
        ("base", "T/number"),
        ("twice", "T/doubler"),
        ("frame", "T/frame"),
        ("waits", "T/needs"),
    ]
    assert nodes[2]["output_schema"] == {
        "df": [{"name": "a", "type": nodes[2]["output_schema"]["df"][0]["type"]}]
    }
    assert "output_schema" not in nodes[0]
    assert ops.nodes("T/doubler") == [{"name": "twice", "component": "T/doubler"}]


def test_nodes_match_former_component_ids():
    editor = FlowDash(
        components={**COMPONENTS, "T/fetch": fetch},
        include_builtin_components=False,
        notifications=False,
        user="alice",
    )
    editor.new_dashboard("Fetch")
    ops = DashboardOps(editor)
    ops.add_node("Old/fetch", name="fetched")
    assert [n["name"] for n in ops.nodes("Old/fetch")] == ["fetched"]
    assert [n["name"] for n in ops.nodes("T/fetch")] == ["fetched"]
    editor.dispose()


def test_node_config_is_a_copy(ops):
    config = ops.node_config("frame")
    assert config == {"rows": 3}
    config["rows"] = 9
    assert ops.node_config("frame") == {"rows": 3}
    with pytest.raises(OperationError, match="No node 'nope'"):
        ops.node_config("nope")


def test_node_output_values(ops):
    assert ops.node_output("base", "value") == 21
    assert ops.node_output("twice.doubled") == 42
    frame = ops.node_output("frame.df")
    assert isinstance(frame, pd.DataFrame) and len(frame) == 3
    assert ops.node_output("frame", "df") is frame
    assert ops.node_output("frame.nothing") is None
    with pytest.raises(OperationError, match="has no output 'value'"):
        ops.node_output("twice.value")
    with pytest.raises(OperationError, match="not both"):
        ops.node_output("frame.df", "df")
    with pytest.raises(OperationError, match=r"Name the output as 'frame.<port>'"):
        ops.node_output("frame")


def test_waiting_node_has_no_output(ops):
    with pytest.raises(OutputUnavailable, match="'waits' is waiting") as info:
        ops.node_output("waits.out")
    assert info.value.status == "waiting"
    assert not isinstance(info.value, OperationError)


@pytest.mark.failures
async def test_failed_output_and_failed_upstream_are_reported():
    editor = FlowDash(
        FAILING_COMPONENTS,
        notifications=False,
        propagate_failures=True,
        include_builtin_components=False,
    )
    ops = DashboardOps(editor)
    ops.add_node("Demo/inverse", name="src")
    ops.add_node("Demo/inverse", name="dst")
    ops.connect("src.inverse", "dst.value")
    source_state = editor.graph.get_state(editor.export_dashboard()["items"][0]["instance_id"])
    source_state.value = 4
    assert ops.node_output("dst.inverse") == 4
    source_state.value = 0
    with pytest.raises(OutputUnavailable) as info:
        ops.node_output("src.inverse")
    assert info.value.status == "failed"
    with pytest.raises(
        OutputUnavailable, match="'dst' has failed: input 'value' failed upstream"
    ) as info:
        ops.node_output("dst.inverse")
    assert info.value.status == ops.preview()["nodes"]["dst"]["status"] == "failed"
    editor.dispose()


def test_restricted_node_is_masked(store):  # noqa: F811
    ops = _opened(store)
    assert ops.nodes() == [
        {"name": "secret", "component": "flowdash:restricted"},
        {"name": "double", "component": "T/doubler"},
    ]
    assert ops.nodes("T/secret") == []
    with pytest.raises(PermissionError, match=r"^'secret' is restricted\.$"):
        ops.node_config("secret")
    for ref in ("secret.value", "secret.nope"):
        with pytest.raises(PermissionError, match=r"^'secret' is restricted\.$") as info:
            ops.node_output(ref)
        assert "Secret source" not in str(info.value)
    with pytest.raises(OutputUnavailable, match="waiting"):
        ops.node_output("double.doubled")


@pytest.mark.parametrize("viewers_can_inspect", [False, True])
def test_viewer_reads_only_what_inspect_allows(store, viewers_can_inspect):  # noqa: F811
    (model,) = store._all_assets()
    ops = _opened(store, access={model.asset_id: "view"}, inspect_outputs=True)
    ops.editor.settings.viewers_can_inspect = viewers_can_inspect
    if viewers_can_inspect:
        assert [n["name"] for n in ops.nodes()] == ["secret", "double"]
        with pytest.raises(OutputUnavailable):
            ops.node_output("double.doubled")
    else:
        for read in (
            ops.nodes,
            lambda: ops.node_config("double"),
            lambda: ops.node_output("double.doubled"),
        ):
            with pytest.raises(PermissionError, match="definition"):
                read()
        with pytest.raises(PermissionError, match="definition"):
            ops.node_output("nope.x")


def test_definition_visible_without_sampling(store):  # noqa: F811
    (model,) = store._all_assets()
    ops = _opened(store, access={model.asset_id: "view"}, inspect_outputs=False)
    assert ops.node_config("double") == {}
    with pytest.raises(PermissionError, match="inspect"):
        ops.node_output("double.doubled")


def test_reads_refused_once_edit_access_is_revoked(store):  # noqa: F811
    (model,) = store._all_assets()
    access = {}
    ops = _opened(store, access=access, inspect_outputs=True)
    ops.add_node("T/number", name="n")
    access[model.asset_id] = "view"
    ops.editor.read_only = True
    for read in (ops.nodes, lambda: ops.node_output("n.value")):
        with pytest.raises(PermissionError):
            read()


def _yaml_doc(ops):
    return yaml.safe_load(ops.get_dashboard())


def test_snapshot_reads_what_the_yaml_says(ops):
    ops.set_inputs("waits", {"x": 3})
    snapshot = ops.snapshot()
    assert snapshot.document == _yaml_doc(ops)
    assert ops.get_dashboard() == f"# revision: {ops.revision()}\n{snapshot.text}"
    assert snapshot.nodes() == ops.nodes()
    assert snapshot.nodes("T/doubler") == ops.nodes("T/doubler")
    assert snapshot.edges() == [{"from": "base.value", "to": "twice.value"}]
    assert snapshot.incoming("twice") == snapshot.outgoing("base") == snapshot.edges()
    assert snapshot.incoming("twice", "value") == snapshot.edges()
    assert snapshot.incoming("base") == snapshot.outgoing("twice") == []
    assert snapshot.inputs("waits") == {"x": 3}
    assert snapshot.inputs("twice") == snapshot.inputs("nope") == {}
    assert snapshot.config("frame") == {"rows": 3}
    assert snapshot.component("frame") == snapshot.resolved_component("frame") == "T/frame"
    assert snapshot.component("nope") is None
    assert snapshot.ids["frame"] == ops.instance_id("frame")
    assert snapshot.names[ops.instance_id("frame")] == "frame"
    assert snapshot.restricted == set() and snapshot.restricted_edges() == []


def test_snapshot_is_detached_and_does_not_follow_edits(ops):
    snapshot = ops.snapshot()
    snapshot.config("frame")["rows"] = 9
    snapshot.nodes()[2]["output_schema"]["df"].clear()
    snapshot.edges().clear()
    snapshot.incoming("twice")[0]["from"] = "frame.df"
    assert snapshot.config("frame") == {"rows": 3}
    assert snapshot.nodes() == ops.nodes()
    assert snapshot.incoming("twice") == [{"from": "base.value", "to": "twice.value"}]
    ops.set_config("frame", {"rows": 4})
    ops.disconnect("base.value", "twice.value")
    assert snapshot.config("frame") == {"rows": 3}
    assert snapshot.edges() == [{"from": "base.value", "to": "twice.value"}]
    fresh = ops.snapshot()
    assert fresh.config("frame") == {"rows": 4} and fresh.edges() == []
    assert ops.node_config("frame") == {"rows": 4}


def test_snapshot_resolves_former_component_ids_and_port_names():
    editor = FlowDash(
        components={**COMPONENTS, "T/renamed": renamed},
        include_builtin_components=False,
        notifications=False,
        user="alice",
    )
    editor.new_dashboard("Renamed")
    ops = DashboardOps(editor)
    ops.add_node("Old/renamed", name="first")
    ops.add_node("T/renamed", name="second")
    ops.connect("first.out", "second.table")
    snapshot = ops.snapshot()
    assert [n["name"] for n in snapshot.nodes("Old/renamed")] == ["first", "second"]
    assert snapshot.nodes("T/renamed") == snapshot.nodes("Old/renamed") == ops.nodes("Old/renamed")
    assert snapshot.resolved_component("first") == "T/renamed"
    edge = {"from": "first.out", "to": "second.table"}
    assert snapshot.incoming("second", "source") == snapshot.incoming("second", "table") == [edge]
    assert snapshot.outgoing("first", "rows") == snapshot.outgoing("first", "out") == [edge]
    assert snapshot.incoming("second", "out") == []
    editor.dispose()


def test_snapshot_names_colliding_ids_as_the_yaml_does():
    assets = MemoryAssetStore()
    model = assets.create_asset("alice", "Collide")
    first, second, third = "T__number_abc123", "T__frame_abc123", "number_abc123"
    model.items = [
        AssetItem(first, "T/number"),
        AssetItem(second, "T/frame"),
        AssetItem(third, "T/doubler"),
    ]
    model.edges = [AssetEdge(first, "value", third, "value")]
    assets.save_asset(model)
    editor = FlowDash(
        components={**COMPONENTS, "T/frame": frame},
        include_builtin_components=False,
        notifications=False,
        store=assets,
        user="alice",
    )
    ops = DashboardOps(editor)
    ops.open_dashboard(model.asset_id)
    snapshot = ops.snapshot()
    names = snapshot.names
    assert len(set(names.values())) == 3
    assert names[third] == "number_abc123" and names[first] != names[third]
    assert set(snapshot.document["nodes"]) == set(_yaml_doc(ops)["nodes"]) == set(names.values())
    assert snapshot.ids[names[second]] == second
    assert snapshot.incoming(names[third]) == [
        {"from": f"{names[first]}.value", "to": f"{names[third]}.value"}
    ]
    assert [n["name"] for n in ops.nodes()] == [names[first], names[second], names[third]]
    editor.dispose()


def test_snapshot_masks_restricted_nodes_and_their_edges(store):  # noqa: F811
    ops = _opened(store)
    snapshot = ops.snapshot()
    assert snapshot.document == _yaml_doc(ops)
    assert snapshot.nodes() == ops.nodes()
    assert snapshot.nodes("T/secret") == []
    assert snapshot.component("secret") == "flowdash:restricted"
    assert snapshot.resolved_component("secret") is None
    assert snapshot.config("secret") == snapshot.inputs("secret") == {}
    assert "SELECT" not in snapshot.text
    assert snapshot.restricted == {"secret"}
    edge = {"from": "secret", "to": "double.value"}
    assert snapshot.edges() == snapshot.restricted_edges() == [edge]
    assert snapshot.incoming("double", "value") == snapshot.outgoing("secret", "value") == [edge]


def test_snapshot_refused_when_the_definition_is_hidden(store):  # noqa: F811
    (model,) = store._all_assets()
    ops = _opened(store, access={model.asset_id: "view"}, inspect_outputs=True)
    with pytest.raises(PermissionError, match="definition"):
        ops.snapshot()
    ops.editor.settings.viewers_can_inspect = True
    assert [n["name"] for n in ops.snapshot().nodes()] == ["secret", "double"]


def test_names_and_nodes_read_no_export(ops):
    with patch.object(ops.editor, "export_dashboard", side_effect=AssertionError("exported")):
        assert ops.instance_id("frame") in {i["instance_id"] for i in ops.editor._tile_items}
        assert [n["name"] for n in ops.nodes()] == ["base", "twice", "frame", "waits"]
        assert ops.area_nodes("grid")


def _count_model_reads(ops):
    calls = []
    to_model = ops.editor.to_model

    def counted(*args, **kwargs):
        calls.append(1)
        return to_model(*args, **kwargs)

    return calls, patch.object(ops.editor, "to_model", counted)


@pytest.mark.parametrize(
    "read",
    [
        lambda ops, text: ops.snapshot(),
        lambda ops, text: ops.nodes(),
        lambda ops, text: ops.get_dashboard(),
        lambda ops, text: ops.dashboard_with_schemas(),
        lambda ops, text: ops.revision(),
        lambda ops, text: ops._check_replace(text.replace("rows: 3", "rows: 4"), None),
        lambda ops, text: ops.validate(text, checks=False),
    ],
    ids=["snapshot", "nodes", "get_dashboard", "with_schemas", "revision", "replace", "validate"],
)
def test_each_read_serializes_the_canvas_once(ops, read):
    text = ops.get_dashboard()
    calls, counting = _count_model_reads(ops)
    with counting:
        read(ops, text)
    assert len(calls) == 1


def test_snapshot_masks_a_node_whose_component_was_withdrawn_after_placement():
    allowed = {"T/scaled", "T/doubler"}
    editor = FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        user="alice",
        store=MemoryAssetStore(),
        authorize_component=lambda entry: entry.app_id in allowed,
    )
    editor.new_dashboard("Mine")
    ops = DashboardOps(editor)
    ops.add_node("T/scaled", {"factor": 7}, name="n")
    ops.add_node("T/doubler", name="d")
    ops.connect("n.out", "d.value")
    ops.save()
    allowed.discard("T/scaled")
    assert editor._node_restricted(ops.instance_id("n"))
    snapshot = ops.snapshot()
    assert snapshot.document == _yaml_doc(ops)
    assert snapshot.component("n") == "flowdash:restricted"
    assert snapshot.resolved_component("n") is None
    assert snapshot.config("n") == {} and snapshot.nodes("T/scaled") == []
    assert snapshot.restricted == {"n"}
    edge = {"from": "n", "to": "d.value"}
    assert snapshot.edges() == snapshot.restricted_edges() == [edge]
    assert snapshot.incoming("d", "value") == snapshot.outgoing("n") == [edge]
    assert (
        snapshot.nodes()
        == ops.nodes()
        == [
            {"name": "n", "component": "flowdash:restricted"},
            {"name": "d", "component": "T/doubler"},
        ]
    )
    assert "n" not in ops.dashboard_with_schemas()[1]
    assert "factor" not in ops.get_dashboard()
    ops.replace_yaml(ops.get_dashboard())
    kept = ops.snapshot()
    assert kept.restricted == {"n"} and kept.edges() == [edge]
    assert editor.to_model().node("n").config == {"factor": 7}
    editor.dispose()


def test_a_withdrawn_node_does_not_name_its_selected_output():
    allowed = {"T/frame", "T/doubler"}
    shared = MemoryAssetStore()

    def opened():
        editor = FlowDash(
            components={**COMPONENTS, "T/frame": frame},
            include_builtin_components=False,
            notifications=False,
            user="alice",
            store=shared,
            authorize_component=lambda entry: entry.app_id in allowed,
        )
        return editor, DashboardOps(editor)

    editor, ops = opened()
    editor.new_dashboard("Mine")
    ops.add_node("T/frame", {"rows": 3}, name="n")
    text = ops.get_dashboard()
    doc = yaml.safe_load(text)
    doc["nodes"]["n"]["preview_output"] = "df"
    ops.replace_yaml(text.splitlines()[0] + "\n" + yaml.safe_dump(doc, sort_keys=False))
    ops.save()
    asset_id = editor.dashboard.asset_id
    assert editor.to_model().node("n").preview_output == "df"
    allowed.discard("T/frame")

    def masked(ops):
        assert ops.editor._node_restricted(ops.instance_id("n"))
        snapshot = ops.snapshot()
        node = snapshot.document["nodes"]["n"]
        assert node["component"] == "flowdash:restricted"
        assert (
            "preview_output" not in node and "preview_output" not in _yaml_doc(ops)["nodes"]["n"]
        )
        assert yaml.safe_load(snapshot.text)["nodes"]["n"] == node
        assert yaml.safe_load(ops.dashboard_with_schemas()[0])["nodes"]["n"] == node

    masked(ops)
    ops.replace_yaml(ops.get_dashboard())
    assert editor.to_model().node("n").preview_output == "df"
    ops.save()
    editor.dispose()

    editor, reopened = opened()
    reopened.open_dashboard(asset_id)
    masked(reopened)
    reopened.replace_yaml(reopened.get_dashboard())
    assert editor.to_model().node("n").preview_output == "df"
    assert editor.to_model().node("n").config == {"rows": 3}
    editor.dispose()


def test_the_snapshot_builder_is_not_public():
    from panel_flowdash.agent import DashboardSnapshot

    assert not hasattr(DashboardSnapshot, "read")
