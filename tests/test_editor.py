"""Tests for the embeddable ``FlowDash`` editor.

These exercise the programmatic API, which is the whole point of the editor
existing separately from ``FlowDashApp``: constructing it from live component
objects, wiring them, and round-tripping through a store, all without a server.
"""

import asyncio
import gc
import itertools
import json
import logging
import re
import weakref
from typing import ClassVar
from unittest.mock import Mock

import pandas as pd
import panel as pn
import panel_reactflow as pr
import param
import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc
from panel.tests.util import async_wait_until
from panel.viewable import Viewer

from panel_flowdash import DashboardSettings, current_dashboard, register
from panel_flowdash._deprecated import reset_warnings
from panel_flowdash.asset_store import (
    AssetConflictError,
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
    MemoryAssetStore,
)
from panel_flowdash.auth import Permission
from panel_flowdash.component_library import normalize_components
from panel_flowdash.editor import FlowDash
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.placeholders import PLACEHOLDER_NODE_TYPE
from panel_flowdash.ui.inspector_slot import InspectorSlot
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.ui.waiting import WaitingPlaceholder
from panel_flowdash.widgets import BUILTIN_COMPONENTS, _WidgetComponent
from tests._helpers.components import (
    CHART,
    COMPONENTS,
    DISPOSABLE,
    FAILING_COMPONENTS,
    SELECTOR,
    SHOUTER,
    Disposable,
    Inverse,
    Shouter,
    _place_disposable,
    _session_doc,
    price_chart,
    ticker_list,
    ticker_select,
)

BUILTIN_VIEWS = [
    cid for cid, cls in BUILTIN_COMPONENTS.items() if "view" in cls.__panel_app_metadata__.tags
]
BUILTIN_TRANSFORMS = [
    cid
    for cid, cls in BUILTIN_COMPONENTS.items()
    if "transform" in cls.__panel_app_metadata__.tags
]
BUILTIN_SOURCES = [
    cid for cid, cls in BUILTIN_COMPONENTS.items() if "source" in cls.__panel_app_metadata__.tags
]
INPUT_WIDGETS = [
    cid for cid, cls in BUILTIN_COMPONENTS.items() if issubclass(cls, _WidgetComponent)
]


@register(page=False, component=True, title="Header", singleton=True)
def page_header(config):
    return "header"


# Registered like the built-in Select: `provides` without a type leaves the output untyped.
@register(page=False, component=True, provides=[{"key": "picked"}])
class Picker(Viewer):
    """A Viewer whose output is untyped, like a generic selection widget."""

    value = param.Parameter(default="A")

    @param.output(param.Parameter)
    @param.depends("value")
    def picked(self):
        return self.value

    def __panel__(self):
        return str(self.value)


class YearRange(Viewer):
    """A Viewer with a typed Integer input."""

    start_year = param.Integer(default=2000, bounds=(1980, 2025))

    def __panel__(self):
        return str(self.start_year)


SINGLETON = "Demo/header"


@pytest.fixture
def editor():
    return FlowDash(COMPONENTS, notifications=False)


@pytest.fixture
def store_editor():
    return FlowDash(
        COMPONENTS,
        notifications=False,
        store=MemoryAssetStore(),
        user="alice",
    )


class TestConstruction:
    async def test_specs_built_eagerly_for_live_components(self, editor):
        """Live objects need no import, so the editor is usable immediately."""
        assert editor._components_loaded
        assert set(editor.component_specs) == (
            {SELECTOR, CHART, SHOUTER} | BUILTIN_COMPONENTS.keys()
        )

    async def test_components_positional(self):
        editor = FlowDash({SELECTOR: ticker_select}, notifications=False)
        assert set(editor.component_specs) == ({SELECTOR} | BUILTIN_COMPONENTS.keys())

    async def test_ids_default_to_the_defining_module(self):
        editor = FlowDash(ticker_select, notifications=False)
        assert set(editor.component_specs) == (
            {"components/ticker_select"} | BUILTIN_COMPONENTS.keys()
        )

    async def test_no_components_leaves_the_palette_empty(self):
        editor = FlowDash(notifications=False, include_builtin_components=False)
        assert editor.component_specs == {}
        assert editor._palette.items == []

    async def test_builtins_are_available_without_project_components(self):
        editor = FlowDash(notifications=False)
        assert set(editor.component_specs) == set(BUILTIN_COMPONENTS)
        assert editor._palette.items

    async def test_explicit_component_overrides_builtin_id(self):
        editor = FlowDash({"Widgets/Select": ticker_select}, notifications=False)
        assert editor._component_entries["Widgets/Select"].app is ticker_select

    async def test_directory_components_load_lazily(self, tmp_path):
        _write_project(tmp_path, section="LazySection")
        editor = FlowDash(tmp_path, notifications=False)
        assert not editor._components_loaded
        assert "LazySection/selector" in editor.component_specs
        assert editor._components_loaded

    async def test_directory_components_are_importable(self, tmp_path):
        """A scanned entry must actually import, which needs the dir on sys.path."""
        _write_project(tmp_path, section="ImportableSection")
        editor = FlowDash(tmp_path, notifications=False)
        await editor.ensure_components_loaded_async()

        entry = editor._component_entries["ImportableSection/selector"]
        assert entry.app is not None
        assert editor.add_component("ImportableSection/selector")

    async def test_store_path_is_coerced(self, tmp_path):
        editor = FlowDash(notifications=False, store=tmp_path / "dash.db")
        assert editor.store is not None
        assert editor.new_dashboard("From Path").title == "From Path"

    async def test_dashboard_model_loaded_at_construction(self):
        model = AssetModel(asset_id="d1", user_id="alice", title="Preloaded")
        editor = FlowDash(COMPONENTS, notifications=False, dashboard=model)
        assert editor.dashboard is model

    async def test_dashboard_id_at_construction_needs_store(self):
        with pytest.raises(ValueError, match="without a store"):
            FlowDash(COMPONENTS, notifications=False, dashboard="d1")

    async def test_dashboard_id_resolved_through_store(self):
        store = MemoryAssetStore()
        saved = store.create_asset("alice", "Stored")
        editor = FlowDash(COMPONENTS, notifications=False, store=store, dashboard=saved.asset_id)
        assert editor.dashboard.title == "Stored"


@register(page=False, component=True, provides=[{"key": "values", "type": "List"}])
def option_source(config):
    return None


@register(page=False, component=True, provides=[{"key": "bound", "type": "Number"}])
def bound_source(config):
    return None


class TestBuiltinWidgets:
    def test_select_options_port_and_output(self):
        editor = FlowDash({"Test/options": option_source}, notifications=False)
        src = editor.add_component("Test/options")
        dst = editor.add_component("Widgets/Select", config={"default_options": ["A", "B"]})
        widget = editor._tile_objects[-1]

        assert widget.options == ["A", "B"]
        assert editor.graph.get_state(dst).selected == "A"
        widget.value = "B"
        assert editor.graph.get_state(dst).selected == "B"

        editor.graph.get_state(src).values = ["X", "Y"]
        assert editor.connect(src, "values", dst, "options") is True
        assert widget.options == ["X", "Y"]
        assert editor.graph.get_state(dst).options == ["X", "Y"]
        assert editor.graph.get_state(dst).selected == "X"

        editor.disconnect(src, "values", dst, "options")
        assert widget.options == ["A", "B"]
        assert editor.graph.get_state(dst).selected == "A"

    def test_multichoice_filters_selection_when_options_change(self):
        editor = FlowDash({"Test/options": option_source}, notifications=False)
        src = editor.add_component("Test/options")
        dst = editor.add_component("Widgets/MultiChoice")
        widget = editor._tile_objects[-1]
        widget.value = ["A", "B"]
        assert editor.graph.get_state(dst).selected == ["A", "B"]

        editor.graph.get_state(src).values = ["B", "C"]
        assert editor.connect(src, "values", dst, "options") is True
        assert widget.value == ["B"]
        assert editor.graph.get_state(dst).selected == ["B"]
        assert editor.connect(src, "values", dst, "options") == "Connection already exists."

    def test_select_accepts_numeric_options_and_wires_to_string_input(self):
        editor = FlowDash(
            {"Test/options": option_source, "Test/string": Shouter}, notifications=False
        )
        options = editor.add_component("Test/options")
        select = editor.add_component("Widgets/Select")
        shouter = editor.add_component("Test/string")
        editor.graph.get_state(options).values = [1, 2]

        assert editor.connect(options, "values", select, "options") is True
        widget = editor._tile_objects[1]
        assert widget.options == [1, 2]
        assert editor.graph.get_state(select).selected == 1
        # `selected` is untyped, so its current value decides the connection.
        assert "rejects the current value" in editor.connect(select, "selected", shouter, "ticker")

        editor.graph.get_state(options).values = ["X", "Y"]
        assert editor.graph.get_state(select).selected == "X"
        assert editor.connect(select, "selected", shouter, "ticker") is True
        assert editor.graph.get_state(shouter).ticker == "X"

    def test_multichoice_accepts_numeric_options(self):
        editor = FlowDash({"Test/options": option_source}, notifications=False)
        options = editor.add_component("Test/options")
        multi = editor.add_component("Widgets/MultiChoice")
        editor.graph.get_state(options).values = [1, 2]
        assert editor.connect(options, "values", multi, "options") is True
        editor._tile_objects[1].value = [2]
        assert editor.graph.get_state(multi).selected == [2]

    def test_slider_bounds_follow_config_and_ports(self):
        editor = FlowDash({"Test/bound": bound_source}, notifications=False)
        src_start = editor.add_component("Test/bound")
        src_end = editor.add_component("Test/bound")
        dst = editor.add_component(
            "Widgets/Slider", config={"default_start": 10, "default_end": 30, "step": 2}
        )
        widget = editor._tile_objects[-1]
        assert (widget.start, widget.end, widget.step, widget.value) == (10, 30, 2, 10)

        editor.graph.get_state(src_start).bound = 15
        editor.graph.get_state(src_end).bound = 25
        assert editor.connect(src_start, "bound", dst, "start") is True
        assert editor.connect(src_end, "bound", dst, "end") is True
        assert (widget.start, widget.end, widget.value) == (15, 25, 15)
        widget.value = 20
        assert editor.graph.get_state(dst).selected == 20

        editor.graph.get_state(src_start).bound = 26
        assert widget.disabled
        editor.graph.get_config_state(dst).param.update(label="Range", step=0.5)
        assert (widget.label, widget.step) == ("Range", 0.5)
        editor.graph.get_state(src_start).bound = 18
        assert not widget.disabled

        editor.disconnect(src_start, "bound", dst, "start")
        assert widget.start == 10

    @pytest.mark.parametrize("component_id", INPUT_WIDGETS)
    def test_widgets_have_a_minimum_width_for_the_canvas(self, component_id):
        editor = FlowDash({}, notifications=False)
        instance_id = editor.add_component(component_id)
        widget = editor._component_instances[instance_id]._widget
        # The minimum leaves room for the widget's side margins within the width.
        margins = widget.margin[1] * 2
        default = 300 if component_id == "Widgets/DateRange" else 240
        assert (widget.min_width, widget.sizing_mode) == (default - margins, "stretch_width")

        editor.graph.get_config_state(instance_id).min_widget_width = 320
        assert widget.min_width == 320 - margins

    @pytest.mark.parametrize(
        "component_id", [c for c in BUILTIN_COMPONENTS if c not in BUILTIN_TRANSFORMS]
    )
    def test_widget_config_renders_a_schema_form(self, component_id):
        editor = FlowDash({}, notifications=False)
        instance_id = editor.add_component(component_id)
        node = next(n for n in editor._flow.nodes if n["id"] == instance_id)
        schema = editor._flow.node_types[node["type"]]["schema"]
        if not schema:
            assert component_id == "Models/Any of"
            return
        form = pr.SchemaEditor(node["data"], schema)
        # A property the form cannot render makes it fall back to raw JSON.
        assert set(form._form._widgets) == set(schema["properties"])

    def test_select_and_multichoice_config_reaches_the_widget(self):
        editor = FlowDash({}, notifications=False)
        editor.add_component(
            "Widgets/Select",
            config={
                "description": "Pick one",
                "searchable": True,
                "variant": "filled",
                "size": "small",
            },
        )
        select = editor._tile_objects[-1]
        assert (select.description, select.searchable, select.variant, select.size) == (
            "Pick one",
            True,
            "filled",
            "small",
        )

        multi_id = editor.add_component(
            "Widgets/MultiChoice", config={"placeholder": "Any", "max_items": 2}
        )
        multi = editor._tile_objects[-1]
        assert (multi.placeholder, multi.max_items) == ("Any", 2)
        editor.graph.get_config_state(multi_id).max_items = 0
        assert multi.max_items is None

    def test_slider_default_value_and_format(self):
        editor = FlowDash({}, notifications=False)
        instance_id = editor.add_component(
            "Widgets/Slider", config={"default_value": 30, "format": "0.0", "show_value": False}
        )
        widget = editor._tile_objects[-1]
        assert (widget.value, widget.format, widget.show_value) == (30, "0.0", False)
        assert editor.graph.get_state(instance_id).selected == 30

        config = editor.graph.get_config_state(instance_id)
        config.param.update(default_value=200, format="")
        assert widget.value == 100
        assert widget.format == "0"

    def test_slider_number_type_follows_config_and_ports(self):
        editor = FlowDash({"Test/bound": bound_source}, notifications=False)
        src = editor.add_component("Test/bound")
        dst = editor.add_component("Widgets/Slider", config={"default_value": 10})
        widget = editor._tile_objects[-1]
        state = editor.graph.get_state(dst)
        assert (widget.format, widget.step) == ("0", 1)
        assert type(state.selected) is int

        editor.graph.get_state(src).bound = 0.5
        assert editor.connect(src, "bound", dst, "start") is True
        assert widget.format == pn.ui.FloatSlider.param.format.default
        assert type(state.selected) is float

        editor.graph.get_config_state(dst).number_type = "integer"
        assert (widget.start, widget.step, widget.format) == (1, 1, "0")
        assert state.selected == 10
        assert type(state.selected) is int

    def test_slider_explicit_float_keeps_whole_number_bounds_float(self):
        editor = FlowDash({}, notifications=False)
        dst = editor.add_component("Widgets/Slider", config={"number_type": "float"})
        assert type(editor.graph.get_state(dst).selected) is float
        assert editor._tile_objects[-1].format == pn.ui.FloatSlider.param.format.default

    def test_builtin_config_roundtrips(self):
        editor = FlowDash({}, notifications=False)
        editor.add_component(
            "Widgets/Select", config={"label": "Region", "default_options": ["US", "EU"]}
        )
        restored = FlowDash({}, notifications=False)
        restored.load_model(editor.to_model(title="Widgets"))

        assert restored._tile_items[0]["component_id"] == "Widgets/Select"
        assert restored._tile_objects[0].label == "Region"
        assert restored._tile_objects[0].options == ["US", "EU"]


class TestAddRemove:
    async def test_add_component_returns_instance_id(self, editor):
        instance_id = editor.add_component(SELECTOR)
        assert instance_id in editor.graph.node_ids
        assert [n["id"] for n in editor._flow.nodes] == [instance_id]
        assert editor.dirty

    async def test_add_component_unknown_id_raises(self, editor):
        with pytest.raises(KeyError, match="Unknown component"):
            editor.add_component("No/Such")

    async def test_add_component_position(self, editor):
        instance_id = editor.add_component(SELECTOR, position=(120, 340))
        node = next(n for n in editor._flow.nodes if n["id"] == instance_id)
        assert node["position"] == {"x": 120, "y": 340}

    async def test_add_component_position_tuple_and_dict_agree(self, editor):
        a = editor.add_component(SELECTOR, position=(10, 20))
        b = editor.add_component(SELECTOR, position={"x": 10, "y": 20})
        nodes = {n["id"]: n["position"] for n in editor._flow.nodes}
        assert nodes[a] == nodes[b]

    async def test_default_positions_do_not_overlap(self, editor):
        ids = [editor.add_component(SELECTOR) for _ in range(4)]
        positions = {n["id"]: tuple(n["position"].values()) for n in editor._flow.nodes}
        assert len({positions[i] for i in ids}) == 4

    async def test_default_position_follows_viewport(self, editor):
        editor._flow.viewport = {"x": -1000, "y": -500, "zoom": 2}
        instance_id = editor.add_component(SELECTOR)
        node = next(n for n in editor._flow.nodes if n["id"] == instance_id)
        assert node["position"] == {"x": 520, "y": 270}

    async def test_default_position_cascades_within_viewport(self, editor):
        editor._flow.viewport = {"x": 0, "y": 0, "zoom": 1}
        ids = [editor.add_component(SELECTOR) for _ in range(3)]
        positions = {n["id"]: n["position"] for n in editor._flow.nodes}
        assert [positions[i] for i in ids] == [
            {"x": 40, "y": 40},
            {"x": 80, "y": 80},
            {"x": 120, "y": 120},
        ]

    async def test_singleton_can_only_be_added_once(self):
        editor = FlowDash({SINGLETON: page_header}, notifications=False)
        editor.add_component(SINGLETON)
        with pytest.raises(ValueError, match="only be placed once"):
            editor.add_component(SINGLETON)

    async def test_remove_component_drops_node_and_tile(self, editor):
        instance_id = editor.add_component(SELECTOR)
        editor.remove_component(instance_id)
        assert editor._flow.nodes == []
        assert editor._tile_items == []
        assert list(editor.graph.node_ids) == []

    async def test_remove_component_drops_its_edges(self, editor):
        src = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        editor.connect(src, "ticker", dst, "ticker")

        editor.remove_component(src)

        assert editor._flow.edges == []
        assert editor._edge_id_map == {}
        assert list(editor.graph.edges) == []

    async def test_clear_removes_everything(self, editor):
        editor.add_component(SELECTOR)
        editor.add_component(CHART)
        editor.clear()
        assert editor._flow.nodes == []
        assert editor._tile_items == []
        assert list(editor.graph.node_ids) == []


def _overflow_labels(editor):
    return [item["label"] for item in editor._dashboard_bar.overflow.items if item]


def _click_overflow(editor, label):
    items = editor._dashboard_bar.overflow.items
    index = next(i for i, item in enumerate(items) if item and item["label"] == label)
    editor._dashboard_bar.overflow._handle_msg({"type": "click", "item": index})


class TestCanvasMove:
    def _report(self, editor, nodes):
        editor._flow._process_msg({"type": "selection_changed", "nodes": nodes, "edges": []})

    async def test_an_empty_selection_right_after_a_tab_switch_clears_it(self, editor):
        editor.editable = True
        node = editor.add_component(SHOUTER)
        self._report(editor, [node])
        editor.param.update(mode="dashboard", split=True)

        self._report(editor, [])
        assert editor._flow.selection["nodes"] == []


class TestToolbar:
    async def test_clear_offered_only_with_components(self, editor):
        assert "Clear canvas" not in _overflow_labels(editor)
        instance_id = editor.add_component(SELECTOR)
        assert _overflow_labels(editor)[-1] == "Clear canvas"
        editor.remove_component(instance_id)
        assert "Clear canvas" not in _overflow_labels(editor)

    async def test_clear_button_asks_for_confirmation(self, editor):
        editor.add_component(SELECTOR)
        _click_overflow(editor, "Clear canvas")
        assert editor._clear_dialog.open
        assert len(editor._tile_items) == 1

    async def test_clear_confirmation_clears_canvas(self, editor):
        editor.add_component(SELECTOR)
        _click_overflow(editor, "Clear canvas")
        confirm = editor._clear_dialog.actions[-1]
        confirm.clicks += 1
        assert not editor._clear_dialog.open
        assert editor._tile_items == []

    async def test_clear_cancel_keeps_canvas(self, editor):
        editor.add_component(SELECTOR)
        _click_overflow(editor, "Clear canvas")
        cancel = editor._clear_dialog.actions[-2]
        cancel.clicks += 1
        assert not editor._clear_dialog.open
        assert len(editor._tile_items) == 1

    async def test_save_button_enabled_only_with_unsaved_changes(self, store_editor):
        assert store_editor._save_button.disabled
        store_editor.add_component(SELECTOR)
        assert not store_editor._save_button.disabled
        store_editor.save(title="Demo")
        assert store_editor._save_button.disabled

    async def test_save_button_disabled_when_read_only(self, editor):
        editor.read_only = True
        assert editor._save_button.disabled


