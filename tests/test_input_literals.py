"""Literal values for unconnected inputs: engine, editor, file formats, agent and inspector."""

import dataclasses

import param
import pytest

from panel_flowdash import (
    Choices,
    ComponentSpec,
    DataflowGraph,
    InputPort,
    OutputPort,
)
from panel_flowdash.agent import DashboardOps, OperationError
from panel_flowdash.agent.schema import dashboard_schema, inputs_schema
from panel_flowdash.agent.validation import validate_dashboard
from panel_flowdash.agent.yaml_format import dashboard_from_yaml, dashboard_to_yaml
from panel_flowdash.asset_store import AssetItem, AssetModel, MemoryAssetStore
from panel_flowdash.editor import export_model
from panel_flowdash.input_literals import (
    check_literal,
    explain,
    literal_parameter,
    live_parameter,
    takes_literal,
)
from panel_flowdash.ui.choice_widgets import ChoiceSelect
from panel_flowdash.ui.input_editor import _FIELD_MARGIN, LiteralEditor
from panel_flowdash.ui.status_bar import select_on_canvas
from tests._helpers.config_choices import _settle
from tests._helpers.input_literals import (
    CHECKED_INPUTS,
    RUNTIME_OPTIONS,
    Pick,
    Show,
    Years,
    _editor,
    _inspect,
    _placed,
)


def _spec(inputs):
    return ComponentSpec(
        component_id="t",
        title="t",
        description=None,
        icon=None,
        tags=[],
        outputs=[],
        inputs=inputs,
        default_size=None,
    )


class TestLiteralTypes:
    @pytest.mark.parametrize(
        ("port", "takes"),
        [
            (InputPort("v", type="Number"), True),
            (InputPort("v", type="int"), True),
            (InputPort("v", type="str"), True),
            (InputPort("v", type="bool"), True),
            (InputPort("v", type="list"), True),
            (InputPort("v", type="tuple"), True),
            (InputPort("v"), True),
            (InputPort("v", type="DataFrame"), False),
            (InputPort("v", type="date"), False),
            (InputPort("v", type="callable"), False),
        ],
    )
    def test_only_values_a_file_holds_are_literals(self, port, takes):
        assert takes_literal(port) is takes

    def test_a_viewer_input_is_edited_with_a_copy_of_its_parameter(self):
        port = next(p for p in _show_spec().inputs if p.name == "span")
        copied = literal_parameter(port)
        assert isinstance(copied, param.Range) and copied is not Show.param.span
        assert copied.allow_None
        assert Show.param.span.allow_None is False

    def test_object_parameters_take_no_literal(self):
        ports = {p.name: p for p in _show_spec().inputs}
        assert not takes_literal(ports["rows"])

    def test_values_are_checked_against_the_input(self):
        ports = {p.name: p for p in _show_spec().inputs}
        assert check_literal(ports["value"], 50) is None
        assert "at most 100" in check_literal(ports["value"], 500)
        assert check_literal(ports["span"], [2, 3]) is None
        assert check_literal(InputPort("v", type="number"), "x") == "Needs a number."
        assert "cannot hold a value" in check_literal(InputPort("v", type="DataFrame"), 1)
        assert "not object" in check_literal(InputPort("v"), object())
        assert "takes a list" in check_literal(InputPort("v", type="tuple"), 3)


def _show_spec():
    from panel_flowdash.component_spec import build_component_spec
    from panel_flowdash.registry import RegistryEntry

    return build_component_spec(RegistryEntry.from_app(Show, app_id="D/show"))


def _pick_port():
    from panel_flowdash.component_spec import build_component_spec
    from panel_flowdash.registry import RegistryEntry

    spec = build_component_spec(RegistryEntry.from_app(Pick, app_id="D/pick"))
    return next(p for p in spec.inputs if p.name == "state")


