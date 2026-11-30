"""A component's ``on_connect`` adjusts its config to a new edge, in the same edit."""

import logging
from typing import ClassVar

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


@register(page=False, component=True, config=["ref", "rows"])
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


COMPONENTS = {"T/source": Source, "T/table": Table}


@pytest.fixture
def editor():
    Table.calls = []
    Table.answer = None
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