class TestConnect:
    async def test_connect_adds_edge_to_graph_and_canvas(self, editor):
        src = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)

        assert editor.connect(src, "ticker", dst, "ticker") is True

        assert len(editor._flow.edges) == 1
        assert len(list(editor.graph.edges)) == 1

    async def test_connect_survives_reactflow_event_echo(self, editor):
        """Regression: ``ReactFlow.add_edge`` emits the event the app handles.

        Without the mute guard the editor's own ``edge_added`` handler re-enters,
        sees the input as already connected, and removes the edge it just made.
        """
        src = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        editor.connect(src, "ticker", dst, "ticker")
        assert len(editor._flow.edges) == 1

    async def test_connect_rejects_occupied_input(self, editor):
        a = editor.add_component(SELECTOR)
        b = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        editor.connect(a, "ticker", dst, "ticker")

        result = editor.connect(b, "ticker", dst, "ticker")

        assert isinstance(result, str)
        assert len(editor._flow.edges) == 1

    async def test_connect_rejects_unknown_port(self, editor):
        src = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        assert editor.connect(src, "nope", dst, "ticker") is not True

    async def test_connection_policy_and_handle_capacity(self, editor):
        """Browser policies omit types so scalar outputs may feed List inputs."""
        assert editor._flow.connection_validation == {
            "direction": True,
            "cycles": True,
            "duplicates": True,
            "capacity": True,
        }
        assert editor._flow.has_connection_validators
        chart_type = editor._flow.node_types[CHART.replace("/", "__")]
        assert chart_type["inputs"][0]["maxConnections"] == 1

        list_editor = FlowDash(
            {SELECTOR: ticker_select, "Demo/list": ticker_list}, notifications=False
        )
        list_type = list_editor._flow.node_types["Demo__list"]
        assert "maxConnections" not in list_type["inputs"][0]
        src = list_editor.add_component(SELECTOR)
        dst = list_editor.add_component("Demo/list")
        assert list_editor.graph.validate_connection(src, "ticker", dst, "tickers") is None

    async def test_drag_validation_reports_graph_reasons(self, editor, monkeypatch):
        """ReactFlow drag requests receive graph reasons for each candidate handle."""
        src = editor.add_component(SHOUTER)
        dst = editor.add_component(SHOUTER)
        messages = []
        monkeypatch.setattr(editor._flow, "_send_msg", messages.append)

        editor._flow._handle_msg(
            {
                "type": "connection_validation_requested",
                "request_id": 1,
                "node_id": src,
                "handle_id": "shouted",
                "handle_type": "source",
            }
        )
        results = messages[-1]["results"]
        assert messages[-1]["request_id"] == 1
        assert next(r for r in results if r["node_id"] == dst)["reason"] is None
        assert "cycle" in next(r for r in results if r["node_id"] == src)["reason"]

        assert editor.connect(src, "shouted", dst, "ticker") is True
        editor._flow._handle_msg(
            {
                "type": "connection_validation_requested",
                "request_id": 2,
                "node_id": src,
                "handle_id": "shouted",
                "handle_type": "source",
            }
        )
        assert (
            "already exists"
            in next(r for r in messages[-1]["results"] if r["node_id"] == dst)["reason"]
        )
        assert len(editor.graph.edges) == 1

    @pytest.mark.parametrize(
        ("components", "component", "handle"),
        [
            ({"Test/picker": Picker}, "Test/picker", "picked"),
            ({}, "Widgets/Select", "selected"),
        ],
        ids=["viewer", "select-widget"],
    )
    async def test_untyped_output_with_rejected_value_is_refused(
        self, monkeypatch, components, component, handle
    ):
        """An untyped output cannot be wired into an Integer input while it holds a string."""
        editor = FlowDash({**components, "Test/years": YearRange}, notifications=False)
        picker = editor.add_component(component)
        years = editor.add_component("Test/years")
        messages = []
        monkeypatch.setattr(editor._flow, "_send_msg", messages.append)

        editor._flow._handle_msg(
            {
                "type": "connection_validation_requested",
                "request_id": 1,
                "node_id": picker,
                "handle_id": handle,
                "handle_type": "source",
            }
        )
        reason = next(
            r["reason"]
            for r in messages[-1]["results"]
            if r["node_id"] == years and r["handle_id"] == "start_year"
        )
        assert "must be an integer" in reason

        editor._flow.add_edge(
            {
                "id": "bad",
                "source": picker,
                "target": years,
                "sourceHandle": handle,
                "targetHandle": "start_year",
            }
        )
        assert editor._flow.edges == []
        assert editor.graph.edges == []
        assert editor.graph.get_state(years).start_year == 2000

    async def test_untyped_output_connects_once_its_value_fits(self):
        editor = FlowDash({"Test/picker": Picker, "Test/years": YearRange}, notifications=False)
        picker = editor.add_component("Test/picker")
        years = editor.add_component("Test/years")

        editor.graph.get_state(picker).picked = 2010
        assert editor.connect(picker, "picked", years, "start_year") is True
        assert editor.graph.get_state(years).start_year == 2010

    async def test_stale_edge_event_is_rolled_back(self, editor):
        """Server validation rejects a stale client edge even after drag validation."""
        src = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        assert editor.connect(src, "ticker", dst, "ticker") is True
        editor.dirty = False
        original_edge = editor._flow.edges[0].copy()

        editor._flow.add_edge(
            {
                "id": "stale",
                "source": src,
                "target": dst,
                "sourceHandle": "ticker",
                "targetHandle": "ticker",
            }
        )

        assert editor._flow.edges == [original_edge]
        assert len(editor.graph.edges) == 1
        assert editor._edge_id_map == {original_edge["id"]: (src, "ticker", dst, "ticker")}
        assert not editor.dirty

    async def test_edge_without_handle_is_rolled_back(self, editor):
        """A client edge without declared handles cannot remain only on the canvas."""
        src = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        editor.dirty = False

        editor._flow.add_edge({"id": "missing-port", "source": src, "target": dst})

        assert editor._flow.edges == []
        assert editor.graph.edges == []
        assert not editor.dirty

    async def test_disconnect_removes_edge(self, editor):
        src = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        editor.connect(src, "ticker", dst, "ticker")

        editor.disconnect(src, "ticker", dst, "ticker")

        assert editor._flow.edges == []
        assert editor._edge_id_map == {}
        assert list(editor.graph.edges) == []

    async def test_disconnect_frees_the_input(self, editor):
        a = editor.add_component(SELECTOR)
        b = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        editor.connect(a, "ticker", dst, "ticker")
        editor.disconnect(a, "ticker", dst, "ticker")

        assert editor.connect(b, "ticker", dst, "ticker") is True


class TestValuePopup:
    """Handle and edge previews look up live values."""

    async def test_click_is_default_and_popup_has_no_inner_paper(self, editor):
        assert editor.popup_trigger == editor._flow.popup_trigger == "click"
        popup = editor._build_value_popup("Value", None, "sample")
        assert isinstance(popup, pn.Column)
        assert popup[0].object == "**Value**"

    async def test_hover_unhover_only_closes_matching_inspection(self, editor):
        src = editor.add_component(SELECTOR)
        editor.graph.get_state(src).ticker = "aapl"
        editor._on_handle_hovered(
            {
                "node_id": src,
                "handle_id": "ticker",
                "direction": "output",
                "position": {"x": 1, "y": 2},
            },
            editor._flow,
        )
        editor._inspection_key = ("handle", f"{src}:ticker")
        editor._on_inspection_unhovered({"node_id": "other", "handle_id": "ticker"}, editor._flow)
        assert editor._flow._value_popup is not None

    async def test_handle_click_on_output_shows_current_value(self, editor):
        src = editor.add_component(SELECTOR)
        editor.graph.get_state(src).ticker = "aapl"

        editor._on_handle_clicked(
            {
                "node_id": src,
                "handle_id": "ticker",
                "direction": "output",
                "position": {"x": 1, "y": 2},
            },
            editor._flow,
        )

        assert editor._flow._value_popup is not None
        assert editor._flow._value_popup_position == {"x": 1, "y": 2}

    async def test_custom_value_repr_is_used(self, editor):
        editor.value_repr = lambda value: f"custom: {value}"
        src = editor.add_component(SELECTOR)
        editor.graph.get_state(src).ticker = "aapl"

        preview = editor._value_preview("aapl")

        assert preview.object == "custom: aapl"

    async def test_handle_click_on_input_with_no_value_shows_placeholder(self, editor):
        dst = editor.add_component(CHART)

        editor._on_handle_clicked(
            {
                "node_id": dst,
                "handle_id": "ticker",
                "direction": "input",
                "position": {"x": 1, "y": 2},
            },
            editor._flow,
        )

        assert editor._flow._value_popup is not None

    async def test_handle_click_ignored_without_position(self, editor):
        src = editor.add_component(SELECTOR)

        editor._on_handle_clicked(
            {"node_id": src, "handle_id": "ticker", "direction": "output"}, editor._flow
        )

        assert editor._flow._value_popup is None

    async def test_edge_click_shows_source_value(self, editor):
        src = editor.add_component(SELECTOR)
        dst = editor.add_component(CHART)
        editor.connect(src, "ticker", dst, "ticker")
        editor.graph.get_state(src).ticker = "msft"
        edge_id = editor._flow.edges[0]["id"]
        # With the inspector open, a click selects the edge for it instead.
        editor._inspector.collapsed = True

        editor._on_edge_clicked({"edge_id": edge_id, "position": {"x": 3, "y": 4}}, editor._flow)

        assert editor._flow._value_popup is not None
        assert editor._flow._value_popup_position == {"x": 3, "y": 4}

    async def test_edge_click_unknown_edge_is_ignored(self, editor):
        editor._on_edge_clicked({"edge_id": "nope", "position": {"x": 1, "y": 1}}, editor._flow)

        assert editor._flow._value_popup is None

    async def test_port_spec_reports_declared_type(self, editor):
        src = editor.add_component(SELECTOR)

        port = editor._port_spec(src, "ticker", output=True)

        assert port is not None
        assert port.type == "str"


class TestDataflowPropagation:
    async def test_value_flows_along_edge(self, editor):
        src = editor.add_component(SHOUTER)
        dst = editor.add_component(SHOUTER)
        assert editor.connect(src, "shouted", dst, "ticker") is True

        editor.graph.get_state(src).ticker = "aapl"

        assert editor.graph.get_state(dst).ticker == "AAPL"

    async def test_disconnect_resets_the_target_and_stops_propagation(self, editor):
        src = editor.add_component(SHOUTER)
        dst = editor.add_component(SHOUTER)
        editor.connect(src, "shouted", dst, "ticker")
        editor.graph.get_state(src).ticker = "aapl"

        editor.disconnect(src, "shouted", dst, "ticker")

        # Disconnecting restores the input port's declared default...
        assert editor.graph.get_state(dst).ticker == ""
        # ...and further source changes no longer reach it.
        editor.graph.get_state(src).ticker = "msft"
        assert editor.graph.get_state(dst).ticker == ""


class FailingDispose(Disposable):
    def dispose(self):
        super().dispose()
        raise RuntimeError("teardown broke")


class AsyncDispose(Disposable):
    async def dispose(self):
        await asyncio.sleep(0)
        super().dispose()


class BrokenView(Disposable):
    disposed: ClassVar[list] = []

    def dispose(self):
        super().dispose()
        self.disposed.append(self)

    def __panel__(self):
        raise RuntimeError("cannot render")


@pytest.fixture
def disposal_editor():
    return FlowDash(
        {
            **COMPONENTS,
            DISPOSABLE: Disposable,
            "Demo/failing": FailingDispose,
            "Demo/async": AsyncDispose,
            "Demo/broken": BrokenView,
        },
        notifications=False,
    )


class _Blob:
    """A value param cannot compare, so re-setting it always notifies."""


class _Emitter(Viewer):
    blob = param.Parameter(default=_Blob())

    @param.output(param.Parameter)
    def out(self):
        return self.blob

    def __panel__(self):
        return "emitter"


class _Receiver(Viewer):
    blob = param.Parameter(default=None)

    received = param.Integer(default=0)

    @param.depends("blob", watch=True)
    def _count(self):
        self.received += 1

    def __panel__(self):
        return "receiver"


class TestComponentDisposal:
    async def test_remove_component_disposes_once(self, disposal_editor):
        instance_id, instance = _place_disposable(disposal_editor)

        disposal_editor.remove_component(instance_id)

        assert instance.disposals == 1
        assert disposal_editor._component_instances == {}

    async def test_deleting_node_on_canvas_disposes_it(self, disposal_editor):
        instance_id, instance = _place_disposable(disposal_editor)

        disposal_editor._flow._handle_msg({"type": "node_deleted", "node_id": instance_id})

        assert instance.disposals == 1
        assert disposal_editor._tile_items == []

    async def test_hook_runs_after_the_node_left_the_graph(self, disposal_editor):
        src, source = _place_disposable(disposal_editor)
        dst = disposal_editor.add_component(SHOUTER)
        disposal_editor.connect(src, "shouted", dst, "ticker")
        source.ticker = "aapl"

        disposal_editor.remove_component(src)

        assert source.ticker == "disposed"
        assert disposal_editor.graph.get_state(dst).ticker == "AAPL"

    async def test_removed_component_stops_receiving_inputs(self, disposal_editor):
        src = disposal_editor.add_component(SHOUTER)
        dst, target = _place_disposable(disposal_editor)
        disposal_editor.connect(src, "shouted", dst, "ticker")
        disposal_editor.graph.get_state(src).ticker = "aapl"

        disposal_editor.remove_component(dst)
        disposal_editor.graph.get_state(src).ticker = "msft"

        assert target.ticker == "disposed"

    async def test_clear_disposes_every_component(self, disposal_editor):
        placed = [_place_disposable(disposal_editor)[1] for _ in range(3)]
        disposal_editor.add_component(SELECTOR)

        disposal_editor.clear()

        assert [p.disposals for p in placed] == [1, 1, 1]

    async def test_new_dashboard_disposes_previous_components(self, disposal_editor):
        _, instance = _place_disposable(disposal_editor)

        disposal_editor.new_dashboard("Fresh")

        assert instance.disposals == 1

    async def test_loading_a_dashboard_disposes_previous_components(self, disposal_editor):
        _, instance = _place_disposable(disposal_editor)
        model = disposal_editor.to_model()

        disposal_editor.load_model(model)

        assert instance.disposals == 1
        reloaded = next(iter(disposal_editor._component_instances.values()))
        assert reloaded is not instance
        assert reloaded.disposals == 0

    async def test_import_disposes_previous_components(self, disposal_editor):
        _, instance = _place_disposable(disposal_editor)
        data, _src, _dst = _wired_export()

        disposal_editor.import_dashboard(data)

        assert instance.disposals == 1

    async def test_config_change_does_not_dispose(self):
        editor = FlowDash({}, notifications=False)
        instance_id = editor.add_component("Widgets/Slider")
        calls = []
        editor._component_instances[instance_id].dispose = lambda: calls.append(instance_id)

        editor._apply_config_patch(instance_id, {"label": "Range"})
        assert calls == []

        editor.remove_component(instance_id)
        assert calls == [instance_id]

    async def test_disposed_once_across_removal_paths(self, disposal_editor):
        _, instance = _place_disposable(disposal_editor)

        disposal_editor.clear()
        disposal_editor.clear()
        disposal_editor.dispose()

        assert instance.disposals == 1

    async def test_failing_hook_is_logged_and_removal_completes(self, disposal_editor, caplog):
        instance_id, instance = _place_disposable(disposal_editor, "Demo/failing")
        _, other = _place_disposable(disposal_editor)

        disposal_editor.remove_component(instance_id)

        assert instance.disposals == 1
        assert f"dispose() of component '{instance_id}' failed" in caplog.text
        assert "teardown broke" in caplog.text
        assert instance_id not in [i["instance_id"] for i in disposal_editor._tile_items]
        assert instance_id not in disposal_editor.graph.node_ids
        assert other.disposals == 0

    async def test_failing_hook_does_not_stop_clear(self, disposal_editor):
        _, failing = _place_disposable(disposal_editor, "Demo/failing")
        _, other = _place_disposable(disposal_editor)

        disposal_editor.clear()

        assert (failing.disposals, other.disposals) == (1, 1)
        assert disposal_editor._tile_items == []

    async def test_async_hook_is_awaited(self, disposal_editor):
        instance_id, instance = _place_disposable(disposal_editor, "Demo/async")

        disposal_editor.remove_component(instance_id)

        await async_wait_until(lambda: instance.disposals == 1)

    async def test_components_without_hook_are_removed(self, disposal_editor):
        ids = [disposal_editor.add_component(c) for c in (SELECTOR, SHOUTER)]

        for instance_id in ids:
            disposal_editor.remove_component(instance_id)

        assert disposal_editor._tile_items == []
        assert disposal_editor._component_instances == {}

    async def test_failed_placement_disposes_the_half_built_component(
        self, disposal_editor, monkeypatch
    ):
        monkeypatch.setattr(BrokenView, "disposed", [])

        with pytest.raises(RuntimeError, match="cannot render"):
            disposal_editor.add_component("Demo/broken")

        (instance,) = BrokenView.disposed
        assert instance.disposals == 1
        assert disposal_editor._component_instances == {}

    async def test_hook_runs_after_the_view_left_the_canvas(self, disposal_editor):
        instance_id, instance = _place_disposable(disposal_editor)
        seen = []
        instance.dispose = lambda: seen.append(_placed_ids(disposal_editor))

        disposal_editor.remove_component(instance_id)

        assert seen == [([], [])]

    async def test_reset_disposes_after_the_canvas_is_cleared(self, disposal_editor):
        placed = [_place_disposable(disposal_editor) for _ in range(2)]
        seen = []
        for _, instance in placed:
            instance.dispose = lambda: seen.append(_placed_ids(disposal_editor))

        disposal_editor.clear()

        assert seen == [([], [])] * 2

    async def test_dispose_tears_down_the_editor(self, disposal_editor):
        src, source = _place_disposable(disposal_editor)
        dst = disposal_editor.add_component(SHOUTER)
        disposal_editor.connect(src, "shouted", dst, "ticker")

        disposal_editor.dispose()

        assert source.disposals == 1
        assert list(disposal_editor.graph.node_ids) == []
        assert _placed_ids(disposal_editor) == ([], [])
        assert disposal_editor._tile_objects == []
        assert disposal_editor._flow.edges == []
        assert disposal_editor._component_instances == {}

        _, again = _place_disposable(disposal_editor)
        assert [n["id"] for n in disposal_editor._flow.nodes] == list(
            disposal_editor._component_instances
        )
        assert again.disposals == 0

    async def test_replacing_an_instance_id_disposes_the_previous_component(self, disposal_editor):
        instance_id, previous = _place_disposable(disposal_editor)

        disposal_editor._place(DISPOSABLE, instance_id, {})

        assert previous.disposals == 1
        assert disposal_editor._component_instances[instance_id] is not previous

    async def test_session_end_disposes_components(self):
        doc, session_context = _session_doc()
        with set_curdoc(doc):
            editor = FlowDash({DISPOSABLE: Disposable}, notifications=False)
            _, instance = _place_disposable(editor)

        for callback in doc.session_destroyed_callbacks:
            callback(session_context)

        assert instance.disposals == 1
        assert list(editor.graph.node_ids) == []

    @pytest.mark.parametrize("action", ["session_end", "clear", "new_dashboard", "dispose"])
    async def test_teardown_does_not_push_values_downstream(self, caplog, action):
        doc, session_context = _session_doc()
        with set_curdoc(doc):
            editor = FlowDash(
                {"Demo/emitter": _Emitter, "Demo/receiver": _Receiver}, notifications=False
            )
            src = editor.add_component("Demo/emitter")
            dst = editor.add_component("Demo/receiver")
            editor.connect(src, "out", dst, "blob")
        receiver = editor._component_instances[dst]
        received = receiver.received
        assert isinstance(receiver.blob, _Blob)

        if action == "session_end":
            for callback in doc.session_destroyed_callbacks:
                callback(session_context)
        elif action == "clear":
            editor.clear()
        elif action == "new_dashboard":
            editor.new_dashboard("Fresh")
        else:
            editor.dispose()

        assert receiver.received == received
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    async def test_session_callback_does_not_keep_the_editor_alive(self):
        doc, session_context = _session_doc()
        with set_curdoc(doc):
            editor = FlowDash({DISPOSABLE: Disposable}, notifications=False)
            _, instance = _place_disposable(editor)
        ref = weakref.ref(editor)

        del editor
        gc.collect()

        assert ref() is None
        for callback in doc.session_destroyed_callbacks:
            callback(session_context)
        assert instance.disposals == 0

    async def test_editor_outside_a_session_registers_no_session_callback(self):
        editor = FlowDash({DISPOSABLE: Disposable}, notifications=False)

        assert not any(_disposes(cb, editor) for cb in pn.state._on_session_destroyed)


def _placed_ids(editor):
    return (
        [item["instance_id"] for item in editor._tile_items],
        [node["id"] for node in editor._flow.nodes],
    )


def _disposes(callback, editor):
    args = getattr(callback, "args", ())
    return bool(args) and isinstance(args[0], weakref.ref) and args[0]() is editor


