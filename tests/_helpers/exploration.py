import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import AssetItem
from tests._helpers.agent import _app, scripted


def _agent(*calls):
    return Agent(scripted(*calls), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])


def _exploring(name, source="base.value"):
    """An Explore agent doubling *source* in a node *name*."""
    return _agent(
        ("add_node", {"component": "T/doubler", "name": name}),
        ("connect", {"source": source, "target": f"{name}.value"}),
    )


def _open(store, monkeypatch, explore_agent, agent=None, **params):
    """Open a dashboard with a number ``base`` on it, made before any request."""
    model = store.create_asset("alice", "Live")
    model.items.append(AssetItem("base", "T/number"))
    store.save_asset(model)
    app = _app(store, monkeypatch, agent=agent or _agent(), explore_agent=explore_agent, **params)
    app._load_dashboard_sync(model.asset_id)
    return app, model


def _nodes(editor):
    return [i["instance_id"] for i in editor._tile_items]


async def _follow_up(runner, *calls):
    runner.agent = _agent(*calls)
    runner.messages = []
    await runner.run("Follow up")
    return runner.run_id
