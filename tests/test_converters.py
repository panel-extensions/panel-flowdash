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
from panel_flowdash.asset_store import AssetEdge, AssetItem, AssetModel, MemoryAssetStore
from panel_flowdash.editor import FlowDash
from panel_flowdash.port_types import _CONVERTERS, conversion_targets, single_number
from panel_flowdash.transforms import parse_transform, summarize_transform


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
register_port_type("test.Raw")


def _frame(lazy, node=None):
    frame = lazy.frame
    limit = getattr(node, "limit", None)
    return frame.head(limit) if limit else frame


def _number(lazy, node=None):
    return single_number(_frame(lazy, node))


register_converter("test.Lazy", "DataFrame", _frame)
register_converter("test.Lazy", "Number", _number)
register_converter(
    "test.Lazy",
    "test.Source",
    Source,
    describe=lambda source: f"it as table `{next(iter(source.tables))}`",
)
register_converter("test.Raw", "test.Lazy", Lazy)

# A query result that reads as rows (DataFrame, a Queryable subtype) or as the query itself.
register_port_type("test.Query")
register_port_type("test.Staged")
register_port_type("test.Rows")
register_converter("test.Query", "DataFrame", lambda query: ("rows", query))
register_converter("test.Query", "Queryable", lambda query: ("query", query))
# Two hops either way: through test.Rows to a DataFrame, or through test.Staged to a Queryable.
register_port_type("test.Plan")
register_converter("test.Plan", "test.Rows", lambda plan: plan)
register_converter("test.Plan", "test.Staged", lambda plan: plan)
register_converter("test.Rows", "DataFrame", lambda rows: rows)
register_converter("test.Staged", "Queryable", lambda staged: staged)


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
        chain = conversion("test.Raw", "Number")
        assert [(c.source, c.target) for c in chain] == [
            ("test.raw", "test.lazy"),
            ("test.lazy", "number"),
        ]

    def test_a_plain_table_does_not_convert_to_a_number(self):
        assert conversion("DataFrame", "Number") is None
        assert conversion_targets("DataFrame") == []

    def test_an_exact_target_wins_over_a_subtype_registered_first(self):
        chain = conversion("test.Query", "Queryable")
        assert [(c.source, c.target) for c in chain] == [("test.query", "queryable")]
        assert chain[0]("q") == ("query", "q")

    def test_a_subtype_target_still_serves_when_no_exact_one_is_registered(self):
        chain = conversion("test.Lazy", "Queryable")
        assert [(c.source, c.target) for c in chain] == [("test.lazy", "dataframe")]

    def test_an_exact_target_wins_within_each_level_of_the_search(self):
        chain = conversion("test.Plan", "Queryable")
        assert [(c.source, c.target) for c in chain] == [
            ("test.plan", "test.staged"),
            ("test.staged", "queryable"),
        ]

    def test_a_shorter_chain_to_a_subtype_wins_over_a_longer_exact_one(self):
        register_port_type("test.Mixed")
        register_converter("test.Mixed", "test.Staged", lambda value: value)
        register_converter("test.Mixed", "DataFrame", lambda value: value)
        try:
            chain = conversion("test.Mixed", "Queryable")
            assert [(c.source, c.target) for c in chain] == [("test.mixed", "dataframe")]
        finally:
            _CONVERTERS.pop("test.mixed", None)

    def test_no_chain_is_none(self):
        assert conversion("test.Source", "Number") is None

    def test_targets_are_listed_nearest_first(self):
        assert conversion_targets("test.Lazy") == ["DataFrame", "Number", "test.Source"]
        assert conversion_targets("test.Raw") == [
            "test.Lazy",
            "DataFrame",
            "Number",
            "test.Source",
        ]

    def test_single_number_takes_one_cell(self):
        assert single_number(pd.DataFrame({"x": [42]})) == 42

    def test_single_number_refuses_many_rows(self):
        with pytest.raises(ValueError, match="one row of one number, got 3 rows of 1 column"):
            single_number(pd.DataFrame({"x": [1, 2, 3]}))

    @pytest.mark.parametrize("cell", [complex(1, 2), float("nan"), float("inf"), True, "7"])
    def test_single_number_refuses_what_is_no_finite_number(self, cell):
        with pytest.raises(ValueError, match="finite numeric result"):
            single_number(pd.DataFrame({"x": [cell]}))

    def test_converter_inspects_its_signature_once(self, monkeypatch):
        import panel_flowdash.port_types as port_types

        converter = register_converter("test.Raw", "test.Other", lambda v, node=None: node)
        try:
            calls = []
            monkeypatch.setattr(port_types, "_accepts_keyword", lambda *a: calls.append(a))
            assert converter(1, node="n") == "n"
            assert converter(2, node="m") == "m"
            assert calls == []
        finally:
            del _CONVERTERS["test.raw"]["test.other"]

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

    def test_output_converts_to_a_number(self):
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


