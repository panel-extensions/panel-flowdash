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
from panel_flowdash.agent.extensions import ExtensionTools, as_agent_tools, library_agent_tools
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.project import PROJECT_FILE


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    for name in ("FLOWDASH_AGENT_MODEL", "FLOWDASH_AGENT_MODELS"):
        monkeypatch.delenv(name, raising=False)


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
        registry={},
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
    tools = AgentTools(_cells_toolset(), instructions="Only for editing.", surfaces="assistant")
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


def test_agent_tools_take_toolsets_lists_and_callables():
    toolset = _cells_toolset()
    (tools,) = as_agent_tools(toolset)
    assert tools.toolset is toolset and tools.surfaces == ("assistant", "explore")
    assert [t.toolset for t in as_agent_tools(lambda: [toolset, AgentTools(toolset)])] == [
        toolset,
        toolset,
    ]
    with pytest.raises(TypeError, match="agent_toolsets"):
        as_agent_tools("count_cells")
    with pytest.raises(ValueError, match="surfaces"):
        AgentTools(toolset, surfaces=("drawer",))


def test_a_toolset_that_cannot_be_built_is_left_out(caplog):
    def broken():
        raise RuntimeError("no scanpy")

    extensions = ExtensionTools([AgentTools(broken), AgentTools(_cells_toolset)])
    (toolset,) = extensions.for_run("explore", create_agent(Seen().model()))
    assert "count_cells" in toolset.tools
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


async def test_a_component_library_offers_its_tools_to_both_agents(
    tmp_path, monkeypatch, cells_library
):
    assistant, explore = Seen(), Seen()
    project = tmp_path / "project"
    project.mkdir()
    session = _app(
        project,
        monkeypatch,
        component_libraries=[cells_library],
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
    _app(project, monkeypatch, component_libraries=[cells_library], **_factories(Seen(), Seen()))
    assert sys.modules[cells_library].CALLS == [1]


def test_a_library_without_agent_tools_offers_none(tmp_path, monkeypatch):
    root = tmp_path / "libs"
    root.mkdir()
    (root / "fd_plain_library.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(root))
    try:
        assert library_agent_tools("fd_plain_library") == ()
    finally:
        library_agent_tools.cache_clear()
        sys.modules.pop("fd_plain_library", None)
