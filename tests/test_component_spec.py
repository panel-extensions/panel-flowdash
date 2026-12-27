"""Tests for ComponentSpec port extraction from different component styles."""

import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import PanelAppMetadata, RegistryEntry, build_component_spec, register
from panel_flowdash.component_spec import parameter_patch
from panel_flowdash.text_components import MultilineText
from tests._helpers.components import make_entry


@pytest.mark.parametrize(
    "descriptor",
    [
        param.Path(),
        param.Filename(),
        param.Foldername(),
        param.FileSelector(),
        param.DataFrame(),
        param.Array(),
        param.Callable(),
        param.ClassSelector(class_=object, is_instance=False),
        param.Event(),
    ],
    ids=lambda p: type(p).__name__,
)
def test_wire_patch_refuses_unsafe_descriptors_without_native_validation(descriptor, monkeypatch):
    class Config(param.Parameterized):
        field = descriptor
        text = param.String()

    def unexpected(*args):
        pytest.fail("Unsafe descriptor reached native validation")

    monkeypatch.setattr("panel_flowdash.component_spec.validate_native", unexpected)
    state = Config()
    for owner, apply in [(Config, False), (state, True)]:
        with pytest.raises(param.ValidationError) as error:
            parameter_patch(owner, {"field": "missing", "text": "changed"}, apply=apply)
        assert [e["loc"] for e in error.value.errors] == [("field",)]
    assert state.text == ""


def test_custom_patch_redacts_sibling_secrets_on_rollback():
    class Config(param.Parameterized):
        text = MultilineText()
        credential = param.String(default="private-value", secret=True)

    state = Config()

    def reject(event):
        raise ValueError(f"Rejected with {state.credential}")

    state.param.watch(reject, "text")
    with pytest.raises(param.ValidationError) as error:
        parameter_patch(state, {"text": "changed"}, apply=True)
    assert state.text == ""
    assert state.credential not in str(error.value)
    assert error.value.__cause__ is None


@pytest.mark.parametrize("apply", [False, True])
def test_custom_patch_checks_immutable_fields_against_the_current_value(apply):
    class Config(param.Parameterized):
        fixed = MultilineText(default="initial", constant=True)
        output = MultilineText(default="result", readonly=True)

    state = Config(fixed="chosen")
    parameter_patch(Config, {"output": "result", "fixed": "chosen"})
    parameter_patch(state, {"output": "result", "fixed": "chosen"}, apply=apply)
    with pytest.raises(param.ValidationError) as error:
        parameter_patch(state, {"output": "other", "fixed": "initial"}, apply=apply)
    assert {e["path"]: e["code"] for e in error.value.errors} == {
        "output": "readonly",
        "fixed": "constant",
    }
    assert state.fixed == "chosen" and state.output == "result"


class TestDecoratorStringPorts:
    """Components that use simple string lists for provides/requires."""

    async def test_provides_as_strings(self):
        @register(component=True, provides=["company", "date_range"])
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        assert len(spec.outputs) == 2
        assert spec.outputs[0].name == "company"
        assert spec.outputs[1].name == "date_range"
        assert spec.outputs[0].type is None
        assert spec.outputs[0].label is None

    async def test_requires_as_strings(self):
        @register(component=True, requires=["company", "date_start"])
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        assert len(spec.inputs) == 2
        assert spec.inputs[0].name == "company"
        assert spec.inputs[1].name == "date_start"
        assert spec.inputs[0].required is True
        assert spec.inputs[0].blocking is True