class TestModelRoundTrip:
    async def test_to_model_captures_items_and_edges(self, editor):
        src = editor.add_component(SELECTOR, position=(10, 20))
        dst = editor.add_component(CHART, position=(300, 20))
        editor.connect(src, "ticker", dst, "ticker")

        model = editor.to_model(title="Round Trip")

        assert model.title == "Round Trip"
        assert [i.instance_id for i in model.items] == [src, dst]
        assert (model.items[0].x, model.items[0].y) == (10, 20)
        assert len(model.edges) == 1
        assert model.edges[0].source == src

    async def test_to_model_is_detached(self, editor):
        editor.add_component(SELECTOR)
        model = editor.to_model()
        editor.clear()
        assert len(model.items) == 1

    async def test_load_model_rebuilds_canvas(self, editor):
        src = editor.add_component(SELECTOR, position=(10, 20))
        dst = editor.add_component(CHART)
        editor.connect(src, "ticker", dst, "ticker")
        model = editor.to_model(title="Saved")

        fresh = FlowDash(COMPONENTS, notifications=False)
        fresh.load_model(model)

        assert sorted(fresh.graph.node_ids) == sorted([src, dst])
        assert len(fresh._flow.edges) == 1
        assert not fresh.dirty

    async def test_load_model_assigns_canvas_once(self, editor):
        ids = [editor.add_component(SHOUTER, position=(i * 10, 0)) for i in range(5)]
        for src, dst in itertools.pairwise(ids):
            editor.connect(src, "shouted", dst, "ticker")
        model = editor.to_model()

        fresh = FlowDash(COMPONENTS, notifications=False)
        assignments = []
        fresh._flow.param.watch(
            lambda *events: assignments.extend(e.name for e in events), ["nodes", "edges"]
        )
        fresh.load_model(model)

        # One reset and one fill per list, instead of one assignment per item.
        assert assignments.count("nodes") <= 2
        assert assignments.count("edges") <= 2
        assert [n["id"] for n in fresh._flow.nodes] == ids
        assert all(n["view"] is not None and n["deletable"] for n in fresh._flow.nodes)
        assert len(fresh._flow.edges) == 4

        state = fresh.graph.get_state(ids[0])
        state.ticker = "abc"
        assert fresh.graph.get_state(ids[-1]).ticker == "ABC"

    async def test_load_model_shows_node_with_invalid_data_as_failed(self, editor):
        # panel-reactflow only validates node data when jsonschema is installed.
        pytest.importorskip("jsonschema")
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Bad data",
            items=[AssetItem(instance_id="n1", component_id=SELECTOR)],
        )
        editor._flow.node_types = {
            "Demo__selector": {
                "type": "Demo__selector",
                "schema": {"type": "object", "required": ["x"]},
            }
        }
        editor.load_model(model)
        # Like any item that fails to load, it stays on the canvas as a placeholder.
        assert [(n["id"], n["type"]) for n in editor._flow.nodes] == [
            ("n1", PLACEHOLDER_NODE_TYPE)
        ]
        assert editor._placeholders()["n1"].reason == "failed"
        assert "n1" not in editor.graph.node_ids
        assert "n1" not in editor._component_instances

    @pytest.mark.parametrize("count", [2, 12])
    async def test_load_model_syncs_the_toolbar_and_bar_a_fixed_number_of_times(
        self, editor, monkeypatch, count
    ):
        bar = editor._dashboard_bar
        synced = []
        sync = type(bar).sync
        monkeypatch.setattr(
            type(bar),
            "sync",
            lambda self: synced.append(not getattr(self, "_hold_depth", 0)) or sync(self),
        )
        toolbar = []
        toolbar_sync = FlowDash._sync_toolbar_state
        monkeypatch.setattr(
            FlowDash, "_sync_toolbar_state", lambda self: toolbar.append(1) or toolbar_sync(self)
        )
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Many",
            items=[AssetItem(instance_id=f"n{i}", component_id=SELECTOR) for i in range(count)],
        )
        editor.load_model(model)
        assert len(editor._tile_items) == count
        assert len(toolbar) <= 5
        assert synced.count(True) <= 2

    async def test_node_data_is_validated_once_with_a_validator_per_node_type(
        self, editor, monkeypatch
    ):
        pytest.importorskip("jsonschema")
        import panel_flowdash.editor as editor_module

        built = Mock(wraps=editor_module._validator_for)
        monkeypatch.setattr(editor_module, "_validator_for", built)
        editor._flow.node_types = {
            "Demo__selector": {"type": "Demo__selector", "schema": {"type": "object"}}
        }
        checked = Mock(wraps=editor._check_node_data)
        monkeypatch.setattr(editor, "_check_node_data", checked)
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Many",
            items=[AssetItem(instance_id=f"n{i}", component_id=SELECTOR) for i in range(4)],
        )
        editor.load_model(model)
        assert not editor._flow.validate_on_add
        assert checked.call_count == 4
        assert built.call_count == 1

    async def test_load_model_warns_once_without_node_validator(self, editor, monkeypatch, caplog):
        import panel_flowdash.editor as editor_module

        monkeypatch.setattr(editor_module, "_validator_for", None)
        editor_module._warn_validation_unavailable.cache_clear()
        editor._flow.node_types = {
            "Demo__selector": {"type": "Demo__selector", "schema": {"type": "object"}}
        }
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Unvalidated",
            items=[
                AssetItem(instance_id="n1", component_id=SELECTOR),
                AssetItem(instance_id="n2", component_id=SELECTOR),
            ],
        )
        with caplog.at_level("WARNING", logger="panel_flowdash"):
            editor.load_model(model)
            editor.load_model(model)
        editor_module._warn_validation_unavailable.cache_clear()
        warnings = [r for r in caplog.records if "not validated" in r.getMessage()]
        assert len(warnings) == 1
        assert [n["id"] for n in editor._flow.nodes] == ["n1", "n2"]

    async def test_load_model_skips_unknown_components(self, editor):
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Partly Unknown",
            items=[
                AssetItem(instance_id="n1", component_id=SELECTOR),
                AssetItem(instance_id="n2", component_id="Gone/missing"),
            ],
        )
        editor.load_model(model)
        assert list(editor.graph.node_ids) == ["n1"]

    async def test_load_model_preserves_tile_layout(self, editor):
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Laid Out",
            items=[AssetItem(instance_id="n1", component_id=SELECTOR)],
            tile_layout=[{"i": "n1", "x": 2, "y": 0, "w": 4, "h": 3}],
        )
        editor.load_model(model)
        assert editor.layout == [{"i": "n1", "x": 2, "y": 0, "w": 4, "h": 3, "instance_id": "n1"}]

    async def test_saving_from_wiring_mode_keeps_unrendered_layout(self, editor):
        """A layout loaded but never rendered must survive a save from wiring mode."""
        layout = [{"i": "n1", "x": 2, "y": 0, "w": 4, "h": 3}]
        editor.load_model(
            AssetModel(
                asset_id="d1",
                user_id="alice",
                title="Laid Out",
                items=[AssetItem(instance_id="n1", component_id=SELECTOR)],
                tile_layout=layout,
            )
        )
        assert editor.mode == "wiring"
        assert editor.to_model().tile_layout == [{**layout[0], "instance_id": "n1"}]

    async def test_reference_width_survives_wiring_and_dashboard_modes(self, editor):
        editor.load_model(
            AssetModel(
                asset_id="d1",
                user_id="alice",
                title="Laid Out",
                items=[AssetItem(instance_id="n1", component_id=SELECTOR)],
                reference_width=1400,
            )
        )
        assert editor.to_model().reference_width == 1400

        editor.mode = "dashboard"
        assert editor._tile_grid.reference_width == 1400

        editor._tile_grid.reference_width = 1100
        editor.mode = "wiring"
        assert editor.to_model().reference_width == 1100

        editor.mode = "dashboard"
        assert editor._tile_grid.reference_width == 1100

    async def test_loading_dashboard_without_reference_width_clears_it(self, editor):
        items = [AssetItem(instance_id="n1", component_id=SELECTOR)]
        editor.load_model(
            AssetModel(
                asset_id="d1", user_id="alice", title="A", items=items, reference_width=1400
            )
        )
        editor.mode = "dashboard"
        editor.load_model(AssetModel(asset_id="d2", user_id="alice", title="B", items=items))
        editor.mode = "dashboard"
        assert editor._tile_grid.reference_width is None
        assert editor.to_model().reference_width is None

    async def test_loading_dashboard_clears_previous_custom_layouts(self, editor):
        """Stale overrides would stop the next dashboard's layouts from being generated."""
        items = [AssetItem(instance_id="n1", component_id=SELECTOR)]
        xs = [{"index": 0, "width": 100, "height": 80, "visible": True}]
        editor.load_model(
            AssetModel(
                asset_id="d1",
                user_id="alice",
                title="A",
                items=items,
                breakpoints=[600],
                responsive_layouts={"xs": xs},
            )
        )
        editor.mode = "dashboard"
        assert editor._tile_grid.responsive_layouts == {"xs": xs}
        assert editor._tile_grid.breakpoints == [600]

        editor.load_model(AssetModel(asset_id="d2", user_id="alice", title="B", items=items))
        editor.mode = "dashboard"
        assert editor._tile_grid.responsive_layouts == {}
        assert editor._tile_grid.breakpoints == [768, 1200]


def _spec(index, width, visible=True):
    return {"index": index, "width": width, "height": 200, "visible": visible}


def _layout_model(items, tile_layout, **kwargs):
    return AssetModel(
        asset_id="d1",
        user_id="alice",
        title="Laid Out",
        items=[AssetItem(instance_id=i, component_id=c) for i, c in items],
        tile_layout=tile_layout,
        **kwargs,
    )


class TestTileLayoutKeys:
    """The tile layout follows the tiles by instance id rather than by position."""

    def _three_tiles(self, editor):
        ids = [editor.add_component(SHOUTER) for _ in range(3)]
        editor.mode = "dashboard"
        editor._tile_grid.layout = [_spec(0, 100), _spec(1, 50), _spec(2, 50, visible=False)]
        return ids

    async def test_removing_a_tile_in_wiring_mode_keeps_the_others_layout(self, editor):
        ids = self._three_tiles(editor)
        editor.mode = "wiring"
        editor.remove_component(ids[0])
        editor.mode = "dashboard"

        assert editor._tile_grid.layout == [_spec(0, 50), _spec(1, 50, visible=False)]

    async def test_removing_a_tile_in_dashboard_mode_keeps_the_others_layout(self, editor):
        ids = self._three_tiles(editor)
        editor.remove_component(ids[0])
        editor.mode = "wiring"
        editor.mode = "dashboard"

        assert editor._tile_grid.layout == [_spec(0, 50), _spec(1, 50, visible=False)]

    async def test_saved_layout_is_keyed_and_drops_removed_tiles(self, editor):
        ids = self._three_tiles(editor)
        editor.mode = "wiring"
        editor.remove_component(ids[1])

        assert editor.to_model().tile_layout == [
            {**_spec(0, 100), "instance_id": ids[0]},
            {**_spec(2, 50, visible=False), "instance_id": ids[2]},
        ]

    async def test_keyed_layout_survives_a_component_that_no_longer_loads(self, editor):
        model = _layout_model(
            [("gone", "Gone/missing"), ("k1", SHOUTER), ("k2", SHOUTER)],
            [
                {**_spec(0, 100), "instance_id": "gone"},
                {**_spec(1, 50), "instance_id": "k1"},
                {**_spec(2, 30, visible=False), "instance_id": "k2"},
            ],
        )
        editor.load_model(model)
        editor.mode = "dashboard"

        # The missing component keeps its slot as a placeholder tile.
        assert editor._tile_grid.layout == [
            _spec(0, 100),
            _spec(1, 50),
            _spec(2, 30, visible=False),
        ]

    async def test_untagged_legacy_layout_maps_by_saved_position(self, editor):
        """Layouts saved by older versions line up with the items as they were saved."""
        model = _layout_model(
            [("gone", "Gone/missing"), ("k1", SHOUTER), ("k2", SHOUTER)],
            [_spec(0, 100), _spec(1, 50), _spec(2, 30, visible=False)],
        )
        editor.load_model(model)

        assert editor.layout == [
            {**_spec(0, 100), "instance_id": "gone"},
            {**_spec(1, 50), "instance_id": "k1"},
            {**_spec(2, 30, visible=False), "instance_id": "k2"},
        ]
        editor.mode = "dashboard"
        assert editor._tile_grid.layout == [
            _spec(0, 100),
            _spec(1, 50),
            _spec(2, 30, visible=False),
        ]

    async def test_importing_an_export_with_an_untagged_layout_keeps_it(self, editor):
        """Exports from before tiles were keyed by instance id keep their layout on import."""
        model = _layout_model(
            [("k1", SHOUTER), ("k2", SHOUTER), ("k3", SHOUTER)],
            [_spec(0, 60), _spec(1, 40), _spec(2, 30, visible=False)],
            responsive_layouts={"sm": [_spec(0, 100), _spec(1, 100), _spec(2, 100)]},
        )
        editor.import_dashboard(model.to_dict())

        assert editor.layout == [
            {**_spec(0, 60), "instance_id": "k1"},
            {**_spec(1, 40), "instance_id": "k2"},
            {**_spec(2, 30, visible=False), "instance_id": "k3"},
        ]
        assert editor.to_model().responsive_layouts == {
            "sm": [
                {**_spec(0, 100), "instance_id": "k1"},
                {**_spec(1, 100), "instance_id": "k2"},
                {**_spec(2, 100), "instance_id": "k3"},
            ]
        }

    async def test_tiles_without_an_entry_get_an_empty_one(self, editor):
        model = _layout_model(
            [("k1", SHOUTER), ("k2", SHOUTER), ("k3", SHOUTER)],
            [{**_spec(0, 40), "instance_id": "k1"}, {**_spec(1, 60), "instance_id": "k3"}],
        )
        editor.load_model(model)
        editor.mode = "dashboard"

        # The grid holds its tiles in display order, so the tile without an entry comes last.
        assert editor._grid_ids == ["k1", "k3", "k2"]
        assert editor._tile_grid.layout == [_spec(0, 40), _spec(1, 60)]

    async def test_responsive_layouts_follow_the_tiles(self, editor):
        ids = [editor.add_component(SHOUTER) for _ in range(2)]
        editor.mode = "dashboard"
        editor._tile_grid.responsive_layouts = {"xs": [_spec(0, 100), _spec(1, 80)]}
        editor.mode = "wiring"
        editor.remove_component(ids[0])
        editor.mode = "dashboard"

        assert editor._tile_grid.responsive_layouts == {"xs": [_spec(0, 80)]}
        assert editor.to_model().responsive_layouts == {
            "xs": [{**_spec(0, 80), "instance_id": ids[1]}]
        }


class TestPersistence:
    async def test_new_dashboard_persists_and_resets(self, store_editor):
        store_editor.add_component(SELECTOR)
        model = store_editor.new_dashboard("Fresh")

        assert model.title == "Fresh"
        assert model.user_id == "alice"
        assert store_editor.dashboard is model
        assert store_editor._flow.nodes == []
        assert not store_editor.dirty
        assert store_editor.store.find_by_id_or_title("Fresh") is not None

    async def test_new_dashboard_without_store_is_ephemeral(self, editor):
        model = editor.new_dashboard("Ephemeral")
        assert model.title == "Ephemeral"
        assert editor.dashboard is model

    async def test_save_persists_and_clears_dirty(self, store_editor):
        store_editor.new_dashboard("Persisted")
        store_editor.add_component(SELECTOR)
        assert store_editor.dirty

        saved = store_editor.save()

        assert not store_editor.dirty
        reloaded = store_editor.store.load_asset("alice", saved.asset_id)
        assert len(reloaded.items) == 1

    async def test_save_triggers_saved_event(self, store_editor):
        events = []
        store_editor.param.watch(lambda e: events.append(e), "saved")
        store_editor.save()
        assert len(events) == 1

    async def test_save_without_store_returns_model(self, editor):
        editor.add_component(SELECTOR)
        model = editor.save(title="Unstored")
        assert model.title == "Unstored"
        assert len(model.items) == 1

    async def test_save_refuses_when_read_only(self, store_editor):
        store_editor.new_dashboard("Locked")
        store_editor.read_only = True
        with pytest.raises(RuntimeError, match="read-only"):
            store_editor.save()

    async def test_save_reuses_dashboard_identity(self, store_editor):
        created = store_editor.new_dashboard("Stable")
        saved = store_editor.save()
        assert saved.asset_id == created.asset_id
        assert len(store_editor.store.list_assets("alice")) == 1

    async def test_round_trip_through_store_in_fresh_editor(self, store_editor):
        store_editor.new_dashboard("Shared")
        src = store_editor.add_component(SHOUTER)
        dst = store_editor.add_component(SHOUTER)
        store_editor.connect(src, "shouted", dst, "ticker")
        saved = store_editor.save()

        fresh = FlowDash(COMPONENTS, notifications=False, store=store_editor.store)
        fresh.load(saved.asset_id)

        assert sorted(fresh.graph.node_ids) == sorted([src, dst])
        fresh.graph.get_state(src).ticker = "nvda"
        assert fresh.graph.get_state(dst).ticker == "NVDA"

    async def test_load_by_title(self, store_editor):
        store_editor.new_dashboard("By Title")
        store_editor.save()
        store_editor.clear()

        store_editor.load("By Title")

        assert store_editor.dashboard.title == "By Title"

    async def test_load_missing_raises(self, store_editor):
        with pytest.raises(KeyError, match="Dashboard not found"):
            store_editor.load("nope")

    async def test_load_without_store_raises(self, editor):
        with pytest.raises(ValueError, match="without a store"):
            editor.load("anything")


class TestDisplayModes:
    async def test_wiring_mode_shows_the_canvas_under_the_bar(self, editor):
        assert editor.mode == "wiring"
        assert editor._view.objects[0] is editor._dashboard_bar.__panel__()
        assert editor._canvas_area.objects[0] is editor._flow
        assert editor._flow.top_panel == []
        assert editor._side_panel.visible

    async def test_dashboard_mode_shows_the_grid_under_the_bar(self, editor):
        editor.mode = "dashboard"
        assert editor._canvas_area.objects[:2] == [
            editor._view_controls.__panel__(),
            editor._tile_grid,
        ]
        assert editor._flow.top_panel == []
        assert not editor._side_panel.visible

    async def test_canvas_returns_after_the_grid(self, editor):
        editor.mode = "dashboard"
        editor.mode = "wiring"
        assert editor._flow.visible
        shown = [o for o in editor._canvas_area.objects if o.visible]
        assert shown[0] is editor._flow
        assert editor._tile_grid not in shown

    async def test_switching_dataflow_and_layout_keeps_both_mounted(self, editor):
        root = editor._canvas_area.get_root()
        editor.mode = "dashboard"
        flow_model = editor._flow._models[root.ref["id"]][0]
        grid_model = editor._tile_grid._models[root.ref["id"]][0]
        for mode in ("wiring", "dashboard", "wiring"):
            editor.mode = mode
            assert editor._flow._models[root.ref["id"]][0] is flow_model
            assert editor._tile_grid._models[root.ref["id"]][0] is grid_model
            assert editor._flow.visible is (mode == "wiring")
            controls = editor._view_controls.__panel__()
            assert controls.visible is (mode == "dashboard")

    async def test_the_hidden_pane_adds_nothing_to_the_canvas_minimum_height(self, editor):
        area = editor._canvas_area.get_root()
        canvas = area.min_height
        editor.mode = "dashboard"
        grid = area.min_height
        assert grid < canvas
        editor.mode = "wiring"
        assert area.min_height == canvas
        editor.mode = "dashboard"
        assert area.min_height == grid

    async def test_a_grid_mounted_read_only_remounts_editable(self, editor):
        # TileGrid installs its drag handlers only when it is rendered editable.
        editor.editable = False
        root = editor._canvas_area.get_root()
        read_only = editor._tile_grid._models[root.ref["id"]][0]
        editor.editable = True
        assert editor.mode == "wiring"
        assert editor._tile_grid not in editor._canvas_area.objects
        editor.mode = "dashboard"
        remounted = editor._tile_grid._models[root.ref["id"]][0]
        assert remounted is not read_only
        assert remounted.data.editable

    async def test_a_canvas_never_rendered_is_not_kept_hidden(self):
        editor = FlowDash(COMPONENTS, notifications=False, editable=False)
        editor.param.update(editable=True, mode="wiring")
        editor.mode = "dashboard"
        assert editor._flow not in editor._canvas_area.objects
        root = editor._canvas_area.get_root()
        assert root.ref["id"] not in editor._flow._models

    async def test_a_grid_never_rendered_is_not_kept_hidden(self):
        editor = FlowDash(COMPONENTS, notifications=False, mode="dashboard")
        editor.mode = "wiring"
        assert editor._tile_grid not in editor._canvas_area.objects

    async def test_entering_edit_mode_sends_the_card_handles_with_the_bridge(self):
        editor = FlowDash(COMPONENTS, notifications=False, editable=False)
        src = editor.add_component(SHOUTER)
        root = editor.__panel__().get_root()
        editor.param.update(editable=True, mode="wiring")
        bridge = editor._card_bridge._models[root.ref["id"]][0]
        assert src in bridge.data.handles

    async def test_view_mode_mounts_no_edit_only_scripts_until_editing(self):
        from panel_flowdash.ui.drag_guard import DragGuard
        from panel_flowdash.ui.node_card import CardBridge
        from panel_flowdash.ui.tile_drag import TileDrag

        editor = FlowDash(COMPONENTS, notifications=False, editable=False)
        scripts = (TileDrag, DragGuard, CardBridge)
        assert not any(editor.__panel__().select(cls) for cls in scripts)
        editor.editable = True
        assert all(len(editor.__panel__().select(cls)) == 1 for cls in scripts)
        editor.editable = False
        editor.editable = True
        assert all(len(editor.__panel__().select(cls)) == 1 for cls in scripts)

    async def test_leaving_edit_mode_drops_the_hidden_canvas(self, editor):
        editor.mode = "dashboard"
        editor.mode = "wiring"
        editor.editable = False
        assert editor._flow not in editor._canvas_area.objects
        assert editor._tile_grid in editor._canvas_area.objects
        assert editor._view_controls.__panel__().visible

    async def test_edits_while_the_canvas_is_hidden_are_sent_once_it_is_shown(
        self, editor, monkeypatch
    ):
        import panel_reactflow as pr

        sent = []
        monkeypatch.setattr(pr.ReactFlow, "_send_msg", lambda self, msg: sent.append(msg))
        kept = editor.add_component(SHOUTER)
        root = editor.__panel__().get_root()
        ref = root.ref["id"]
        flow = editor._flow._models[ref][0]
        bridge = editor._card_bridge._models[ref][0]
        monkeypatch.setattr(
            editor._card_bridge, "_send_msg", lambda msg: sent.append(("bridge", msg))
        )
        editor.mode = "dashboard"
        nodes, views, handles = (
            list(flow.data.nodes),
            list(flow.data._views),
            dict(bridge.data.handles),
        )

        added = editor.add_component(SHOUTER)
        editor._flow.patch_node_props(kept, {"position": {"x": 321, "y": 123}})
        removed = editor.add_component(SHOUTER)
        editor.remove_component(removed)

        assert sent == []
        assert flow.data.nodes == nodes
        assert flow.data._views == views
        assert bridge.data.handles == handles

        editor.mode = "wiring"
        assert editor._flow._models[ref][0] is flow
        assert [n["id"] for n in flow.data.nodes] == [n["id"] for n in editor._flow.nodes]
        assert added in [n["id"] for n in flow.data.nodes]
        assert removed not in [n["id"] for n in flow.data.nodes]
        assert next(n for n in flow.data.nodes if n["id"] == kept)["position"] == {
            "x": 321,
            "y": 123,
        }
        assert len(flow.data._views) == len(editor._flow._views)
        assert [m for m in sent if m[0] == "bridge"] == [
            ("bridge", {"handles": {added: editor._card_bridge.handles[added]}, "removed": []})
        ]

    async def test_the_hidden_ask_dock_adds_nothing_to_the_canvas_minimum_width(self, editor):
        row = editor._ask_row.get_root()
        canvas = row.children[1]
        assert canvas.min_width and row.min_width == canvas.min_width

    async def test_dialogs_stay_mounted_across_modes_and_surfaces(self, editor):
        dialogs = [
            editor._clear_dialog,
            editor._import_dialog,
            editor._settings_dialog,
            editor._transform_offer.dialog,
        ]
        assert editor._dialogs in editor._view.objects
        for surface in ("canvas", "explore", "report"):
            editor.surface = surface
            for mode in ("wiring", "dashboard"):
                editor.mode = mode
                objects = editor._dialogs.objects
                start = objects.index(dialogs[0])
                assert objects[start : start + 4] == dialogs
                assert editor._dialogs in editor._view.objects

    async def test_closed_dialogs_add_nothing_to_the_canvas_minimum_width(self, editor):
        # The settings dialog is far wider than a phone, but it overlays the page.
        assert editor._settings_dialog in editor._dialogs.objects
        assert editor._dialogs in editor._view.objects
        assert (editor._dialogs.width, editor._dialogs.height) == (0, 0)
        assert editor._canvas_area.get_root().min_width == 0
        editor.editable = False
        assert editor._view.get_root().min_width == 0

    async def test_non_editable_always_shows_the_grid(self, editor):
        editor.editable = False
        assert editor._tile_grid in editor._canvas_area.objects
        assert editor._dashboard_bar.mode_tabs not in editor._dashboard_bar.shown(
            editor._dashboard_bar._actions
        )
        assert not editor._side_panel.visible

    async def test_toolbar_can_be_hidden(self):
        editor = FlowDash(COMPONENTS, notifications=False, toolbar=False)
        assert not editor._dashboard_bar.visible
        assert editor._side_panel.visible
        editor.editable = False
        assert not editor._dashboard_bar.visible

    async def test_empty_canvas_shows_drop_hint(self, editor):
        assert editor._flow.bottom_panel == [editor._empty_hint]
        instance_id = editor.add_component(SELECTOR)
        assert editor._flow.bottom_panel == []
        editor.remove_component(instance_id)
        assert editor._flow.bottom_panel == [editor._empty_hint]

    async def test_preview_locks_the_grid(self, editor):
        editor.param.update(mode="dashboard", preview=True)
        assert not editor._tile_grid.editable
        assert not editor._tile_grid.card

    async def test_toolbar_extra_is_seated_in_the_bar_actions(self):
        button = pn.ui.Button(label="Share")
        editor = FlowDash(COMPONENTS, notifications=False, toolbar_extra=[button])
        actions = editor._dashboard_bar.shown(editor._dashboard_bar._actions)
        assert actions.index(editor._settings_button) < actions.index(button)
        editor.settings.refresh_enabled = True
        editor.editable = False
        actions = editor._dashboard_bar.shown(editor._dashboard_bar._actions)
        bar = editor._dashboard_bar
        assert actions.index(bar.edit_button) < actions.index(bar.refresh_button)
        assert actions.index(bar.refresh_period) < actions.index(button)
        assert actions.index(button) < actions.index(bar.overflow)

    async def test_toolbar_extra_updates_reactively(self, editor):
        button = pn.ui.Button(label="Later")
        editor.toolbar_extra = [button]
        assert button in editor._dashboard_bar.shown(editor._dashboard_bar._actions)

    async def test_switching_out_of_dashboard_mode_stashes_layout(self, editor):
        editor.add_component(SELECTOR)
        editor.mode = "dashboard"
        rendered = editor.layout
        editor.mode = "wiring"
        assert editor.layout == rendered


