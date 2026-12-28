import pytest

pytest.importorskip("pydantic_ai")

import asyncio
import inspect

import panel as pn
import param
from panel_agents import events as ev
from panel_agents.adapters.pydantic_ai import AgentRunner
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from panel_flowdash import register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.agent.assistant import create_agent
from panel_flowdash.agent.tools import FlowDashDeps, approval_policy, dashboard_toolset
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.editor import FlowDash
from tests._helpers.editors import COMPONENTS


class Factory:
    """Records what FlowDash asked for and builds an agent whose model answers with its id."""

    def __init__(self, create=create_agent):
        self.calls = []
        self.answered = []
        self._create = create

    def __call__(self, model, choice):
        self.calls.append((model, choice.id, choice.label))

        async def stream(messages, info, model_id=choice.id):
            self.answered.append(model_id)
            yield "ok"

        return self._create(FunctionModel(stream_function=stream))


FETCHED = []


class FetchConfig(param.Parameterized):
    url = param.String(default="")


@register(
    page=False,
    component=True,
    title="Fetch",
    config_schema=FetchConfig,
    aliases=["Old/fetch"],
    provides=[{"key": "out", "type": "str"}],
    requires=[{"key": "url", "type": "str", "required": False}],
)
def fetch(config, instance_config):
    FETCHED.append(instance_config.url)
    return "fetch"


@register(page=False, component=True, title="Text", provides=[{"key": "text", "type": "str"}])
def text(config):
    config.text = "http://y"
    return "text"


class QueryConfig(param.Parameterized):
    sql = param.String(default="")
    limit = param.Integer(default=10)


@register(
    page=False,
    component=True,
    title="Query",
    config_schema=QueryConfig,
    aliases=["Old/query"],
    port_aliases={"query": "sql", "source": "table"},
    provides=[{"key": "rows", "type": "str"}],
    requires=[{"key": "table", "type": "str", "required": False}],
)
def query(config, instance_config):
    return "query"


class SourceConfig(param.Parameterized):
    value = param.String(default="FROM_A")


@register(
    page=False,
    component=True,
    title="Source A",
    config_schema=SourceConfig,
    provides=[{"key": "text", "type": "str"}],
)
def source_a(config, instance_config):
    config.text = instance_config.value
    return "a"


@register(page=False, component=True, title="Source B", provides=[{"key": "text", "type": "str"}])
def source_b(config):
    config.text = "FROM_B"
    return "b"


class SinkConfig(param.Parameterized):
    n = param.Number(default=0)
    options = param.Dict(default={})


@register(
    page=False,
    component=True,
    title="Sink",
    config_schema=SinkConfig,
    requires=[
        {"key": "table", "type": "str", "required": False},
        {"key": "tables", "type": "str", "multiple": True, "required": False},
    ],
)
def sink(config, instance_config):
    return "sink"


WITH_FETCH = {
    **COMPONENTS,
    "T/fetch": fetch,
    "T/text": text,
    "T/query": query,
    "P/srca": source_a,
    "P/srcb": source_b,
    "P/sink": sink,
}


def _results(messages):
    return [
        p
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, (ToolReturnPart, RetryPromptPart))
    ]


def _streaming(model):
    """A FunctionModel for *model* that also streams its parts."""

    async def stream(messages, info):
        for i, part in enumerate(model(messages, info).parts):
            if isinstance(part, TextPart):
                yield part.content
            else:
                yield {
                    i: DeltaToolCall(
                        name=part.tool_name,
                        json_args=part.args_as_json_str(),
                        tool_call_id=part.tool_call_id,
                    )
                }

    return FunctionModel(model, stream_function=stream)


def responses(*steps):
    """A model making each step's calls in one response, then reporting the tool results."""

    def model(messages, info):
        done = sum(isinstance(m, ModelResponse) for m in messages)
        if done < len(steps):
            return ModelResponse(
                parts=[
                    ToolCallPart(name, args, tool_call_id=f"call-{done}-{i}")
                    for i, (name, args) in enumerate(steps[done])
                ]
            )
        contents = [
            r.content if isinstance(r, ToolReturnPart) else r.model_response()
            for r in _results(messages)
        ]
        return ModelResponse(parts=[TextPart("Done: " + " | ".join(map(str, contents)))])

    return _streaming(model)


def scripted(*calls):
    """A model that makes *calls*, one per step, then reports the last tool result.

    A call's args may be a callable taking the contents of the earlier tool
    results, for args that depend on them, such as node names.
    """

    def model(messages, info):
        results = _results(messages)
        if len(results) < len(calls):
            name, args = calls[len(results)]
            if callable(args):
                args = args([str(r.content) for r in results])
            return ModelResponse(
                parts=[ToolCallPart(name, args, tool_call_id=f"call-{len(results) + 1}")]
            )
        last = results[-1]
        content = last.content if isinstance(last, ToolReturnPart) else last.model_response()
        return ModelResponse(parts=[TextPart(f"Done: {content}")])

    return _streaming(model)


def _runner(ops, *calls):
    agent = Agent(scripted(*calls), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    # The editor's edit history publishes a version per edit into its state.
    return AgentRunner(
        agent,
        ops.editor.edit_history.state,
        deps=FlowDashDeps(ops),
        approval_policy=approval_policy(),
    )


def _resolve(state, approved):
    def callback(event):
        if isinstance(event, ev.ApprovalRequested):
            asyncio.get_running_loop().call_soon(
                lambda: state.resolve_approval(event.tool_call_id, approved=approved)
            )

    state.subscribe(callback)


def _app(store, monkeypatch, user="alice", components=COMPONENTS, **params):
    identity = Identity(user=user, oauth_user=user)
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _config: identity)
    return FlowDashApp(
        registry=normalize_components(components),
        store=store,
        auth_config=AuthConfig(),
        notifications=False,
        include_builtin_components=False,
        **params,
    )


async def _request(surface="report", **params):
    seen = {}

    def respond(messages, info):
        seen["tools"] = [tool.name for tool in info.function_tools]
        seen["instructions"] = info.instructions or ""
        return ModelResponse(parts=[TextPart("ok")])

    # The instructions under test describe the built-in component catalogue.
    editor = FlowDash(include_builtin_components=True)
    # On its report the dashboard is offered every tool, the report's too.
    editor.surface = surface
    try:
        agent = create_agent(FunctionModel(respond), **params)
        await agent.run("Hi", deps=FlowDashDeps(DashboardOps(editor)))
    finally:
        editor.dispose()
    return seen


def _approval(session):
    """The row of an approval waiting out of sight, in the drawer's or the Explore feed's stack, or None."""
    stacks = [session.drawer.notices, session.app._editor.explore_feed.notices.stack]
    return next((i for s in stacks for i in s.items if i["id"] == "approval"), None)


class Scheduled(list):
    """The callbacks handed to ``pn.state.execute``, run when the test says so."""

    async def run(self):
        while self:
            result = self.pop(0)()
            if inspect.isawaitable(result):
                await result


def _scheduled(monkeypatch) -> Scheduled:
    """Hold what is handed to ``pn.state.execute`` from now on, see :class:`Scheduled`."""
    scheduled = Scheduled()
    monkeypatch.setattr(
        pn.state, "execute", lambda callback, schedule="auto": scheduled.append(callback)
    )
    return scheduled
