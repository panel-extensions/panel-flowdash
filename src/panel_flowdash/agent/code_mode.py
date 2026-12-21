"""Code mode: the assistant writes a Python script that calls the dashboard tools as functions.

Instead of one model request per tool call, the model sends one ``run_code``
call whose script builds a dashboard: adds nodes, connects them, lays out the
tiles and validates the result. The script runs in Monty, Pydantic's sandboxed
Python interpreter, through ``pydantic-ai-harness``'s ``CodeMode``; it cannot
reach files, the environment or the network, and every function it calls is a
dashboard tool that runs on the host, with the user's rights, as a tool call
would.

Opt in with ``create_agent(code_mode=True)`` or ``FlowDashApp(agent_code_mode=True)``.
Needs the ``panel-flowdash[agent-code]`` extra. Experimental.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass, replace
from typing import NotRequired

from pydantic import TypeAdapter
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturn
from pydantic_ai.toolsets import WrapperToolset
from typing_extensions import TypedDict

from .steps import REFUSAL_PREFIXES
from .tool_calls import ToolText

MISSING = (
    "The assistant's code mode needs pydantic-ai-harness with Monty: "
    'pip install "panel-flowdash[agent-code]".'
)

if t.TYPE_CHECKING:
    from pydantic_ai.toolsets import ToolsetTool


class EditResult(TypedDict):
    """What an edit did: its message, the node it is about and what the node's config check found."""

    message: str
    node: NotRequired[str]
    problems: NotRequired[list[str]]
    warnings: NotRequired[list[str]]
    pending: NotRequired[list[str]]


class IssueDict(TypedDict):
    severity: str
    path: str
    message: str


class ValidationResult(TypedDict):
    message: str
    ok: bool
    issues: list[IssueDict]


class PreviewResult(TypedDict):
    message: str
    preview: dict[str, t.Any]


class DashboardList(TypedDict):
    message: str
    dashboards: list[dict[str, t.Any]]


class GroupResult(TypedDict):
    message: str
    group: str
    nodes: NotRequired[list[str]]


_EDITS = (
    "add_node",
    "remove_node",
    "set_config",
    "connect",
    "disconnect",
    "set_transform",
    "place_tile",
    "arrange_canvas",
    "arrange_tiles",
    "ungroup",
    "set_settings",
    "set_title",
    "add_filter",
    "remove_filter",
    "declare_parameter",
    "remove_parameter",
)

#: What each script function returns, by tool name.
RESULT_TYPES: dict[str, type] = {
    **dict.fromkeys(_EDITS, EditResult),
    "group_nodes": GroupResult,
    "validate_dashboard": ValidationResult,
    "preview_dashboard": PreviewResult,
    "list_dashboards": DashboardList,
}

#: The dashboard tools a script can call. The rest stay tool calls: those that store,
#: delete, share or export, which the user approves with what they will store as the
#: model last saw it, the report's tools, those that make, move to or go to another
#: asset, the picture of the dashboard and the web tables.
CODE_MODE_TOOLS = (
    "list_components",
    "get_dashboard",
    "open_dashboard",
    *RESULT_TYPES,
)


def instructions(names: t.Collection[str]) -> str:
    """Return what the model is told about code mode in a run offering the script tools *names*."""
    steps = [
        step
        for name, step in (
            ("add_node", "add the nodes"),
            ("connect", "connect them"),
            ("set_config", "set their config"),
            ("place_tile", "lay out the tiles"),
            ("validate_dashboard", "validate the result"),
        )
        if name in names
    ]
    example = f"One script can {', '.join(steps)}.\n" if steps else ""
    return (
        "Work in code mode: call the dashboard functions from run_code, in as few calls as you can.\n"
        f"{example}"
        "The functions take keyword arguments and return a dict: "
        '"message" is what a tool\ncall would have said, and edits of a node add "node", '
        '"problems" and "warnings" from\nits config check. A refused or failed call raises an '
        "exception that stops the script\nunless you catch it; the edits made before it stay.\n"
        "Tools that are not functions in run_code stay tool calls: call them on their own,\n"
        "outside scripts, and save only after the script that made the changes."
    )


