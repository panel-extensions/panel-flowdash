import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND
from tests._helpers.agent import _app, scripted


def _agent(*calls):
    return Agent(scripted(*calls), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])


# One request answering with two different outputs built on one number.
_TWO_ANSWERS = _agent(
    ("add_node", {"component": "T/number", "name": "n"}),
    ("add_node", {"component": "T/doubler", "name": "twice"}),
    ("connect", {"source": "n.value", "target": "twice.value"}),
    ("add_node", {"component": "T/scaled", "name": "again", "config": {"factor": 3}}),
    ("connect", {"source": "n.value", "target": "again.value"}),
)


async def _chat(store, monkeypatch, explore_agent=_TWO_ANSWERS, user="alice"):
    """Open a chat of *user*'s and ask one question in it; return the app and the run."""
    chat = store.create_asset(user, "Wind speeds", kind=CHAT_KIND)
    app = _app(
        store, monkeypatch, user=user, agent=_agent(), explore_agent=explore_agent, chats=True
    )
    app._load_dashboard_sync(chat.asset_id)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    return app, session.explore_runner.run_id


def _nodes(model):
    return sorted(item.instance_id for item in model.items)


def _card(feed, run, node):
    feed.sync()
    return next(a for a in feed.state.artifacts if a.artifact_id == f"explore:{run}:{node}")


async def _feed(store, monkeypatch):
    app, run = await _chat(store, monkeypatch)
    feed = app._editor.explore_feed
    feed.shown = True
    opened = []
    monkeypatch.setattr(app, "_request_navigation", lambda path, *_: opened.append(path))
    return app, run, feed, opened
