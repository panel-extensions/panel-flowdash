"""The assistant's tools for the dashboard as a whole: global filters, the title, the step labels and parallel calls."""

import asyncio
import os

import panel as pn
import param
import pytest
import yaml
from panel.viewable import Viewer

pytest.importorskip("pydantic_ai")

from panel_agents.adapters.pydantic_ai import AgentRunner
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import FlowDash, MemoryAssetStore, register
from panel_flowdash.agent import DashboardOps, OperationError
from panel_flowdash.agent.assistant import create_agent
from panel_flowdash.agent.chrome import TOOL_LABELS
from panel_flowdash.agent.live import LiveDashboardOps
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import Permission

from .test_agent_ops import _editor
from .test_agent_tools import _app, _runner, scripted
from .test_global_filters import COMPONENTS as FILTER_COMPONENTS, rows


@register(component=True, page=False, provides=[{"key": "count", "type": "int"}])
class Count(Viewer):
    count = param.Integer(default=5)

    def __panel__(self):
        return pn.pane.Str("count")


@register(component=True, page=False, tags=["view"], requires=[{"key": "value", "type": "int"}])
class Kpi(Viewer):
    value = param.Integer(default=None, allow_None=True)

    def __panel__(self):
        return pn.pane.Str("kpi")


@register(
    component=True,
    page=False,
    tags=["transform", "filter"],
    config=["column"],
    requires=[{"key": "data", "type": "DataFrame"}],
    provides=[{"key": "filtered", "type": "DataFrame"}],
)
class ByColumn(Viewer):
    column = param.String(default="")
    data = param.DataFrame(default=None, allow_None=True)

    @param.output(param.DataFrame)
    @param.depends("data")
    def filtered(self):
        return self.data

    def __panel__(self):
        return pn.pane.Str("filter")


COMPONENTS = {**FILTER_COMPONENTS, "T/Count": Count, "T/Kpi": Kpi, "T/ByColumn": ByColumn}


@pytest.fixture
def store():
    return MemoryAssetStore()


@pytest.fixture
def ops(store):
    editor = FlowDash(COMPONENTS, notifications=False, store=store, user="alice")
    editor.new_dashboard("Untitled")
    ops = DashboardOps(editor)
    ops.add_node("T/Fleet", {}, name="fleet")
    ops.add_node("T/Regions", {}, name="regions")
    ops.add_node("T/Count", {}, name="count")
    for name in ("by_state", "regional"):
        ops.add_node("T/Table", {}, name=name)
    ops.add_node("T/Kpi", {}, name="total")
    ops.connect("fleet.data", "by_state.table")
    ops.connect("regions.data", "regional.table")
    ops.connect("count.count", "total.value")
    yield ops
    editor.dispose()


@pytest.fixture
def crossfilter_ops():
    editor = FlowDash({"T/Fleet": FILTER_COMPONENTS["T/Fleet"]}, notifications=False, user="alice")
    ops = DashboardOps(editor)
    ops.new_dashboard("Fleet")
    ops.add_node("T/Fleet", {}, name="fleet")
    yield ops
    editor.dispose()


async def _check_three_chart_crossfilter(ops, model):
    editor = ops.editor
    prompt = (
        "Make three Vega-Lite charts (a scatter, line and bar chart) of year against mw "
        "from fleet.data. Put mw on x and give each an x interval brush. "
        "Brushing any chart filters the other two. Dim the unselected marks."
    )
    deps = FlowDashDeps(ops)
    deps.start_request(prompt)
    try:
        await create_agent(model).run(prompt, deps=deps)
    finally:
        deps.end_request()
    doc = yaml.safe_load(ops.get_dashboard())
    nodes = doc["nodes"]
    assert all("Filter" not in n["component"] for n in nodes.values())
    charts = [
        editor._component_instances[ops._instance(name)]
        for name, n in nodes.items()
        if n["component"] == "Views/VegaLite"
    ]
    assert len(charts) == 3
    for chart in charts:
        (brush,) = [name for name in chart._pane.selection.param if name != "name"]
        assert chart.spec["encoding"]["opacity"]["condition"]["param"] == brush
        setattr(chart._pane.selection, brush, {"mw": [2, 4]})
        for view in charts:
            assert len(view._last_frame) == (5 if view is chart else 3)
        setattr(chart._pane.selection, brush, None)


