import pytest

pytest.importorskip("pydantic_ai")

from panel_flowdash.asset_store import CHAT_KIND
from tests._helpers.agent import _app
from tests._helpers.chat_to_dashboard import _TWO_ANSWERS, _agent


def _open(store, monkeypatch, chat_id, explore_agent=None, **params):
    """Open the chat *chat_id* in a new session of alice's, with its feed shown."""
    app = _app(
        store,
        monkeypatch,
        agent=_agent(),
        explore_agent=explore_agent or _agent(),
        chats=True,
        **params,
    )
    app._load_dashboard_sync(chat_id)
    feed = app._editor.explore_feed
    feed.shown = True
    feed.sync()
    return app, feed


async def _ask(store, monkeypatch, explore_agent=_TWO_ANSWERS, **params):
    chat = store.create_asset("alice", "Wind speeds", kind=CHAT_KIND)
    app, _ = _open(store, monkeypatch, chat.asset_id, explore_agent, **params)
    runner = app._agent_session.explore_runner
    await runner.run("How windy is it?")
    return app, chat.asset_id, runner.run_id