class TestEngine:
    def setup_method(self):
        source = dataclasses.replace(
            _spec([]), component_id="src", outputs=[OutputPort("out", "int")]
        )
        target = dataclasses.replace(
            _spec([InputPort("value", type="int", default=1), InputPort("items", type="list")]),
            component_id="dst",
        )
        self.graph = DataflowGraph({"src": source, "dst": target})
        self.src = self.graph.add_node("a", "src")
        self.dst = self.graph.add_node("b", "dst")

    def test_a_literal_applies_while_the_input_is_unwired(self):
        self.graph.set_literal("b", "value", 7)
        assert self.dst.value == 7
        self.src.out = 3
        assert self.graph.add_edge("a", "out", "b", "value") is True
        assert self.dst.value == 3, "the connection wins"
        self.graph.set_literal("b", "value", 9)
        assert self.dst.value == 3, "a literal set on a wired input waits"
        self.graph.remove_edge("a", "out", "b", "value")
        assert self.dst.value == 9, "removing the connection brings the literal back"
        self.graph.clear_literal("b", "value")
        assert self.dst.value == 1, "clearing it goes back to the default"

    def test_removing_the_source_node_brings_the_literal_back(self):
        self.graph.set_literal("b", "value", 7)
        self.src.out = 3
        self.graph.add_edge("a", "out", "b", "value")
        self.graph.remove_node("a")
        assert self.dst.value == 7

    def test_a_list_input_takes_a_literal_list(self):
        self.graph.set_literal("b", "items", [1, 2])
        assert self.dst.items == [1, 2]
        self.src.out = 3
        self.graph.add_edge("a", "out", "b", "items")
        assert self.dst.items == [3]
        self.graph.remove_edge("a", "out", "b", "items")
        assert self.dst.items == [1, 2]
        self.graph.clear_literal("b", "items")
        assert self.dst.items == []

    def test_a_refused_literal_changes_nothing(self):
        with pytest.raises(ValueError, match="has no input"):
            self.graph.set_literal("b", "nope", 1)
        with pytest.raises(ValueError, match="Needs a whole number"):
            self.graph.set_literal("b", "value", "x")
        assert self.graph.literals("b") == {}
        assert self.dst.value == 1

    def test_removing_the_node_forgets_its_literals(self):
        self.graph.set_literal("b", "value", 7)
        self.graph.remove_node("b")
        assert self.graph.literals("b") == {}