class TestDecoratorDictPorts:
    """Components that use rich dict format for provides/requires."""

    async def test_provides_as_dicts(self):
        @register(
            component=True,
            provides=[
                {"key": "revenue", "type": "float", "label": "Total Revenue"},
                {"key": "costs", "type": "float", "label": "Total Costs"},
            ],
        )
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        assert len(spec.outputs) == 2
        assert spec.outputs[0].name == "revenue"
        assert spec.outputs[0].type == "float"
        assert spec.outputs[0].label == "Total Revenue"

    async def test_requires_as_dicts(self):
        @register(
            component=True,
            requires=[
                {
                    "key": "company",
                    "type": "str",
                    "label": "Company Name",
                    "required": True,
                    "blocking": True,
                },
                {
                    "key": "date",
                    "type": "date",
                    "label": "Filter Date",
                    "required": False,
                    "blocking": False,
                    "fallback": "2024-01-01",
                },
            ],
        )
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        assert len(spec.inputs) == 2
        assert spec.inputs[0].name == "company"
        assert spec.inputs[0].type == "str"
        assert spec.inputs[0].label == "Company Name"
        assert spec.inputs[0].required is True
        assert spec.inputs[0].blocking is True

        assert spec.inputs[1].name == "date"
        assert spec.inputs[1].required is False
        assert spec.inputs[1].blocking is False
        assert spec.inputs[1].default == "2024-01-01"

    async def test_mixed_provides_and_requires(self):
        @register(
            component=True,
            provides=["profit"],
            requires=[{"key": "revenue", "blocking": True}, {"key": "costs", "blocking": True}],
        )
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        assert len(spec.outputs) == 1
        assert spec.outputs[0].name == "profit"
        assert len(spec.inputs) == 2


class TestViewerSubclass:
    """Components defined as Viewer subclasses with param.output."""

    async def test_param_output_extraction(self):
        class MyComponent(Viewer):
            company = param.String(default="")

            @param.output(param.String)
            def selected_company(self):
                return self.company

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        output_names = [o.name for o in spec.outputs]
        assert "selected_company" in output_names

    async def test_param_inputs_extraction(self):
        class MyComponent(Viewer):
            revenue = param.Number(default=0)
            costs = param.Number(default=0)

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        input_names = [i.name for i in spec.inputs]
        assert "revenue" in input_names
        assert "costs" in input_names

    async def test_base_params_excluded(self):
        class MyComponent(Viewer):
            custom_param = param.String(default="")

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        input_names = [i.name for i in spec.inputs]
        assert "custom_param" in input_names
        assert "name" not in input_names

    async def test_private_params_excluded(self):
        class MyComponent(Viewer):
            visible_param = param.String(default="")
            _hidden = param.String(default="internal")

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        input_names = [i.name for i in spec.inputs]
        assert "visible_param" in input_names
        assert "_hidden" not in input_names


class TestParameterizedComponent:
    """A plain param.Parameterized class is refused as a component, not loaded without inputs."""

    def test_register_refuses_it_and_names_the_fix(self):
        with pytest.raises(TypeError, match=r"Transform is a param.Parameterized.*Viewer"):

            @register(page=False, component=True)
            class Transform(param.Parameterized):
                countries = param.DataFrame()

                @param.output(param.DataFrame)
                def filtered(self):
                    return self.countries

    def test_an_undecorated_class_is_refused_too(self):
        class Transform(param.Parameterized):
            countries = param.DataFrame()

        with pytest.raises(TypeError, match="Viewer"):
            RegistryEntry.from_app(Transform)

    def test_viewers_viewables_and_pages_are_accepted(self):
        import panel as pn

        class Panel(Viewer):
            countries = param.DataFrame()

            def __panel__(self):
                return "view"

        assert [port.name for port in build_component_spec(make_entry(Panel)).inputs] == [
            "countries"
        ]
        note = register(page=False, component=True)(type("Note", (pn.pane.Markdown,), {}))
        assert build_component_spec(make_entry(note)).inputs == []
        register(page=True)(type("Page", (param.Parameterized,), {}))


