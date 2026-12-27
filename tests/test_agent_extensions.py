"""Tools an app or a component library adds to every agent (``agent_toolsets``, ``__flowdash_agent_tools__``)."""

import sys
import textwrap

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import FunctionToolset, RunContext
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import AgentTools
from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.agent.exploration import ExplorationOps
from panel_flowdash.agent.extensions import (
    PROFILES,
    ExtensionTools,
    _running_tool,
    _RunningTool,
    as_agent_tools,
    library_agent_tools,
    placement_refusal,
)
from panel_flowdash.agent.ops import OperationError
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import PROJECT_FILE
from tests._helpers.editors import COMPONENTS


class Seen:
    """A model that records the tools and instructions of each request and answers "ok"."""

    def __init__(self, call: str | None = None):
        self.requests: list[tuple[set[str], str]] = []
        self._call = call

    def model(self) -> FunctionModel:
        async def answer(messages, info: AgentInfo):
            self.requests.append(({t.name for t in info.function_tools}, info.instructions or ""))
            if self._call and len(messages) == 1:
                yield {0: DeltaToolCall(name=self._call, json_args="{}")}
            else:
                yield "ok"

        return FunctionModel(stream_function=answer)

    @property
    def tools(self) -> set[str]:
        return self.requests[-1][0]

    @property
    def instructions(self) -> str:
        return self.requests[-1][1]


def _cells_toolset(seen_ops: list | None = None) -> FunctionToolset:
    def count_cells(ctx: RunContext) -> str:
        """Count the cells."""
        if seen_ops is not None:
            seen_ops.append(ctx.deps.ops)
        return "42 cells"

    return FunctionToolset([count_cells])


def _app(tmp_path, monkeypatch, **params):
    identity = Identity(user="ana")
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _config: identity)
    (tmp_path / PROJECT_FILE).write_text("")
    return FlowDashApp(
        registry=params.pop("registry", {}),
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        auth_config=AuthConfig(),
        notifications=False,
        include_builtin_components=False,
        **params,
    )


def _factories(assistant: Seen, explore: Seen) -> dict:
    return {
        "agent_models": ["test:luna"],
        "agent_factory": lambda model, choice: create_agent(assistant.model()),
        "explore_agent_factory": lambda model, choice: create_explore_agent(explore.model()),
    }


async def test_a_toolset_reaches_the_assistant_and_explore_agents_a_factory_builds(
    tmp_path, monkeypatch
):
    assistant, explore = Seen(), Seen()
    tools = AgentTools(_cells_toolset(), instructions="Cells are rows of obs.")
    session = _app(
        tmp_path, monkeypatch, agent_toolsets=[tools], **_factories(assistant, explore)
    )._agent_session
    await session.runner.run("Hi")
    await session.explore_runner.run("How many cells?")
    for seen in (assistant, explore):
        assert "count_cells" in seen.tools
        assert "Cells are rows of obs." in seen.instructions


async def test_a_toolset_reaches_ready_made_agents(tmp_path, monkeypatch):
    assistant, explore = Seen(), Seen()
    session = _app(
        tmp_path,
        monkeypatch,
        agent=create_agent(assistant.model()),
        explore_agent=create_explore_agent(explore.model()),
        agent_toolsets=[_cells_toolset()],
    )._agent_session
    await session.runner.run("Hi")
    await session.explore_runner.run("How many cells?")
    assert "count_cells" in assistant.tools and "count_cells" in explore.tools


async def test_a_toolset_for_one_surface_and_its_instructions_stay_off_the_other(
    tmp_path, monkeypatch
):
    assistant, explore = Seen(), Seen()
    tools = AgentTools(
        _cells_toolset(),
        instructions="Only for editing.",
        surfaces=("dashboard_edit", "report_edit", "report_insert"),
    )
    session = _app(
        tmp_path,
        monkeypatch,
        agent_toolsets=[tools],
        agent_instructions="The data is single-cell.",
        **_factories(assistant, explore),
    )._agent_session
    await session.runner.run("Hi")
    await session.explore_runner.run("How many cells?")
    assert "count_cells" in assistant.tools and "Only for editing." in assistant.instructions
    assert "count_cells" not in explore.tools and "Only for editing." not in explore.instructions
    assert "The data is single-cell." in assistant.instructions
    assert "The data is single-cell." in explore.instructions


async def test_a_tool_the_agent_has_already_is_not_added_twice(tmp_path, monkeypatch):
    assistant = Seen()
    toolset = _cells_toolset()
    session = _app(
        tmp_path,
        monkeypatch,
        agent_models=["test:luna"],
        agent_factory=lambda model, choice: create_agent(assistant.model(), toolsets=[toolset]),
        explore_agent=False,
        agent_toolsets=[_cells_toolset()],
    )._agent_session
    await session.runner.run("Hi")
    assert "count_cells" in assistant.tools


