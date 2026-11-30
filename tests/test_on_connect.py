"""A component's ``on_connect`` adjusts its config to a new edge, in the same edit."""

import logging
from typing import ClassVar

import pandas as pd
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import MemoryDashboardStore, Upstream, register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.dashboard_store import DashboardEdge, DashboardItem, DashboardModel
from panel_flowdash.editor import FlowDash


@register(page=False, component=True, provides=[{"key": "table", "type": "str"}])
class Source(Viewer):
    table = param.String(default="orders")

    def __panel__(self):
        return self.table


def table_presets(context):
    return [{"title": "turbines table", "config": {"ref": "turbines"}}]


@register(page=False, component=True, config=["ref", "rows"], palette_presets=table_presets)
class Table(Viewer):
    """Reads a source by ``ref``, unless one is connected, as a Lumen table does."""

    source = param.String(default=None, allow_None=True)
    ref = param.String(default="")
    rows = param.Integer(default=10)

    calls: ClassVar[list] = []
    answer = None

    def on_connect(self, port, upstream):
        Table.calls.append((port, upstream))
        if Table.answer is not None:
            return Table.answer()
        if port == "source" and self.ref:
            return {"ref": ""}
        return None

    def __panel__(self):
        return self.source or self.ref


@register(page=False, component=True, provides=[{"key": "frame", "type": "DataFrame"}])
class Frame(Viewer):
    @param.output(param.DataFrame)
    def frame(self):
        return pd.DataFrame({"capacity": [1.5, 2.0]})

    def __panel__(self):
        return "frame"


@register(page=False, component=True, config=["label"])
class Total(Viewer):
    """A number input that a table only reaches through transform steps."""

    value = param.Number(default=None, allow_None=True)
    label = param.String(default="")

    calls: ClassVar[list] = []

    def on_connect(self, port, upstream):
        Total.calls.append((port, upstream.port))
        return {"label": ""}

    def __panel__(self):
        return self.label


COMPONENTS = {"T/source": Source, "T/table": Table, "T/frame": Frame, "T/total": Total}


@pytest.fixture
def editor():
    Table.calls = []
    Table.answer = None
    Total.calls = []
    editor = FlowDash(
        COMPONENTS, store=MemoryDashboardStore(), notifications=False, history_coalesce=0
    )
    editor.new_dashboard("Mine")
    yield editor
    editor.dispose()


def _placed(editor):
    source = editor.add_component("T/source", instance_id="src")
    table = editor.add_component("T/table", instance_id="tbl", config={"ref": "turbines"})
    return source, table


def _config(editor, instance_id):
    return next(i for i in editor._tile_items if i["instance_id"] == instance_id)["config"]


def _draw(editor, source, source_port, target, target_port):
    """Report an edge drawn in the browser, as panel-reactflow does."""
    edge = {
        "id": f"{source}-{target}",
        "source": source,
        "sourceHandle": source_port,
        "target": target,
        "targetHandle": target_port,
    }
    editor._flow._handle_msg({"type": "edge_added", "edge": edge})


def _connected_by(how, editor, source, target):
    if how == "canvas":
        _draw(editor, source, "table", target, "source")
    elif how == "palette":
        editor._wire_dropped(
            target, "T/table", {"node_id": source, "handle_id": "table", "direction": "output"}
        )
    elif how == "agent":
        names = editor.node_names()
        DashboardOps(editor).connect(f"{names[source]}.table", f"{names[target]}.source")


@pytest.mark.parametrize("how", ["canvas", "palette", "agent"])
def test_a_new_edge_clears_the_ref_in_the_same_edit(editor, how):
    source, table = _placed(editor)
    versions = len(editor.edit_history.versions)

    _connected_by(how, editor, source, table)

    assert [(e["source"], e["target"]) for e in editor.graph.edges] == [(source, table)]
    assert _config(editor, table)["ref"] == ""
    assert editor._component_instances[table].ref == ""
    editor.edit_history.flush()
    assert len(editor.edit_history.versions) == versions + 1
    assert editor.edit_history.versions[-1].metadata["op"] == "connect"


def test_the_hook_gets_the_port_and_the_upstream_output(editor):
    source, table = _placed(editor)

    _draw(editor, source, "table", table, "source")

    [(port, upstream)] = Table.calls
    assert port == "source"
    assert upstream == Upstream(
        node=editor.node_name(source),
        component_id="T/source",
        port="table",
        type="str",
        value="orders",
    )


def test_undo_restores_the_ref_and_removes_the_edge(editor):
    source, table = _placed(editor)
    _draw(editor, source, "table", table, "source")

    assert editor.undo()

    assert editor.graph.edges == []
    assert _config(editor, table)["ref"] == "turbines"
    assert editor._component_instances[table].ref == "turbines"


def test_the_change_is_saved(editor):
    source, table = _placed(editor)
    _draw(editor, source, "table", table, "source")
    model = editor.save()

    saved = editor.store._load_any(model.dashboard_id)

    assert next(i for i in saved.items if i.instance_id == table).config["ref"] == ""