class TestViewableComponent:
    """A Viewable's own params are inputs; those of the Panel classes it builds on are not."""

    def test_a_custom_components_own_params_are_inputs(self):
        from panel.custom import JSComponent

        @register(page=False, component=True)
        class Gauge(JSComponent):
            value = param.Number(default=0)
            label = param.String(default="")

            _esm = "export function render() {}"

        spec = build_component_spec(make_entry(Gauge))
        assert {port.name: port.type for port in spec.inputs} == {
            "value": "Number",
            "label": "String",
        }

    def test_a_subclassed_widget_keeps_only_the_params_it_declares(self):
        import panel as pn

        class Counter(pn.ui.Button):
            clicks_seen = param.Integer(default=0)
            label = param.String(default="Count")

        spec = build_component_spec(make_entry(Counter))
        assert sorted(port.name for port in spec.inputs) == ["clicks_seen", "label"]

    def test_params_from_a_projects_own_panel_module_are_inputs(self):
        import panel as pn

        base = type("Base", (pn.pane.Markdown,), {"heading": param.String(default="")})
        base.__module__ = "panel_app.components"
        note = type("Note", (base,), {})

        assert [port.name for port in build_component_spec(make_entry(note)).inputs] == ["heading"]

    def test_an_installed_panel_extensions_own_component_keeps_its_ports(self):
        from panel.custom import JSComponent

        def peak(self):
            return self.value

        gauge = type(
            "Gauge",
            (JSComponent,),
            {
                "__module__": "panel_material_ui.gauge",
                "value": param.Number(default=0),
                "peak": param.output(param.Number())(peak),
                "_esm": "export function render() {}",
            },
        )

        spec = build_component_spec(make_entry(gauge))
        assert [port.name for port in spec.inputs] == ["value"]
        assert [port.name for port in spec.outputs] == ["peak"]

    def test_an_editable_panel_extension_still_counts_as_panel(self, monkeypatch):
        import importlib.metadata

        import panel as pn

        from panel_flowdash import component_spec

        # Editable installs are missing from packages_distributions().
        monkeypatch.setattr(importlib.metadata, "packages_distributions", dict)
        component_spec._is_panel_package.cache_clear()

        class Counter(pn.ui.Button):
            clicks_seen = param.Integer(default=0)

        try:
            spec = build_component_spec(make_entry(Counter))
        finally:
            component_spec._is_panel_package.cache_clear()
        assert [port.name for port in spec.inputs] == ["clicks_seen"]

    def test_a_subclassed_pane_with_no_params_of_its_own_has_no_inputs(self):
        import panel as pn

        note = type("Note", (pn.pane.Markdown,), {})
        assert build_component_spec(make_entry(note)).inputs == []

    def test_config_names_a_viewables_param(self):
        import panel as pn

        @register(page=False, component=True, config=["object"])
        class Note(pn.pane.Markdown):
            heading = param.String(default="")

        spec = build_component_spec(make_entry(Note))
        assert [field.name for field in spec.config] == ["object"]
        assert [port.name for port in spec.inputs] == ["heading"]


class TestParameterOutputs:
    """Viewer Parameters named in ``provides`` are ports, with no output method."""

    async def test_output_is_typed_after_its_parameter(self):
        @register(component=True, provides=["picks"])
        class MyComponent(Viewer):
            picks = param.List(default=[])

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        assert [(o.name, o.type) for o in spec.outputs] == [("picks", "List")]

    async def test_declared_type_and_label_win(self):
        @register(component=True, provides=[{"key": "picks", "type": "Items", "label": "Picks"}])
        class MyComponent(Viewer):
            picks = param.List(default=[])

            def __panel__(self):
                return "test"

        (output,) = build_component_spec(make_entry(MyComponent)).outputs
        assert (output.type, output.label) == ("Items", "Picks")

    async def test_base_parameter_leaves_the_port_untyped(self):
        @register(component=True, provides=["picked"])
        class MyComponent(Viewer):
            picked = param.Parameter()

            def __panel__(self):
                return "test"

        (output,) = build_component_spec(make_entry(MyComponent)).outputs
        assert output.type is None

    async def test_output_parameter_is_not_also_an_input(self):
        @register(component=True, provides=["picks"])
        class MyComponent(Viewer):
            picks = param.List(default=[])
            threshold = param.Number(default=0)

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        assert [i.name for i in spec.inputs] == ["threshold"]

    async def test_explicit_requires_are_left_alone(self):
        @register(component=True, provides=["picks"], requires=["picks"])
        class MyComponent(Viewer):
            picks = param.List(default=[])

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        assert [i.name for i in spec.inputs] == ["picks"]

    async def test_name_that_is_no_parameter_stays_untyped(self):
        @register(component=True, provides=["custom_output"])
        class MyComponent(Viewer):
            def __panel__(self):
                return "test"

        (output,) = build_component_spec(make_entry(MyComponent)).outputs
        assert (output.name, output.type) == ("custom_output", None)