class TestEditor:
    def test_the_node_records_a_value_before_the_component_sees_it(self, input_editor):
        _, show = _placed(input_editor)
        seen = []
        input_editor._component_instances[show].param.watch(
            lambda event: seen.append(input_editor.input_values(show)), "value"
        )
        input_editor.set_input_value(show, "value", 42)
        input_editor.set_input_value(show, "value", None)
        assert seen == [{"value": 42}, {}]

    def test_a_literal_reaches_the_component_and_the_edge_wins(self, input_editor):
        num, show = _placed(input_editor)
        component = input_editor._component_instances[show]
        input_editor.set_input_value(show, "value", 42)
        assert component.value == 42
        input_editor.connect(num, "value", show, "value")
        assert component.value == 5
        input_editor.disconnect(num, "value", show, "value")
        assert component.value == 42
        assert input_editor.input_values(show) == {"value": 42}

    def test_none_removes_the_literal(self, input_editor):
        _, show = _placed(input_editor)
        input_editor.set_input_value(show, "value", 42)
        input_editor.set_input_value(show, "value", None)
        assert input_editor.input_values(show) == {}
        assert input_editor.graph.get_state(show).value is None

    def test_refused_values_change_nothing(self, input_editor):
        _, show = _placed(input_editor)
        with pytest.raises(ValueError, match="at most 100"):
            input_editor.set_input_value(show, "value", 500)
        with pytest.raises(ValueError, match="has no input"):
            input_editor.set_input_value(show, "nope", 1)
        with pytest.raises(ValueError, match="cannot hold a value"):
            input_editor.set_input_value(show, "rows", 1)
        assert input_editor.input_values(show) == {}

    def test_each_change_is_one_version_and_undo_restores_it(self, input_editor):
        _, show = _placed(input_editor)
        input_editor.set_input_value(show, "value", 42)
        input_editor.set_input_value(show, "span", (2, 3))
        versions = input_editor.edit_history.versions
        assert [v.metadata["op"] for v in versions[-2:]] == ["set_input", "set_input"]
        assert versions[-1].metadata["label"] == "Set Span of show"
        state = input_editor.graph.get_state(show)
        assert (
            input_editor.undo()
            and state.span == (0, 1)
            and input_editor.input_values(show) == {"value": 42}
        )
        assert (
            input_editor.undo() and state.value is None and input_editor.input_values(show) == {}
        )
        assert input_editor.redo() and input_editor.redo()
        assert state.value == 42 and state.span == (2, 3)

    def test_the_model_stores_inputs_and_reloads_them(self, input_editor):
        _, show = _placed(input_editor)
        input_editor.set_input_value(show, "span", (2, 3))
        model = input_editor.to_model()
        item = next(i for i in model.items if i.instance_id == show)
        assert item.inputs == {"span": [2, 3]}
        assert item.to_dict()["inputs"] == {"span": [2, 3]}
        restored = AssetModel.from_dict(model.to_dict())
        other = _editor()
        other.load_model(restored)
        assert other.graph.get_state(show).span == (2, 3)
        assert other.input_values(show) == {"span": [2, 3]}

    def test_an_item_without_inputs_writes_no_key(self):
        assert "inputs" not in AssetItem("a", "D/show").to_dict()

    def test_malformed_stored_inputs_are_refused(self):
        with pytest.raises(TypeError):
            AssetItem.from_dict({"instance_id": "a", "component_id": "D/show", "inputs": [1]})

    def test_a_stored_literal_the_input_refuses_is_kept_for_the_next_save(self):
        model = AssetModel("d", "alice", "D")
        model.items = [AssetItem("show", "D/show", inputs={"value": 500, "gone": 1})]
        editor = _editor()
        editor.load_model(model)
        assert editor.graph.get_state("show").value is None
        assert editor.to_model().items[0].inputs == {"value": 500, "gone": 1}

    def test_a_restricted_export_leaves_inputs_out(self, input_editor):
        _, show = _placed(input_editor)
        input_editor.set_input_value(show, "value", 4)
        data = export_model(input_editor.to_model(), restricted={show})
        item = next(i for i in data["items"] if i["instance_id"] == show)
        assert "inputs" not in item


class TestFile:
    def test_the_yaml_round_trips_inputs(self, input_editor):
        _, show = _placed(input_editor)
        input_editor.set_input_value(show, "value", 4)
        text = dashboard_to_yaml(input_editor)
        assert "inputs:\n      value: 4" in text
        data = dashboard_from_yaml(text)
        (item,) = [i for i in data["items"] if i["component_id"] == "D/show"]
        assert item["inputs"] == {"value": 4}

    def test_validation_checks_inputs(self, input_editor):
        text = (
            "flowdash: 4\nnodes:\n"
            "  show: {component: D/show, inputs: {value: 500, nope: 1, rows: 1}}\n"
            "  count: {component: D/count, inputs: {limit: 3}}\n"
        )
        issues = validate_dashboard(text, input_editor.component_specs)
        errors = {i.path: i.message for i in issues if i.severity == "error"}
        assert "at most 100" in errors["nodes.show.inputs.value"]
        assert "has no input 'nope'" in errors["nodes.show.inputs.nope"]
        assert "cannot hold a value" in errors["nodes.show.inputs.rows"]
        assert not any("limit" in i.message for i in issues), (
            "a required input with a literal is not reported as missing"
        )

    def test_the_schema_types_each_literal(self, input_editor):
        spec = input_editor.component_specs["D/show"]
        schema = inputs_schema(spec)
        assert schema["properties"]["value"]["type"] == "number"
        assert schema["properties"]["span"]["type"] == "array"
        assert "rows" not in schema["properties"]
        node = dashboard_schema(input_editor.component_specs)["$defs"]["node"]["oneOf"]
        assert any("inputs" in variant["properties"] for variant in node)