def _editor(**params):
    return FlowDash(
        {"T/query": Query, "T/number": Number, "T/table": Table, "T/anything": Anything},
        **params,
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
    async def test_startup_keeps_the_form_an_untyped_input_received(self):
        store = MemoryAssetStore()
        store.save_asset(_old_model())
        _editor(store=store)
        assert [(e.source_port, e.transform) for e in store.get_asset("d").edges] == [
            ("result", []),
            ("result", []),
            ("result", [{"op": "as", "type": "Number"}]),
        ]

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

    async def test_a_former_forms_step_is_not_listed_as_a_transform(self):
        editor = _editor()
        editor.load_model(_old_model())
        mapping = ("q1", "result", "a1", "value")
        assert summarize_transform(parse_transform([{"op": "as", "type": "Number"}])) is None
        assert "transform" not in editor._inspector._origin_text(mapping)
        _feeds, comes_from = editor._output_lineage("a1", "value")
        assert comes_from == [editor._instance_title("q1")]

    async def test_steps_added_to_a_former_form_replace_its_as_step(self):
        editor = _editor()
        editor.load_model(_old_model())
        mapping = ("q1", "result", "a1", "value")
        edge_id = next(key for key, value in editor._edge_id_map.items() if value == mapping)
        view = editor._transform_editor(edge_id)
        view.reset()
        assert view._steps == []
        assert isinstance(view._table_input(), pd.DataFrame)

        steps = [{"op": "column", "column": "total"}, {"op": "aggregate", "how": "sum"}]
        view._steps = parse_transform(steps)
        view._commit()
        assert editor.graph.get_edge_transform(*mapping) == steps
        assert editor.graph.get_state("a1").value == 42

        view._steps = []
        view._commit()
        assert editor.graph.get_edge_transform(*mapping) == [{"op": "as", "type": "Number"}]
        assert editor.graph.get_state("a1").value == 42


class Misnamed(Viewer):
    @param.output(param.Parameter)
    def result(self):
        return None

    def __panel__(self):
        return "misnamed"


def test_a_form_alias_naming_no_output_is_ignored(caplog):
    entry = register(
        page=False,
        component=True,
        provides=[{"key": "result", "type": "test.Lazy"}],
        port_aliases={"value": ("total", "Number"), "data": ("result", "DataFrame")},
    )(Misnamed)
    spec = FlowDash(
        {"T/misnamed": entry}, notifications=False, include_builtin_components=False
    ).component_specs["T/misnamed"]
    assert spec.port_forms == {"data": "DataFrame"}
    assert "value" not in spec.port_aliases
    assert "'value' names 'total'" in caplog.text


class OneCell(Viewer):
    @param.output(param.DataFrame)
    def rows(self):
        return pd.DataFrame({"total": [35]})

    def __panel__(self):
        return "one cell"


register(page=False, component=True, provides=[{"key": "rows", "type": "DataFrame"}])(OneCell)


def _readers():
    from panel_flowdash.agent import DashboardOps

    editor = FlowDash(
        {
            "T/query": Query,
            "T/number": Number,
            "T/table": Table,
            "T/anything": Anything,
            "T/cell": OneCell,
        },
        notifications=False,
        include_builtin_components=False,
    )
    editor.load_model(_old_model())
    editor.add_component("T/cell", instance_id="c1", position=(0, 400))
    return editor, DashboardOps(editor)


class TestReaders:
    async def test_report_reads_a_converting_output_as_its_number_and_a_table_as_a_table(self):
        from panel_flowdash.report import _node_ids, output_value

        editor, _ops = _readers()
        ids = _node_ids(editor)
        query = next(name for name, iid in ids.items() if iid == "q1")
        cell = next(name for name, iid in ids.items() if iid == "c1")
        assert output_value(editor, query, "result", ids) == 42
        assert output_value(editor, query, "value", ids) == 42
        rows = output_value(editor, cell, "rows", ids)
        assert isinstance(rows, pd.DataFrame) and list(rows["total"]) == [35]

    async def test_report_data_lists_a_converting_output_as_its_table(self):
        from panel_flowdash.agent.report_data import data_outputs
        from panel_flowdash.report import TableSample, _node_ids

        editor, ops = _readers()
        ids = _node_ids(editor)
        query = next(name for name, iid in ids.items() if iid == "q1")
        cell = next(name for name, iid in ids.items() if iid == "c1")
        assert [port for port, _ in data_outputs(ops, query)] == ["result"]
        [(port, rows)] = data_outputs(ops, cell)
        assert port == "rows" and isinstance(rows, TableSample)
        assert rows.rows == 1 and rows.head == [{"total": 35}]

    async def test_the_agent_reads_and_connects_a_former_form(self):
        from panel_flowdash.report import _node_ids

        editor, ops = _readers()
        names = {iid: name for name, iid in _node_ids(editor).items()}
        assert ops.node_output(f"{names['q1']}.value") == 42
        assert isinstance(ops.node_output(f"{names['q1']}.data"), pd.DataFrame)
        editor.disconnect("q1", "result", "a1", "value")
        ops.connect(f"{names['q1']}.value", f"{names['a1']}.value")
        assert editor.graph.get_edge_transform("q1", "result", "a1", "value") == [
            {"op": "as", "type": "Number"}
        ]
        assert editor.graph.get_state("a1").value == 42

    async def test_the_preview_samples_a_converting_output_as_its_table(self):
        from panel_flowdash.agent.preview import preview_editor
        from panel_flowdash.report import _node_ids

        editor, _ops = _readers()
        names = {iid: name for name, iid in _node_ids(editor).items()}
        sample = preview_editor(editor, names)["nodes"][names["q1"]]["outputs"]["result"]
        assert "total" in str(sample)


class TestCatalogue:
    def test_an_output_lists_what_it_converts_to(self):
        from panel_flowdash.agent.schema import component_schema

        editor = _editor()
        schema = component_schema(editor.component_specs["T/query"])
        assert schema["outputs"][0]["converts_to"] == ["DataFrame", "Number", "test.Source"]
        table = component_schema(editor.component_specs["T/table"])
        assert all("converts_to" not in port for port in table["inputs"])

    def test_the_catalogue_signature_lists_the_conversions(self):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.assistant import _signature
        from panel_flowdash.agent.schema import component_schema

        schema = component_schema(_editor().component_specs["T/query"])
        assert "result: test.Lazy -> DataFrame, Number, test.Source" in _signature(schema)

    def test_the_yaml_check_accepts_a_converting_edge_and_refuses_a_plain_table_into_a_number(
        self,
    ):
        from panel_flowdash.agent.validation import validate_dashboard

        editor, _ops = _readers()
        specs = editor.component_specs

        def issues(source, port):
            document = {
                "flowdash": 1,
                "nodes": {"src": {"component": source}, "kpi": {"component": "T/number"}},
                "edges": [{"from": f"src.{port}", "to": "kpi.value"}],
            }
            return [i.message for i in validate_dashboard(document, specs)]

        assert issues("T/query", "result") == []
        assert any("Type mismatch" in message for message in issues("T/cell", "rows"))


async def test_explore_shows_a_converting_output_as_its_table():
    from panel_flowdash.explore import ExploreFeed, _data_port

    editor, _ops = _readers()
    assert _data_port(editor.component_specs["T/query"]) == "result"
    frame = ExploreFeed._node_value(editor, "q1")
    assert isinstance(frame, pd.DataFrame) and list(frame["total"]) == [42]