async def test_live_three_chart_crossfilter(crossfilter_ops):
    """Set FLOWDASH_CROSSFILTER_MODEL to a provider:model name to evaluate the assistant."""
    if not (model := os.environ.get("FLOWDASH_CROSSFILTER_MODEL")):
        pytest.skip("Set FLOWDASH_CROSSFILTER_MODEL to run the live crossfilter scenario")
    await _check_three_chart_crossfilter(crossfilter_ops, model)


async def test_brushing_any_chart_filters_the_other_two(crossfilter_ops):
    calls = []
    for mark in ("point", "line", "bar"):
        spec = {
            "mark": mark,
            "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
            "encoding": {
                "x": {"field": "mw", "type": "quantitative"},
                "y": {"field": "year", "type": "quantitative"},
                "opacity": {"condition": {"param": "brush", "value": 1}, "value": 0.2},
            },
        }
        calls.append(
            ("add_node", {"component": "Views/VegaLite", "name": mark, "config": {"spec": spec}})
        )
        calls.append(("connect", {"source": "fleet.data", "target": f"{mark}.data"}))
    await _check_three_chart_crossfilter(crossfilter_ops, scripted(*calls))


class TestAddFilter:
    def test_adds_the_column_to_the_filter_bar_and_says_what_it_reaches(self, ops):
        result = ops.add_filter("state", label="State")
        assert result["new"]
        assert result["filter"] == {"column": "state", "label": "State", "widget": "select"}
        assert result["filters"] == ["by_state"]
        assert result["cannot"]["regional"] == "its data has no column 'state'"
        assert "receives no table" in result["cannot"]["total"]
        assert yaml.safe_load(ops.get_dashboard())["filters"] == [
            {"column": "state", "label": "State", "widget": "select"}
        ]
        ops.editor.set_filter_value("state", ["TX"])
        assert rows(ops, "by_state") == [1.0, 3.0]
        assert rows(ops, "regional") == [6.0, 4.0]

    def test_a_starting_value_and_the_widget_of_the_column_type(self, ops):
        result = ops.add_filter("year", value=[2005, 2020])
        assert result["filter"]["widget"] == "range"
        assert rows(ops, "by_state") == [2.0, 3.0, 4.0]

    def test_a_column_no_view_has_is_refused_with_the_columns_there_are(self, ops):
        with pytest.raises(OperationError, match=r"a column 'State'.*Did you mean 'state'"):
            ops.add_filter("State")
        with pytest.raises(OperationError, match="The views' columns: mw, region, state, year"):
            ops.add_filter("p_cap")
        assert ops.editor.filters == []

    def test_long_and_control_character_names_are_refused_while_a_view_waits(self, ops):
        ops.add_node("T/Table", {}, name="waiting")
        with pytest.raises(OperationError) as info:
            ops.add_filter("x" * 1_000_000)
        assert "at most 128 characters" in str(info.value)
        assert len(str(info.value)) < 300
        with pytest.raises(OperationError, match="control characters"):
            ops.add_filter("state\x00")
        with pytest.raises(OperationError) as info:
            ops.remove_filter("y" * 10_000)
        assert len(str(info.value)) < 200
        assert ops.editor.filters == []
        assert ops.add_filter("x" * 128)["filters"] == []

    def test_a_malformed_value_is_refused(self, ops):
        with pytest.raises(OperationError, match="a range takes"):
            ops.add_filter("year", widget="range", value=[2005])
        assert ops.editor.filters == []

    def test_adding_it_again_changes_it_and_remove_takes_it_out(self, ops):
        ops.add_filter("state")
        result = ops.add_filter("state", label="US state", value=["TX"])
        assert not result["new"]
        assert ops.editor.filters == [
            {"column": "state", "label": "US state", "widget": "select", "value": ["TX"]}
        ]
        ops.remove_filter("state")
        assert ops.editor.filters == []
        with pytest.raises(OperationError, match=r"no global filter on 'state'. It has none"):
            ops.remove_filter("state")

    def test_it_is_an_undoable_edit(self, ops):
        ops.add_filter("state")
        assert ops.editor.dirty
        ops.editor.undo(whole_runs=False)
        assert ops.editor.filters == []

    def test_views_that_opt_out_are_named(self, ops):
        ops.add_filter("state")
        ops.editor.exclude_from_filter("state", ops._instance("by_state"))
        assert ops.filters()[0]["exclude"] == ["by_state"]
        applies, cannot = ops.filter_reach("state")
        assert applies == [] and cannot["by_state"] == "it opts out of this filter"

    def test_views_a_filter_node_filters_on_the_column_are_named(self, ops):
        ops.add_node("T/ByColumn", {"column": "state"}, name="pick_state")
        ops.add_node("T/Table", {}, name="picked")
        ops.connect("fleet.data", "pick_state.data")
        ops.connect("pick_state.filtered", "picked.table")
        result = ops.add_filter("state")
        assert set(result["filters"]) == {"by_state", "picked"}
        assert result["filtered_locally"] == {"picked": "pick_state"}
        assert ops.add_filter("year")["filtered_locally"] == {}