class TestDeclaredInputs:
    def test_a_declared_input_is_checked_against_the_components_parameter(self, input_editor):
        years = input_editor.add_component("D/years", instance_id="years")
        port = next(p for p in input_editor.component_specs["D/years"].inputs if p.name == "span")
        assert port.parameter is Years.param.span
        with pytest.raises(ValueError, match=r"Needs two numbers, like \(2010, 2020\)\."):
            input_editor.set_input_value(years, "span", [2015, 2010, 3])
        input_editor.set_input_value(years, "span", [2010, 2015])
        assert input_editor._component_instances[years].span == (2010, 2015)

    async def test_its_editor_starts_from_the_components_default(self, input_editor):
        years = input_editor.add_component("D/years", instance_id="years")
        inspector = await _inspect(input_editor, years)
        literal = _literal_editor(inspector, "span")
        assert literal._holder.value == (2000, 2020)
        assert isinstance(literal._parameter, param.Range)


class TestExplain:
    @pytest.mark.parametrize(
        ("parameter", "value", "words"),
        [
            (param.Range(bounds=(0, 100)), (1, 2, 3), "Needs two numbers, like (2010, 2020)."),
            (
                param.Range(bounds=(0, 100)),
                (1, 200),
                "The upper end must be between 0 and 100, not 200.",
            ),
            (param.Integer(bounds=(0, 5)), 9, "Must be at most 5, not 9."),
            (param.Integer(), 2.5, "Needs a whole number."),
            (param.Number(), "x", "Needs a number."),
            (param.Boolean(), "x", "Needs true or false."),
            (param.Tuple(default=(1, 2, 3)), (1,), "Needs 3 values, like (1, 2, 3)."),
            (param.Selector(objects=["a", "b"]), "z", "Needs one of: a, b."),
            (param.List(), 3, "Needs a list, like [1, 2]."),
            (
                param.List(item_type=str),
                [1, 2],
                "Items must be instances of str, not int.",
            ),
            (
                param.List(bounds=(0, 2)),
                [1, 2, 3],
                "Length must be between 0 and 2 (inclusive), not 3.",
            ),
            (
                param.String("a", regex="^[a-z]+$"),
                "ABC",
                "Value 'ABC' does not match regex '^[a-z]+$'.",
            ),
            (
                param.Number(1, bounds=(0, 5), inclusive_bounds=(True, False)),
                5,
                "Must be less than 5, not 5.",
            ),
            (param.DateRange(), (1, 2), "Needs two dates."),
            (
                param.Selector(objects=list("abcdefghij")),
                "z",
                "Needs one of: a, b, c, d, e, f, g, h and 2 more.",
            ),
        ],
    )
    def test_refusals_are_in_words(self, parameter, value, words):
        class Holder(param.Parameterized):
            p = parameter

        with pytest.raises((ValueError, TypeError)) as info:
            Holder.param.p._validate(value)
        assert explain(Holder.param.p, info.value) == words

    def test_a_reversed_range_is_refused(self, input_editor):
        years = input_editor.add_component("D/years", instance_id="years")
        with pytest.raises(ValueError, match="must not be after its end"):
            input_editor.set_input_value(years, "span", [2015, 2010])

    def test_disconnecting_a_declared_input_restores_the_components_default(self, input_editor):
        years = input_editor.add_component("D/years", instance_id="years")
        span = input_editor.add_component("D/span", instance_id="span")
        input_editor.connect(span, "out", years, "span")
        assert input_editor._component_instances[years].span == (1, 2)
        input_editor.disconnect(span, "out", years, "span")
        assert input_editor._component_instances[years].span == (2000, 2020)

    def test_clearing_a_declared_input_restores_the_components_default(self, input_editor):
        years = input_editor.add_component("D/years", instance_id="years")
        input_editor.set_input_value(years, "span", [2010, 2015])
        assert input_editor.undo()
        assert input_editor._component_instances[years].span == (2000, 2020)
        assert input_editor.graph.get_state(years).span == (2000, 2020)