async def test_explore_tools_act_on_the_exploration_not_the_dashboard(tmp_path, monkeypatch):
    ops: list = []
    assistant, explore = Seen(), Seen(call="count_cells")
    session = _app(
        tmp_path,
        monkeypatch,
        agent_toolsets=[_cells_toolset(ops)],
        **_factories(assistant, explore),
    )._agent_session
    await session.explore_runner.run("How many cells?")
    assert len(ops) == 1 and isinstance(ops[0], ExplorationOps)


def test_a_tool_placing_a_sensitive_component_needs_approval(tmp_path, monkeypatch):
    tools = AgentTools(
        _cells_toolset(), places={"count_cells": "Cells/counter", "other": "Cells/plain"}
    )
    session = _app(
        tmp_path,
        monkeypatch,
        agent=create_agent(Seen().model()),
        explore_agent=False,
        agent_toolsets=[tools],
        agent_sensitive_components=["Cells/count*"],
    )._agent_session
    policy = session.approval_policy()
    assert policy.requires_approval("count_cells", {})
    assert not policy.requires_approval("other", {})


def test_a_wrong_agent_toolsets_fails_when_the_app_is_made(tmp_path, monkeypatch):
    def describe_cells() -> str:
        return "cells"

    with pytest.raises(TypeError, match="agent_toolsets"):
        _app(tmp_path, monkeypatch, agent_toolsets=[describe_cells])


def _placing_toolset(component: str, done: list) -> FunctionToolset:
    async def place(ctx: RunContext) -> str:
        """Place a node."""
        try:
            done.append(await ctx.deps.ops.add_node_async(component))
        except OperationError as exc:
            done.append(str(exc))
        return "done"

    return FunctionToolset([place])


@pytest.mark.parametrize("surface", ["assistant", "explore"])
async def test_a_tool_may_not_place_a_sensitive_component_it_does_not_declare(
    tmp_path, monkeypatch, surface
):
    done: list = []
    assistant, explore = Seen(call="place"), Seen(call="place")
    app = _app(
        tmp_path,
        monkeypatch,
        registry=normalize_components(COMPONENTS),
        agent_toolsets=[
            AgentTools(_placing_toolset("T/number", done), places={"place": "T/doubler"})
        ],
        agent_sensitive_components=["T/number"],
        **_factories(assistant, explore),
    )
    model = app.store.create_asset("ana", "Cells")
    app._load_dashboard_sync(model.asset_id)
    session = app._agent_session
    runner = session.runner if surface == "assistant" else session.explore_runner
    await runner.run("Place it")
    (refusal,) = done
    assert "place may not place 'T/number'" in refusal
    assert "AgentTools.places" in refusal
    assert [i["component_id"] for i in session.ops.editor._tile_items] == []


async def test_a_tool_places_a_component_that_is_not_sensitive(tmp_path, monkeypatch):
    done: list = []
    explore = Seen(call="place")
    app = _app(
        tmp_path,
        monkeypatch,
        registry=normalize_components(COMPONENTS),
        agent_toolsets=[_placing_toolset("T/doubler", done)],
        agent_sensitive_components=["T/number"],
        **_factories(Seen(), explore),
    )
    model = app.store.create_asset("ana", "Cells")
    app._load_dashboard_sync(model.asset_id)
    await app._agent_session.explore_runner.run("Place it")
    assert "may not place" not in done[0]


def test_only_the_declared_sensitive_component_is_placed_while_a_tool_runs():
    def resolve(component_id):
        return {"Old/number": "T/number"}.get(component_id, component_id)

    def sensitive(component_id):
        return resolve(component_id) in ("T/number", "T/secret")

    assert placement_refusal("T/number", resolve) is None
    token = _running_tool.set(_RunningTool("place", "Old/number", sensitive))
    try:
        assert placement_refusal("T/number", resolve) is None
        assert placement_refusal("T/doubler", resolve) is None
        assert "may not place 'T/secret'" in placement_refusal("T/secret", resolve)
    finally:
        _running_tool.reset(token)


def test_two_extension_toolsets_with_one_tool_name_warn(caplog):
    extensions = ExtensionTools([AgentTools(_cells_toolset()), AgentTools(_cells_toolset())])
    assert len(extensions.for_run("explore", create_agent(Seen().model()))) == 1
    assert "Two agent toolsets offer the tools count_cells" in caplog.text


async def test_a_tool_the_run_is_given_already_is_not_added_twice(tmp_path, monkeypatch):
    assistant = Seen()
    session = _app(
        tmp_path,
        monkeypatch,
        agent=create_agent(assistant.model()),
        explore_agent=False,
        agent_toolsets=[_cells_toolset()],
    )._agent_session
    session.runner.run_kwargs = {"toolsets": [_cells_toolset()]}
    await session.runner.run("Hi")
    assert "count_cells" in assistant.tools