@register(page=False, component=True, sidebar=True, title="Side")
def side_panel(config):
    return "side"


SIDE = "Demo/side"


@pytest.fixture
def sidebar_editor():
    return FlowDash({**COMPONENTS, SIDE: side_panel}, notifications=False)


class TestSidebarPublishing:
    async def test_sidebar_components_are_published(self, sidebar_editor):
        sidebar_editor.add_component(SIDE)
        assert len(sidebar_editor.sidebar) == 1

    async def test_sidebar_components_are_kept_out_of_the_grid(self, sidebar_editor):
        sidebar_editor.add_component(SIDE)
        sidebar_editor.add_component(SELECTOR)
        sidebar_editor.mode = "dashboard"

        assert len(sidebar_editor._tile_grid.objects) == 1
        assert len(sidebar_editor.sidebar) == 1

    async def test_clear_empties_the_sidebar(self, sidebar_editor):
        sidebar_editor.add_component(SIDE)
        sidebar_editor.clear()
        assert sidebar_editor.sidebar == []


@register(page=False, component=True, title="Async", provides=[{"key": "ticker", "type": "str"}])
async def async_select(config):
    await asyncio.sleep(0)
    return pn.pane.Markdown("async selector")


@register(page=False, component=True, title="Gen", provides=[{"key": "ticker", "type": "str"}])
async def gen_select(config):
    yield pn.pane.Markdown("first")
    yield pn.pane.Markdown("second")


class AsyncShouter(Viewer):
    """A Viewer whose output method and ``__panel__`` are both async."""

    ticker = param.String(default="")

    @param.output(param.String)
    async def shouted(self):
        await asyncio.sleep(0)
        return self.ticker.upper()

    async def __panel__(self):
        return pn.pane.Markdown(self.ticker)


class GenShouter(Viewer):
    """A Viewer whose output method is an async generator."""

    ticker = param.String(default="")

    @param.output(param.String)
    async def shouted(self):
        yield self.ticker.upper()
        yield f"{self.ticker.upper()}!"

    def __panel__(self):
        return self.ticker


ASYNC = "Demo/async"
GEN = "Demo/gen"
ASYNC_SHOUTER = "Demo/async_shouter"
GEN_SHOUTER = "Demo/gen_shouter"

ASYNC_COMPONENTS = {
    ASYNC: async_select,
    GEN: gen_select,
    ASYNC_SHOUTER: AsyncShouter,
    GEN_SHOUTER: GenShouter,
    CHART: price_chart,
}


@pytest.fixture
def async_editor():
    return FlowDash(ASYNC_COMPONENTS, notifications=False)


def _tile_content(view):
    """Resolve the object a tile actually renders, through any deferred pane."""
    return getattr(view, "_pane", view)


class TestAsyncComponents:
    """An ``async def app`` must render as a tile, not leak an un-awaited coroutine.

    A coroutine handed to ``pn.panel`` becomes a ``Str`` pane of its repr and the
    body never runs, so the tile renders blank. These assert the async paths are
    deferred to Panel instead of being called inline.
    """

    async def test_async_component_is_awaited(self, async_editor, recwarn):
        async_editor.add_component(ASYNC)
        view = async_editor._tile_objects[0]
        await async_wait_until(
            lambda: getattr(_tile_content(view), "object", None) == "async selector"
        )

        assert isinstance(_tile_content(view), pn.ui.Markdown)
        assert not [w for w in recwarn if "never awaited" in str(w.message)]

    async def test_async_generator_component_is_iterated(self, async_editor):
        async_editor.add_component(GEN)
        view = async_editor._tile_objects[0]
        await async_wait_until(lambda: getattr(_tile_content(view), "object", None) == "second")

    async def test_async_viewer_panel_is_awaited(self, async_editor):
        async_editor.add_component(ASYNC_SHOUTER)
        view = async_editor._tile_objects[0]
        await async_wait_until(lambda: isinstance(_tile_content(view), pn.ui.Markdown))

    async def test_async_output_publishes_a_value_not_a_coroutine(self, async_editor):
        instance_id = async_editor.add_component(ASYNC_SHOUTER)
        async_editor.graph.get_state(instance_id).ticker = "msft"
        await async_wait_until(lambda: async_editor.graph.get_state(instance_id).shouted == "MSFT")

    async def test_async_output_propagates_downstream(self, async_editor):
        src = async_editor.add_component(ASYNC_SHOUTER)
        dst = async_editor.add_component(ASYNC_SHOUTER)
        assert async_editor.connect(src, "shouted", dst, "ticker") is True

        async_editor.graph.get_state(src).ticker = "aapl"
        await async_wait_until(lambda: async_editor.graph.get_state(dst).ticker == "AAPL")

    async def test_async_generator_output_publishes_every_value(self, async_editor):
        instance_id = async_editor.add_component(GEN_SHOUTER)
        state = async_editor.graph.get_state(instance_id)
        seen = []
        state.param.watch(lambda event: seen.append(event.new), "shouted")

        state.ticker = "msft"
        await async_wait_until(lambda: seen[-2:] == ["MSFT", "MSFT!"])


class Polling(Viewer):
    """A Viewer whose output is an endless async generator, like a live feed."""

    ticks: ClassVar[list] = []

    @param.output(param.Integer)
    async def tick(self):
        i = 0
        while True:
            Polling.ticks.append(i)
            yield i
            i += 1
            await asyncio.sleep(0.01)

    def __panel__(self):
        return "polling"


class Counter(Viewer):
    """A Viewer publishing an Integer."""

    value = param.Integer(default=0)

    @param.output(param.Integer)
    @param.depends("value")
    def count(self):
        return self.value

    def __panel__(self):
        return str(self.value)


class Summing(Viewer):
    """A Viewer with an async output that records each time it starts."""

    a = param.Integer(default=0)
    b = param.Integer(default=0)
    runs: ClassVar[list] = []

    @param.output(param.Integer)
    @param.depends("a", "b")
    async def total(self):
        Summing.runs.append((self.a, self.b))
        await asyncio.sleep(0)
        return self.a + self.b

    def __panel__(self):
        return "summing"


class Exploding(Viewer):
    """A Viewer whose own watcher raises on one particular input."""

    ticker = param.String(default="")

    @param.depends("ticker", watch=True)
    def _react(self):
        if self.ticker == "BOOM":
            raise ValueError("watcher failed")

    def __panel__(self):
        return self.ticker


class Badge(pn.custom.JSComponent):
    """A custom component whose own params are inputs, with an output of its own."""

    ticker = param.String(default="")

    _esm = "export function render({ model }) { return model.ticker }"

    @param.output(param.String)
    def lowered(self):
        return self.ticker.lower()


class TestViewableComponent:
    @pytest.fixture
    def editor(self):
        return FlowDash({SHOUTER: Shouter, "Demo/badge": Badge}, notifications=False)

    async def test_an_edge_into_its_param_updates_the_component(self, editor):
        src = editor.add_component(SHOUTER)
        dst = editor.add_component("Demo/badge")

        assert editor.connect(src, "shouted", dst, "ticker") is True
        editor.graph.get_state(src).ticker = "acme"

        badge = editor._component_instances[dst]
        assert isinstance(badge, Badge)
        assert badge.ticker == "ACME"
        assert editor.graph.get_state(dst).lowered == "acme"

    async def test_a_saved_edge_into_its_param_loads_resolved(self, editor):
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Badge",
            items=[
                AssetItem(instance_id="src", component_id=SHOUTER),
                AssetItem(instance_id="dst", component_id="Demo/badge"),
            ],
            edges=[
                AssetEdge(source="src", source_port="shouted", target="dst", target_port="ticker")
            ],
        )

        editor.load_model(model)

        assert editor._unresolved_edges == []
        editor.graph.get_state("src").ticker = "acme"
        assert editor._component_instances["dst"].ticker == "ACME"


class TestComponentWiring:
    @pytest.fixture
    def editor(self):
        Polling.ticks = []
        Summing.runs = []
        return FlowDash(
            {
                SHOUTER: Shouter,
                "Demo/counter": Counter,
                "Demo/polling": Polling,
                "Demo/summing": Summing,
                "Demo/exploding": Exploding,
            },
            notifications=False,
        )

    async def test_removed_async_generator_output_stops(self, editor):
        instance_id = editor.add_component("Demo/polling")
        await async_wait_until(lambda: len(Polling.ticks) >= 3)

        editor.remove_component(instance_id)
        await asyncio.sleep(0)
        count = len(Polling.ticks)
        await asyncio.sleep(0.05)

        assert len(Polling.ticks) == count

    async def test_cleared_async_generator_output_stops(self, editor):
        editor.add_component("Demo/polling")
        await async_wait_until(lambda: len(Polling.ticks) >= 3)

        editor.clear()
        await asyncio.sleep(0)
        count = len(Polling.ticks)
        await asyncio.sleep(0.05)

        assert len(Polling.ticks) == count

    async def test_removed_component_is_released(self, editor):
        src = editor.add_component(SHOUTER)
        dst = editor.add_component(SHOUTER)
        editor.connect(src, "shouted", dst, "ticker")
        state = editor.graph.get_state(dst)
        instance = weakref.ref(editor._component_instances[dst])

        editor.remove_component(dst)
        gc.collect()

        assert instance() is None
        assert not any(w for by_type in state.param.watchers.values() for w in by_type.values())

    async def test_failing_consumer_does_not_stop_its_siblings(self, editor, caplog):
        src = editor.add_component(SHOUTER)
        bad = editor.add_component("Demo/exploding")
        good = editor.add_component(SHOUTER)
        editor.connect(src, "shouted", bad, "ticker")
        editor.connect(src, "shouted", good, "ticker")

        editor.graph.get_state(src).ticker = "boom"

        assert editor.graph.get_state(good).ticker == "BOOM"
        assert editor._component_instances[good].ticker == "BOOM"
        assert "watcher failed" in caplog.text

    async def test_async_output_runs_once_per_input_change(self, editor):
        a = editor.add_component("Demo/counter")
        b = editor.add_component("Demo/counter")
        total = editor.add_component("Demo/summing")
        assert editor.connect(a, "count", total, "a") is True
        assert editor.connect(b, "count", total, "b") is True
        await asyncio.sleep(0.01)
        Summing.runs.clear()

        editor._component_instances[a].value = 2
        await async_wait_until(lambda: editor.graph.get_state(total).total == 2)
        await asyncio.sleep(0.01)

        assert Summing.runs == [(2, 0)]


@register(page=False, component=True, provides=["pick", "doubled"])
class Collector(Viewer):
    """A Viewer exposing a Parameter and a method as outputs."""

    instances: ClassVar[list] = []

    pick = param.String(default="seed")
    scale = param.Integer(default=2)

    def __init__(self, **params):
        super().__init__(**params)
        Collector.instances.append(self)

    @param.output(param.Integer)
    @param.depends("pick", "scale")
    def doubled(self):
        return len(self.pick) * self.scale

    def __panel__(self):
        return self.pick


class Receiver(Viewer):
    """A Viewer with a String input."""

    text = param.String(default="")

    def __panel__(self):
        return self.text


class TestParameterOutputs:
    @pytest.fixture
    def editor(self):
        Collector.instances.clear()
        return FlowDash(
            {"Demo/collector": Collector, "Demo/receiver": Receiver}, notifications=False
        )

    async def test_output_publishes_the_parameter(self, editor):
        source = editor.add_component("Demo/collector")
        (collector,) = Collector.instances

        collector.pick = "ab"

        assert editor.graph.get_state(source).pick == "ab"

    async def test_output_starts_from_the_parameters_value(self, editor):
        source = editor.add_component("Demo/collector")
        assert editor.graph.get_state(source).pick == "seed"

    async def test_output_feeds_a_connected_input(self, editor):
        source = editor.add_component("Demo/collector")
        target = editor.add_component("Demo/receiver")
        (collector,) = Collector.instances
        assert editor.connect(source, "pick", target, "text") is True

        collector.pick = "ab"

        assert editor.graph.get_state(target).text == "ab"

    async def test_output_cannot_be_written_from_the_canvas(self, editor):
        source = editor.add_component("Demo/collector")
        (collector,) = Collector.instances
        assert "pick" not in [p.name for p in editor.component_specs["Demo/collector"].inputs]

        editor.graph.get_state(source).pick = "x"

        assert collector.pick == "seed"

    async def test_method_output_still_works_beside_a_parameter_output(self, editor):
        source = editor.add_component("Demo/collector")
        (collector,) = Collector.instances

        collector.pick = "abc"

        assert editor.graph.get_state(source).doubled == 6

    async def test_disconnecting_stops_publishing(self, editor):
        source = editor.add_component("Demo/collector")
        target = editor.add_component("Demo/receiver")
        (collector,) = Collector.instances
        editor.connect(source, "pick", target, "text")
        editor.disconnect(source, "pick", target, "text")

        collector.pick = "a"

        assert editor.graph.get_state(target).text == ""


class MetadataSource(Viewer):
    """A Viewer publishing Parameters through metadata, one set during ``__init__``."""

    instances: ClassVar[list] = []

    company = param.String(default="seed", metadata={"flowdash": {"output": True}})
    count = param.Integer(default=0, metadata={"flowdash": {"output": True, "label": "Count"}})
    scale = param.Integer(default=2)

    def __init__(self, **params):
        super().__init__(**params)
        self.company = "from-init"
        MetadataSource.instances.append(self)

    @param.output(param.Integer)
    @param.depends("company", "scale")
    def size(self):
        return len(self.company) * self.scale

    def __panel__(self):
        return self.company


class CountReceiver(Viewer):
    """A Viewer with an Integer input."""

    amount = param.Integer(default=0)

    def __panel__(self):
        return str(self.amount)


class TestMetadataOutputs:
    @pytest.fixture
    def editor(self):
        MetadataSource.instances.clear()
        return FlowDash(
            {
                "Demo/source": MetadataSource,
                "Demo/text": Receiver,
                "Demo/count": CountReceiver,
            },
            notifications=False,
        )

    async def test_value_set_in_init_reaches_a_connected_input(self, editor):
        source = editor.add_component("Demo/source")
        target = editor.add_component("Demo/text")

        assert editor.connect(source, "company", target, "text") is True

        assert editor.graph.get_state(target).text == "from-init"

    async def test_later_change_reaches_a_connected_input(self, editor):
        source = editor.add_component("Demo/source")
        target = editor.add_component("Demo/text")
        (instance,) = MetadataSource.instances
        editor.connect(source, "company", target, "text")

        instance.company = "changed"

        assert editor.graph.get_state(target).text == "changed"

    async def test_node_state_follows_the_parameter_before_any_connection(self, editor):
        source = editor.add_component("Demo/source")
        (instance,) = MetadataSource.instances
        assert editor.graph.get_state(source).company == "from-init"

        instance.company = "later"

        assert editor.graph.get_state(source).company == "later"

    async def test_typed_output_connects_to_a_matching_input_only(self, editor):
        source = editor.add_component("Demo/source")
        count_target = editor.add_component("Demo/count")
        text_target = editor.add_component("Demo/text")
        (instance,) = MetadataSource.instances

        assert "produces 'Integer'" in editor.connect(source, "count", text_target, "text")
        assert editor.connect(source, "count", count_target, "amount") is True
        instance.count = 3

        assert editor.graph.get_state(count_target).amount == 3

    async def test_method_output_works_beside_metadata_outputs(self, editor):
        source = editor.add_component("Demo/source")
        (instance,) = MetadataSource.instances
        assert editor.graph.get_state(source).size == len("from-init") * 2

        instance.company = "abc"

        assert editor.graph.get_state(source).size == 6

    async def test_output_is_not_an_input_and_cannot_be_written_from_the_canvas(self, editor):
        source = editor.add_component("Demo/source")
        (instance,) = MetadataSource.instances
        assert [p.name for p in editor.component_specs["Demo/source"].inputs] == ["scale"]

        editor.graph.get_state(source).company = "x"

        assert instance.company == "from-init"

    async def test_class_factory_output_is_wired(self):
        instances = []

        def init(self, **params):
            Viewer.__init__(self, **params)
            self.company = "factory"
            instances.append(self)

        Factory = type(
            "Factory",
            (Viewer,),
            {
                "company": param.String(default="", metadata={"flowdash": {"output": True}}),
                "__init__": init,
                "__panel__": lambda self: self.company,
            },
        )
        editor = FlowDash({"Demo/factory": Factory, "Demo/text": Receiver}, notifications=False)
        source = editor.add_component("Demo/factory")
        target = editor.add_component("Demo/text")
        editor.connect(source, "company", target, "text")
        assert editor.graph.get_state(target).text == "factory"

        instances[0].company = "updated"

        assert editor.graph.get_state(target).text == "updated"

    async def test_provides_replaces_metadata_outputs_in_the_editor(self):
        @register(page=False, component=True, provides=["scale"])
        class Replaced(Viewer):
            company = param.String(default="seed", metadata={"flowdash": {"output": True}})
            scale = param.Integer(default=2)

        editor = FlowDash({"Demo/replaced": Replaced}, notifications=False)
        spec = editor.component_specs["Demo/replaced"]

        assert [o.name for o in spec.outputs] == ["scale"]
        assert spec.inputs == []


@register(page=False, component=True, provides=[{"key": "company"}])
def company_source(config):
    return "source"


@register(
    page=False,
    component=True,
    requires=[
        {"key": "company", "label": "Company"},
        {"key": "region", "label": "Region"},
        {"key": "note", "required": False},
        {"key": "hint", "blocking": False},
    ],
)
def report_function(config):
    return pn.pane.Markdown("function report")


@register(page=False, component=True, requires=[{"key": "company", "fallback": "ACME"}])
def report_with_fallback(config):
    return "fallback report"


class RequiredReport(Viewer):
    """A Viewer that cannot render without a company."""

    instances: ClassVar[list] = []

    company = param.String(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )
    notes = param.String(default="")

    def __init__(self, **params):
        super().__init__(**params)
        RequiredReport.instances.append(self)

    def __panel__(self):
        return pn.pane.Markdown(pn.bind("report for {}".format, self.param.company))


@register(page=False, component=True, placeholder="Pick a company to start")
class MessageReport(RequiredReport):
    pass


REPORT = "Demo/report"