class TestOps:
    @pytest.fixture
    def ops(self, input_editor):
        return DashboardOps(input_editor)

    def test_the_agent_sets_and_removes_literals(self, ops):
        ops.editor.add_component("D/show", instance_id="show")
        ops.set_inputs("show", {"value": 12, "span": [1, 2]})
        assert ops.editor.input_values("show") == {"value": 12, "span": [1, 2]}
        assert "value: 12" in ops.get_dashboard()
        ops.set_inputs("show", {"value": None})
        assert ops.editor.input_values("show") == {"span": [1, 2]}

    def test_several_inputs_are_one_version(self, ops):
        ops.editor.add_component("D/show", instance_id="show")
        before = len(ops.editor.edit_history.versions)
        ops.set_inputs("show", {"value": 12, "span": [1, 2]})
        versions = ops.editor.edit_history.versions
        assert len(versions) == before + 1
        assert versions[-1].metadata["label"] == "Set Value, Span of show"

    def test_config_and_inputs_are_checked_first_and_applied_together(self, ops):
        ops.editor.add_component("D/years", instance_id="years")
        with pytest.raises(OperationError, match="Needs two numbers"):
            ops.set_config("years", {"label": "Years"}, inputs={"span": [1, 2, 3]})
        assert ops.node_config("years") == {}
        before = len(ops.editor.edit_history.versions)
        ops.set_config("years", {"label": "Years"}, inputs={"span": [1, 2]})
        assert ops.node_config("years") == {"label": "Years"}
        assert ops.editor.input_values("years") == {"span": [1, 2]}
        assert len(ops.editor.edit_history.versions) == before + 1

    def test_a_refused_value_changes_nothing(self, ops):
        ops.editor.add_component("D/show", instance_id="show")
        with pytest.raises(OperationError, match="at most 100"):
            ops.set_inputs("show", {"span": [1, 2], "value": 500})
        with pytest.raises(OperationError, match=r"has no input 'vale'\. Did you mean"):
            ops.set_inputs("show", {"vale": 1})
        assert ops.editor.input_values("show") == {}