def output_meta(**declared):
    return {"flowdash": {"output": True, **declared}}


class TestMetadataOutputs:
    """A Parameter declares itself an output through ``metadata["flowdash"]``."""

    async def test_output_is_typed_after_its_parameter(self):
        @register(component=True)
        class MyComponent(Viewer):
            picks = param.List(default=[], metadata=output_meta())

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        assert [(o.name, o.type, o.label) for o in spec.outputs] == [("picks", "List", None)]

    async def test_label_is_carried_to_the_port(self):
        class MyComponent(Viewer):
            region = param.Selector(objects=["EU", "US"], metadata=output_meta(label="Region"))

        (output,) = build_component_spec(make_entry(MyComponent)).outputs
        assert (output.name, output.type, output.label) == ("region", "Selector", "Region")

    async def test_base_parameter_leaves_the_port_untyped(self):
        class MyComponent(Viewer):
            picked = param.Parameter(metadata=output_meta())

        (output,) = build_component_spec(make_entry(MyComponent)).outputs
        assert output.type is None

    async def test_output_parameter_is_not_also_an_input(self):
        class MyComponent(Viewer):
            picks = param.List(default=[], metadata=output_meta())
            threshold = param.Number(default=0)

        spec = build_component_spec(make_entry(MyComponent))
        assert [i.name for i in spec.inputs] == ["threshold"]

    async def test_inherited_parameter_is_an_output(self):
        class Base(Viewer):
            company = param.String(default="ACME", metadata=output_meta())

        class Child(Base):
            threshold = param.Number(default=0)

        spec = build_component_spec(make_entry(Child))
        assert [(o.name, o.type) for o in spec.outputs] == [("company", "String")]
        assert [i.name for i in spec.inputs] == ["threshold"]

    async def test_subclass_can_turn_an_inherited_output_off(self):
        """Param inherits unset slots, so a redeclared Parameter keeps the metadata."""

        class Base(Viewer):
            company = param.String(default="ACME", metadata=output_meta())

        class Inherits(Base):
            company = param.String(default="Other")

        class Child(Base):
            company = param.String(default="ACME", metadata={"flowdash": {"output": False}})

        assert [o.name for o in build_component_spec(make_entry(Inherits)).outputs] == ["company"]

        spec = build_component_spec(make_entry(Child))
        assert spec.outputs == []
        assert [i.name for i in spec.inputs] == ["company"]

    async def test_parameters_added_by_a_class_factory(self):
        def make_selector(name):
            return type(
                name,
                (Viewer,),
                {
                    "company": param.String(default="ACME", metadata=output_meta()),
                    "__panel__": lambda self: "test",
                },
            )

        spec = build_component_spec(make_entry(make_selector("Selector")))
        assert [(o.name, o.type) for o in spec.outputs] == [("company", "String")]

    async def test_viewer_is_not_instantiated(self):
        class MyComponent(Viewer):
            picks = param.List(default=[], metadata=output_meta())

            def __init__(self, **params):
                raise AssertionError("introspection must not instantiate the Viewer")

        (output,) = build_component_spec(make_entry(MyComponent)).outputs
        assert output.name == "picks"

    @pytest.mark.parametrize(
        "metadata",
        [
            None,
            {},
            {"other": {"output": True}},
            {"flowdash": "output"},
            {"flowdash": None},
            {"flowdash": {}},
            {"flowdash": {"output": False}},
            {"flowdash": {"required": True}},
        ],
        ids=[
            "none",
            "empty",
            "other_namespace",
            "non_dict_namespace",
            "none_namespace",
            "empty_namespace",
            "output_false",
            "unrelated_key",
        ],
    )
    async def test_other_metadata_does_not_declare_an_output(self, metadata):
        class MyComponent(Viewer):
            picks = param.List(default=[], metadata=metadata)

        spec = build_component_spec(make_entry(MyComponent))
        assert spec.outputs == []
        assert [i.name for i in spec.inputs] == ["picks"]

    async def test_other_keys_are_tolerated_beside_output(self):
        class MyComponent(Viewer):
            picks = param.List(
                default=[],
                metadata={"flowdash": {"output": True, "required": "yes"}, "other": 1},
            )

        (output,) = build_component_spec(make_entry(MyComponent)).outputs
        assert output.name == "picks"

    async def test_combines_with_param_output_methods(self):
        class MyComponent(Viewer):
            pick = param.String(default="a", metadata=output_meta())

            @param.output(param.Integer)
            @param.depends("pick")
            def size(self):
                return len(self.pick)

        spec = build_component_spec(make_entry(MyComponent))
        assert [(o.name, o.type) for o in spec.outputs] == [
            ("size", "Integer"),
            ("pick", "String"),
        ]
        assert spec.inputs == []

    async def test_provides_replaces_metadata_outputs(self):
        """``provides`` replaces every introspected output, metadata ones included."""

        @register(component=True, provides=["extra"])
        class MyComponent(Viewer):
            pick = param.String(default="a", metadata=output_meta())
            extra = param.Integer(default=1)

        spec = build_component_spec(make_entry(MyComponent))
        assert [o.name for o in spec.outputs] == ["extra"]
        # The declared output stays out of the inputs, so it is not reachable at all.
        assert [i.name for i in spec.inputs] == []

    async def test_provides_can_relist_a_metadata_output(self):
        @register(component=True, provides=["pick", "size"])
        class MyComponent(Viewer):
            pick = param.String(default="a", metadata=output_meta())

            @param.output(param.Integer)
            @param.depends("pick")
            def size(self):
                return len(self.pick)

        spec = build_component_spec(make_entry(MyComponent))
        assert [(o.name, o.type) for o in spec.outputs] == [("pick", "String"), ("size", None)]

    async def test_provides_entry_wins_over_the_metadata_label(self):
        @register(component=True, provides=[{"key": "pick", "label": "Choice"}])
        class MyComponent(Viewer):
            pick = param.String(default="a", metadata=output_meta(label="Pick"))

        (output,) = build_component_spec(make_entry(MyComponent)).outputs
        assert (output.type, output.label) == ("String", "Choice")

    @pytest.mark.parametrize("name", ["width", "height", "visible", "loading"])
    async def test_viewable_parameter_name_is_rejected(self, name):
        class MyComponent(Viewer):
            locals()[name] = param.Parameter(metadata=output_meta())

        with pytest.raises(ValueError, match=rf"'{name}'.*MyComponent"):
            build_component_spec(make_entry(MyComponent))

    async def test_underscore_name_is_rejected(self):
        class MyComponent(Viewer):
            _hidden = param.Parameter(metadata=output_meta())

        with pytest.raises(ValueError, match="'_hidden'"):
            build_component_spec(make_entry(MyComponent))

    async def test_base_name_without_the_declaration_is_not_an_error(self):
        class MyComponent(Viewer):
            width = param.Integer(default=10, metadata={"flowdash": {"label": "W"}})

        assert build_component_spec(make_entry(MyComponent)).outputs == []