class TestRequiredInputPlaceholder:
    @pytest.fixture
    def editor(self):
        RequiredReport.instances.clear()
        return FlowDash(
            {
                "Demo/source": company_source,
                "Demo/viewer": RequiredReport,
                "Demo/message": MessageReport,
                "Demo/function": report_function,
                "Demo/fallback": report_with_fallback,
                "Demo/receiver": Receiver,
                "Demo/picker": Picker,
            },
            notifications=False,
            include_builtin_components=False,
        )

    @staticmethod
    def _shown(view):
        placeholder, body = view
        return placeholder.visible, body.visible

    @pytest.mark.parametrize("component", ["Demo/viewer", "Demo/function"])
    async def test_placeholder_swaps_with_view_as_input_changes(self, editor, component):
        source = editor.add_component("Demo/source")
        target = editor.add_component(component)
        view = editor._tile_objects[1]
        assert editor.connect(source, "company", target, "company") is True
        state = editor.graph.get_state(source)
        if component == "Demo/function":
            editor.graph.get_state(target).region = "EU"

        assert self._shown(view) == (True, False)

        state.company = "ACME"
        assert self._shown(view) == (False, True)

        state.company = None
        assert self._shown(view) == (True, False)

    async def test_disconnecting_returns_the_placeholder(self, editor):
        source = editor.add_component("Demo/source")
        target = editor.add_component("Demo/viewer")
        view = editor._tile_objects[1]
        editor.connect(source, "company", target, "company")
        editor.graph.get_state(source).company = "ACME"
        assert self._shown(view) == (False, True)

        editor.disconnect(source, "company", target, "company")

        assert self._shown(view) == (True, False)

    async def test_setting_an_unconnected_input_directly_shows_the_view(self, editor):
        target = editor.add_component("Demo/viewer")
        view = editor._tile_objects[0]
        assert self._shown(view) == (True, False)

        editor.graph.get_state(target).company = "ACME"

        assert self._shown(view) == (False, True)

    async def test_default_message_names_only_the_missing_inputs(self, editor):
        target = editor.add_component("Demo/function")
        view = editor._tile_objects[0]
        placeholder, _ = view
        assert placeholder.headline.object == "This tile needs Company and Region"

        editor.graph.get_state(target).company = "ACME"

        assert placeholder.headline.object == "This tile needs Region"

    async def test_a_connected_input_waits_for_its_source_rather_than_a_connection(self, editor):
        source = editor.add_component("Demo/source")
        target = editor.add_component("Demo/viewer")
        placeholder, _ = editor._tile_objects[1]
        assert placeholder.headline.object == "This tile needs Company"

        editor.connect(source, "company", target, "company")

        name = editor.node_name(source)
        assert placeholder.headline.object == "Waiting for Company"
        assert placeholder.hint.object == f"It appears once {name} has a value."
        assert "connected in the editor" not in placeholder.hint.object

        editor.disconnect(source, "company", target, "company")

        assert placeholder.headline.object == "This tile needs Company"
        assert "connected in the editor" in placeholder.hint.object

    async def test_a_restored_tile_waits_for_its_connected_source(self, editor):
        source = editor.add_component("Demo/source")
        target = editor.add_component("Demo/viewer")
        editor.connect(source, "company", target, "company")
        model = editor.to_model()
        editor.load_model(model)

        index = next(
            i for i, item in enumerate(editor._tile_items) if item["instance_id"] == target
        )
        placeholder, _ = editor._tile_objects[index]
        assert placeholder.headline.object == "Waiting for Company"

    async def test_viewer_message_uses_the_param_label(self, editor):
        editor.add_component("Demo/viewer")
        placeholder, _ = editor._tile_objects[0]
        assert placeholder.headline.object == "This tile needs Company"

    async def test_registered_message_replaces_the_default(self, editor):
        target = editor.add_component("Demo/message")
        view = editor._tile_objects[0]
        placeholder, _ = view
        assert placeholder.headline.object == "Pick a company to start"

        editor.graph.get_state(target).company = "ACME"
        assert self._shown(view) == (False, True)
        assert placeholder.headline.object == "Pick a company to start"

    async def test_component_is_instantiated_while_blocked(self, editor):
        editor.add_component("Demo/viewer")
        assert len(RequiredReport.instances) == 1

    async def test_view_is_not_rebuilt_when_toggling(self, editor):
        source = editor.add_component("Demo/source")
        target = editor.add_component("Demo/viewer")
        editor.connect(source, "company", target, "company")
        view = editor._tile_objects[1]
        _, body = view
        (inner,) = body
        root = view.get_root()
        model = inner._models[root.ref["id"]][0]
        state = editor.graph.get_state(source)

        for value in ("ACME", None, "Globex", None):
            state.company = value

        assert editor._tile_objects[1] is view
        assert list(body) == [inner]
        assert inner._models[root.ref["id"]][0] is model
        assert len(RequiredReport.instances) == 1

    @pytest.mark.parametrize(
        "component", ["Demo/receiver", "Demo/source"], ids=["optional_param", "no_inputs"]
    )
    async def test_components_without_blocking_inputs_are_not_gated(self, editor, component):
        editor.add_component(component)
        view = editor._tile_objects[0]
        assert not isinstance(view, pn.Column)

    async def test_fallback_satisfies_a_blocking_input(self, editor):
        target = editor.add_component("Demo/fallback")
        view = editor._tile_objects[0]
        assert editor.graph.get_state(target).company == "ACME"
        assert self._shown(view) == (False, True)

    async def test_metadata_output_marked_required_is_not_gated(self):
        class Source(Viewer):
            company = param.String(
                default=None,
                allow_None=True,
                metadata={"flowdash": {"output": True, "required": True}},
            )

            def __panel__(self):
                return "source"

        editor = FlowDash({"Demo/source": Source}, notifications=False)
        editor.add_component("Demo/source")

        assert not isinstance(editor._tile_objects[0], pn.Column)

    async def test_builtin_widgets_are_not_gated(self):
        editor = FlowDash({}, notifications=False)
        for component_id in BUILTIN_COMPONENTS:
            if component_id not in BUILTIN_TRANSFORMS:
                editor.add_component(component_id)

        assert not any(
            isinstance(view, pn.Column) and len(view) and isinstance(view[0], WaitingPlaceholder)
            for view in editor._tile_objects
        )

    async def test_gated_view_reaches_the_tile_grid(self, editor):
        editor.add_component("Demo/viewer")
        editor.mode = "dashboard"
        assert editor._tile_grid[0].view is editor._tile_objects[0]

    async def test_saved_dashboard_loads_gated(self, editor):
        source = editor.add_component("Demo/source")
        target = editor.add_component("Demo/viewer")
        editor.connect(source, "company", target, "company")
        model = editor.to_model("Gated")

        editor.load_model(model)

        view = editor._tile_objects[1]
        assert self._shown(view) == (True, False)
        editor.graph.get_state(source).company = "ACME"
        assert self._shown(view) == (False, True)

    async def test_batched_load_delivers_upstream_values_to_the_gate(self, editor):
        editor.add_component("Demo/picker")
        editor.add_component("Demo/viewer")
        picker, target = (item["instance_id"] for item in editor._tile_items)
        editor.connect(picker, "picked", target, "company")
        model = editor.to_model("Gated")

        editor.load_model(model)

        assert editor.graph.get_state(target).company == "A"
        assert self._shown(editor._tile_objects[1]) == (False, True)

    @pytest.mark.parametrize("component", ["Demo/viewer", "Demo/function"])
    async def test_removing_a_component_releases_its_placeholder(self, editor, component):
        target = editor.add_component(component)
        view = editor._tile_objects[0]
        state = editor.graph.get_state(target)

        editor.remove_component(target)
        state.company = "ACME"
        state.region = "EU" if component == "Demo/function" else None

        assert self._shown(view) == (True, False)
        assert target not in editor._component_wiring

    @pytest.mark.parametrize("teardown", ["clear", "dispose"])
    async def test_teardown_releases_function_component_placeholders(self, editor, teardown):
        target = editor.add_component("Demo/function")
        view = editor._tile_objects[0]
        state = editor.graph.get_state(target)

        getattr(editor, teardown)()
        state.param.update(company="ACME", region="EU")

        assert self._shown(view) == (True, False)
        assert editor._component_wiring == {}


@register(page=False, component=True, title="Explained Totals")
class Explained(Viewer):
    """A Viewer that explains one of its two outputs through the inspect hook."""

    value = param.Integer(default=2)

    @param.output(param.Integer)
    @param.depends("value")
    def doubled(self):
        return self.value * 2

    @param.output(param.String)
    def label(self):
        return "fixed"

    def __flowdash_inspect__(self, port):
        if port == "doubled":
            return f"value * 2, with value = {self.value}"
        return None

    def __panel__(self):
        return str(self.value)


class BrokenExplanation(Explained):
    def __flowdash_inspect__(self, port):
        raise RuntimeError("no explanation today")


class GatedTotals(Viewer):
    """A Viewer whose tile waits for a company and that publishes its length."""

    company = param.String(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )

    @param.output(param.Integer)
    @param.depends("company")
    def length(self):
        return None if self.company is None else len(self.company)

    def __panel__(self):
        return pn.pane.Markdown(pn.bind("report for {}".format, self.param.company))


EXPLAINED = "Demo/explained"
BROKEN = "Demo/broken"
GATED = "Demo/gated"


def _texts(sheet):
    """The sheet's title and the text of every pane in it, in document order."""
    title = [sheet.title] if isinstance(sheet, InspectorSlot) else []
    panes = sheet.select(lambda obj: hasattr(obj, "object"))
    return [*title, *(str(pane.object) for pane in panes)]


def _shown(sheet):
    """What the sheet shows below the header the shell draws."""
    return list(sheet.body.objects[0].objects) if sheet.body.objects else []


def _tile(editor, index=0):
    """The grid's framed tile, in view mode."""
    editor.editable = False
    return editor._tile_grid.objects[index]


def _sections(sheet):
    """The sheet's output tabs, as (label, section) pairs."""
    (tabs,) = sheet.select(pn.ui.Tabs)
    return list(zip(tabs._names, tabs.objects, strict=True))


class TestInspectOutputs:
    @pytest.fixture
    def editor(self):
        return FlowDash(
            {
                **COMPONENTS,
                EXPLAINED: Explained,
                BROKEN: BrokenExplanation,
                GATED: GatedTotals,
            },
            notifications=False,
            inspect_outputs=True,
        )

    def _click(self, editor, instance_id):
        editor._inspect_tiles[instance_id]._on_inspect()

    async def test_off_by_default_tiles_have_no_inspect_action(self):
        # "How was this made?" shares the side sheet, so it is turned off to see the sheet left out.
        editor = FlowDash(COMPONENTS, notifications=False, provenance=False)
        editor.add_component(SELECTOR)
        editor.editable = False

        (tile,) = editor._tile_grid.objects
        assert tile.view is editor._tile_objects[0]
        assert not tile.inspectable
        assert "inspect" not in [item["action"] for item in tile.menu]
        assert editor._inspect_dialog not in editor._dialogs.objects
        assert editor._inspect_dialog not in editor._canvas_area.objects

    async def test_action_only_on_components_with_outputs(self, editor):
        editor.add_component(SELECTOR)
        editor.add_component(CHART)
        editor.editable = False

        with_outputs, without = editor._tile_grid.objects
        assert with_outputs.inspectable
        assert not without.inspectable
        assert without.view is editor._tile_objects[1]

    async def test_title_bar_is_hidden_while_arranging_tiles(self, editor):
        instance_id = editor.add_component(SELECTOR)
        editor.mode = "dashboard"
        tile = editor._inspect_tiles[instance_id]
        assert not tile.chrome

        editor.preview = True
        assert tile.chrome and tile.inspectable

        editor.param.update(preview=False, editable=False)
        assert tile.chrome and tile.inspectable

    async def test_tiles_are_not_rebuilt_across_mode_switches(self, editor):
        editor.add_component(SELECTOR)
        first = _tile(editor)
        editor.editable = True
        editor.mode = "wiring"
        editor.mode = "dashboard"
        editor.editable = False

        assert editor._tile_grid.objects[0] is first

    async def test_enabling_at_runtime_offers_inspect(self):
        editor = FlowDash(COMPONENTS, notifications=False)
        instance_id = editor.add_component(SELECTOR)
        editor.editable = False
        tile = editor._inspect_tiles[instance_id]
        assert not tile.inspectable

        editor.inspect_outputs = True

        assert editor._tile_grid.objects == [tile]
        assert tile.inspectable
        assert editor._inspect_dialog in editor._dialogs.objects

    async def test_sheet_is_mounted_across_modes_and_surfaces(self, editor):
        assert editor._dialogs in editor._view.objects
        for surface in ("canvas", "explore", "report"):
            editor.surface = surface
            assert editor._inspect_dialog in editor._dialogs.objects
        editor.surface = "canvas"
        editor.mode = "dashboard"
        assert editor._inspect_dialog in editor._dialogs.objects

    async def test_sheet_lists_outputs_with_current_values(self, editor):
        instance_id = editor.add_component(EXPLAINED)
        editor.graph.get_state(instance_id).value = 5
        _tile(editor)

        self._click(editor, instance_id)

        sheet = editor._inspect_dialog
        assert sheet.opened
        assert "Explained Totals" in _texts(sheet)
        assert [label for label, _ in _sections(sheet)] == ["doubled", "label"]
        (doubled, label) = [section for _, section in _sections(sheet)]
        assert "Computed" in _texts(doubled)
        assert "int" in _texts(doubled)
        assert [p.object for p in doubled.select(pn.pane.JSON)] == [10]
        assert [p.object for p in label.select(pn.pane.JSON)] == ["fixed"]

    async def test_unset_output_says_it_has_no_value(self, editor):
        instance_id = editor.add_component(SELECTOR)
        _tile(editor)

        self._click(editor, instance_id)

        ((_, section),) = _sections(editor._inspect_dialog)
        assert "No value yet" in _texts(section)
        assert not section.select(pn.pane.JSON)

    async def test_value_repr_renders_every_value(self, editor):
        editor.value_repr = lambda value: f"custom: {value}"
        instance_id = editor.add_component(EXPLAINED)
        _tile(editor)

        self._click(editor, instance_id)

        texts = _texts(editor._inspect_dialog)
        assert "custom: 4" in texts
        assert "custom: fixed" in texts

    async def test_sheet_is_a_snapshot_taken_at_click_time(self, editor):
        instance_id = editor.add_component(EXPLAINED)
        state = editor.graph.get_state(instance_id)
        _tile(editor)

        self._click(editor, instance_id)
        shown = list(editor._inspect_dialog.body.objects)
        state.value = 50

        assert [p.object for p in pn.Column(*shown).select(pn.pane.JSON)] == [4, "fixed"]
        self._click(editor, instance_id)
        assert 100 in [p.object for p in editor._inspect_dialog.select(pn.pane.JSON)]

    async def test_one_sheet_serves_every_tile(self, editor):
        a = editor.add_component(EXPLAINED)
        b = editor.add_component(SELECTOR)
        _tile(editor)
        sheet = editor._inspect_dialog

        self._click(editor, a)
        assert "Explained Totals" in _texts(sheet)
        self._click(editor, b)

        assert "Ticker" in _texts(sheet)
        assert "Explained Totals" not in _texts(sheet)
        assert editor._dialogs.objects.count(sheet) == 1

    async def test_hook_content_follows_the_default_rendering(self, editor):
        instance_id = editor.add_component(EXPLAINED)
        _tile(editor)

        self._click(editor, instance_id)

        _, section = _sections(editor._inspect_dialog)[0]
        assert isinstance(section[-1], pn.pane.Markdown)
        assert section[-1].object == "value * 2, with value = 2"
        assert isinstance(section[-2][-1], pn.pane.JSON)

    async def test_hook_returning_none_keeps_only_the_default(self, editor):
        instance_id = editor.add_component(EXPLAINED)
        _tile(editor)

        self._click(editor, instance_id)

        _, label_section = _sections(editor._inspect_dialog)[1]
        assert isinstance(label_section[-1][-1], pn.pane.JSON)
        assert not any(
            isinstance(obj, pn.pane.Markdown) and not isinstance(obj, pn.ui.Typography)
            for obj in label_section
        )

    async def test_hook_error_is_logged_and_shown_without_propagating(self, editor, caplog):
        instance_id = editor.add_component(BROKEN)
        _tile(editor)

        with caplog.at_level("ERROR", logger="panel_flowdash"):
            self._click(editor, instance_id)

        sheet = editor._inspect_dialog
        assert sheet.opened
        alerts = sheet.select(pn.ui.Alert)
        assert len(alerts) == 2
        assert "no explanation today" in alerts[0].object
        assert alerts[0].severity == "error"
        assert "Inspecting output 'doubled'" in caplog.text
        assert any(isinstance(p, pn.pane.JSON) for p in sheet.select())

    async def test_function_components_have_no_hook_and_still_inspect(self, editor):
        instance_id = editor.add_component(SELECTOR)
        _tile(editor)

        self._click(editor, instance_id)

        assert editor._inspect_dialog.opened
        assert len(_sections(editor._inspect_dialog)) == 1

    async def test_removing_a_component_forgets_its_tile(self, editor):
        instance_id = editor.add_component(SELECTOR)
        _tile(editor)
        assert instance_id in editor._inspect_tiles

        editor.remove_component(instance_id)

        assert editor._inspect_tiles == {}

    async def test_hook_runs_on_the_instance_the_editor_disposes(self, editor):
        instance_id = editor.add_component(EXPLAINED)
        instance = editor._component_instances[instance_id]
        instance.value = 7
        _tile(editor)

        self._click(editor, instance_id)

        _, section = _sections(editor._inspect_dialog)[0]
        assert section[-1].object == "value * 2, with value = 7"

    async def test_dispose_forgets_every_tile(self, editor):
        editor.add_component(EXPLAINED)
        _tile(editor)

        editor.dispose()

        assert editor._inspect_tiles == {}
        assert editor._component_instances == {}

    async def test_session_end_forgets_every_tile(self, editor):
        editor.add_component(EXPLAINED)
        _tile(editor)

        editor._dispose_components()

        assert editor._inspect_tiles == {}

    async def test_click_from_a_replaced_dashboard_is_ignored(self, editor):
        def model(title):
            return AssetModel(
                asset_id=title,
                user_id="u",
                title=title,
                items=[AssetItem(instance_id="g1", component_id=EXPLAINED)],
            )

        editor.load_model(model("A"))
        old_tile = _tile(editor)
        editor.load_model(model("B"))
        _tile(editor)

        old_tile._on_inspect()

        assert not editor._inspect_dialog.opened
        editor._inspect_tiles["g1"]._on_inspect()
        assert editor._inspect_dialog.opened

    async def test_loading_another_dashboard_closes_the_sheet(self, editor):
        instance_id = editor.add_component(EXPLAINED)
        _tile(editor)
        self._click(editor, instance_id)
        editor._inspect_dialog.placement = "column"
        assert "flowdash-inspecting" in editor._ask_row.css_classes

        editor.load_model(AssetModel(asset_id="other", user_id="u", title="Other", items=[]))

        assert not editor._inspect_dialog.opened
        assert editor._inspect_dialog.body.objects == []
        assert "flowdash-inspecting" not in editor._ask_row.css_classes

    async def test_switching_to_edit_mode_closes_the_sheet(self, editor):
        instance_id = editor.add_component(EXPLAINED)
        _tile(editor)
        self._click(editor, instance_id)
        assert editor._inspect_dialog.opened

        editor.editable = True

        assert not editor._inspect_dialog.opened
        assert editor._inspect_dialog.body.objects == []
        assert "flowdash-inspecting" not in editor._ask_row.css_classes

    async def test_removing_the_inspected_component_closes_the_sheet(self, editor):
        inspected = editor.add_component(EXPLAINED)
        other = editor.add_component(SELECTOR)
        _tile(editor)
        self._click(editor, inspected)

        editor.remove_component(other)
        assert editor._inspect_dialog.opened

        editor.remove_component(inspected)
        assert not editor._inspect_dialog.opened

    async def test_gated_tile_keeps_its_action_and_says_what_it_waits_for(self, editor):
        instance_id = editor.add_component(GATED)
        tile = _tile(editor)
        gated = editor._tile_objects[0]
        assert tile.view is gated
        placeholder, body = gated
        assert placeholder.visible and not body.visible
        assert tile.inspectable

        self._click(editor, instance_id)

        sheet = editor._inspect_dialog
        notice = _shown(sheet)[0]
        assert isinstance(notice, pn.ui.Alert)
        assert notice.severity == "info"
        assert "Waiting for Company" in notice.object
        assert "No value yet" in _texts(sheet)

        editor.graph.get_state(instance_id).company = "ACME"
        self._click(editor, instance_id)

        assert not sheet.select(pn.ui.Alert)
        assert 4 in [pane.object for pane in sheet.select(pn.pane.JSON)]

    async def test_app_passes_the_switch_to_its_editor(self):
        from panel_flowdash.app import FlowDashApp

        registry = normalize_components(COMPONENTS)
        on = FlowDashApp(
            registry=registry,
            store=MemoryAssetStore(),
            editor_options={"inspect_outputs": True},
        )
        off = FlowDashApp(registry=registry, store=MemoryAssetStore())

        assert on._editor.inspect_outputs
        assert not off._editor.inspect_outputs


class TestOutputFailures:
    async def test_failing_output_keeps_last_value_downstream(self, caplog):
        editor = FlowDash({"Demo/inverse": Inverse}, notifications=False)
        src = editor.add_component("Demo/inverse")
        dst = editor.add_component("Demo/inverse")
        assert editor.connect(src, "inverse", dst, "value") is True

        editor.graph.get_state(src).value = 4
        assert editor.graph.get_state(dst).value == 0.25

        editor.graph.get_state(src).value = 0
        assert editor.graph.get_state(src).inverse == 0.25
        assert editor.graph.get_state(dst).value == 0.25
        assert "Output 'inverse' failed" in caplog.text


def _overlay_text(view):
    """The details of a tile's failure overlay and whether it is showing."""
    overlay = next(obj for obj in view.select(pn.Column) if "flowdash-failure" in obj.css_classes)
    return view.details.object, overlay.visible


def _edge_style(editor, edge_id):
    edge = next(e for e in editor._flow.edges if e["id"] == edge_id)
    return edge.get("style")


async def test_failing_async_generator_without_propagation_ends_its_run():
    editor = FlowDash(FAILING_COMPONENTS, notifications=False)
    src = editor.add_component("Demo/gen_inverse")
    state = editor.graph.get_state(src)
    state.value = 4
    await asyncio.sleep(0.05)
    escaped = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _loop, context: escaped.append(context.get("exception")))
    try:
        state.value = 0
        await asyncio.sleep(0.05)
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)

    assert state.inverse == 0
    assert isinstance(editor._output_failures[src]["inverse"], ZeroDivisionError)
    assert escaped == []


def _failing_list_model():
    """A frame wired into a list input through a step its rows cannot take."""
    return AssetModel(
        asset_id="d1",
        user_id="alice",
        title="Failing",
        items=[
            AssetItem(instance_id="src", component_id="Demo/frame"),
            AssetItem(instance_id="lst", component_id="Demo/list"),
        ],
        edges=[
            AssetEdge(
                source="src",
                source_port="frame",
                target="lst",
                target_port="tickers",
                transform=[{"op": "column", "column": "x"}],
            )
        ],
    )


async def test_list_edge_whose_transform_fails_during_load_is_wired():
    """A list input fails as a whole, so it takes an edge whose transform fails on the current value."""
    editor = FlowDash(FAILING_COMPONENTS, notifications=False)
    editor.load_model(_failing_list_model())

    assert editor._unresolved_edges == []
    assert [(e["source"], e["target"]) for e in editor.graph.edges] == [("src", "lst")]


async def test_list_edge_whose_transform_cannot_take_the_value_is_refused():
    """A step refusing the kind of value an output holds is a mismatch, not a failure."""
    editor = FlowDash(FAILING_COMPONENTS, notifications=False)
    src = editor.add_component("Demo/inverse")
    lst = editor.add_component("Demo/list")
    result = editor.connect(src, "inverse", lst, "tickers", [{"op": "column", "column": "x"}])
    assert result == (
        "Transform fails on the current value of 'inverse': Column cannot be applied to a float."
    )
    assert editor.graph.edges == []