class TestFilterTools:
    async def test_add_filter_reports_the_views_it_cannot_filter(self, ops):
        runner = _runner(ops, ("add_filter", {"column": "state", "label": "State"}))
        output = await runner.run("Add a state dropdown")
        assert output.startswith(
            "Done: Added the global filter on 'state' (State, select). It filters: by_state."
        )
        assert "It cannot filter: regional: its data has no column 'state'; total:" in output

    async def test_add_filter_warns_of_a_filter_node_on_the_column(self, ops):
        ops.add_node("T/ByColumn", {"column": "state"}, name="pick_state")
        ops.add_node("T/Table", {}, name="picked")
        ops.connect("fleet.data", "pick_state.data")
        ops.connect("pick_state.filtered", "picked.table")
        output = await _runner(ops, ("add_filter", {"column": "state"})).run("Add a state filter")
        assert (
            "Warning: views already filtered on 'state' by a Filter node upstream now keep only "
            "the rows both filters keep: picked by pick_state."
        ) in output

    async def test_remove_filter(self, ops):
        ops.add_filter("state")
        output = await _runner(ops, ("remove_filter", {"column": "state"})).run("Drop it")
        assert output == "Done: Removed the global filter on 'state'."
        assert ops.editor.filters == []

    async def test_a_local_filter_is_refused_by_default(self, ops):
        runner = _runner(ops, ("add_filter", {"column": "state", "scope": "local"}))
        output = await runner.run("A state filter for this chart only")
        assert output.startswith("Done: Refused: add_filter only adds filters to the dashboard's")
        assert "No tool here builds one" in output
        assert ops.editor.filters == []

    @staticmethod
    def _local(ops, route, *calls):
        agent = Agent(
            scripted(*calls),
            deps_type=FlowDashDeps,
            toolsets=[dashboard_toolset(["add_filter"], local_filter=route)],
        )
        return AgentRunner(agent, ops.editor.edit_history.state, deps=FlowDashDeps(ops))

    async def test_a_toolset_can_route_local_filters(self, ops):
        call = ("add_filter", {"column": "state", "scope": "local", "label": "State"})
        output = await self._local(ops, "add_filter_control", call).run("Local one")
        assert "Build a local filter with add_filter_control instead." in output
        calls = []

        def route(ctx, **kwargs):
            calls.append(kwargs)
            return "Built a local filter."

        output = await self._local(ops, route, call).run("Local one")
        assert output == "Done: Built a local filter."
        assert calls == [{"column": "state", "label": "State", "widget": None, "value": None}]
        assert ops.editor.filters == []

    async def test_a_local_filter_route_is_the_toolsets_own(self, ops):
        call = ("add_filter", {"column": "state", "scope": "local"})
        await self._local(ops, "add_filter_control", call).run("Local one")
        output = await _runner(ops, call).run("Local one")
        assert "No tool here builds one" in output
        assert "add_filter_control" not in output

    async def test_a_mistake_is_sent_back(self, ops):
        output = await _runner(ops, ("add_filter", {"column": "nope"})).run("Filter by nope")
        assert "No view on the dashboard has a column 'nope'" in output