#: What the model is told in a run offering every script tool.
INSTRUCTIONS = instructions(CODE_MODE_TOOLS)


def script_result(value: t.Any) -> t.Any:
    """Return a tool's result as a script sees it: ``{"message": text, **data}``.

    A refusal is raised instead, so a script stops at it rather than carry on.
    """
    if isinstance(value, ToolReturn):
        return replace(value, return_value=script_result(value.return_value))
    if not isinstance(value, str):
        return value
    if value.startswith(REFUSAL_PREFIXES):
        raise RuntimeError(str(value))
    data = value.data if isinstance(value, ToolText) else {}
    return {"message": str(value), **data}


@dataclass
class ScriptResults(WrapperToolset):
    """Gives the script functions typed results, see :data:`RESULT_TYPES`.

    It wraps the dashboard tools only in code mode, where the tools in
    *names* are called from scripts only, so tool calls read the same text.
    """

    names: t.Collection[str] = ()

    async def get_tools(self, ctx: RunContext[t.Any]) -> dict[str, ToolsetTool[t.Any]]:
        tools = dict(await super().get_tools(ctx))
        for name, tool in tools.items():
            if name in self.names and name in RESULT_TYPES:
                schema = _schema(RESULT_TYPES[name])
                tools[name] = replace(tool, tool_def=replace(tool.tool_def, return_schema=schema))
        return tools

    async def call_tool(self, name, tool_args, ctx, tool) -> t.Any:
        result = await super().call_tool(name, tool_args, ctx, tool)
        if name in self.names and name in RESULT_TYPES:
            return script_result(result)
        return result


_SCHEMAS: dict[type, dict[str, t.Any]] = {}


def _schema(kind: type) -> dict[str, t.Any]:
    if kind not in _SCHEMAS:
        _SCHEMAS[kind] = TypeAdapter(kind).json_schema()
    return _SCHEMAS[kind]


def code_mode(
    names: t.Collection[str] = CODE_MODE_TOOLS, **options: t.Any
) -> AbstractCapability[t.Any]:
    """Return the ``CodeMode`` capability running the dashboard tools *names* in scripts.

    *options* go to ``CodeMode``, e.g. ``resource_limits={"max_duration_seconds": 10}``
    or ``max_tool_calls``.
    """
    try:
        from pydantic_ai_harness import CodeMode
    except ImportError as exc:
        raise ImportError(MISSING) from exc
    return CodeMode(tools=list(names), **options)


@dataclass
class ScriptApprovals(AbstractCapability[t.Any]):
    """Shows the approvals a script's calls wait for without a delay.

    panel-agents' runner shows a request once the run's event stream has
    reported it. A call a script makes waits inside the ``run_code`` call,
    whose events are only streamed once it returns, so the runner would wait
    out its own timeout first. The request is handed to the stream here
    instead. Calls the model made itself are left to the stream.
    """

    runner: t.Any = None

    async def handle_deferred_tool_calls(self, ctx: RunContext[t.Any], *, requests):
        stream = self.runner._stream
        made = _model_calls(ctx)
        for call in requests.approvals:
            if call.tool_call_id not in made:
                stream._requested[call.tool_call_id] = stream.approval_request(
                    call, requests.metadata
                )
        async with stream.requests_changed:
            stream.requests_changed.notify_all()
        return None


def _model_calls(ctx: RunContext[t.Any]) -> set[str]:
    for message in reversed(ctx.messages):
        if isinstance(message, ModelResponse):
            return {p.tool_call_id for p in message.parts if isinstance(p, ToolCallPart)}
    return set()


def uses_code_mode(agent: t.Any) -> bool:
    """Whether *agent* runs tools in scripts, so its runner needs :class:`ScriptApprovals`."""
    pending = [getattr(agent, "root_capability", None)]
    while pending:
        capability = pending.pop()
        if type(capability).__name__ == "CodeMode":
            return True
        pending.extend(getattr(capability, "capabilities", None) or ())
    return False


__all__ = [
    "CODE_MODE_TOOLS",
    "INSTRUCTIONS",
    "RESULT_TYPES",
    "ScriptApprovals",
    "ScriptResults",
    "code_mode",
    "instructions",
    "script_result",
    "uses_code_mode",
]