@pytest.mark.failures
class TestFailurePropagation:
    @pytest.fixture
    def editor(self):
        return FlowDash(FAILING_COMPONENTS, notifications=False, propagate_failures=True)

    def _chain(self, editor, source="Demo/inverse", target="Demo/inverse"):
        src = editor.add_component(source)
        dst = editor.add_component(target)
        assert editor.connect(src, "inverse", dst, "value") is True
        editor.graph.get_state(src).value = 4
        return src, dst

    async def test_default_is_off_and_adds_no_overlay(self):
        editor = FlowDash({"Demo/inverse": Inverse}, notifications=False)
        assert editor.propagate_failures is False
        assert editor.graph.propagate_failures is False

        editor.add_component("Demo/inverse")

        assert isinstance(editor._tile_objects[0], pn.pane.Markdown)

    async def test_failing_output_reaches_downstream_and_logs_once(self, editor, caplog):
        src, dst = self._chain(editor)
        assert editor.graph.get_state(dst).value == 0.25

        editor.graph.get_state(src).value = 0

        assert isinstance(editor.graph.get_state(src).inverse, param.ReactiveError)
        failed = editor.graph.get_failures(dst).failed
        assert failed["value"].text == "ZeroDivisionError: division by zero"
        assert caplog.text.count("Output 'inverse' failed") == 1

    async def test_typed_input_keeps_its_last_value(self, editor):
        src, dst = self._chain(editor)

        editor.graph.get_state(src).value = 0

        assert editor.graph.get_state(dst).value == 0.25
        assert editor._tile_items and dst in editor.graph.node_ids

    async def test_recovery_replaces_the_failure(self, editor):
        src, dst = self._chain(editor)
        editor.graph.get_state(src).value = 0

        editor.graph.get_state(src).value = 2

        assert editor.graph.get_state(src).inverse == 0.5
        assert editor.graph.get_state(dst).value == 0.5
        assert editor.graph.get_failures(dst).failed == {}

    async def test_async_output_failure_reaches_downstream(self, editor):
        src, dst = self._chain(editor, "Demo/async_inverse")
        await async_wait_until(lambda: editor.graph.get_state(dst).value == 0.25)

        editor.graph.get_state(src).value = 0
        await async_wait_until(lambda: "value" in editor.graph.get_failures(dst).failed)

        assert "ZeroDivisionError" in editor.graph.get_failures(dst).failed["value"].text
        assert editor.graph.get_state(dst).value == 0.25

        editor.graph.get_state(src).value = 5
        await async_wait_until(lambda: editor.graph.get_state(dst).value == 0.2)
        assert editor.graph.get_failures(dst).failed == {}

    async def test_async_generator_failure_reaches_downstream(self, editor):
        src, dst = self._chain(editor, "Demo/gen_inverse")
        await async_wait_until(lambda: editor.graph.get_state(dst).value == 0.25)

        editor.graph.get_state(src).value = 0
        await async_wait_until(lambda: "value" in editor.graph.get_failures(dst).failed)

        assert "ZeroDivisionError" in editor.graph.get_failures(dst).failed["value"].text

        editor.graph.get_state(src).value = 4
        await async_wait_until(lambda: editor.graph.get_failures(dst).failed == {})

    async def test_opted_in_component_receives_the_failure(self, editor):
        src, dst = self._chain(editor, target="Demo/tolerant")

        editor.graph.get_state(src).value = 0

        received = editor.graph.get_state(dst).value
        assert isinstance(received, param.ReactiveError)
        assert editor.graph.get_failures(dst).failed == {}

    async def test_opted_in_component_passes_the_failure_on_through_its_outputs(self, editor):
        src, dst = self._chain(editor, target="Demo/tolerant")
        after = editor.add_component("Demo/inverse")
        assert editor.connect(dst, "echo", after, "value") is True
        assert editor.graph.get_state(after).value == 0.25

        editor.graph.get_state(src).value = 0

        assert editor.graph.get_failures(after).failed["value"].source_id == dst

    async def test_tile_is_covered_by_a_message_naming_the_failure(self, editor):
        src, _ = self._chain(editor)
        view = editor._tile_objects[1]
        assert _overlay_text(view) == ("", False)

        editor.graph.get_state(src).value = 0

        text, visible = _overlay_text(view)
        assert visible
        assert text == escape_markdown(
            "Input 'value' is stale: 'inverse' of 'inverse' failed "
            "(ZeroDivisionError: division by zero)"
        )

        editor.graph.get_state(src).value = 1
        assert _overlay_text(view) == ("", False)

    async def test_opted_in_tile_has_no_message(self, editor):
        src, _ = self._chain(editor, target="Demo/tolerant")
        view = editor._tile_objects[1]

        editor.graph.get_state(src).value = 0

        assert _overlay_text(view)[1] is False

    async def test_failed_edge_and_node_are_marked_on_the_canvas(self, editor):
        src, dst = self._chain(editor)
        (edge_id,) = editor._edge_id_map
        assert _edge_style(editor, edge_id) is None

        editor.graph.get_state(src).value = 0

        assert "danger" in _edge_style(editor, edge_id)["stroke"]
        node = next(n for n in editor._flow.nodes if n["id"] == dst)
        assert "danger" in node["style"]["borderColor"]

        editor.graph.get_state(src).value = 1
        assert _edge_style(editor, edge_id) is None
        node = next(n for n in editor._flow.nodes if n["id"] == dst)
        # Only the card's handle positions are left.
        assert all(key.startswith("--fd-port-") for key in node.get("style") or {})

    async def test_edge_wired_while_failed_is_marked_at_once(self, editor):
        src = editor.add_component("Demo/inverse")
        dst = editor.add_component("Demo/inverse")
        editor.graph.get_state(src).value = 0

        editor.connect(src, "inverse", dst, "value")

        (edge_id,) = editor._edge_id_map
        assert "danger" in _edge_style(editor, edge_id)["stroke"]

    async def test_transformed_failed_edge_stays_dashed(self, editor):
        src, dst = self._chain(editor)
        steps = [{"op": "round", "digits": 2}]
        assert editor.set_edge_transform(src, "inverse", dst, "value", steps) is True
        (edge_id,) = editor._edge_id_map

        editor.graph.get_state(src).value = 0

        style = _edge_style(editor, edge_id)
        assert "danger" in style["stroke"]
        assert style["strokeDasharray"] == "6 3"

    async def test_failing_edge_transform_reaches_the_target(self, editor):
        src = editor.add_component("Demo/inverse")
        dst = editor.add_component("Demo/inverse")
        editor.graph.get_state(src).value = 4
        assert editor.connect(src, "inverse", dst, "value", [{"op": "round", "digits": 1}]) is True
        assert editor.graph.get_state(dst).value == 0.2

        editor.graph.get_state(src).inverse = "text"

        assert "StepInputError" in editor.graph.get_failures(dst).failed["value"].text
        assert editor.graph.get_state(dst).value == 0.2

    async def test_list_input_fails_as_a_whole(self, editor):
        a = editor.add_component("Demo/inverse")
        b = editor.add_component("Demo/inverse")
        lst = editor.add_component("Demo/list")
        editor.connect(a, "inverse", lst, "tickers")
        editor.connect(b, "inverse", lst, "tickers")
        assert editor.graph.get_state(lst).tickers == [1, 1]

        editor.graph.get_state(b).value = 0

        assert editor.graph.get_state(lst).tickers == [1, 1]
        assert editor.graph.get_failures(lst).failed["tickers"].source_id == b

    async def test_failed_handle_shows_the_failure_in_the_value_popup(self, editor):
        src, dst = self._chain(editor)
        editor.graph.get_state(src).value = 0
        shown = []
        editor._show_inspection = lambda key, title, value, position, flow, **kw: shown.append(
            value
        )

        editor._on_handle_clicked(
            {
                "node_id": dst,
                "handle_id": "value",
                "direction": "input",
                "position": {"x": 0, "y": 0},
            },
            editor._flow,
        )

        assert isinstance(shown[0], param.ReactiveError)
        assert isinstance(editor._value_preview(shown[0]), pn.ui.Alert)

    async def test_failure_during_load_marks_the_canvas(self, editor):
        """A failure raised while a dashboard loads reaches nodes and edges still being batched."""
        editor.load_model(_failing_list_model())

        assert "tickers" in editor.graph.get_failures("lst").failed
        node = next(n for n in editor._flow.nodes if n["id"] == "lst")
        assert "danger" in node["style"]["borderColor"]
        (edge,) = editor._flow.edges
        assert "danger" in edge["style"]["stroke"]

    async def test_removing_a_component_releases_its_failure_marks(self, editor):
        _, dst = self._chain(editor)
        failures = editor.graph.get_failures(dst)

        editor.remove_component(dst)

        callbacks = [
            w.fn for ws in failures._param__private.watchers["failed"].values() for w in ws
        ]
        assert not any(getattr(fn, "func", None) == editor._sync_failure_marks for fn in callbacks)

    @staticmethod
    def _failing_source(editor):
        src = editor.add_component("Demo/inverse")
        editor.graph.get_state(src).value = 0
        return src

    async def test_failure_shows_over_the_placeholder_of_a_waiting_input(self, editor):
        src = self._failing_source(editor)
        dst = editor.add_component("Demo/waiting_inverse")
        assert editor.connect(src, "inverse", dst, "value") is True
        view = editor._tile_objects[1]
        gated, overlay = view.objects
        placeholder, body = gated.objects

        assert editor.graph.get_state(dst).value is None
        assert placeholder.visible and not body.visible
        assert overlay.visible
        assert "ZeroDivisionError" in _overlay_text(view)[0]

        editor.graph.get_state(src).value = 2

        assert editor.graph.get_state(dst).value == 0.5
        assert not placeholder.visible and body.visible
        assert _overlay_text(view)[1] is False

    async def test_failure_on_a_handling_input_opens_its_gate(self, editor):
        """A component that handles failures is shown so it can present the failure itself."""
        src = editor.add_component("Demo/inverse")
        dst = editor.add_component("Demo/waiting_tolerant")
        gated, overlay = editor._tile_objects[1].objects
        placeholder, body = gated.objects
        assert placeholder.visible

        assert editor.connect(src, "inverse", dst, "value") is True
        editor.graph.get_state(src).value = 0

        assert isinstance(editor.graph.get_state(dst).value, param.ReactiveError)
        assert not placeholder.visible and body.visible
        assert not overlay.visible

    async def test_inspect_dialog_shows_a_failed_output_as_an_error(self):
        editor = FlowDash(
            FAILING_COMPONENTS, notifications=False, propagate_failures=True, inspect_outputs=True
        )
        src = self._failing_source(editor)
        editor.editable = False
        editor.mode = "dashboard"
        editor._inspect_tiles[src]._on_inspect()

        (alert,) = editor._inspect_dialog.select(pn.ui.Alert)
        assert alert.severity == "error"
        assert "ZeroDivisionError" in alert.objects[0].object

    async def test_unknown_handles_failures_input_is_rejected(self):
        @register(page=False, component=True, handles_failures=["nope"])
        class Typo(Viewer):
            value = param.Parameter()

        with pytest.raises(ValueError, match="unknown inputs: nope"):
            FlowDash({"Demo/typo": Typo}, notifications=False)


def _write_project(tmp_path, section="Analytics"):
    """Write a one-component project.

    Importing a section caches a module bound to this tmp_path for the rest of
    the session, so each test that imports needs its own section name.
    """
    section = tmp_path / section
    section.mkdir()
    (section / "__init__.py").write_text("")
    (section / "selector.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=False, component=True, provides=['company'])\n"
        "def app(config):\n"
        "    return 'selector'\n"
    )


def _write_marker_project(tmp_path, section):
    """Write a two-component project where each module records its own import.

    A module touches ``<tmp_path>/<name>.imported`` at import time, so a test can
    assert which components were actually imported rather than merely which
    specs exist.
    """
    directory = tmp_path / section
    directory.mkdir()
    (directory / "__init__.py").write_text("")
    for name in ("used", "unused"):
        (directory / f"{name}.py").write_text(
            "import pathlib\n"
            "from panel_flowdash import register\n\n"
            f"pathlib.Path({str(tmp_path)!r}, '{name}.imported').touch()\n\n"
            "@register(page=False, component=True, provides=['company'])\n"
            "def app(config):\n"
            f"    return '{name}'\n"
        )
    return f"{section}/used", f"{section}/unused"


def _imported(tmp_path, name):
    return (tmp_path / f"{name}.imported").exists()


class TestScopedLoading:
    """Loading a dashboard must not import components it does not place.

    Importing a module runs its top-level code, so a component doing I/O at
    import time would otherwise tax every dashboard in the project.
    """

    async def test_load_model_imports_only_placed_components(self, tmp_path):
        used, _ = _write_marker_project(tmp_path, "ScopedLoad")
        editor = FlowDash(tmp_path, notifications=False)
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Only used",
            items=[AssetItem(instance_id="n1", component_id=used)],
        )

        editor.load_model(model)

        assert _imported(tmp_path, "used")
        assert not _imported(tmp_path, "unused")
        assert [n["id"] for n in editor._flow.nodes] == ["n1"]

    async def test_load_model_async_imports_only_placed_components(self, tmp_path):
        used, _ = _write_marker_project(tmp_path, "ScopedLoadAsync")
        editor = FlowDash(tmp_path, notifications=False)
        model = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Only used",
            items=[AssetItem(instance_id="n1", component_id=used)],
        )

        await editor.load_model_async(model)

        assert _imported(tmp_path, "used")
        assert not _imported(tmp_path, "unused")
        assert [n["id"] for n in editor._flow.nodes] == ["n1"]

    async def test_empty_dashboard_imports_nothing(self, tmp_path):
        _write_marker_project(tmp_path, "ScopedEmpty")
        editor = FlowDash(tmp_path, notifications=False)

        editor.load_model(AssetModel(asset_id="d1", user_id="alice", title="Empty"))

        assert not _imported(tmp_path, "used")
        assert not _imported(tmp_path, "unused")

    async def test_add_component_imports_only_that_component(self, tmp_path):
        used, _ = _write_marker_project(tmp_path, "ScopedAdd")
        editor = FlowDash(tmp_path, notifications=False)

        editor.add_component(used)

        assert _imported(tmp_path, "used")
        assert not _imported(tmp_path, "unused")

    async def test_add_component_unknown_id_imports_nothing(self, tmp_path):
        _write_marker_project(tmp_path, "ScopedUnknown")
        editor = FlowDash(tmp_path, notifications=False)

        with pytest.raises(KeyError, match="Unknown component"):
            editor.add_component("No/Such")

        assert not _imported(tmp_path, "used")
        assert not _imported(tmp_path, "unused")

    async def test_scoped_load_keeps_full_catalog_available(self, tmp_path):
        """A scoped load must not make the unloaded components unreachable."""
        used, unused = _write_marker_project(tmp_path, "ScopedThenAll")
        editor = FlowDash(tmp_path, notifications=False)
        editor.load_model(
            AssetModel(
                asset_id="d1",
                user_id="alice",
                title="Only used",
                items=[AssetItem(instance_id="n1", component_id=used)],
            )
        )

        instance_id = editor.add_component(unused)

        assert _imported(tmp_path, "unused")
        assert set(editor.component_specs) == ({used, unused} | BUILTIN_COMPONENTS.keys())
        assert instance_id in editor.graph.node_ids
        # The node placed by the scoped load survives the later spec registration.
        assert "n1" in editor.graph.node_ids

    async def test_scoped_load_preserves_edges(self, tmp_path):
        """Registering specs later must not tear down existing wiring."""
        directory = tmp_path / "ScopedEdges"
        directory.mkdir()
        (directory / "__init__.py").write_text("")
        (directory / "src.py").write_text(
            "from panel_flowdash import register\n\n"
            "@register(page=False, component=True, provides=[{'key': 'ticker', 'type': 'str'}])\n"
            "def app(config):\n"
            "    return 'src'\n"
        )
        (directory / "dst.py").write_text(
            "from panel_flowdash import register\n\n"
            "@register(page=False, component=True, requires=[{'key': 'ticker', 'type': 'str'}])\n"
            "def app(config):\n"
            "    return 'dst'\n"
        )
        (directory / "other.py").write_text(
            "from panel_flowdash import register\n\n"
            "@register(page=False, component=True, provides=['company'])\n"
            "def app(config):\n"
            "    return 'other'\n"
        )
        editor = FlowDash(tmp_path, notifications=False)
        editor.load_model(
            AssetModel(
                asset_id="d1",
                user_id="alice",
                title="Wired",
                items=[
                    AssetItem(instance_id="a", component_id="ScopedEdges/src"),
                    AssetItem(instance_id="b", component_id="ScopedEdges/dst"),
                ],
                edges=[
                    AssetEdge(source="a", source_port="ticker", target="b", target_port="ticker")
                ],
            )
        )
        assert len(list(editor.graph.edges)) == 1

        editor.add_component("ScopedEdges/other")

        assert len(list(editor.graph.edges)) == 1
        assert set(editor.graph.node_ids) >= {"a", "b"}


class TestSpecCaching:
    async def test_viewer_specs_do_not_construct_the_component(self):
        """Spec introspection reads the class, so a Viewer's __init__ never runs.

        Constructing every registered Viewer to read its ports would run each
        component's __init__ on every session.
        """
        constructed = []

        class Exploding(Viewer):
            ticker = param.String(default="")

            def __init__(self, **params):
                constructed.append(1)
                super().__init__(**params)

            @param.output(param.String)
            def shouted(self):
                return self.ticker.upper()

            def __panel__(self):
                return self.ticker

        editor = FlowDash({"Demo/exploding": Exploding}, notifications=False)
        spec = editor.component_specs["Demo/exploding"]

        assert not constructed
        assert [p.name for p in spec.outputs] == ["shouted"]
        assert "ticker" in [p.name for p in spec.inputs]

    async def test_spec_is_cached_on_the_registry_entry(self, tmp_path):
        """Entries are shared between sessions, so specs are built once per process."""
        _write_project(tmp_path, section="CachedSpecs")
        registry = normalize_components(tmp_path)

        first = FlowDash(registry, notifications=False)
        spec = first.component_specs["CachedSpecs/selector"]

        second = FlowDash(registry, notifications=False)

        assert second.component_specs["CachedSpecs/selector"] is spec


def _palette_path(editor, component_id):
    for i, section in enumerate(editor._palette.items):
        for j, item in enumerate(section["items"]):
            if item["component_id"] == component_id:
                return [i, j]
    raise AssertionError(f"{component_id} not in palette")


def _drop(editor, component_id=None, *, path=None, position=(10, 20), target=None):
    editor._flow._handle_msg(
        {
            "type": "drop",
            "drop_type": "application/x-flowdash-component",
            "data": {"path": path or _palette_path(editor, component_id), "label": ""},
            "position": {"x": position[0], "y": position[1]},
            "target": target,
        }
    )


class TestPalette:
    async def test_palette_groups_components_by_role(self, editor):
        groups = {g["label"]: g for g in editor._palette.items}
        assert list(groups) == ["Data sources", "Transforms", "Views", "Widgets"]
        assert all(g["draggable"] is False for g in groups.values())
        assert [i["component_id"] for i in groups["Data sources"]["items"]] == [
            SELECTOR,
            *BUILTIN_SOURCES,
        ]
        assert [i["component_id"] for i in groups["Transforms"]["items"]] == [
            SHOUTER,
            *BUILTIN_TRANSFORMS,
        ]
        assert [i["component_id"] for i in groups["Views"]["items"]] == [CHART, *BUILTIN_VIEWS]
        assert all(i["draggable"] for g in groups.values() for i in g["items"])
        assert editor._palette.drag_type in editor._flow.drop_types

    async def test_placed_singleton_is_not_draggable(self):
        editor = FlowDash({SINGLETON: page_header}, notifications=False)
        editor.add_component(SINGLETON)
        views = next(s for s in editor._palette.items if s["label"] == "Views")["items"]
        item = next(i for i in views if i["component_id"] == SINGLETON)
        assert item["draggable"] is False

    async def test_clicking_placed_singleton_does_not_add_it_again(self):
        editor = FlowDash({SINGLETON: page_header}, notifications=False)
        editor.add_component(SINGLETON)
        path = _palette_path(editor, SINGLETON)
        item = editor._palette.items[path[0]]["items"][path[1]]
        editor._palette._process_click({}, tuple(path), item)
        assert len(editor._tile_items) == 1

    async def test_clicking_palette_item_adds_component(self, editor):
        path = _palette_path(editor, CHART)
        item = editor._palette.items[path[0]]["items"][path[1]]
        editor._palette._process_click({}, tuple(path), item)
        assert [i["component_id"] for i in editor._tile_items] == [CHART]

    async def test_drop_on_canvas_adds_component_at_position(self, editor):
        _drop(editor, CHART, position=(120, 80))
        (node,) = editor._flow.nodes
        assert editor._tile_items[0]["component_id"] == CHART
        assert node["position"] == {"x": 120, "y": 80}
        assert editor.graph.edges == []

    async def test_drop_on_input_wires_new_output(self, editor):
        chart = editor.add_component(CHART, position=(500, 100))
        _drop(
            editor,
            SELECTOR,
            target={"node_id": chart, "handle_id": "ticker", "direction": "input"},
        )
        selector = editor._tile_items[1]["instance_id"]
        assert [(e["source"], e["target"]) for e in editor.graph.edges] == [(selector, chart)]
        node = next(n for n in editor._flow.nodes if n["id"] == selector)
        assert node["position"] == {"x": 140, "y": 100}

    async def test_drop_on_output_wires_new_input(self, editor):
        selector = editor.add_component(SELECTOR, position=(0, 0))
        _drop(
            editor,
            CHART,
            target={"node_id": selector, "handle_id": "ticker", "direction": "output"},
        )
        chart = editor._tile_items[1]["instance_id"]
        assert [(e["source"], e["target"]) for e in editor.graph.edges] == [(selector, chart)]
        node = next(n for n in editor._flow.nodes if n["id"] == chart)
        assert node["position"] == {"x": 360, "y": 0}

    async def test_drop_on_incompatible_port_keeps_node_unwired(self):
        @register(page=False, component=True, requires=[{"key": "count", "type": "int"}])
        def counter(config):
            return "counter"

        editor = FlowDash({SELECTOR: ticker_select, "Demo/counter": counter}, notifications=False)
        count = editor.add_component("Demo/counter", position=(500, 0))
        _drop(
            editor, SELECTOR, target={"node_id": count, "handle_id": "count", "direction": "input"}
        )
        assert len(editor._tile_items) == 2
        assert editor.graph.edges == []

    async def test_drop_on_node_body_adds_without_wiring(self, editor):
        chart = editor.add_component(CHART, position=(500, 100))
        _drop(
            editor,
            SELECTOR,
            position=(510, 110),
            target={"node_id": chart, "handle_id": None, "direction": None},
        )
        assert len(editor._tile_items) == 2
        assert editor.graph.edges == []

    async def test_drop_of_section_header_is_ignored(self, editor):
        _drop(editor, path=[0])
        assert editor._tile_items == []

    async def test_dropped_singleton_is_refused_once_placed(self):
        editor = FlowDash({SINGLETON: page_header}, notifications=False)
        editor.add_component(SINGLETON)
        _drop(editor, SINGLETON)
        assert len(editor._tile_items) == 1