class TestRuntimeOptions:
    """A Selector input whose component sets its options from its data, like state_filter."""

    @pytest.fixture
    async def picked(self):
        store = MemoryAssetStore()
        editor = _editor(RUNTIME_OPTIONS, store=store)
        editor.new_dashboard("States")
        ops = DashboardOps(editor)
        editor.add_component("D/codes", instance_id="codes")
        editor.add_component("D/pick", instance_id="pick")
        ops.connect("codes.out", "pick.dataset")
        yield ops
        editor.dispose()
        await _settle(0.1)

    def test_a_literal_is_checked_against_the_live_options(self):
        port = _pick_port()
        pick = Pick()
        pick.param.state.objects = ["CA", "IA"]
        live = live_parameter(port, pick)
        assert check_literal(port, "IA", live) is None
        assert check_literal(port, "Texas", live) == "Needs one of: CA, IA."
        assert check_literal(port, "IA") == "Needs one of: Texas."
        assert check_literal(port, "IA", options=False) is None

    def test_the_agent_sets_an_option_the_component_offers_at_runtime(self, picked):
        ops = picked
        instance = ops.editor._component_instances["pick"]
        assert instance.param.state.objects == ["CA", "IA", "TX"]
        assert instance.state == "CA"
        with pytest.raises(OperationError, match=r"Needs one of: CA, IA, TX\."):
            ops.set_config("pick", {}, inputs={"state": "Texas"})
        ops.set_config("pick", {}, inputs={"state": "IA"})
        assert ops.editor.input_values("pick") == {"state": "IA"}
        assert instance.state == "IA"

    def test_a_saved_option_reaches_the_component_once_it_offers_it(self, picked):
        ops = picked
        ops.set_inputs("pick", {"state": "IA"})
        dashboard_id = ops.save()
        reopened = _editor(RUNTIME_OPTIONS, store=ops.editor.store)
        try:
            DashboardOps(reopened).open_dashboard(dashboard_id)
            assert reopened.input_values("pick") == {"state": "IA"}
            assert reopened._component_instances["pick"].state == "IA"
        finally:
            reopened.dispose()

    def test_replacing_the_dashboard_keeps_the_option(self, picked):
        ops = picked
        ops.set_inputs("pick", {"state": "IA"})
        issues = ops.replace_yaml(ops.get_dashboard().replace("state: IA", "state: TX"))
        assert not [i for i in issues if i.severity == "error"]
        assert ops.editor._component_instances["pick"].state == "TX"
        with pytest.raises(OperationError, match=r"Needs one of: CA, IA, TX\."):
            ops.replace_yaml(ops.get_dashboard().replace("state: TX", "state: Texas"))

    async def test_the_inspector_offers_the_runtime_options(self, picked):
        editor = picked.editor
        inspector = await _inspect(editor, "pick")
        literal = _literal_editor(inspector, "state")
        assert literal._holder.param.value.objects == ["CA", "IA", "TX"]
        literal._holder.value = "IA"
        assert editor.input_values("pick") == {"state": "IA"}
        assert editor._component_instances["pick"].state == "IA"

    def test_a_list_selector_literal_must_be_a_list_before_its_options_arrive(self):
        port = InputPort(
            "states", type="list", parameter=param.ListSelector(default=[], objects=["Texas"])
        )
        assert check_literal(port, ["IA"], options=False) is None
        assert check_literal(port, "IA", options=False) == "Needs a list, like [1, 2]."
        assert check_literal(port, 123, options=False) == "Needs a list, like [1, 2]."

    def test_a_hidden_dashboard_is_validated_against_the_class_options(self, picked, monkeypatch):
        ops = picked
        draft = _with_state(ops, "IA")
        assert not [i for i in ops.validate(draft) if i.severity == "error"]
        monkeypatch.setattr(ops, "_source_visible", lambda model=None: False)
        issues = [i for i in ops.validate(draft) if i.severity == "error"]
        assert [(i.path, i.message) for i in issues] == [
            ("nodes.pick.inputs.state", "Needs one of: Texas.")
        ]

    def test_a_config_check_gets_a_runtime_option_when_edges_change(self):
        editor = _editor(RUNTIME_OPTIONS)
        try:
            ops = DashboardOps(editor)
            editor.add_component("D/codes", instance_id="codes")
            editor.add_component("D/checked_pick", instance_id="pick")
            ops.connect("codes.out", "pick.dataset")
            draft = _with_state(ops, "IA")
            draft = draft.replace("- from: codes.out\n  to: pick.dataset\n", "")
            assert "codes.out" not in draft
            CHECKED_INPUTS.clear()
            assert not [i for i in ops.validate(draft) if i.severity == "error"]
            assert CHECKED_INPUTS and CHECKED_INPUTS[-1]["state"] == "IA"
        finally:
            editor.dispose()

    async def test_the_inspector_shows_a_literal_the_component_no_longer_offers(self, picked):
        editor = picked.editor
        picked.set_inputs("pick", {"state": "IA"})
        instance = editor._component_instances["pick"]
        instance.param.state.objects = ["CA", "TX"]
        inspector = await _inspect(editor, "pick")
        literal = _literal_editor(inspector, "state")
        assert literal.is_set and literal._holder.value == "IA"
        assert literal._holder.param.value.objects == ["CA", "TX", "IA"]
        assert editor.input_values("pick") == {"state": "IA"}
        # The open inspector follows the options, keeping the held value.
        instance.param.state.objects = ["CA", "OH"]
        assert literal._holder.param.value.objects == ["CA", "OH", "IA"]
        assert literal._holder.value == "IA"
        assert editor.input_values("pick") == {"state": "IA"}
        instance.param.state.objects = ["CA", "IA", "OH"]
        assert literal._holder.param.value.objects == ["CA", "IA", "OH"]
        assert instance.state == "IA"

    async def test_an_open_inspector_follows_new_options(self, picked):
        editor = picked.editor
        inspector = await _inspect(editor, "pick")
        literal = _literal_editor(inspector, "state")
        editor._component_instances["pick"].param.state.objects = ["AK", "CA"]
        assert literal._holder.param.value.objects == ["AK", "CA"]

    def test_clearing_a_runtime_option_shows_a_value_the_options_have(self):
        pick = Pick()
        port = _pick_port()
        live = live_parameter(port, pick)
        literal = LiteralEditor(port, None, False, lambda value: None, live=live)
        assert literal._holder.value == "Texas"
        pick.param.state.objects = ["CA", "IA", "TX"]
        literal.sync("IA", True)
        assert literal._holder.value == "IA"
        literal.clear()
        assert not literal.is_set
        assert literal._holder.value in (None, "CA", "IA", "TX")

    async def test_runtime_options_a_file_cannot_hold_take_no_literal(self, picked):
        editor = picked.editor
        editor._component_instances["pick"].param.state.objects = [object(), object()]
        inspector = await _inspect(editor, "pick")
        assert "state" not in inspector._literal_editors
        port = _pick_port()
        assert takes_literal(port)
        assert not takes_literal(port, editor._live_parameter("pick", port))