class TestSetTitle:
    def test_renames_the_dashboard_as_an_unsaved_edit(self, ops, store):
        ops.editor.save()
        current = ops.editor.dashboard
        assert ops.set_title("  US wind   fleet ") == "US wind fleet"
        assert current.title == "US wind fleet"
        assert yaml.safe_load(ops.get_dashboard())["title"] == "US wind fleet"
        assert ops.editor.dirty
        assert store._load_any(current.asset_id).title == "Untitled"
        ops.editor.save()
        assert store._load_any(current.asset_id).title == "US wind fleet"

    def test_undo_and_revert_take_the_title_back(self, ops):
        ops.editor.save()
        ops.set_title("Fleet")
        ops.editor.undo(whole_runs=False)
        assert ops.editor.dashboard.title == "Untitled"
        assert not ops.editor.dirty
        ops.editor.redo()
        assert ops.editor.dashboard.title == "Fleet"
        history = ops.editor.edit_history
        history.restore(history.artifact, history.versions[0])
        assert ops.editor.dashboard.title == "Untitled"

    def test_a_description_is_an_unsaved_setting(self, ops, store):
        ops.editor.save()
        ops.set_title("Fleet", description="Turbines by state.")
        assert ops.editor.settings.description == "Turbines by state."
        assert ops.editor.dirty

    def test_empty_and_long_titles_are_refused(self, ops):
        with pytest.raises(OperationError, match="Give the dashboard a title"):
            ops.set_title("  ")
        with pytest.raises(OperationError, match="at most 200 characters"):
            ops.set_title("x" * 201)

    def test_a_viewer_cannot_rename(self, store):
        editor = _editor(store)
        editor.new_dashboard("Mine")
        editor.read_only = True
        with pytest.raises(PermissionError):
            DashboardOps(editor).set_title("Theirs")
        assert editor.dashboard.title == "Mine"
        editor.dispose()

    def test_an_editor_who_does_not_own_it_cannot_rename(self, store):
        bob = store.create_asset("bob", "Bob's")
        store.set_permission(bob.asset_id, Permission(allow_edit_users={"alice"}))
        editor = _editor(store)
        editor.load(bob.asset_id)
        ops = DashboardOps(editor)
        with pytest.raises(PermissionError, match="owner or an administrator"):
            ops.set_title("Hijacked")
        with pytest.raises(PermissionError):
            editor.set_title("Hijacked")
        assert editor.dashboard.title == "Bob's"
        ops.add_node("T/number")
        editor.save()
        assert store._load_any(bob.asset_id).title == "Bob's"
        editor.dispose()

    def test_an_editor_who_does_not_own_it_may_change_the_description(self, store):
        bob = store.create_asset("bob", "Bob's")
        store.set_permission(bob.asset_id, Permission(allow_edit_users={"alice"}))
        editor = _editor(store)
        editor.load(bob.asset_id)
        assert DashboardOps(editor).set_title("Bob's", "Wind fleet") == "Bob's"
        assert editor.settings.description == "Wind fleet"
        editor.set_title("Bob's")
        with pytest.raises(PermissionError, match="owner or an administrator"):
            DashboardOps(editor).set_title("Hijacked", "Mine")
        assert editor.settings.description == "Wind fleet"
        editor.dispose()

    @pytest.mark.parametrize("title", ["Fleet\x00", "Fleet \u202eteelf", "Fl\u200beet"])
    def test_control_and_format_characters_are_refused(self, ops, title):
        with pytest.raises(OperationError, match="control or formatting characters"):
            ops.set_title(title)
        assert ops.editor.dashboard.title == "Untitled"

    def test_whitespace_in_a_title_is_collapsed(self, ops):
        assert ops.set_title("Wind\tfleet\n overview") == "Wind fleet overview"

    def test_authorize_rename_decides(self, store):
        bob = store.create_asset("bob", "Bob's")
        editor = _editor(store, authorize_rename=lambda model: model.owner == "bob")
        editor.load(bob.asset_id)
        DashboardOps(editor).set_title("Fleet")
        editor.save()
        assert store._load_any(bob.asset_id).title == "Fleet"
        editor.dispose()

    def test_a_rename_in_the_store_survives_undo(self, ops, store):
        editor = ops.editor
        editor.save()
        ops.add_node("T/Count", {}, name="other")
        store.rename_asset("alice", editor.dashboard.asset_id, "Renamed")
        editor.title_renamed("Renamed")
        editor.undo(whole_runs=False)
        assert editor.dashboard.title == "Renamed"
        editor.save()
        assert store._load_any(editor.dashboard.asset_id).title == "Renamed"

    def test_renaming_and_renaming_back_then_undo(self, ops):
        editor = ops.editor
        editor.save()
        ops.set_title("B")
        ops.set_title("Untitled")
        editor.undo(whole_runs=False)
        assert editor.dashboard.title == "B"
        editor.undo(whole_runs=False)
        assert editor.dashboard.title == "Untitled"

    def test_renaming_twice_then_undo(self, ops):
        editor = ops.editor
        editor.save()
        ops.set_title("B")
        ops.set_title("C")
        editor.undo(whole_runs=False)
        assert editor.dashboard.title == "B"
        editor.undo(whole_runs=False)
        assert editor.dashboard.title == "Untitled"

    def test_the_rename_action_back_and_forth_then_undo(self, ops, store):
        editor = ops.editor
        editor.save()
        asset_id = editor.dashboard.asset_id
        ops.add_node("T/Count", {}, name="other")
        for title in ("B", "Untitled"):
            store.rename_asset("alice", asset_id, title)
            editor.title_renamed(title)
        assert editor._store_renames == {"B": "Untitled"}
        editor.undo(whole_runs=False)
        assert editor.dashboard.title == "Untitled"
        for title in ("B", "C"):
            store.rename_asset("alice", asset_id, title)
            editor.title_renamed(title)
        assert editor._store_renames == {"Untitled": "C", "B": "C"}
        editor.redo()
        assert editor.dashboard.title == "C"

    async def test_the_apps_rename_back_and_forth_then_undo(self, store, monkeypatch):
        mine = store.create_asset("alice", "A")
        app = _app(store, monkeypatch)
        app._load_dashboard_sync(mine.asset_id, edit=True)
        LiveDashboardOps(app).add_node("T/number")
        assert app._rename_dashboard(mine.asset_id, "B")
        assert app._rename_dashboard(mine.asset_id, "A")
        app._editor.undo(whole_runs=False)
        assert app._current_dashboard.title == "A"
        assert store._load_any(mine.asset_id).title == "A"

    @pytest.mark.parametrize(
        "renames", [{"Untitled": "Untitled"}, {"Untitled": "B", "B": "Untitled"}]
    )
    def test_a_corrupted_rename_map_cannot_hang_undo(self, ops, renames):
        editor = ops.editor
        editor.save()
        ops.add_node("T/Count", {}, name="other")
        editor._store_renames = renames
        editor.undo(whole_runs=False)
        assert editor.dashboard.title in ("Untitled", "B")

    def test_saving_keeps_a_rename_made_elsewhere(self, ops, store):
        editor = ops.editor
        editor.save()
        store.rename_asset("alice", editor.dashboard.asset_id, "Elsewhere")
        ops.add_node("T/Count", {}, name="other")
        editor.save()
        assert store._load_any(editor.dashboard.asset_id).title == "Elsewhere"

    async def test_the_tool(self, ops):
        output = await _runner(ops, ("set_title", {"title": "Fleet"})).run("Name it")
        assert output == "Done: Titled the dashboard 'Fleet'."
        assert ops.editor.dashboard.title == "Fleet"

    async def test_live_rename_needs_administrator_rights(self, store, monkeypatch):
        theirs = store.create_asset("bob", "Bob's")
        mine = store.create_asset("alice", "Mine")
        app = _app(store, monkeypatch)
        ops = LiveDashboardOps(app)
        app._load_dashboard_sync(mine.asset_id)
        ops.set_title("Alice's fleet")
        assert app._current_dashboard.title == "Alice's fleet"
        assert store._load_any(mine.asset_id).title == "Mine"
        ops.save()
        assert store._load_any(mine.asset_id).title == "Alice's fleet"
        store.set_permission(theirs.asset_id, Permission(allow_edit_users={"alice"}))
        app._load_dashboard_sync(theirs.asset_id, edit=True)
        with pytest.raises(PermissionError, match="owner or an administrator"):
            ops.set_title("Mine now")
        assert app._current_dashboard.title == "Bob's"
        assert store._load_any(theirs.asset_id).title == "Bob's"

    async def test_a_refused_live_edit_leaves_view_mode(self, store, monkeypatch):
        theirs = store.create_asset("bob", "Bob's")
        store.set_permission(theirs.asset_id, Permission(allow_edit_users={"alice"}))
        app = _app(store, monkeypatch)
        ops = LiveDashboardOps(app)
        app._load_dashboard_sync(theirs.asset_id)
        assert not app._editor.editable
        with pytest.raises(PermissionError, match="owner or an administrator"):
            ops.set_title("Mine now")
        with pytest.raises(OperationError, match="nothing to filter"):
            ops.add_filter("state")
        with pytest.raises(OperationError, match="no global filter"):
            ops.remove_filter("state")
        assert not app._editor.editable
        assert not app._has_unsaved_changes()
        ops.set_title("Bob's", "Wind fleet")
        assert app._editor.editable


