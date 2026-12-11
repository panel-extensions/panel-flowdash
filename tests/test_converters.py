"""Tests for port type converters: one output feeding inputs of other types."""

import pandas as pd
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import (
    ComponentSpec,
    DataflowGraph,
    InputPort,
    OutputPort,
    conversion,
    register,
    register_converter,
    register_port_type,
)
from panel_flowdash.asset_store import AssetEdge, AssetItem, AssetModel
from panel_flowdash.editor import FlowDash
from panel_flowdash.port_types import _CONVERTERS, conversion_targets, single_number


class Lazy:
    """A result that is only fetched on demand, like a Lumen pipeline."""

    def __init__(self, frame, table="result"):
        self.frame = frame
        self.table = table


class Source:
    def __init__(self, lazy):
        self.tables = {lazy.table: lazy.frame}


register_port_type("test.Lazy", color="#0072B5")
register_port_type("test.Source")


def _frame(lazy, node=None):
    frame = lazy.frame
    limit = getattr(node, "limit", None)
    return frame.head(limit) if limit else frame


register_converter("test.Lazy", "DataFrame", _frame)
register_converter(
    "test.Lazy",
    "test.Source",
    Source,
    describe=lambda source: f"as table `{next(iter(source.tables))}`",
)


def make_spec(component_id, inputs=None, outputs=None):
    return ComponentSpec(
        component_id=component_id,
        title=component_id,
        description=None,
        icon=None,
        tags=[],
        outputs=outputs or [],
        inputs=inputs or [],
        default_size=None,
    )


def _graph(target_type, instance=None):
    graph = DataflowGraph(
        {
            "q": make_spec("q", outputs=[OutputPort(name="result", type="test.Lazy")]),
            "t": make_spec("t", inputs=[InputPort(name="inp", type=target_type)]),
        },
        instance_of=lambda node_id: instance if node_id == "q1" else None,
    )
    graph.add_node("q1", "q")
    graph.add_node("t1", "t")
    return graph


class TestConversion:
    def test_compatible_types_need_no_converter(self):
        assert conversion("test.Lazy", "test.Lazy") == []
        assert conversion("test.Lazy", None) == []

    def test_converters_chain(self):
        chain = conversion("test.Lazy", "Number")
        assert [(c.source, c.target) for c in chain] == [
            ("test.lazy", "dataframe"),
            ("dataframe", "number"),
        ]

    def test_no_chain_is_none(self):
        assert conversion("test.Source", "Number") is None

    def test_targets_are_listed_nearest_first(self):
        assert conversion_targets("test.Lazy") == ["DataFrame", "test.Source", "Number"]

    def test_single_number_takes_one_cell(self):
        assert single_number(pd.DataFrame({"x": [42]})) == 42

    def test_single_number_refuses_many_rows(self):
        with pytest.raises(ValueError, match="one row of one number, got 3 rows of 1 column"):
            single_number(pd.DataFrame({"x": [1, 2, 3]}))

    def test_any_is_not_convertible(self):
        with pytest.raises(ValueError):
            register_converter("any", "Number", lambda v: v)

    def test_reregistering_replaces(self):
        before = _CONVERTERS["test.lazy"]["dataframe"]
        try:
            register_converter("test.Lazy", "DataFrame", lambda v: v.frame.head(1))
            assert _CONVERTERS["test.lazy"]["dataframe"] is not before
        finally:
            _CONVERTERS["test.lazy"]["dataframe"] = before


