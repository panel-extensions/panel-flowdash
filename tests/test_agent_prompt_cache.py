"""The default agent's instructions are sent as literal text, so a model with a prompt cache caches them."""

import importlib.util
import json
from dataclasses import replace

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import DeferredToolRequests, DeferredToolResults, ToolReturn
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel

from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset


def _parts_model(seen):
    def respond(messages, info):
        seen.append(info.model_request_parameters.instruction_parts)
        return ModelResponse(parts=[TextPart("ok")])

    return FunctionModel(respond)


@pytest.mark.parametrize("factory", [create_agent, create_explore_agent])
async def test_the_instructions_start_with_a_literal_part(ops, factory):
    # pydantic-ai places the instructions' cache breakpoint after their literal parts only.
    seen = []
    agent = factory(_parts_model(seen))
    result = await agent.run("Hi", deps=FlowDashDeps(ops))
    await agent.run("Again", message_history=result.all_messages(), deps=FlowDashDeps(ops))
    for parts in seen:
        first = parts[0]
        assert not first.dynamic
        assert "get_dashboard" in first.content and "Components you may place" not in first.content
        assert all(part.dynamic for part in parts[1:])


async def test_the_literal_instructions_follow_the_profile_of_each_run(ops):
    seen = []
    agent = create_agent(_parts_model(seen))
    # As a session's request on a dashboard, which offers the command palette's tools.
    deps = FlowDashDeps(ops, offers_palette=True)
    result = await agent.run("Hi", deps=deps)
    deps = FlowDashDeps(ops, surface="report_insert", offers_palette=True)
    await agent.run("A paragraph", message_history=result.all_messages(), deps=deps)
    dashboard, inserting = (parts[0] for parts in seen)
    assert not dashboard.dynamic and not inserting.dynamic
    assert "new_dashboard" in dashboard.content and "list_commands" in dashboard.content
    assert "new_dashboard" not in inserting.content and "list_commands" not in inserting.content


@pytest.mark.parametrize("large", [False, True], ids=["cacheable-prefix", "large-results"])
async def test_only_large_discovery_results_are_stubbed_in_later_turns(ops, large):
    if large:
        description = "Some details. " * 200
        ops.set_settings({"description": description})
        specs = ops.editor.component_specs
        specs["T/scaled"] = replace(specs["T/scaled"], description=description)
    requests = []

    def respond(messages, info):
        requests.append(list(messages))
        step = len(requests) % 3
        if step == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart("get_dashboard", {}),
                    ToolCallPart("list_components", {"components": ["T/scaled"]}),
                    ToolCallPart("list_dashboards", {}),
                ]
            )
        if step == 2:
            return ModelResponse(parts=[ToolCallPart("get_dashboard", {})])
        return ModelResponse(parts=[TextPart("ok")])

    def results(messages):
        parts = [p for m in messages for p in m.parts]
        calls = [p.tool_call_id for p in parts if isinstance(p, ToolCallPart)]
        returns = [p for p in parts if isinstance(p, ToolReturnPart)]
        assert calls == [p.tool_call_id for p in returns]
        return {p.tool_call_id: p.content for p in returns}

    agent = create_agent(FunctionModel(respond))
    first = await agent.run("Hi", deps=FlowDashDeps(ops))
    original = results(first.all_messages())
    dashboard, schema, dashboards, reread = original
    assert "# revision:" in original[dashboard] and "maximum" in original[schema]
    second = await agent.run("Again", message_history=first.all_messages(), deps=FlowDashDeps(ops))
    assert results(requests[2]) == original
    trimmed = results(requests[3])
    assert trimmed.keys() == original.keys()
    assert trimmed[dashboards] == original[dashboards]
    if large:
        for key in (dashboard, schema, reread):
            assert "call again" in trimmed[key] and len(trimmed[key]) < len(original[key])
    else:
        assert requests[3][: len(requests[2])] == requests[2]
    assert results(requests[4]).items() >= trimmed.items()
    for start in (0, 3):
        middle = results(requests[start + 1])
        assert list(middle.values())[-3:] == list(original.values())[:3]
        assert results(requests[start + 2]).items() >= middle.items()
    assert results(first.all_messages()) == original
    assert results(second.all_messages()).items() >= original.items()