def test_set_config_says_an_input_it_cannot_find_may_be_an_output():
    editor = _editor()
    ops = DashboardOps(editor)
    node = ops.add_node("T/number")
    doubler = ops.add_node("T/doubler")
    with pytest.raises(OperationError) as info:
        ops.set_config(node, {}, {"value": 3})
    message = str(info.value)
    assert f"'{node}' (Number) has no input 'value'. 'value' is an output of '{node}'" in message
    assert "Its inputs: none; its outputs: value. Change its config instead." in message
    with pytest.raises(
        OperationError, match=r"Did you mean 'value'.*Its inputs: value; its outputs: doubled"
    ):
        ops.set_inputs(doubler, {"values": 3})
    editor.dispose()


@pytest.mark.parametrize(
    "name, args, label",
    [
        ("set_title", {"title": "Fleet"}, "Title the dashboard Fleet"),
        ("add_filter", {"column": "t_state", "label": "State"}, "Add a filter on State"),
        ("add_filter", {"column": "t_state"}, "Add a filter on t_state"),
        ("remove_filter", {"column": "t_state"}, "Remove the filter on t_state"),
    ],
)
def test_step_labels(name, args, label):
    assert TOOL_LABELS[name](args) == label


class TestParallelCalls:
    def test_the_tools_that_change_the_dashboard_run_alone(self):
        toolset = dashboard_toolset()
        sequential = {name for name, tool in toolset.tools.items() if tool.sequential}
        assert {"add_node", "set_config", "connect", "place_tile", "save_dashboard"} <= sequential
        assert not {"get_dashboard", "list_components", "preview_dashboard"} & sequential

    async def test_parallel_edits_in_one_response_do_not_interleave(self, ops, monkeypatch):
        ops.add_node("T/ByColumn", {}, name="first")
        ops.add_node("T/ByColumn", {}, name="second")
        running, overlaps, done = [], [], []
        set_config_async = ops.set_config_async

        async def slow_set_config(name, config, inputs=None):
            if running:
                overlaps.append((running[-1], name))
            running.append(name)
            try:
                await asyncio.sleep(0.01)
                result = await set_config_async(name, config, inputs)
                done.append(name)
                return result
            finally:
                running.remove(name)

        monkeypatch.setattr(ops, "set_config_async", slow_set_config)

        def model(messages, info):
            if any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
                return ModelResponse(parts=[TextPart("Done.")])
            calls = [
                ("set_config", {"name": "first", "config": {"column": "state"}}),
                ("add_node", {"component": "T/Table", "name": "extra"}),
                ("set_config", {"name": "second", "config": {"column": "year"}}),
                ("connect", {"source": "fleet.data", "target": "extra.table"}),
                ("get_dashboard", {}),
            ]
            return ModelResponse(
                parts=[ToolCallPart(n, a, tool_call_id=f"c{i}") for i, (n, a) in enumerate(calls)]
            )

        agent = Agent(FunctionModel(model), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
        await agent.run("Change several things", deps=FlowDashDeps(ops))
        assert overlaps == []
        assert done == ["first", "second"]
        doc = yaml.safe_load(ops.get_dashboard())
        assert doc["nodes"]["second"]["config"] == {"column": "year"}
        assert any(e["to"] == "extra.table" for e in doc["edges"])