def test_agent_tools_take_toolsets_lists_and_callables():
    toolset = _cells_toolset()
    (tools,) = as_agent_tools(toolset)
    assert tools.toolset is toolset and tools.surfaces == PROFILES
    assert [t.toolset for t in as_agent_tools(lambda: [toolset, AgentTools(toolset)])] == [
        toolset,
        toolset,
    ]
    with pytest.raises(TypeError, match="agent_toolsets"):
        as_agent_tools("count_cells")
    with pytest.raises(TypeError, match="agent_toolsets"):
        as_agent_tools(lambda: "count_cells")
    with pytest.raises(ValueError, match="surfaces"):
        AgentTools(toolset, surfaces=("drawer",))


def test_a_toolset_that_cannot_be_built_is_left_out(caplog):
    def broken():
        raise RuntimeError("no scanpy")

    extensions = ExtensionTools([AgentTools(broken), AgentTools(_cells_toolset)])
    (toolset,) = extensions.for_run("explore", create_agent(Seen().model()))
    assert "count_cells" in toolset.wrapped.tools
    assert "could not be built" in caplog.text


LIBRARY = """
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.agent import AgentTools

CALLS = []


@register(page=False, component=True, title="Cells")
class CellsNode(Viewer):
    def __panel__(self):
        return "cells"


__flowdash_components__ = {"Cells/node": CellsNode}


def __flowdash_agent_tools__():
    from pydantic_ai import FunctionToolset

    CALLS.append(1)

    def describe_cells() -> str:
        "Describe the cells."
        return "cells"

    return AgentTools(
        FunctionToolset([describe_cells]),
        instructions="Use describe_cells first.",
        places={"describe_cells": "Cells/node"},
    )
"""


@pytest.fixture
def cells_library(tmp_path, monkeypatch):
    root = tmp_path / "libs"
    root.mkdir()
    (root / "fd_cells_library.py").write_text(textwrap.dedent(LIBRARY))
    monkeypatch.syspath_prepend(str(root))
    library_agent_tools.cache_clear()
    yield "fd_cells_library"
    library_agent_tools.cache_clear()
    sys.modules.pop("fd_cells_library", None)


@pytest.mark.parametrize("namespaced", [False, True])
async def test_a_component_library_offers_its_tools_to_both_agents(
    tmp_path, monkeypatch, cells_library, namespaced
):
    entry = f"mine={cells_library}" if namespaced else cells_library
    assistant, explore = Seen(), Seen()
    project = tmp_path / "project"
    project.mkdir()
    session = _app(
        project,
        monkeypatch,
        component_libraries=[entry],
        agent_sensitive_components=["Cells/*"],
        **_factories(assistant, explore),
    )._agent_session
    await session.runner.run("Hi")
    await session.explore_runner.run("Describe the cells")
    for seen in (assistant, explore):
        assert "describe_cells" in seen.tools
        assert "Use describe_cells first." in seen.instructions
    assert session.approval_policy().requires_approval("describe_cells", {})
    # Built once however many sessions use it.
    _app(project, monkeypatch, component_libraries=[entry], **_factories(Seen(), Seen()))
    assert sys.modules[cells_library].CALLS == [1]


def test_a_library_without_agent_tools_offers_none(tmp_path, monkeypatch):
    root = tmp_path / "libs"
    root.mkdir()
    (root / "fd_plain_library.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(root))
    try:
        assert library_agent_tools("fd_plain_library") == ()
        assert library_agent_tools("plain=fd_plain_library") == ()
    finally:
        library_agent_tools.cache_clear()
        sys.modules.pop("fd_plain_library", None)


def test_a_namespaced_component_library_offers_its_tools(cells_library):
    (tools,) = library_agent_tools(f"mine={cells_library}")
    assert tools.places == {"describe_cells": "Cells/node"}
    assert "Use describe_cells first." in tools.instructions


def test_a_tool_may_not_bring_in_a_sensitive_component_by_replacing_the_yaml():
    from panel_flowdash import FlowDash
    from panel_flowdash.agent.ops import DashboardOps

    editor = FlowDash(
        components=COMPONENTS, include_builtin_components=False, notifications=False, user="ana"
    )
    editor.new_dashboard("Mine")
    ops = DashboardOps(editor)
    ops.add_node("T/doubler", name="twice")
    text = ops.get_dashboard() + "\n"
    added = text.replace("nodes:\n", "nodes:\n  n:\n    component: T/number\n", 1)
    assert added != text
    token = _running_tool.set(_RunningTool("load", None, lambda c: c == "T/number"))
    try:
        with pytest.raises(OperationError, match="load may not add, remove or change"):
            ops.replace_yaml(added)
        ops.replace_yaml(text)
    finally:
        _running_tool.reset(token)
        editor.dispose()