class TestViewerWithDecoratorOverride:
    """Viewer subclass where decorator metadata overrides introspected ports."""

    async def test_decorator_provides_overrides_param_output(self):
        @register(component=True, provides=["custom_output"])
        class MyComponent(Viewer):
            val = param.String()

            @param.output(param.String)
            def introspected_output(self):
                return self.val

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        output_names = [o.name for o in spec.outputs]
        assert output_names == ["custom_output"]

    async def test_decorator_requires_overrides_params(self):
        @register(component=True, requires=[{"key": "company", "type": "str"}])
        class MyComponent(Viewer):
            company = param.String()
            ignored_param = param.Number()

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(MyComponent))
        input_names = [i.name for i in spec.inputs]
        assert input_names == ["company"]


class TestMetadataLookup:
    async def test_reused_id_does_not_inherit_metadata(self, monkeypatch):
        from panel_flowdash import registry

        class Slotted:
            __slots__ = ("__weakref__",)

            def __call__(self):
                return "test"

        registered = register(component=True, provides=["picks"])(Slotted())
        bare = Slotted()

        # Simulate CPython handing a collected app's id to a new object.
        monkeypatch.setitem(
            registry._APP_METADATA_BY_ID, id(bare), registry._APP_METADATA_BY_ID[id(registered)]
        )
        assert PanelAppMetadata.from_app(bare) == PanelAppMetadata()

    async def test_attribute_capable_app_skips_id_table(self):
        from panel_flowdash import registry

        @register(component=True, provides=["picks"])
        class Registered(Viewer):
            def __panel__(self):
                return "test"

        assert id(Registered) not in registry._APP_METADATA_BY_ID
        assert PanelAppMetadata.from_app(Registered).provides == ["picks"]

    async def test_fallback_entry_is_pruned_when_collected(self):
        import gc

        from panel_flowdash import registry

        class Slotted:
            __slots__ = ("__weakref__",)

            def __call__(self):
                return "test"

        obj = register(component=True, provides=["picks"])(Slotted())
        obj_id = id(obj)
        assert obj_id in registry._APP_METADATA_BY_ID
        assert PanelAppMetadata.from_app(obj).provides == ["picks"]
        del obj
        gc.collect()
        assert obj_id not in registry._APP_METADATA_BY_ID