class TestEdges:
    def test_output_converts_to_a_table(self):
        graph = _graph("DataFrame")
        assert graph.add_edge("q1", "result", "t1", "inp") is True
        graph.get_state("q1").result = Lazy(pd.DataFrame({"x": [1, 2]}))
        assert list(graph.get_state("t1").inp["x"]) == [1, 2]

    def test_output_converts_to_a_number_through_a_table(self):
        graph = _graph("Number")
        assert graph.add_edge("q1", "result", "t1", "inp") is True
        graph.get_state("q1").result = Lazy(pd.DataFrame({"total": [42]}))
        assert graph.get_state("t1").inp == 42

    def test_converter_gets_the_source_node(self):
        class Node:
            limit = 1

        graph = _graph("DataFrame", instance=Node())
        graph.add_edge("q1", "result", "t1", "inp")
        graph.get_state("q1").result = Lazy(pd.DataFrame({"x": [1, 2, 3]}))
        assert len(graph.get_state("t1").inp) == 1

    def test_a_value_that_does_not_fit_refuses_the_connection(self):
        graph = _graph("Number")
        graph.get_state("q1").result = Lazy(pd.DataFrame({"x": [1, 2]}))
        result = graph.add_edge("q1", "result", "t1", "inp")
        assert isinstance(result, str)
        assert "one row of one number" in result

    def test_a_value_that_stops_fitting_fails_the_input(self):
        errors = []
        graph = DataflowGraph(
            {
                "q": make_spec("q", outputs=[OutputPort(name="result", type="test.Lazy")]),
                "t": make_spec("t", inputs=[InputPort(name="inp", type="Number")]),
            },
            on_error=lambda *args: errors.append(args),
        )
        graph.add_node("q1", "q")
        graph.add_node("t1", "t")
        graph.add_edge("q1", "result", "t1", "inp")
        graph.get_state("q1").result = Lazy(pd.DataFrame({"x": [7]}))
        graph.get_state("q1").result = Lazy(pd.DataFrame({"x": [1, 2]}))
        assert graph.get_state("t1").inp == 7
        assert "one row of one number" in str(errors[-1][-1])

    def test_unconvertible_types_are_a_mismatch(self):
        graph = _graph("test.Other")
        assert "Type mismatch" in graph.add_edge("q1", "result", "t1", "inp")

    def test_untyped_input_receives_the_output_as_is(self):
        graph = _graph(None)
        graph.add_edge("q1", "result", "t1", "inp")
        lazy = Lazy(pd.DataFrame({"x": [1]}))
        graph.get_state("q1").result = lazy
        assert graph.get_state("t1").inp is lazy

    def test_as_step_names_the_type_for_an_untyped_input(self):
        graph = _graph(None)
        graph.add_edge("q1", "result", "t1", "inp", [{"op": "as", "type": "Number"}])
        graph.get_state("q1").result = Lazy(pd.DataFrame({"x": [5]}))
        assert graph.get_state("t1").inp == 5
        assert graph.get_edge_transform("q1", "result", "t1", "inp") == [
            {"op": "as", "type": "Number"}
        ]

    def test_steps_receive_a_table(self):
        graph = _graph("Number")
        steps = [{"op": "column", "column": "x"}, {"op": "aggregate", "how": "sum"}]
        assert graph.add_edge("q1", "result", "t1", "inp", steps) is True
        graph.get_state("q1").result = Lazy(pd.DataFrame({"x": [1, 2, 3]}))
        assert graph.get_state("t1").inp == 6
        assert isinstance(graph.edge_input("q1", "result", "t1", "inp", steps), pd.DataFrame)

    def test_the_edge_tells_its_conversion(self):
        graph = _graph("test.Source")
        graph.add_edge("q1", "result", "t1", "inp")
        assert [c.target for c in graph.edge_conversion("q1", "result", "t1", "inp")] == [
            "test.source"
        ]


class Query(Viewer):
    rows = param.Integer(default=1)

    @param.output(param.Parameter)
    def result(self):
        return Lazy(pd.DataFrame({"total": list(range(42, 42 + self.rows))}))

    def __panel__(self):
        return "query"


register(
    page=False,
    component=True,
    config=["rows"],
    provides=[{"key": "result", "type": "test.Lazy"}],
    port_aliases={
        "data": ("result", "DataFrame"),
        "value": ("result", "Number"),
        "lazy": "result",
    },
)(Query)


class Number(Viewer):
    value = param.Number(default=None, allow_None=True)

    def __panel__(self):
        return str(self.value)


class Table(Viewer):
    data = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return "table"


class Anything(Viewer):
    value = param.Parameter(default=None)

    def __panel__(self):
        return "anything"


for component in (Number, Table, Anything):
    register(page=False, component=True)(component)


def _editor():
    return FlowDash(
        {"T/query": Query, "T/number": Number, "T/table": Table, "T/anything": Anything},
        notifications=False,
        include_builtin_components=False,
    )


def _old_model():
    return AssetModel(
        asset_id="d",
        user_id="u",
        title="Saved with four outputs",
        items=[
            AssetItem(instance_id="q1", component_id="T/query"),
            AssetItem(instance_id="n1", component_id="T/number"),
            AssetItem(instance_id="t1", component_id="T/table"),
            AssetItem(instance_id="a1", component_id="T/anything"),
        ],
        edges=[
            AssetEdge(source="q1", source_port="value", target="n1", target_port="value"),
            AssetEdge(source="q1", source_port="data", target="t1", target_port="data"),
            AssetEdge(source="q1", source_port="value", target="a1", target_port="value"),
        ],
    )


class TestFormerForms:
    async def test_saved_edges_from_former_forms_keep_their_values(self):
        editor = _editor()
        editor.load_model(_old_model())

        assert editor.graph.get_state("n1").value == 42
        assert list(editor.graph.get_state("t1").data["total"]) == [42]
        assert editor.graph.get_state("a1").value == 42
        saved = editor.to_model()
        assert [(e.source_port, e.target, e.transform) for e in saved.edges] == [
            ("result", "n1", []),
            ("result", "t1", []),
            ("result", "a1", [{"op": "as", "type": "Number"}]),
        ]

    async def test_reading_a_former_form_converts(self):
        editor = _editor()
        editor.load_model(_old_model())
        spec = editor.component_specs["T/query"]
        value = editor.graph.get_state("q1").result
        assert spec.read_output("value", value) == 42
        assert isinstance(spec.read_output("data", value), pd.DataFrame)
        assert spec.read_output("lazy", value) is value
        assert spec.output_form("result") is None

    async def test_a_former_forms_step_draws_no_transform_chip(self):
        editor = _editor()
        editor.load_model(_old_model())
        chip = editor._edge_chip(("q1", "result", "a1", "value"))
        assert chip == {"label": None, "style": None}
