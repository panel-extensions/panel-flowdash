"""Agent tools and instructions an app or a component library adds to every agent FlowDash runs.

``FlowDashApp(agent_toolsets=..., agent_instructions=...)`` and a component
library's ``__flowdash_agent_tools__`` give the assistant and the Explore
agent more tools, whichever way the app builds them: FlowDash's default
agents, those an ``agent_factory`` builds, or ready-made ones. FlowDash adds
them to each run, as it does an MCP server's tools, so a host needs no agent
factory of its own to offer a library's tools.
"""

from __future__ import annotations

import functools
import importlib
import logging
import typing as t
from dataclasses import dataclass, field

from panel_flowdash.component_library import ComponentLibraryError

logger = logging.getLogger(__name__)

#: Module attribute a component library sets to declare the agent tools it offers.
AGENT_TOOLS_ATTRIBUTE = "__flowdash_agent_tools__"

#: The agents of a FlowDash session.
SURFACES = ("assistant", "explore")


@dataclass(frozen=True)
class AgentTools:
    """Tools, and instructions about them, that FlowDash offers its agents.

    Parameters
    ----------
    toolset
        A pydantic-ai toolset taking ``FlowDashDeps``, or a callable without
        arguments returning one, called once when the first agent session is
        built. None offers *instructions* only. Its tools act through
        ``ctx.deps.ops``: in the Explore view that is an ``ExplorationOps``,
        which keeps the dashboard and earlier answers as they are, so the
        tools must not reach the app or the editor some other way.
    instructions
        Added to the instructions of every run the toolset is offered to.
    surfaces
        The agents offered the toolset: ``"assistant"``, the drawer's, and
        ``"explore"``, the Explore view's and chats'.
    places
        The component each tool places, by tool name, so placing one the app
        treats as sensitive needs the person's approval, as ``add_node`` of
        that component does.
    """

    toolset: t.Any = None
    instructions: str = ""
    surfaces: tuple[str, ...] = SURFACES
    places: t.Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        """Check the surfaces and keep them, and *places*, as a tuple and a dict."""
        surfaces = (self.surfaces,) if isinstance(self.surfaces, str) else tuple(self.surfaces)
        unknown = [s for s in surfaces if s not in SURFACES]
        if unknown:
            raise ValueError(
                f"AgentTools surfaces must be among {', '.join(SURFACES)}, not {unknown[0]!r}."
            )
        object.__setattr__(self, "surfaces", surfaces)
        object.__setattr__(self, "places", dict(self.places))


def as_agent_tools(value: t.Any, origin: str = "agent_toolsets") -> list[AgentTools]:
    """Return *value* as a list of ``AgentTools``: one, a toolset, a list of either, or a callable giving them."""
    if value is None:
        return []
    if isinstance(value, AgentTools):
        return [value]
    if isinstance(value, (list, tuple)):
        return [tools for item in value for tools in as_agent_tools(item, origin)]
    if _is_toolset(value):
        return [AgentTools(value)]
    if callable(value):
        return as_agent_tools(value(), origin)
    raise TypeError(
        f"{origin} takes AgentTools, pydantic-ai toolsets or a callable returning them, "
        f"not {type(value).__name__}."
    )


@functools.cache
def library_agent_tools(name: str) -> tuple[AgentTools, ...]:
    """Return the agent tools component library *name* declares in ``__flowdash_agent_tools__``.

    *name* is as in ``FlowDashApp.component_libraries``; a ``module:attribute``
    name is looked up in its module. A library without the attribute offers none.
    The attribute is read, and a callable there called, once per process.
    """
    module_name = name.partition(":")[0]
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise ComponentLibraryError(
            f"Cannot import component library {module_name!r}: {type(exc).__name__}: {exc}"
        ) from exc
    value = getattr(module, AGENT_TOOLS_ATTRIBUTE, None)
    return tuple(as_agent_tools(value, f"{module_name}.{AGENT_TOOLS_ATTRIBUTE}"))


def _is_toolset(value: t.Any) -> bool:
    try:
        from pydantic_ai.toolsets import AbstractToolset
    except ImportError:  # pragma: no cover - the agent extra is installed wherever agents run
        return False
    return isinstance(value, AbstractToolset)


def _resolved(tools: AgentTools) -> t.Any:
    """Return the toolset *tools* offers, with its instructions, or None."""
    from pydantic_ai import FunctionToolset

    toolset = tools.toolset
    if toolset is not None and not _is_toolset(toolset):
        toolset = toolset()
        if not _is_toolset(toolset):
            raise TypeError(
                f"An AgentTools toolset callable returned {type(toolset).__name__}, "
                "not a pydantic-ai toolset."
            )
    if not tools.instructions:
        return toolset
    notes = FunctionToolset([], instructions=tools.instructions)
    if toolset is None:
        return notes
    from pydantic_ai.toolsets import CombinedToolset

    return CombinedToolset([toolset, notes])


class ExtensionTools:
    """The extension toolsets of one app, built once and offered to each run of the agents they are for."""

    def __init__(self, tools: t.Sequence[AgentTools]):
        self.tools = list(tools)
        self._toolsets: list[tuple[AgentTools, t.Any]] | None = None

    @property
    def places(self) -> dict[str, str]:
        """The component each extension tool places, by tool name."""
        return {
            tool: component for tools in self.tools for tool, component in tools.places.items()
        }

    def _built(self) -> list[tuple[AgentTools, t.Any]]:
        if self._toolsets is None:
            built = []
            for tools in self.tools:
                try:
                    toolset = _resolved(tools)
                except Exception:
                    logger.exception(
                        "An agent toolset could not be built; the agents go without it"
                    )
                    continue
                if toolset is not None:
                    built.append((tools, toolset))
            self._toolsets = built
        return self._toolsets

    def for_run(self, surface: str, agent: t.Any) -> list[t.Any]:
        """Return the toolsets for a run of *agent* on *surface*.

        A toolset with a tool the agent has already, e.g. from a host's agent
        factory that still adds it itself, is left out for that agent, since
        pydantic-ai refuses two tools of one name.
        """
        own = _tool_names(agent)
        offered = []
        for tools, toolset in self._built():
            if surface not in tools.surfaces:
                continue
            names = _tool_names(toolset)
            if names & own:
                logger.debug(
                    "%s has the tools %s already", getattr(agent, "name", agent), names & own
                )
                continue
            own |= names
            offered.append(toolset)
        return offered


def _tool_names(value: t.Any) -> set[str]:
    """Return the names of the tools a toolset, or an agent's toolsets, declare up front."""
    from pydantic_ai import Agent

    if isinstance(value, Agent):
        names: set[str] = set()
        for toolset in value.toolsets:
            names |= _tool_names(toolset)
        return names
    tools = getattr(value, "tools", None)
    if isinstance(tools, dict):
        return set(tools)
    names = set()
    for child in getattr(value, "toolsets", None) or ():
        names |= _tool_names(child)
    wrapped = getattr(value, "wrapped", None)
    if wrapped is not None:
        names |= _tool_names(wrapped)
    return names