def _file_drop(editor, *files):
    editor._flow._handle_msg(
        {
            "type": "drop",
            "drop_type": "Files",
            "data": [
                {
                    "name": name,
                    "type": "application/json",
                    "size": len(content),
                    "content": content,
                }
                for name, content in files
            ],
            "position": {"x": 0, "y": 0},
            "target": None,
        }
    )


def _wired_export():
    source = FlowDash(COMPONENTS, notifications=False)
    src = source.add_component(SELECTOR, position=(10, 20))
    dst = source.add_component(CHART, position=(400, 20))
    source.connect(src, "ticker", dst, "ticker")
    data = source.export_dashboard()
    data["title"] = "Exported"
    data["reference_width"] = 1300
    return data, src, dst


class TestSaveKeepsStoredIdentity:
    async def test_json_import_keeps_the_loaded_creation_id(self, tmp_path):
        editor = FlowDash(
            COMPONENTS, store=JSONFolderAssetStore(tmp_path), user="alice", notifications=False
        )
        editor.new_dashboard("Sales")
        editor.import_dashboard(editor.export_dashboard())
        assert editor.save().revision == 2

    async def test_stale_tab_cannot_replace_recreated_dashboard(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        old = FlowDash(COMPONENTS, store=store, user="alice", notifications=False)
        new = FlowDash(COMPONENTS, store=store, user="alice", notifications=False)
        old.new_dashboard("Sales")
        first = old.save()
        store.delete_asset("alice", first.asset_id)
        new.new_dashboard("Sales")
        new.add_component(next(iter(new.component_specs)))
        replacement = new.save()
        assert replacement.revision == first.revision
        with pytest.raises(AssetConflictError):
            old.save()
        assert store._load_any(replacement.asset_id) == replacement

    @pytest.mark.parametrize("backend", [JSONFolderAssetStore, AssetStore])
    @pytest.mark.parametrize("change", ["rename", "share"])
    async def test_save_detects_metadata_change_during_write(
        self, tmp_path, monkeypatch, backend, change
    ):
        store = backend(tmp_path / "assets")
        editor = FlowDash(COMPONENTS, store=store, user="alice", notifications=False)
        model = editor.new_dashboard("Sales")
        save = store.save_asset
        permission = Permission.from_spec(allow_users=["bob"])

        def interleave(asset):
            if change == "rename":
                store.rename_asset("alice", asset.asset_id, "Quarterly")
            else:
                store.set_permission(asset.asset_id, permission)
            save(asset)

        monkeypatch.setattr(store, "save_asset", interleave)
        with pytest.raises(AssetConflictError):
            editor.save()
        stored = store._load_any(model.asset_id)
        assert (
            stored.title == "Quarterly" if change == "rename" else stored.permission == permission
        )

    async def test_save_does_not_revert_sharing_or_rename_made_elsewhere(self, store_editor):
        store = store_editor.store
        model = store_editor.new_dashboard("Quarterly")
        store.set_permission(model.asset_id, Permission.from_spec(allow_users=["alice", "bob"]))
        store_editor.load_model(store._load_any(model.asset_id))

        store.set_permission(model.asset_id, Permission.from_spec(allow_users=["alice"]))
        store.rename_asset("alice", model.asset_id, "Quarterly (confidential)")
        store_editor.add_component(next(iter(store_editor.component_specs)))
        saved = store_editor.save()

        stored = store._load_any(model.asset_id)
        assert stored.permission.allow_users == frozenset({"alice"})
        assert stored.title == "Quarterly (confidential)"
        assert len(stored.items) == 1
        assert saved.permission == stored.permission
        assert store_editor.dashboard.title == "Quarterly (confidential)"

    async def test_save_after_delete_elsewhere_does_not_restore_previous_owner(self, store_editor):
        store = store_editor.store
        bobs = store.create_asset("bob", "Bob's board")
        store.set_permission(bobs.asset_id, Permission.from_spec(allow_users=["alice"]))
        store_editor.load_model(store._load_any(bobs.asset_id))

        store.delete_asset("bob", bobs.asset_id)
        store_editor.add_component(next(iter(store_editor.component_specs)))
        store_editor.save()

        assert store._load_any(bobs.asset_id).owner == "alice"

    async def test_explicit_title_still_renames(self, store_editor):
        model = store_editor.new_dashboard("Draft")
        store_editor.save(title="Final")
        assert store_editor.store._load_any(model.asset_id).title == "Final"


class TestExportImport:
    async def test_export_omits_identity_and_keeps_contents(self, store_editor):
        store_editor.new_dashboard("Mine")
        src = store_editor.add_component(SELECTOR)
        dst = store_editor.add_component(CHART)
        store_editor.connect(src, "ticker", dst, "ticker")

        data = store_editor.export_dashboard()

        assert not {"asset_id", "user_id", "permission"} & data.keys()
        assert data["title"] == "Mine"
        assert [i["instance_id"] for i in data["items"]] == [src, dst]
        assert data["edges"] == [
            {"source": src, "source_port": "ticker", "target": dst, "target_port": "ticker"}
        ]
        json.dumps(data)

    async def test_import_recreates_canvas(self, editor):
        data, src, dst = _wired_export()
        editor.add_component(SHOUTER)

        editor.import_dashboard(json.dumps(data))

        assert [i["instance_id"] for i in editor._tile_items] == [src, dst]
        assert [(e["source"], e["target"]) for e in editor.graph.edges] == [(src, dst)]
        assert {n["id"]: n["position"] for n in editor._flow.nodes}[dst] == {"x": 400, "y": 20}
        assert editor.to_model().reference_width == 1300
        assert editor.dirty

    async def test_import_keeps_loaded_dashboard_identity(self, store_editor):
        target = store_editor.new_dashboard("Target")
        store_editor.store.set_permission(
            target.asset_id, Permission.from_spec(allow_users=["bob"])
        )
        data, src, _dst = _wired_export()
        data.update(asset_id="other", user_id="mallory", permission={"allow_users": ["x"]})

        model = store_editor.import_dashboard(data)
        store_editor.save()

        assert (model.asset_id, model.user_id, model.title) == (
            target.asset_id,
            "alice",
            "Target",
        )
        saved = store_editor.store.load_asset("alice", target.asset_id)
        assert saved.items[0].instance_id == src
        assert saved.permission.allow_users == frozenset({"bob"})
        assert store_editor.store.load_asset("mallory", "other") is None

    async def test_import_without_dashboard_uses_file_title(self, editor):
        data, _src, _dst = _wired_export()
        model = editor.import_dashboard(data)
        assert (model.title, model.user_id) == ("Exported", editor.user)

    @pytest.mark.parametrize(
        ("data", "match"),
        [
            ("{not json", "Not valid JSON"),
            ('["items"]', "Not a FlowDash dashboard"),
            ({"title": "No items"}, "Not a FlowDash dashboard"),
            ({"items": [{"component_id": SELECTOR}]}, "Malformed"),
            ({"items": [], "settings": "oops"}, "Malformed"),
        ],
    )
    async def test_import_rejects_invalid_data(self, editor, data, match):
        instance = editor.add_component(SELECTOR)
        with pytest.raises(ValueError, match=match):
            editor.import_dashboard(data)
        assert [i["instance_id"] for i in editor._tile_items] == [instance]

    async def test_download_writes_export_under_dashboard_title(self, editor):
        editor.new_dashboard("Sales / Q3 report")
        editor.add_component(SELECTOR)

        content = json.loads(editor._download_callback().read())

        assert content == editor.export_dashboard()
        assert editor._download_button.filename == "Sales_Q3_report.json"


class TestFileDrop:
    async def test_canvas_accepts_file_drops(self, editor):
        assert "Files" in editor._flow.drop_types

    async def test_drop_on_empty_canvas_loads_file(self, editor):
        data, src, dst = _wired_export()
        _file_drop(editor, ("notes.txt", "hi"), ("dash.json", json.dumps(data)))
        await async_wait_until(lambda: len(editor._tile_items) == 2)
        assert [(e["source"], e["target"]) for e in editor.graph.edges] == [(src, dst)]
        assert editor.dirty
        assert not editor._import_dialog.open

    async def test_drop_on_populated_canvas_asks_first(self, editor):
        existing = editor.add_component(SHOUTER)
        data, src, _dst = _wired_export()
        _file_drop(editor, ("dash.json", json.dumps(data)))
        await async_wait_until(lambda: editor._import_dialog.open)

        assert "dash.json" in editor._import_message.object
        assert [i["instance_id"] for i in editor._tile_items] == [existing]

        confirm = editor._import_dialog.actions[-1]
        confirm.clicks += 1
        await async_wait_until(lambda: editor._tile_items[0]["instance_id"] == src)
        assert not editor._import_dialog.open

    async def test_cancelled_drop_keeps_canvas(self, editor):
        existing = editor.add_component(SHOUTER)
        data, _src, _dst = _wired_export()
        _file_drop(editor, ("dash.json", json.dumps(data)))
        cancel = editor._import_dialog.actions[-2]
        cancel.clicks += 1
        await asyncio.sleep(0.05)
        assert not editor._import_dialog.open
        assert editor._pending_import is None
        assert [i["instance_id"] for i in editor._tile_items] == [existing]

    @pytest.mark.parametrize("files", [[("notes.txt", "{}")], [("dash.json", "{broken")]])
    async def test_unusable_drop_is_ignored(self, editor, files):
        existing = editor.add_component(SHOUTER)
        _file_drop(editor, *files)
        await asyncio.sleep(0.05)
        assert not editor._import_dialog.open
        assert [i["instance_id"] for i in editor._tile_items] == [existing]

    async def test_drop_keeps_components_the_editor_lacks(self):
        data, src, dst = _wired_export()
        editor = FlowDash({SELECTOR: ticker_select}, notifications=False)
        _file_drop(editor, ("dash.json", json.dumps(data)))
        await async_wait_until(lambda: len(editor._tile_items) == 2)
        assert editor._tile_items[0]["instance_id"] == src
        assert "placeholder" in editor._tile_items[1]
        assert editor.graph.edges == []
        assert [(e.source, e.target) for e in editor.to_model().edges] == [(src, dst)]


class BrandSettings(DashboardSettings):
    """An application's own dashboard-wide values."""

    accent = param.String(default="blue")
    density = param.Integer(default=1, bounds=(0, 3))


class FakeTimer:
    """Stands in for the object ``pn.state.add_periodic_callback`` returns."""

    def __init__(self, callback, period):
        self.callback = callback
        self.period = period
        self.stopped = False

    def stop(self):
        self.stopped = True


@pytest.fixture
def timers(monkeypatch):
    created = []

    def add_periodic_callback(callback, period=500, **_):
        created.append(FakeTimer(callback, period))
        return created[-1]

    monkeypatch.setattr(pn.state, "add_periodic_callback", add_periodic_callback)
    return created


# Every setting a dashboard saves, at its default, pinned whole because it is the stored format.
_DEFAULT_SETTINGS = {
    "compact_rows": False,
    "controls_position": "top",
    "description": "",
    "header_layout": "compact",
    "node_previews": False,
    "refresh_enabled": False,
    "refresh_period": 0,
    "tile_cards": True,
    "tile_titles": False,
    "viewers_can_inspect": False,
    "viewers_run_models": False,
}


def _dashboard(settings=None, asset_id="d1"):
    return AssetModel(asset_id=asset_id, user_id="alice", title=asset_id, settings=settings or {})


class TestDashboardSettings:
    async def test_period_is_bounded(self, editor):
        with pytest.raises(ValueError, match="at least 0"):
            editor.settings.refresh_period = -1

    async def test_settings_class_extends_the_settings(self):
        editor = FlowDash(COMPONENTS, notifications=False, settings_class=BrandSettings)
        assert isinstance(editor.settings, BrandSettings)
        assert editor.settings.accent == "blue"
        assert editor.settings.refresh_period == 0

    async def test_settings_class_must_extend_the_builtin_one(self):
        with pytest.raises(ValueError, match="subclass of DashboardSettings"):
            FlowDash(COMPONENTS, notifications=False, settings_class=dict)

    async def test_editors_do_not_share_settings(self):
        first, second = FlowDash(notifications=False), FlowDash(notifications=False)
        first.settings.refresh_period = 7
        assert second.settings.refresh_period == 0

    async def test_loading_applies_stored_values(self):
        editor = FlowDash(COMPONENTS, notifications=False, settings_class=BrandSettings)
        editor.load_model(_dashboard({"refresh_period": 15, "accent": "red", "density": 2}))
        assert editor.settings.refresh_period == 15
        assert editor.settings.accent == "red"
        assert editor.settings.density == 2

    async def test_missing_keys_take_the_default_not_the_previous_dashboards_value(self):
        editor = FlowDash(COMPONENTS, notifications=False, settings_class=BrandSettings)
        editor.load_model(_dashboard({"refresh_period": 15, "accent": "red"}, "a"))
        editor.load_model(_dashboard({"accent": "green"}, "b"))
        assert editor.settings.refresh_period == 0
        assert editor.settings.accent == "green"

    async def test_unknown_keys_are_ignored_with_a_debug_log(self, editor, caplog):
        with caplog.at_level(logging.DEBUG, logger="panel_flowdash"):
            editor.load_model(_dashboard({"refresh_period": 3, "retired": True, "name": "x"}))
        assert editor.settings.refresh_period == 3
        assert "unknown dashboard setting 'retired'" in caplog.text
        assert "unknown dashboard setting 'name'" in caplog.text
        assert not hasattr(editor.settings, "retired")

    async def test_unknown_keys_survive_a_save(self, editor):
        editor.load_model(_dashboard({"refresh_period": 3, "retired": True}))
        assert editor.save().settings == {
            **_DEFAULT_SETTINGS,
            "refresh_enabled": True,
            "refresh_period": 3,
            "retired": True,
        }

    async def test_rejected_value_falls_back_to_the_default(self, editor, caplog):
        editor.load_model(_dashboard({"refresh_period": 9}, "a"))
        with caplog.at_level(logging.WARNING, logger="panel_flowdash"):
            editor.load_model(_dashboard({"refresh_period": -5}, "b"))
        assert editor.settings.refresh_period == 0
        assert "refresh_period" in caplog.text

    async def test_loading_does_not_mark_the_dashboard_dirty(self, editor):
        editor.load_model(_dashboard({"refresh_period": 15}))
        assert not editor.dirty

    async def test_changing_a_setting_marks_the_dashboard_dirty(self, editor):
        editor.load_model(_dashboard())
        editor.settings.refresh_period = 20
        assert editor.dirty

    async def test_saving_writes_the_current_values(self):
        editor = FlowDash(
            COMPONENTS,
            notifications=False,
            store=MemoryAssetStore(),
            user="alice",
            settings_class=BrandSettings,
        )
        model = editor.new_dashboard("Live")
        editor.settings.param.update(refresh_period=45, accent="red")
        saved = editor.save()
        assert saved.settings == {
            **_DEFAULT_SETTINGS,
            "refresh_period": 45,
            "accent": "red",
            "density": 1,
        }
        assert editor.store.load_asset("alice", model.asset_id).settings == saved.settings
        assert not editor.dirty

    async def test_settings_round_trip_through_a_store(self):
        store = MemoryAssetStore()
        writer = FlowDash(notifications=False, store=store, user="alice")
        model = writer.new_dashboard("Live")
        writer.settings.refresh_period = 60
        writer.save()
        reader = FlowDash(notifications=False, store=store, user="alice")
        reader.load(model.asset_id)
        assert reader.settings.refresh_period == 60

    async def test_new_dashboard_starts_from_defaults(self, store_editor):
        store_editor.load_model(_dashboard({"refresh_period": 15}))
        store_editor.new_dashboard("Fresh")
        assert store_editor.settings.refresh_period == 0
        assert not store_editor.settings.refresh_enabled
        assert not store_editor.dirty

    @pytest.mark.parametrize(
        ("stored", "enabled"),
        [
            ({}, False),
            ({"refresh_period": 0}, False),
            ({"refresh_period": 900}, True),
            ({"refresh_enabled": False, "refresh_period": 900}, False),
            ({"refresh_enabled": True, "refresh_period": 0}, True),
        ],
    )
    async def test_refresh_is_on_for_saved_dashboards_with_a_period(self, editor, stored, enabled):
        editor.load_model(_dashboard(stored))
        assert editor.settings.refresh_enabled is enabled
        assert not editor.dirty

    async def test_refresh_enabled_round_trips_through_a_store(self):
        store = MemoryAssetStore()
        writer = FlowDash(notifications=False, store=store, user="alice")
        model = writer.new_dashboard("Live")
        writer.settings.refresh_enabled = True
        writer.save()
        reader = FlowDash(notifications=False, store=store, user="alice")
        reader.load(model.asset_id)
        assert reader.settings.refresh_enabled
        assert reader.settings.refresh_period == 0

    async def test_export_and_import_carry_the_settings(self, editor):
        editor.load_model(_dashboard({"refresh_period": 15}))
        data = editor.export_dashboard()
        assert data["settings"] == {
            **_DEFAULT_SETTINGS,
            "refresh_enabled": True,
            "refresh_period": 15,
        }
        other = FlowDash(COMPONENTS, notifications=False)
        other.import_dashboard(data)
        assert other.settings.refresh_period == 15
        assert other.dirty

    async def test_settings_are_in_place_before_components_are_created(self):
        seen = []

        @register(page=False, component=True)
        class ReadsSettings(Viewer):
            def __init__(self, **params):
                super().__init__(**params)
                seen.append(current_dashboard().settings.refresh_period)

            def __panel__(self):
                return "x"

        editor = FlowDash({"Demo/reads": ReadsSettings}, notifications=False)
        model = _dashboard({"refresh_period": 8})
        model.items = [AssetItem(instance_id="n1", component_id="Demo/reads")]
        editor.load_model(model)
        assert seen == [8]


class TestSettingsForm:
    async def test_form_is_generated_from_the_settings(self):
        editor = FlowDash(COMPONENTS, notifications=False, settings_class=BrandSettings)
        form = editor._settings_view._extra_form
        assert set(form._widgets) == {
            "compact_rows",
            "controls_position",
            "header_layout",
            "node_previews",
            "tile_cards",
            "tile_titles",
            "viewers_run_models",
            "accent",
            "density",
        }

    async def test_form_edits_the_settings_on_save(self, editor):
        editor._settings_dialog.open = True
        editor._settings_view._custom_period.value = 12
        assert editor.settings.refresh_period == 0
        editor._settings_view._save_button.clicks += 1
        assert editor.settings.refresh_period == 12
        assert editor.dirty

    async def test_form_follows_a_loaded_dashboard(self, editor):
        editor.load_model(_dashboard({"refresh_period": 33}))
        editor._settings_dialog.open = True
        assert editor._settings_view._custom_period.value == 33

    async def test_button_opens_the_dialog(self, editor):
        assert not editor._settings_dialog.open
        editor._settings_button.clicks += 1
        assert editor._settings_dialog.open

    async def test_button_is_in_the_toolbar(self, editor):
        assert editor._settings_button in editor._dashboard_bar.shown(
            editor._dashboard_bar._actions
        )

    async def test_button_is_disabled_when_the_dashboard_cannot_be_saved(self, editor):
        assert not editor._settings_button.disabled
        editor.read_only = True
        assert editor._settings_button.disabled

    async def test_button_opens_the_general_section(self, editor):
        editor._settings_view.section = "refresh"
        editor._settings_button.clicks += 1
        assert editor._settings_view.section == "general"

    async def test_view_mode_offers_settings_in_the_overflow_menu(self, editor):
        editor.editable = False
        assert editor._settings_button not in editor._dashboard_bar.shown(
            editor._dashboard_bar._actions
        )
        _click_overflow(editor, "Settings")
        assert editor._settings_dialog.open

    async def test_tile_settings_are_switches(self, editor):
        widgets = editor._settings_view._extra_form._widgets
        assert isinstance(widgets["tile_cards"], pn.ui.Switch)
        assert isinstance(widgets["tile_titles"], pn.ui.Switch)
        assert widgets["tile_cards"].label == "Frame tiles"
        assert widgets["tile_titles"].label == "Show tile titles"

    async def test_tile_titles_need_frames(self, editor):
        editor.settings.tile_cards = False
        editor._settings_dialog.open = True
        widgets = editor._settings_view._extra_form._widgets
        assert widgets["tile_titles"].disabled
        widgets["tile_cards"].value = True
        assert not widgets["tile_titles"].disabled

    async def test_tile_settings_apply_on_save(self, editor):
        editor._settings_dialog.open = True
        editor._settings_view._extra_form._widgets["tile_cards"].value = False
        assert editor.settings.tile_cards
        editor._settings_view._save_button.clicks += 1
        assert not editor.settings.tile_cards


class TestRefreshTimer:
    async def test_starts_for_a_dashboard_with_a_period(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}))
        assert [t.period for t in timers] == [5000]

    async def test_not_started_without_a_period(self, editor, timers):
        editor.load_model(_dashboard())
        assert timers == []

    async def test_not_started_without_a_dashboard(self, editor, timers):
        editor.settings.refresh_period = 5
        assert timers == []

    async def test_tick_triggers_refresh(self, editor, timers):
        fired = []
        editor.param.watch(fired.append, "refresh")
        editor.load_model(_dashboard({"refresh_period": 5}))
        timers[0].callback()
        timers[0].callback()
        assert len(fired) == 2

    async def test_period_change_restarts_the_callback(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}))
        editor.settings.refresh_period = 2.5
        assert [t.period for t in timers] == [5000, 2500]
        assert [t.stopped for t in timers] == [True, False]

    async def test_zero_stops_it(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}))
        editor.settings.refresh_period = 0
        assert [t.stopped for t in timers] == [True]
        editor.settings.refresh_period = 3
        assert [t.period for t in timers] == [5000, 3000]

    async def test_reloading_with_the_same_period_keeps_one_callback(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}, "a"))
        editor.load_model(_dashboard({"refresh_period": 5}, "b"))
        assert len(timers) == 1
        assert not timers[0].stopped

    async def test_loading_a_dashboard_with_another_period_restarts(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}, "a"))
        editor.load_model(_dashboard({"refresh_period": 9}, "b"))
        assert [t.period for t in timers] == [5000, 9000]
        assert [t.stopped for t in timers] == [True, False]

    async def test_loading_a_dashboard_without_a_period_stops_it(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}, "a"))
        editor.load_model(_dashboard({}, "b"))
        assert [t.stopped for t in timers] == [True]

    async def test_leaving_the_dashboard_stops_it(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}))
        editor.dashboard = None
        assert timers[0].stopped

    async def test_new_dashboard_stops_it(self, store_editor, timers):
        store_editor.load_model(_dashboard({"refresh_period": 5}))
        store_editor.new_dashboard("Fresh")
        assert timers[0].stopped

    async def test_ending_the_session_stops_it(self, timers):
        doc, session_context = _session_doc()
        with set_curdoc(doc):
            editor = FlowDash(COMPONENTS, notifications=False)
            editor.dashboard = _dashboard()
            editor.settings.param.update(refresh_enabled=True, refresh_period=5)
            editor._sync_refresh_timer()
        assert len(timers) == 1
        for callback in doc.session_destroyed_callbacks:
            callback(session_context)
        assert timers[0].stopped

    async def test_dispose_stops_it(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}))
        editor.dispose()
        assert timers[0].stopped
        editor.settings.refresh_period = 6
        assert [t.period for t in timers] == [5000, 6000]

    async def test_not_started_while_refresh_is_off(self, editor, timers):
        editor.load_model(_dashboard({"refresh_enabled": False, "refresh_period": 5}))
        assert editor.settings.refresh_period == 5
        assert timers == []

    async def test_turning_refresh_off_and_on_stops_and_restarts_it(self, editor, timers):
        editor.load_model(_dashboard({"refresh_period": 5}))
        editor.settings.refresh_enabled = False
        assert [t.stopped for t in timers] == [True]
        editor.settings.refresh_enabled = True
        assert [t.period for t in timers] == [5000, 5000]
        assert not timers[1].stopped

    async def test_waits_for_the_page_to_load(self, editor, timers, monkeypatch):
        deferred = []
        monkeypatch.setattr(pn.state, "onload", deferred.append)
        editor.load_model(_dashboard({"refresh_period": 5}))
        assert timers == []
        for callback in deferred:
            callback()
        assert len(timers) == 1