def test_loading_or_a_plain_connect_does_not_call_it(editor):
    model = DashboardModel(
        dashboard_id="d1",
        user_id="alice",
        title="Saved",
        items=[
            DashboardItem(instance_id="src", component_id="T/source"),
            DashboardItem(instance_id="tbl", component_id="T/table", config={"ref": "kept"}),
        ],
        edges=[
            DashboardEdge(source="src", source_port="table", target="tbl", target_port="source")
        ],
    )
    editor.load_model(model)
    assert Table.calls == []
    assert _config(editor, "tbl")["ref"] == "kept"

    editor.disconnect("src", "table", "tbl", "source")
    editor.connect("src", "table", "tbl", "source")
    assert Table.calls == []


def test_a_failing_hook_leaves_the_connection(editor, caplog):
    source, table = _placed(editor)
    Table.answer = lambda: 1 / 0

    with caplog.at_level(logging.ERROR):
        _draw(editor, source, "table", table, "source")

    assert [(e["source"], e["target"]) for e in editor.graph.edges] == [(source, table)]
    assert _config(editor, table)["ref"] == "turbines"
    assert "on_connect of 'tbl' failed" in caplog.text


def test_only_config_fields_are_changed(editor, caplog):
    source, table = _placed(editor)
    Table.answer = lambda: {"rows": 5, "source": "elsewhere", "nonsense": 1}

    with caplog.at_level(logging.WARNING):
        _draw(editor, source, "table", table, "source")

    assert _config(editor, table) == {"ref": "turbines", "rows": 5}
    assert editor._component_instances[table].source == "orders"
    assert "not config fields" in caplog.text


def test_a_palette_drop_onto_an_output_adds_then_connects(editor):
    source = editor.add_component("T/source", instance_id="src")
    path = next(
        [i, j]
        for i, group in enumerate(editor._palette.items)
        for j, item in enumerate(group["items"])
        if item["label"] == "turbines table"
    )
    editor.edit_history.flush()
    versions = len(editor.edit_history.versions)

    editor._flow._handle_msg(
        {
            "type": "drop",
            "drop_type": "application/x-flowdash-component",
            "data": {"path": path, "label": "turbines table"},
            "position": {"x": 10, "y": 20},
            "target": {"node_id": source, "handle_id": "table", "direction": "output"},
        }
    )

    [(_, table)] = [(e["source"], e["target"]) for e in editor.graph.edges]
    assert [port for port, _ in Table.calls] == ["source"]
    assert _config(editor, table)["ref"] == ""
    editor.edit_history.flush()
    assert [v.metadata["op"] for v in editor.edit_history.versions[versions:]] == [
        "add_node",
        "connect",
    ]


def test_a_connection_through_the_transform_offer_calls_it(editor):
    frame = editor.add_component("T/frame", instance_id="frame")
    total = editor.add_component("T/total", instance_id="total", config={"label": "Total"})

    _draw(editor, frame, "frame", total, "value")
    assert Total.calls == [], "nothing is connected until the offer is confirmed"
    assert editor._transform_offer.confirm() is True

    assert Total.calls == [("value", "frame")]
    assert _config(editor, total)["label"] == ""


def test_replacing_the_upstream_node_counts_as_connecting(editor):
    from panel_flowdash.node_actions import NodeActionContext

    source, table = _placed(editor)
    editor.connect(source, "table", table, "source")
    ctx = NodeActionContext(editor, table)

    ctx.replace_node(editor.node_name(source), "T/source", new_name="other")

    [(port, upstream)] = Table.calls
    assert (port, upstream.node) == ("source", "other")
    assert _config(editor, table)["ref"] == ""


@register(page=False, component=True)
class Plain(Viewer):
    source = param.String(default=None, allow_None=True)

    calls: ClassVar[list] = []

    def on_connect(self, port, upstream):
        Plain.calls.append(port)
        return {"source": "x"}

    def __panel__(self):
        return "plain"


@register(page=False, component=True, config=["ref"])
class Waiting(Viewer):
    source = param.String(default=None, allow_None=True)
    ref = param.String(default="kept")

    async def on_connect(self, port, upstream):
        return {"ref": ""}

    def __panel__(self):
        return "waiting"


@pytest.mark.parametrize(
    ("cls", "message"),
    [(Plain, None), (Waiting, "must be a plain (sync) method")],
    ids=["no-config", "async"],
)
def test_the_hook_is_skipped(cls, message, caplog):
    Plain.calls = []
    editor = FlowDash(
        {"T/source": Source, "T/target": cls},
        store=MemoryDashboardStore(),
        notifications=False,
        history_coalesce=0,
    )
    editor.new_dashboard("Mine")
    source = editor.add_component("T/source", instance_id="src")
    target = editor.add_component("T/target", instance_id="tgt")

    with caplog.at_level(logging.WARNING):
        _draw(editor, source, "table", target, "source")

    assert [(e["source"], e["target"]) for e in editor.graph.edges] == [(source, target)]
    assert Plain.calls == []
    if message:
        assert message in caplog.text
        assert _config(editor, target).get("ref", "kept") == "kept"
    else:
        assert "on_connect" not in caplog.text
    editor.dispose()
