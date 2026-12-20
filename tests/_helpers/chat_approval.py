import pytest

pytest.importorskip("pydantic_ai")

from panel_agents import events as ev

TOOL = "mcp_slack__post_message"


ARGS = {"channel": "#wind-ops", "text": "New capacity peaked in 2020."}


def _ask(state, call_id="c1", args=ARGS, run_id="run-1"):
    state.apply_many(
        [
            ev.RunStarted(run_id=run_id),
            ev.ToolCallStart(tool_call_id=call_id, tool_name=TOOL, run_id=run_id),
            ev.ToolCallEnd(tool_call_id=call_id, run_id=run_id),
            ev.ApprovalRequested(
                tool_call_id=call_id,
                tool_name=TOOL,
                args=dict(args),
                schema={
                    "type": "object",
                    "properties": {"channel": {"type": "string"}, "text": {"type": "string"}},
                },
                run_id=run_id,
            ),
        ]
    )