class TestRefreshButton:
    async def test_click_fires_refresh(self, editor):
        fired = []
        editor.param.watch(fired.append, "refresh")
        editor._refresh_button.clicks += 1
        assert len(fired) == 1

    async def test_click_updates_the_indicator(self, editor):
        bar = editor._dashboard_bar
        bar.refresh_text = ""
        editor._refresh_button.clicks += 1
        assert re.fullmatch(r"Refreshed \d\d:\d\d", bar.refresh_text)
        assert editor._refresh_button.description.startswith("Refresh now. Refreshed ")

    async def test_loading_a_dashboard_stamps_the_indicator(self, editor):
        bar = editor._dashboard_bar
        bar.refresh_text = ""
        editor.load_model(_dashboard())
        assert bar.refresh_text.startswith("Refreshed ")

    async def test_view_mode_shows_refresh_in_the_bar(self, editor):
        editor.settings.refresh_enabled = True
        editor.editable = False
        bar = editor._dashboard_bar
        assert editor._refresh_button in bar.shown(bar._actions)
        assert editor._canvas_area.objects[:2] == [
            editor._view_controls.__panel__(),
            editor._tile_grid,
        ]

    @pytest.mark.parametrize("mode", ["wiring", "dashboard"])
    async def test_edit_mode_has_no_refresh(self, editor, mode):
        editor.mode = mode
        assert editor._refresh_button not in editor._dashboard_bar.shown(
            editor._dashboard_bar._actions
        )

    async def test_view_mode_has_no_refresh_until_the_dashboard_enables_it(self, editor):
        editor.new_dashboard("Plant")
        editor.editable = False
        bar = editor._dashboard_bar
        assert bar.refresh_button not in bar.shown(bar._actions)
        assert bar.refresh_period not in bar.shown(bar._actions)
        editor.settings.refresh_enabled = True
        assert bar.shown(bar._actions).index(bar.refresh_period) == (
            bar.shown(bar._actions).index(bar.refresh_button) + 1
        )
        editor.settings.refresh_enabled = False
        assert bar.refresh_button not in bar.shown(bar._actions)

    async def test_edit_mode_refreshes_from_the_overflow_menu(self, editor):
        fired = []
        editor.param.watch(fired.append, "refresh")
        actions = [i["action"] for i in editor._dashboard_bar._overflow_items() if i]
        assert actions.count("refresh") == 1
        editor._dashboard_bar._on_overflow({"action": "refresh"})
        assert len(fired) == 1

    async def test_refresh_returns_to_view_mode_after_editing(self, editor):
        editor.settings.refresh_enabled = True
        editor.editable = False
        editor.editable = True
        editor.editable = False
        assert (
            editor._dashboard_bar.shown(editor._dashboard_bar._actions).count(
                editor._refresh_button
            )
            == 1
        )


class Subscriber(Viewer):
    """A Viewer re-fetching when the dashboard refreshes."""

    calls: ClassVar[list] = []

    def __init__(self, **params):
        super().__init__(**params)
        dashboard = current_dashboard()
        self._text = pn.pane.Markdown(pn.bind(self._fetch, dashboard.param.refresh))

    def _fetch(self, _refresh):
        Subscriber.calls.append(_refresh)
        return f"fetch {len(Subscriber.calls)}"

    def __panel__(self):
        return self._text


def make_function_component():
    captured = []

    def func_component():
        captured.append(current_dashboard())
        return "func"

    return func_component, captured


class TestCurrentDashboard:
    async def test_none_outside_a_dashboard(self):
        assert current_dashboard() is None

    async def test_viewer_sees_its_editor_while_it_is_created(self):
        seen = []

        class Probe(Viewer):
            def __init__(self, **params):
                super().__init__(**params)
                seen.append(current_dashboard())

            def __panel__(self):
                return "probe"

        editor = FlowDash({"Demo/probe": Probe}, notifications=False)
        editor.add_component("Demo/probe")
        assert seen == [editor]
        assert seen[0].settings is editor.settings
        assert current_dashboard() is None

    async def test_function_component_sees_its_editor(self):
        func, captured = make_function_component()
        editor = FlowDash({"Demo/func": func}, notifications=False)
        editor.add_component("Demo/func")
        assert captured == [editor]

    async def test_each_editor_gives_its_own_components_their_own_context(self):
        func, captured = make_function_component()
        first = FlowDash({"Demo/func": func}, notifications=False)
        second = FlowDash({"Demo/func": func}, notifications=False)
        second.add_component("Demo/func")
        first.add_component("Demo/func")
        assert captured == [second, first]

    async def test_context_is_released_when_creation_fails(self):
        class Broken(Viewer):
            def __init__(self, **params):
                raise RuntimeError("boom")

        editor = FlowDash({"Demo/broken": Broken}, notifications=False)
        with pytest.raises(RuntimeError, match="boom"):
            editor.add_component("Demo/broken")
        assert current_dashboard() is None

    async def test_later_calls_in_a_session_find_the_sessions_editor(self):
        doc = Document()
        pn.state.curdoc = doc
        try:
            editor = FlowDash(notifications=False)
            assert current_dashboard() is editor
        finally:
            pn.state.curdoc = None
        assert current_dashboard() is None

    async def test_viewer_rebinds_on_refresh(self):
        Subscriber.calls.clear()
        editor = FlowDash({"Demo/sub": Subscriber}, notifications=False)
        editor.add_component("Demo/sub")
        pane = editor._tile_objects[0]
        assert pane.object == "fetch 1"
        editor._refresh_button.clicks += 1
        assert pane.object == "fetch 2"
        editor.param.trigger("refresh")
        assert pane.object == "fetch 3"


class Watcher(Viewer):
    """A Viewer subscribing with explicit watchers on the editor and its settings."""

    refreshes: ClassVar[list] = []
    changes: ClassVar[list] = []

    def __init__(self, **params):
        super().__init__(**params)
        dashboard = current_dashboard()
        dashboard.param.watch(lambda event: Watcher.refreshes.append(event.new), "refresh")
        dashboard.settings.param.watch(
            lambda event: Watcher.changes.append(event.new), "refresh_period"
        )

    def __panel__(self):
        return "watcher"


class GatedWatcher(Watcher):
    """A Watcher behind a required input, so its tile is gated by a placeholder."""

    company = param.String(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )

    def __panel__(self):
        return pn.pane.Markdown(pn.bind("watching {}".format, self.param.company))


class TestSubscriptionLifetime:
    @pytest.fixture
    def editor(self):
        Watcher.refreshes.clear()
        Watcher.changes.clear()
        Subscriber.calls.clear()
        return FlowDash({"Demo/watch": Watcher, "Demo/sub": Subscriber}, notifications=False)

    async def test_subscriptions_stay_while_the_component_is_placed(self, editor):
        editor.add_component("Demo/watch")
        editor.param.trigger("refresh")
        editor.settings.refresh_period = 4
        assert (len(Watcher.refreshes), len(Watcher.changes)) == (1, 1)

    async def test_removing_a_component_ends_its_subscriptions(self, editor):
        node = editor.add_component("Demo/watch")
        sub = editor.add_component("Demo/sub")
        editor.remove_component(node)
        editor.remove_component(sub)
        editor.param.trigger("refresh")
        editor.settings.refresh_period = 4
        assert Watcher.refreshes == []
        assert Watcher.changes == []
        assert len(Subscriber.calls) == 1  # the fetch when it was created

    async def test_only_the_removed_components_subscriptions_end(self, editor):
        gone = editor.add_component("Demo/watch")
        editor.add_component("Demo/watch")
        editor.remove_component(gone)
        editor.param.trigger("refresh")
        assert len(Watcher.refreshes) == 1

    async def test_switching_dashboard_ends_the_previous_ones_subscriptions(self, editor):
        editor.add_component("Demo/watch")
        editor.load_model(_dashboard())
        editor.param.trigger("refresh")
        assert Watcher.refreshes == []

    async def test_loading_a_dashboard_does_not_hand_its_settings_to_the_previous_one(
        self, editor
    ):
        editor.add_component("Demo/watch")
        editor.load_model(_dashboard({"refresh_period": 9}))
        assert Watcher.changes == []
        assert editor.settings.refresh_period == 9

    async def test_gated_component_keeps_its_placeholder_and_subscriptions_until_removed(self):
        Watcher.refreshes.clear()
        editor = FlowDash({"Demo/gated": GatedWatcher}, notifications=False)
        node = editor.add_component("Demo/gated")
        assert current_dashboard() is None
        editor.param.trigger("refresh")
        assert len(Watcher.refreshes) == 1

        editor.remove_component(node)
        editor.param.trigger("refresh")
        assert len(Watcher.refreshes) == 1
        assert node not in editor._component_wiring

    async def test_clearing_the_canvas_ends_subscriptions(self, editor):
        editor.add_component("Demo/watch")
        editor.clear()
        editor.param.trigger("refresh")
        assert Watcher.refreshes == []

    async def test_a_component_that_fails_to_load_leaves_nothing_behind(self, editor):
        class Failing(Viewer):
            def __init__(self, **params):
                super().__init__(**params)
                current_dashboard().param.watch(
                    lambda event: Watcher.refreshes.append(1), "refresh"
                )
                raise RuntimeError("boom")

        entry = normalize_components({"Demo/failing": Failing})["Demo/failing"]
        editor._registry = editor._registry.extended([entry], "demo", "the test")
        editor._component_entries = editor._registry.filter(lambda e: e.metadata.component)
        editor.ensure_components_loaded(["Demo/failing"])
        with pytest.raises(RuntimeError, match="boom"):
            editor.add_component("Demo/failing")
        editor.param.trigger("refresh")
        assert Watcher.refreshes == []


class TestComponentExtensionDeduplication:
    @pytest.mark.parametrize("builtins", [True, False])
    def test_server_defers_only_lazy_safe_extensions(self, builtins):
        """An empty session list keeps globally loaded models out of this page's bundle."""
        from panel.io.resources import extension_declared
        from panel.models.ace import AcePlot
        from panel.models.tabulator import DataTabulator
        from panel.models.vega import VegaPlot

        doc, session = _session_doc()
        session.server_context = object()
        with set_curdoc(doc), pn.config.set(lazy_resources=True, notifications=False):
            editor = FlowDash({}, include_builtin_components=builtins, notifications=False)
            try:
                assert pn.state._extensions_[doc] == (["deckgl"] if builtins else [])
                assert not extension_declared(VegaPlot)
                assert not extension_declared(DataTabulator)
                assert not extension_declared(AcePlot)
            finally:
                editor.dispose()

    @pytest.mark.parametrize("mode", ["strict", "panel-inline", "bokeh-inline", "inline"])
    def test_server_loads_extensions_before_bundling(self, mode):
        """Inline settings must take effect even before Panel updates its resource mode."""
        from bokeh.settings import settings
        from panel.io.resources import set_resource_mode

        doc, session = _session_doc()
        session.server_context = object()
        with (
            set_curdoc(doc),
            pn.config.set(lazy_resources=mode != "strict", inline=mode == "panel-inline"),
            set_resource_mode("inline" if mode == "inline" else "server"),
        ):
            if mode == "bokeh-inline":
                settings.resources.set_value("inline")
            editor = FlowDash({}, notifications=False)
            try:
                declared = pn.state._extensions_[doc]
                assert {"codeeditor", "deckgl", "tabulator", "vega"} <= set(declared)
            finally:
                editor.dispose()

    def test_server_keeps_explicit_extensions(self):
        """Both pn.extension and project declarations take precedence over lazy loading."""

        @register(component=True, page=False, extensions=["tabulator"])
        class CustomTable(Viewer):
            def __panel__(self):
                return pn.ui.Tabulator(pd.DataFrame({"value": [1]}))

        doc, session = _session_doc()
        session.server_context = object()
        with set_curdoc(doc), pn.config.set(lazy_resources=True):
            pn.extension("vega")
            editor = FlowDash({"Test/table": CustomTable}, notifications=False)
            try:
                declared = pn.state._extensions_[doc]
                assert declared.count("vega") == 1
                assert declared.count("tabulator") == 1
                assert "codeeditor" not in declared
            finally:
                editor.dispose()

    def test_load_component_extensions_dedupes_and_tracks_curdoc(self, monkeypatch):
        """Repeated FlowDash sessions register curdoc extensions without growing _loaded_extensions."""
        from bokeh.core.has_props import _default_resolver
        from bokeh.resources import Resources
        from panel.config import panel_extension
        from panel.io.resources import bundle_resources, extension_declared, set_resource_mode
        from panel.models.ace import AcePlot
        from panel.models.tabulator import DataTabulator
        from panel.reactive import ReactiveHTMLMetaclass

        monkeypatch.setattr(panel_extension, "_loaded_extensions", [])
        monkeypatch.setattr(ReactiveHTMLMetaclass, "_loaded_extensions", set())

        calls: list[tuple[str, ...]] = []
        orig_ext = pn.extension

        def spy_ext(*args, **kwargs):
            calls.append(args)
            return orig_ext(*args, **kwargs)

        monkeypatch.setattr(pn, "extension", spy_ext)
        monkeypatch.setattr(pn.config, "notifications", True)

        editors = []
        docs: list[Document] = []
        probe = Document()
        with set_curdoc(probe):
            orig_ext()
        # Panel 1.12 records notifications itself on every extension call; earlier versions don't.
        baseline = list(panel_extension._loaded_extensions)
        pn.state._extensions_.pop(probe, None)
        expected_exts = ["codeeditor", "deckgl", "tabulator", "vega", *baseline]
        expected_doc_exts = [*expected_exts, *({"notifications"} - set(expected_exts))]
        monkeypatch.setattr(panel_extension, "_loaded_extensions", [])
        try:
            doc1 = Document()
            docs.append(doc1)
            with set_curdoc(doc1):
                editors.append(FlowDash({}, notifications=False))
                assert len(calls) == 1
                loaded = list(panel_extension._loaded_extensions)
                assert loaded == expected_exts
                assert pn.state._extensions_[doc1] == expected_doc_exts

                # Second FlowDash on the same Document must not re-call pn.extension or append duplicates.
                editors.append(FlowDash({}, notifications=False))
                assert len(calls) == 1
                assert panel_extension._loaded_extensions == loaded
                assert pn.state._extensions_[doc1] == expected_doc_exts

            # New Document session gets curdoc extensions registered without duplicating _loaded_extensions.
            doc2 = Document()
            docs.append(doc2)
            with set_curdoc(doc2):
                editors.append(FlowDash({}, notifications=False))
                assert len(calls) == 1
                assert panel_extension._loaded_extensions == loaded
                assert pn.state._extensions_[doc2] == expected_doc_exts
                assert extension_declared(DataTabulator)
                assert extension_declared(AcePlot)
                tab = pn.widgets.Tabulator(pd.DataFrame({"a": [1]}))
                with set_resource_mode("cdn"):
                    bundle = bundle_resources([tab.get_root(doc2)], Resources(mode="cdn"))
                assert any("tabulator" in str(url) for url in bundle.js_files)

            # Headless (no curdoc) repeat calls must not duplicate _loaded_extensions.
            with set_curdoc(None):
                editors.append(FlowDash({}, notifications=False))
                assert len(calls) == 1
                assert panel_extension._loaded_extensions == loaded
        finally:
            for ed in editors:
                ed.dispose()
            for doc in docs:
                pn.state._extensions_.pop(doc, None)
            assert "panel.models.tabulator.DataTabulator" in _default_resolver.known_models

    def test_load_component_extensions_falls_back_when_panel_internals_missing(self, monkeypatch):
        """Missing Panel private attributes fall back to pn.extension(*extensions) instead of failing."""
        from panel.config import panel_extension

        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(pn, "extension", lambda *args, **kwargs: calls.append(args))
        monkeypatch.delattr(panel_extension, "_loaded_extensions")

        editor = FlowDash({}, notifications=False)
        try:
            assert calls == [("codeeditor", "deckgl", "tabulator", "vega")]
        finally:
            editor.dispose()

    def test_load_component_extensions_falls_back_when_state_extensions_missing(self, monkeypatch):
        """Missing pn.state._extensions_ falls back to pn.extension(*extensions) during curdoc tracking."""
        editor = FlowDash({}, notifications=False)
        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(pn, "extension", lambda *args, **kwargs: calls.append(args))
        monkeypatch.delattr(type(pn.state), "_extensions_")

        doc = Document()
        try:
            with set_curdoc(doc):
                editor._load_component_extensions()
            assert calls == [("codeeditor", "deckgl", "tabulator", "vega")]
        finally:
            editor.dispose()


class TestHiddenChromeIsMadeOnFirstUse:
    async def test_a_desktop_editor_makes_no_phone_sheets_until_it_is_on_a_phone(self, editor):
        assert not editor._phone_sheets_built
        assert list(editor._sheet_host) == []
        editor._on_phone_changed(True)
        assert editor._add_button.visible
        assert list(editor._sheet_host) == [
            editor._add_button,
            editor._layout_button,
            editor._palette_sheet,
            editor._layout_sheet,
            editor._inspector_sheet,
        ]
        editor._on_phone_changed(False)
        assert editor._inspector_sheet not in editor._sheet_host

    async def test_the_phone_sheet_is_made_tall_while_a_spec_is_edited(self, editor):
        from panel_flowdash.ui.sheet import INSPECTOR_SHEET_TALL_HEIGHT

        editor._inspector.editing_spec = True
        editor._ensure_phone_sheets()
        assert editor._inspector_sheet.sheet_height == INSPECTOR_SHEET_TALL_HEIGHT

    async def test_the_ask_dock_is_filled_the_first_time_ask_docks(self, editor):
        assert editor._ask_body is None and list(editor._ask_dock) == []
        editor.param.update(editable=False, ask=True)
        assert editor._ask_dock[0] is editor._ask_body
        assert list(editor._ask_body) == [editor.explore_feed.__panel__()]

    async def test_the_report_export_dialog_is_mounted_the_first_time_it_opens(self, editor):
        export = editor._report_export
        assert export._dialog is None and export._button is None
        assert list(export.host) == [export.downloader]
        export.close()
        assert export._dialog is None
        export.open()
        assert list(export.host) == [export.downloader, export.dialog] and export.dialog.open
        export.close()
        assert not export.dialog.open

    async def test_the_header_popups_are_filled_the_first_time_they_open(self, editor):
        bar = editor._dashboard_bar
        health = bar.health_popover
        # Mounted empty beside their buttons, which they take as their triggers.
        assert health.popup in health.__panel__() and bar.info_popup in bar.info
        assert health.popup.objects == [] and bar.info_popup.objects == []
        health._toggle()
        assert health.popup.open
        assert len(health.popup.objects) == 3 and health._ok_note in health.popup.objects
        editor.editable = False
        await bar.toggle_info()
        assert bar.info_popup.open
        assert list(bar.info_popup.objects[0]) == [bar._about, bar._lineage]


@pytest.mark.parametrize("how", ["init", "set", "update"])
def test_the_old_workspace_surface_still_shows_the_canvas_with_a_warning(how):
    reset_warnings()
    with pytest.warns(DeprecationWarning, match="surface 'workspace'.*'canvas'"):
        if how == "init":
            editor = FlowDash(COMPONENTS, notifications=False, surface="workspace")
        else:
            editor = FlowDash(COMPONENTS, notifications=False, surface="report")
            if how == "set":
                editor.surface = "workspace"
            else:
                editor.param.update(surface="workspace")
    assert editor.surface == "canvas"
    assert editor._canvas_area.objects[0] is editor._flow
    assert editor.report_view.__panel__() not in editor._canvas_area.objects
    editor.dispose()
