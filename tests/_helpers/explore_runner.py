import asyncio

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from tests._helpers.agent import _app, _results, scripted


def _adding(name):
    return Agent(
        scripted(("add_node", {"component": "T/number", "name": name})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


def _open(store, monkeypatch, **params):
    model = store.create_asset("alice", "Live")
    app = _app(store, monkeypatch, **params)
    app._load_dashboard_sync(model.asset_id)
    return app, model


def _gated(steps, end=None):
    """A model adding a node per step, each waiting for its gate, then answering once *end* is set.

    A step named "FAIL" makes the model fail instead.
    """

    async def stream(messages, info):
        results = _results(messages)
        if len(results) >= len(steps):
            if end is not None:
                await end.wait()
            yield f"Done: {results[-1].content}"
            return
        name, gate = steps[len(results)]
        if gate is not None:
            await gate.wait()
        if name == "FAIL":
            raise RuntimeError("The model failed")
        args = f'{{"component": "T/number", "name": "{name}"}}'
        yield {0: DeltaToolCall(name="add_node", json_args=args, tool_call_id=f"{name}-call")}

    return Agent(
        FunctionModel(stream_function=stream),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


async def _until(condition, task, timeout=10):
    for _ in range(int(timeout / 0.01)):
        if condition():
            return
        if task.done():
            task.result()
            raise AssertionError("The run ended before the condition held.")
        await asyncio.sleep(0.01)
    raise AssertionError("Timed out")
