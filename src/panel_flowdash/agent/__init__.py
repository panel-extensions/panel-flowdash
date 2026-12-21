"""Reading, checking and editing dashboards as YAML, for people and AI agents.

The YAML format, its JSON Schema, validation and the operations API need
nothing beyond panel-flowdash itself. See the dashboard YAML format reference
for the specification. `palette_actions` builds on panel-agents, which
FlowDash always installs. The agent itself (`create_agent`, `FlowDashDeps`,
`dashboard_toolset`, `approval_policy`, and `DashboardToolCalls` or `guarded`
to run an extension's tools as the dashboard tools run) runs on pydantic-ai, so it needs the
``panel-flowdash[agent]`` extra; all of these are imported on first use.
"""

from typing import TYPE_CHECKING

from panel_flowdash.agent.extensions import PROFILES, AgentTools
from panel_flowdash.agent.models import parse_models
from panel_flowdash.agent.ops import (
    DashboardOps,
    NotApplied,
    NotFound,
    OperationError,
    OutputUnavailable,
    TilePlacement,
    read_revision,
)
from panel_flowdash.agent.schema import SCHEMA_ID, component_schema, dashboard_schema
from panel_flowdash.agent.snapshot import DashboardSnapshot
from panel_flowdash.agent.starters import StarterContext, default_starter_questions
from panel_flowdash.agent.step_text import (
    ChatNotice,
    NoticeAction,
    StepText,
    register_chat_notice,
    register_notice_action,
    register_step_text,
)
from panel_flowdash.agent.steps import REFUSAL_PREFIXES, same_target
from panel_flowdash.agent.validation import Issue, validate_dashboard
from panel_flowdash.agent.yaml_format import (
    FORMAT_VERSION,
    DashboardYAMLError,
    dashboard_from_yaml,
    dashboard_to_yaml,
    own_name,
    parse_yaml,
)

if TYPE_CHECKING:
    from panel_flowdash.agent.actions import palette_actions
    from panel_flowdash.agent.assistant import create_agent, create_explore_agent
    from panel_flowdash.agent.chrome import TOOL_LABELS, register_tool_labels
    from panel_flowdash.agent.exploration import ExplorationOps
    from panel_flowdash.agent.mcp import (
        MCPApprovalRule,
        ResilientMCPToolset,
        ToolAuthorizeCapability,
        build_mcp_toolset,
        build_mcp_toolsets,
        mcp_approval_rules,
    )
    from panel_flowdash.agent.tool_calls import DashboardToolCalls, guarded, run_tool_call
    from panel_flowdash.agent.tools import (
        LAYOUT_TOOLS,
        PROFILE_TOOLS,
        REPORT_TOOLS,
        TOOLS,
        FlowDashDeps,
        approval_policy,
        dashboard_toolset,
        offered_in,
        open_model,
        profile_tools,
    )

# The names that need the agent extra, by the module that defines them.
_AGENT_NAMES = {
    "DashboardToolCalls": "tool_calls",
    "ExplorationOps": "exploration",
    "FlowDashDeps": "tools",
    "LAYOUT_TOOLS": "tools",
    "MCPApprovalRule": "mcp",
    "PROFILE_TOOLS": "tools",
    "REPORT_TOOLS": "tools",
    "ResilientMCPToolset": "mcp",
    "TOOLS": "tools",
    "TOOL_LABELS": "chrome",
    "ToolAuthorizeCapability": "mcp",
    "approval_policy": "tools",
    "build_mcp_toolset": "mcp",
    "build_mcp_toolsets": "mcp",
    "create_agent": "assistant",
    "create_explore_agent": "assistant",
    "dashboard_toolset": "tools",
    "guarded": "tool_calls",
    "mcp_approval_rules": "mcp",
    "offered_in": "tools",
    "open_model": "tools",
    "profile_tools": "tools",
    "register_tool_labels": "chrome",
    "run_tool_call": "tool_calls",
}


def __getattr__(name):
    import importlib

    if name == "palette_actions":
        return importlib.import_module(f"{__name__}.actions").palette_actions
    module = _AGENT_NAMES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    try:
        return getattr(importlib.import_module(f"{__name__}.{module}"), name)
    except ImportError as exc:
        raise ImportError(
            f"panel_flowdash.agent.{name} needs the agent extra: "
            "pip install 'panel-flowdash[agent]'"
        ) from exc


__all__ = [
    "FORMAT_VERSION",
    "LAYOUT_TOOLS",
    "PROFILES",
    "PROFILE_TOOLS",
    "REFUSAL_PREFIXES",
    "REPORT_TOOLS",
    "SCHEMA_ID",
    "TOOLS",
    "TOOL_LABELS",
    "AgentTools",
    "ChatNotice",
    "DashboardOps",
    "DashboardSnapshot",
    "DashboardToolCalls",
    "DashboardYAMLError",
    "ExplorationOps",
    "FlowDashDeps",
    "Issue",
    "MCPApprovalRule",
    "NotApplied",
    "NotFound",
    "NoticeAction",
    "OperationError",
    "OutputUnavailable",
    "ResilientMCPToolset",
    "StarterContext",
    "StepText",
    "TilePlacement",
    "ToolAuthorizeCapability",
    "approval_policy",
    "build_mcp_toolset",
    "build_mcp_toolsets",
    "component_schema",
    "create_agent",
    "create_explore_agent",
    "dashboard_from_yaml",
    "dashboard_schema",
    "dashboard_to_yaml",
    "dashboard_toolset",
    "default_starter_questions",
    "guarded",
    "mcp_approval_rules",
    "offered_in",
    "open_model",
    "own_name",
    "palette_actions",
    "parse_models",
    "parse_yaml",
    "profile_tools",
    "read_revision",
    "register_chat_notice",
    "register_notice_action",
    "register_step_text",
    "register_tool_labels",
    "run_tool_call",
    "same_target",
    "validate_dashboard",
]