class TestRequiredInputMetadata:
    """Viewer params declare required/blocking inputs through ``metadata["flowdash"]``."""

    @staticmethod
    def _port(viewer_cls, name):
        spec = build_component_spec(make_entry(viewer_cls))
        return next(p for p in spec.inputs if p.name == name)

    @pytest.mark.parametrize(
        ("metadata", "required", "blocking"),
        [
            (None, False, False),
            ({}, False, False),
            ({"other": 1}, False, False),
            ({"flowdash": None}, False, False),
            ({"flowdash": "required"}, False, False),
            ({"flowdash": {"required": True}}, True, True),
            ({"flowdash": {"required": True, "blocking": False}}, True, False),
            ({"flowdash": {"blocking": True}}, False, True),
            ({"flowdash": {"required": False}}, False, False),
        ],
        ids=[
            "no_metadata",
            "empty_metadata",
            "foreign_metadata",
            "none_namespace",
            "non_dict_namespace",
            "required_implies_blocking",
            "required_not_blocking",
            "blocking_alone",
            "explicitly_optional",
        ],
    )
    async def test_introspected_flags(self, metadata, required, blocking):
        class Needy(Viewer):
            company = param.String(default=None, allow_None=True, metadata=metadata)

            def __panel__(self):
                return "test"

        port = self._port(Needy, "company")
        assert (port.required, port.blocking) == (required, blocking)

    async def test_required_on_a_metadata_output_is_ignored(self):
        class Source(Viewer):
            company = param.String(
                default=None,
                allow_None=True,
                metadata={"flowdash": {"output": True, "required": True, "blocking": True}},
            )

            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(Source))
        assert [p.name for p in spec.outputs] == ["company"]
        assert spec.inputs == []

    async def test_register_requires_override_introspection(self):
        @register(component=True, requires=[{"key": "company", "required": False}])
        class Needy(Viewer):
            company = param.String(metadata={"flowdash": {"required": True}})

            def __panel__(self):
                return "test"

        port = self._port(Needy, "company")
        assert (port.required, port.blocking) == (False, True)


class TestPlaceholderMetadata:
    async def test_defaults_to_none(self):
        @register(component=True)
        def app():
            pass

        assert PanelAppMetadata.from_app(app).placeholder is None

    async def test_register_stores_placeholder(self):
        @register(component=True, placeholder="Pick a company to start")
        def app():
            pass

        assert PanelAppMetadata.from_app(app).placeholder == "Pick a company to start"