def _with_state(ops, state):
    """Return the dashboard's YAML with the literal *state* on node pick."""
    import yaml

    doc = yaml.safe_load(ops.get_dashboard())
    doc["nodes"]["pick"]["inputs"] = {"state": state}
    return yaml.safe_dump(doc, sort_keys=False)


def _literal_editor(inspector, port):
    return inspector._literal_editors[port]


class TestInspector:
    async def test_an_unwired_input_gets_a_typed_editor(self, input_editor):
        _, show = _placed(input_editor)
        inspector = await _inspect(input_editor, show)
        literal = _literal_editor(inspector, "value")
        assert isinstance(literal, LiteralEditor)
        assert "rows" not in inspector._literal_editors
        literal._holder.value = 30
        assert input_editor.input_values(show) == {"value": 30}
        assert input_editor.graph.get_state(show).value == 30
        assert literal.is_set
        row = next(r for r in inspector._inputs.rows if r["name"] == "value")
        assert row["set"] and row["caption"].startswith("Set here")

    async def test_typing_a_value_does_not_rebuild_the_row(self, input_editor):
        _, show = _placed(input_editor)
        inspector = await _inspect(input_editor, show)
        literal = _literal_editor(inspector, "value")
        literal._holder.value = 30
        literal._holder.value = 31
        assert _literal_editor(inspector, "value") is literal

    async def test_a_refused_value_is_shown_under_the_field(self, input_editor):
        _, show = _placed(input_editor)
        inspector = await _inspect(input_editor, show)
        literal = _literal_editor(inspector, "state")

        def refuse(value):
            raise ValueError("No such state")

        literal._on_change = refuse
        literal._holder.value = "XX"
        assert literal._error.visible and literal._error.object == "No such state"

    async def test_clearing_goes_back_to_the_default(self, input_editor):
        _, show = _placed(input_editor)
        inspector = await _inspect(input_editor, show)
        literal = _literal_editor(inspector, "span")
        literal._holder.value = (3, 4)
        literal.clear()
        assert input_editor.input_values(show) == {}
        assert literal._holder.value == (0, 1)
        assert not literal.is_set

    async def test_text_that_is_no_value_is_explained_and_changes_nothing(self, input_editor):
        _, show = _placed(input_editor)
        input_editor.set_input_value(show, "span", (2, 3))
        inspector = await _inspect(input_editor, show)
        literal = _literal_editor(inspector, "span")
        literal._text.value = "(2, "
        assert literal._error.visible
        assert literal._error.object == "'(2,' is not a value. Write it like (2010, 2020)."
        literal._text.value = "(1, 2, 3)"
        assert literal._error.object == "Needs two numbers, like (2010, 2020)."
        literal._text.value = ""
        assert not literal._error.visible and literal._text.value == "(2, 3)"
        literal._text.value = "(1, 2, 3)"
        assert input_editor.input_values(show) == {"span": [2, 3]}
        literal._text.value = "(4, 5)"
        assert input_editor.input_values(show) == {"span": [4, 5]} and not literal._error.visible

    async def test_an_emptied_number_keeps_the_value(self, input_editor):
        _, show = _placed(input_editor)
        input_editor.set_input_value(show, "value", 30)
        inspector = await _inspect(input_editor, show)
        literal = _literal_editor(inspector, "value")
        literal._holder.value = None
        assert input_editor.input_values(show) == {"value": 30}
        assert literal._holder.value == 30 and not literal._error.visible

    async def test_typing_survives_choices_arriving_late(self, input_editor):
        node = input_editor.add_component("D/slow", instance_id="slow")
        select_on_canvas(input_editor._flow, node_id=node)
        await _settle(0.1)
        inspector = input_editor._inspector
        literal = _literal_editor(inspector, "limit")
        field = literal._form[0]._widgets["value"]
        tag = _literal_editor(inspector, "tag")
        await _settle(1.0)
        assert inspector._choices_busy is None
        assert _literal_editor(inspector, "limit") is literal
        assert literal._form[0]._widgets["value"] is field, "the field typed into stays"
        assert _literal_editor(inspector, "tag") is tag
        new_field = tag._form[0]._widgets["value"]
        assert new_field.options == ["late", "later"]
        tag.set_choices(Choices(["other"], restrict=False))
        assert tag._form[0]._widgets["value"] is new_field, "new options, same field"
        assert new_field.options == ["other"]

    async def test_undo_updates_the_field(self, input_editor):
        _, show = _placed(input_editor)
        inspector = await _inspect(input_editor, show)
        literal = _literal_editor(inspector, "value")
        literal._holder.value = 30
        input_editor.undo()
        literal = _literal_editor(inspector, "value")
        assert literal._holder.value is None
        assert not literal.is_set

    async def test_a_wired_input_says_its_literal_waits(self, input_editor):
        num, show = _placed(input_editor)
        input_editor.set_input_value(show, "value", 30)
        input_editor.connect(num, "value", show, "value")
        inspector = await _inspect(input_editor, show)
        assert "value" not in inspector._literal_editors
        row = next(r for r in inspector._inputs.rows if r["name"] == "value")
        assert row["wired"] and row["ignored"] == "30"
        inspector._inputs._handle_msg({"type": "disconnect", "name": "value"})
        assert not input_editor._edge_id_map
        assert input_editor._component_instances[show].value == 30

    async def test_choices_for_an_input_fill_its_dropdown(self, input_editor):
        _, show = _placed(input_editor)
        inspector = await _inspect(input_editor, show)
        literal = _literal_editor(inspector, "state")
        widgets = list(literal._form.select(ChoiceSelect))
        assert widgets and set(widgets[0].options.values()) >= {"TX", "CA"}


class TestLiteralEditorLayout:
    @pytest.mark.parametrize(
        "port, choices",
        [
            (InputPort(name="count", type="Number"), None),
            (InputPort(name="name", type="str"), None),
            (InputPort(name="name", type="str"), Choices(["a", "b"])),
        ],
    )
    def test_every_kind_of_field_sits_at_the_inset_of_its_error(self, port, choices):
        editor = LiteralEditor(port, None, False, lambda value: None, choices=choices)
        (form,) = editor._form.objects
        fields = [w for n, w in getattr(form, "_widgets", {}).items() if n != "_title"] or [form]
        assert {w.margin[3] for w in fields} == {editor._error.margin[3]}
        assert {w.margin for w in fields} == {_FIELD_MARGIN}
