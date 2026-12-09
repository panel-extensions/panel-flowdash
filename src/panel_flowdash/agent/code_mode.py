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
from .tools import ToolText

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
#: model last saw it, the report's tools and making a dashboard from a template.
CODE_MODE_TOOLS = (
    "list_components",
    "get_dashboard",
    "open_dashboard",
    *RESULT_TYPES,
)

INSTRUCTIONS = """
Work in code mode: build or change a dashboard with run_code, in as few calls as you can.
One script can add the nodes, connect them, set their config, lay out the tiles and
validate the result. The dashboard functions take keyword arguments and return a dict:
"message" is what a tool call would have said, and the edit functions add "node",
"problems" and "warnings" from the node's config check. A refused or failed call raises
an exception that stops the script unless you catch it; the edits made before it stay.
Saving, deleting, sharing, exporting, templates and the report stay tool calls: call
save_dashboard on its own, after the script, when the user asked to save.
""".strip()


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
    """Shows the approvals a script's calls wait for, so the user can decide them mid-script.

    panel-agents' runner resolves approvals inside the run and learns of
    them from the run's event stream. A call a script makes waits inside
    the ``run_code`` call, whose events are only streamed once it returns,
    so the request is put on the runner's state here instead. Calls the
    model made itself are left to the stream.
    """

    runner: t.Any = None

    async def handle_deferred_tool_calls(self, ctx: RunContext[t.Any], *, requests):
        runner = self.runner
        state = runner.state
        made = _model_calls(ctx)
        policy = runner.approval_policy
        from panel_agents import events as ev

        for call in requests.approvals:
            if call.tool_call_id in made or call.tool_call_id in state.approvals:
                continue
            args = runner._validated.get(call.tool_call_id, call.args_as_dict())
            tool_def = runner._tool_defs.get(call.tool_name)
            rule = policy.rule_for(call.tool_name, args) if policy is not None else None
            state.apply(
                ev.ApprovalRequested(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.tool_name,
                    args=args,
                    schema=tool_def.parameters_json_schema if tool_def else None,
                    description=tool_def.description if tool_def else None,
                    labels=dict(rule.labels) if rule is not None and rule.labels else None,
                    run_id=runner.run_id,
                )
            )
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
    "script_result",
    "uses_code_mode",
]