class TestEmptyPorts:
    async def test_no_provides_no_requires(self):
        @register(component=True)
        def app():
            pass

        spec = build_component_spec(make_entry(app))
        assert spec.outputs == []
        assert spec.inputs == []

    async def test_viewer_no_custom_params_no_outputs(self):
        class Bare(Viewer):
            def __panel__(self):
                return "test"

        spec = build_component_spec(make_entry(Bare))
        assert spec.outputs == []
        assert spec.inputs == []


class TestSpecMetadata:
    async def test_title_from_decorator(self):
        @register(component=True, title="My Widget")
        def app():
            pass

        spec = build_component_spec(make_entry(app))
        assert spec.title == "My Widget"

    async def test_tags_and_icon(self):
        @register(component=True, tags=["analytics", "kpi"], icon="bar_chart")
        def app():
            pass

        spec = build_component_spec(make_entry(app))
        assert spec.tags == ["analytics", "kpi"]
        assert spec.icon == "bar_chart"


@pytest.mark.failures
class TestHandlesFailures:
    """``handles_failures`` marks the inputs that can receive an upstream failure."""

    async def test_defaults_to_no_input_handling_failures(self):
        @register(component=True, requires=["a"])
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        assert [p.handles_failures for p in spec.inputs] == [False]

    async def test_marks_declared_inputs_of_a_function(self):
        @register(component=True, requires=["a", "b"], handles_failures=["b"])
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        assert {p.name: p.handles_failures for p in spec.inputs} == {"a": False, "b": True}

    async def test_marks_introspected_viewer_inputs(self):
        @register(component=True, handles_failures=["data"])
        class Table(Viewer):
            data = param.Parameter()
            limit = param.Integer(default=5)

            def __panel__(self):
                return "table"

        spec = build_component_spec(make_entry(Table))
        assert {p.name: p.handles_failures for p in spec.inputs} == {"data": True, "limit": False}

    async def test_unknown_input_is_rejected(self):
        @register(component=True, requires=["a"], handles_failures=["b"])
        def app(config):
            pass

        with pytest.raises(ValueError, match="unknown inputs: b"):
            build_component_spec(make_entry(app))

    async def test_typed_parameter_that_rejects_failures_is_refused(self):
        """A typed param would raise on the failure, so declaring it is a mistake."""

        @register(component=True, handles_failures=["limit"])
        class Table(Viewer):
            limit = param.Integer(default=5)

            def __panel__(self):
                return "table"

        with pytest.raises(ValueError, match="'limit' of 'test/comp' declares handles_failures"):
            build_component_spec(make_entry(Table))


class TestPydanticConfigDefaults:
    def test_default_factory_and_undefined_defaults(self):
        pydantic = pytest.importorskip("pydantic")

        def boom() -> str:
            raise RuntimeError("boom")

        class Config(pydantic.BaseModel):
            required: str
            count: int = 3
            tags: list[str] = pydantic.Field(default_factory=list)
            meta: dict[str, int] = pydantic.Field(default_factory=lambda: {"a": 1})
            broken: str = pydantic.Field(default_factory=boom)

        @register(component=True, config_schema=Config)
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        defaults = {f.name: f.default for f in spec.config}
        assert defaults == {
            "required": None,
            "count": 3,
            "tags": [],
            "meta": {"a": 1},
            "broken": None,
        }
        state = spec.config_state_class()
        assert state.required is None
        assert state.count == 3
        assert state.tags == []
        assert state.meta == {"a": 1}
        assert state.broken is None
        other = spec.config_state_class()
        state.tags.append("x")
        assert other.tags == []

    def test_default_factory_taking_data_defaults_to_none(self):
        pydantic = pytest.importorskip("pydantic")
        try:

            class Config(pydantic.BaseModel):
                base: str = "a"
                derived: str = pydantic.Field(default_factory=lambda data: data["base"] + "b")

        except TypeError:
            pytest.skip("Pydantic version does not support default_factory with validated data")

        @register(component=True, config_schema=Config)
        def app(config):
            pass

        spec = build_component_spec(make_entry(app))
        defaults = {f.name: f.default for f in spec.config}
        assert defaults == {"base": "a", "derived": None}
        assert spec.config_state_class().derived is None