@pytest.mark.parametrize("step", ["add_node", "snapshot"])
async def test_approval_and_tool_content_continue_the_current_turn(ops, step):
    previous = "old dashboard\n" * 200
    failure = "lookup failed\n" * 200
    history = [
        ModelRequest(parts=[UserPromptPart("Inspect the dashboard")]),
        ModelResponse(
            parts=[
                ToolCallPart("get_dashboard", {}, tool_call_id="old"),
                ToolCallPart("list_components", {}, tool_call_id="failed"),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart("get_dashboard", previous, tool_call_id="old"),
                ToolReturnPart(
                    "list_components", failure, tool_call_id="failed", outcome="failed"
                ),
            ]
        ),
        ModelResponse(parts=[TextPart("Inspected")]),
    ]
    ops.set_settings({"description": "Current dashboard. " * 200})
    dashboard = ops.get_dashboard()
    requests = []

    def respond(messages, info):
        requests.append(list(messages))
        if len(requests) == 1:
            return ModelResponse(parts=[ToolCallPart("get_dashboard", {})])
        if len(requests) == 2:
            args = {"component": "T/number"} if step == "add_node" else {}
            return ModelResponse(parts=[ToolCallPart(step, args)])
        return ModelResponse(parts=[TextPart("Done")])

    agent = create_agent(
        FunctionModel(respond),
        tools=["get_dashboard"],
        toolsets=[dashboard_toolset(["add_node"]).approval_required()],
        output_type=[str, DeferredToolRequests],
    )

    @agent.tool_plain
    def snapshot():
        return ToolReturn("Captured", content=["Dashboard image"])

    deps = FlowDashDeps(ops)
    result = await agent.run("Continue", message_history=history, deps=deps)
    if step == "add_node":
        (call,) = result.output.approvals
        result = await agent.run(
            message_history=result.all_messages(),
            deferred_tool_results=DeferredToolResults(approvals={call.tool_call_id: True}),
            deps=deps,
        )
    else:
        assert any(isinstance(p, UserPromptPart) for p in requests[-1][-1].parts)
    assert result.output == "Done"
    old, failed, current, action = [
        p for m in requests[-1] for p in m.parts if isinstance(p, ToolReturnPart)
    ]
    assert "call again" in old.content
    assert failed.content == failure
    assert current.content == dashboard
    assert action.tool_name == step and action.outcome == "success"


def _openrouter(name):
    import httpx
    from openai import AsyncOpenAI
    from pydantic_ai.models.openrouter import OpenRouterModel
    from pydantic_ai.providers.openrouter import OpenRouterProvider

    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        message = {"role": "assistant", "content": "ok"}
        choice = {"index": 0, "finish_reason": "stop", "message": message}
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "provider": "Test",
                "model": name,
                "usage": usage,
                "choices": [choice],
            },
        )

    client = AsyncOpenAI(
        api_key="x",
        base_url="https://openrouter.test/api/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    return OpenRouterModel(name, provider=OpenRouterProvider(openai_client=client)), bodies


@pytest.mark.skipif(importlib.util.find_spec("openai") is None, reason="needs the openai package")
async def test_an_anthropic_model_gets_a_cache_breakpoint_on_the_instructions_every_turn(ops):
    model, bodies = _openrouter("anthropic/claude-haiku-5.5")
    agent = create_agent(model, model_settings={"cache": True})
    result = await agent.run("Hi", deps=FlowDashDeps(ops))
    await agent.run("Again", message_history=result.all_messages(), deps=FlowDashDeps(ops))

    breakpoint = {"type": "ephemeral", "ttl": "5m"}
    for body in bodies:
        system = body["messages"][0]
        assert system["role"] == "system" and isinstance(system["content"], list)
        assert system["content"][-1]["cache_control"] == breakpoint
        assert system["content"][0]["text"].startswith("You help people build")
    # The second turn's system message is the first's, so it reads the cache the first wrote.
    assert bodies[0]["messages"][0] == bodies[1]["messages"][0]
