"""Agent tools and instructions an app or a component library adds to every agent FlowDash runs.

``FlowDashApp(agent_toolsets=..., agent_instructions=...)`` and a component
library's ``__flowdash_agent_tools__`` give the assistant and the Explore
agent more tools, whichever way the app builds them: FlowDash's default
agents, those an ``agent_factory`` builds, or ready-made ones. FlowDash adds
them to each run, as it does an MCP server's tools, so a host needs no agent
factory of its own to offer a library's tools.
"""

from __future__ import annotations

import contextvars
import functools
import importlib
import logging
import typing as t
from dataclasses import dataclass, field

from panel_flowdash.component_library import ComponentLibraryError

logger = logging.getLogger(__name__)

#: Module attribute a component library sets to declare the agent tools it offers.
AGENT_TOOLS_ATTRIBUTE = "__flowdash_agent_tools__"

#: What an agent run is for, each with its own set of tools: a project chat, questions about the
#: open asset, editing a dashboard, editing a report, and inserting at one place in a report.
PROFILES = ("chat", "explore", "dashboard_edit", "report_edit", "report_insert")

#: The former surfaces, the agents of a FlowDash session, and the profiles each stands for.
SURFACE_PROFILES = {
    "assistant": ("dashboard_edit", "report_edit", "report_insert"),
    "explore": ("chat", "explore"),
}

#: The former names of what ``AgentTools.surfaces`` takes.
SURFACES = tuple(SURFACE_PROFILES)


def as_profiles(names: str | t.Iterable[str]) -> tuple[str, ...]:
    """Return the profiles *names* stand for, profiles or the former surfaces, in ``PROFILES`` order.

    ``"explore"`` stands for both the Explore view's profile and chats', as
    the surface of that name did.
    """
    names = (names,) if isinstance(names, str) else tuple(names)
    unknown = [n for n in names if n not in PROFILES and n not in SURFACE_PROFILES]
    if unknown:
        raise ValueError(
            f"AgentTools surfaces must be among {', '.join(PROFILES)} "
            f"(or {', '.join(SURFACES)}), not {unknown[0]!r}."
        )
    wanted = {p for n in names for p in SURFACE_PROFILES.get(n, (n,))}
    return tuple(p for p in PROFILES if p in wanted)


def surface_of(profile: str) -> str:
    """Return the former surface *profile* belongs to, ``"assistant"`` or ``"explore"``."""
    for surface, profiles in SURFACE_PROFILES.items():
        if profile in profiles:
            return surface
    raise ValueError(f"Unknown agent profile {profile!r}; they are {', '.join(PROFILES)}.")


@dataclass(frozen=True)
class AgentTools:
    """Tools, and instructions about them, that FlowDash offers its agents.

    Parameters
    ----------
    toolset
        A pydantic-ai toolset taking ``FlowDashDeps``, or a callable without
        arguments returning one, called once per agent session, on its first
        run. None offers *instructions* only. Its tools act through
        ``ctx.deps.ops``: in the Explore view that is an ``ExplorationOps``,
        which keeps the dashboard and earlier answers as they are, so the
        tools must not reach the app or the editor some other way.
    instructions
        Added to the instructions of every run the toolset is offered to.
    surfaces
        The profiles of the runs offered the toolset, see ``PROFILES``:
        ``"chat"``, ``"explore"``, ``"dashboard_edit"``, ``"report_edit"``
        and ``"report_insert"``. The former surfaces still name theirs:
        ``"assistant"`` the three editing profiles and ``"explore"`` both
        ``"chat"`` and ``"explore"``. Kept as the profiles they stand for.
    places
        The component each tool places, by tool name, so placing one the app
        treats as sensitive needs the person's approval, as ``add_node`` of
        that component does. A tool may place a sensitive component only if
        it declares it here: placing another one, or one from a tool that
        declares none, is refused.
    """

    toolset: t.Any = None
    instructions: str = ""
    surfaces: tuple[str, ...] = PROFILES
    places: t.Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        """Keep the profiles the surfaces stand for, and *places*, as a tuple and a dict."""
        object.__setattr__(self, "surfaces", as_profiles(self.surfaces))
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

    def for_run(
        self,
        surface: str,
        agent: t.Any,
        sensitive: t.Callable[[str], bool] | None = None,
        offered: t.Sequence[t.Any] = (),
    ) -> list[t.Any]:
        """Return the toolsets for a run of *agent* in profile *surface*.

        A former surface, ``"assistant"`` or ``"explore"``, stands for its
        first profile, ``"dashboard_edit"`` or ``"chat"``.

        A toolset with a tool the agent, or one of the toolsets *offered* to
        the run already, has, e.g. from a host's agent factory that still
        adds it itself, is left out for that run, since pydantic-ai refuses
        two tools of one name. *sensitive* tells whether a component is one
        the app treats as sensitive: while a tool runs, the operations refuse
        to place one but the component it declares in ``AgentTools.places``.
        """
        profile = SURFACE_PROFILES.get(surface, (surface,))[0]
        own = _tool_names(agent)
        for toolset in offered:
            own |= _tool_names(toolset)
        extensions: set[str] = set()
        added = []
        for tools, toolset in self._built():
            if profile not in tools.surfaces:
                continue
            names = _tool_names(toolset)
            if clash := names & extensions:
                logger.warning(
                    "Two agent toolsets offer the tools %s; the second is left out",
                    ", ".join(sorted(clash)),
                )
                continue
            if names & own:
                logger.debug(
                    "%s has the tools %s already", getattr(agent, "name", agent), names & own
                )
                continue
            extensions |= names
            added.append(_guarded(toolset, tools.places, sensitive or _never))
        return added


@dataclass(frozen=True)
class _RunningTool:
    tool: str
    places: str | None
    sensitive: t.Callable[[str], bool]


_running_tool: contextvars.ContextVar[_RunningTool | None] = contextvars.ContextVar(
    "flowdash_extension_tool", default=None
)


def _never(_component_id: str) -> bool:
    return False


def placement_refusal(component_id: str, resolve: t.Callable[[str], str]) -> str | None:
    """Say why the extension tool running now may not place *component_id*, or None if it may.

    *resolve* gives a component's current id. Placing a sensitive component
    needs the person's approval, which a tool is asked for only for the
    component it declares in ``AgentTools.places``.
    """
    running = _running_tool.get()
    if running is None or not running.sensitive(component_id):
        return None
    if running.places is not None and resolve(running.places) == resolve(component_id):
        return None
    return (
        f"{running.tool} may not place '{component_id}': placing it needs the person's "
        "approval, which a tool gets only for the component it declares in AgentTools.places"
    )


def running_tool() -> _RunningTool | None:
    """Return the extension tool running now, if one is."""
    return _running_tool.get()


def _guarded(toolset: t.Any, places: t.Mapping[str, str], sensitive) -> t.Any:
    """Return *toolset* recording which of its tools runs, so the operations can check what it places."""
    return _guarded_class()(toolset, dict(places), sensitive)


@functools.cache
def _guarded_class() -> type:
    from pydantic_ai.toolsets import WrapperToolset

    @dataclass
    class GuardedToolset(WrapperToolset):
        places: dict[str, str] = field(default_factory=dict)
        sensitive: t.Callable[[str], bool] = _never

        async def call_tool(self, name, tool_args, ctx, tool):
            token = _running_tool.set(_RunningTool(name, self.places.get(name), self.sensitive))
            try:
                return await self.wrapped.call_tool(name, tool_args, ctx, tool)
            finally:
                _running_tool.reset(token)

    return GuardedToolset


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
