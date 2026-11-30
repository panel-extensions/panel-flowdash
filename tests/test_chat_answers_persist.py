"""A chat's answers are stored on the chat and rebuilt when it is opened again."""

import pytest

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryDashboardStore
from panel_flowdash.dashboard_store import CHAT_KIND, DashboardItem, DashboardStore
from panel_flowdash.json_store import JSONFolderDashboardStore
from panel_flowdash.registry import register

from .test_agent_ops import COMPONENTS
from .test_agent_tools import _app
from .test_chat_to_dashboard import _TWO_ANSWERS, _agent, _nodes


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)
    monkeypatch.delenv("FLOWDASH_AGENT_MODELS", raising=False)


@pytest.fixture(params=["sqlite", "memory", "json"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return DashboardStore(tmp_path / "test.db")
    if request.param == "json":
        return JSONFolderDashboardStore(tmp_path / "dashboards")
    return MemoryDashboardStore()


def _reopened(store, tmp_path):
    if isinstance(store, DashboardStore):
        return DashboardStore(tmp_path / "test.db")
    if isinstance(store, JSONFolderDashboardStore):
        return JSONFolderDashboardStore(tmp_path / "dashboards")
    return store


_BROKEN = {"on": False}


@register(
    page=False,
    component=True,
    title="Fragile",
    provides=[{"key": "out", "type": "int"}],
    requires=[{"key": "value", "type": "int", "required": True}],
)
def fragile(config):
    if _BROKEN["on"]:
        raise RuntimeError("the source is gone")
    return "fragile"


_WITH_FRAGILE = {**COMPONENTS, "T/fragile": fragile}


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
    chat = store.create_dashboard("alice", "Wind speeds", kind=CHAT_KIND)
    app, _ = _open(store, monkeypatch, chat.dashboard_id, explore_agent, **params)
    runner = app._agent_session.explore_runner
    await runner.run("How windy is it?")
    return app, chat.dashboard_id, runner.run_id


async def test_a_chat_stores_its_answers_as_nodes_and_turns_but_no_tiles(
    store, monkeypatch, tmp_path
):
    app, chat_id, run = await _ask(store, monkeypatch)
    stored = _reopened(store, tmp_path)._load_any(chat_id)
    assert stored.kind == CHAT_KIND and stored.title == "Wind speeds"
    assert _nodes(stored) == ["again", "n", "twice"]
    assert sorted((e.source, e.target) for e in stored.edges) == [("n", "again"), ("n", "twice")]
    assert stored.tile_layout == [] and stored.responsive_layouts == {}
    (turn,) = stored.turns
    assert (turn.run, turn.question) == (run, "How windy is it?")
    # The chat's own editor shows none of them.
    assert app._editor._tile_items == []
    assert app._editor.dashboard.revision == stored.revision


async def test_a_reopened_chat_rebuilds_its_answers_live_and_shows_them(
    store, monkeypatch, tmp_path
):
    _, chat_id, run = await _ask(store, monkeypatch)
    app, feed = _open(_reopened(store, tmp_path), monkeypatch, chat_id)
    assert app._editor._tile_items == []
    ops = app._agent_session.explorations
    exploration = ops.exploration()
    assert sorted(exploration._items()) == ["again", "n", "twice"]
    assert exploration.mirrors == {}
    # Built again, so its value is computed afresh.
    assert exploration.editor.graph.get_state("twice").doubled == 42
    answers = ops.chat_answers()
    assert [(a.run, a.node, a.question) for a in answers] == [
        (run, "twice", "How windy is it?"),
        (run, "again", "How windy is it?"),
    ]
    _, cells = feed.project()
    assert sorted(cells) == [f"explore:{run}:again", f"explore:{run}:twice"]
    messages = [m.content for m in feed.state.messages.values()]
    assert "How windy is it?" in messages
    card = feed._render_answer(run, "twice")
    assert "no longer live" not in str(card)


async def test_a_reopened_chats_answers_go_to_a_new_dashboard_or_make_one(
    store, monkeypatch, tmp_path
):
    _, chat_id, run = await _ask(store, monkeypatch)
    store = _reopened(store, tmp_path)
    app, _ = _open(store, monkeypatch, chat_id)
    ops = app._agent_session.explorations
    model, name = await ops.add_to_other(run, "twice")
    assert name == "twice" and model.title == "How windy is it?"
    assert _nodes(store._load_any(model.dashboard_id)) == ["n", "twice"]
    made = await ops.make_dashboard([(run, "twice"), (run, "again")])
    assert _nodes(store._load_any(made.dashboard_id)) == ["again", "n", "twice"]
    # Noting where they went keeps the stored answers.
    assert _nodes(store._load_any(chat_id)) == ["again", "n", "twice"]


async def test_a_follow_up_in_a_reopened_chat_adds_to_its_stored_answers(
    store, monkeypatch, tmp_path
):
    _, chat_id, first = await _ask(store, monkeypatch)
    follow_up = _agent(
        ("add_node", {"component": "T/scaled", "name": "more", "config": {"factor": 5}}),
        ("connect", {"source": "n.value", "target": "more.value"}),
    )
    store = _reopened(store, tmp_path)
    app, _ = _open(store, monkeypatch, chat_id, follow_up)
    runner = app._agent_session.explore_runner
    await runner.run("And five times that?")
    stored = store._load_any(chat_id)
    assert _nodes(stored) == ["again", "more", "n", "twice"]
    assert [(t.run, t.question) for t in stored.turns] == [
        (first, "How windy is it?"),
        (runner.run_id, "And five times that?"),
    ]
    # A third session sees both requests' answers.
    app, feed = _open(_reopened(store, tmp_path), monkeypatch, chat_id)
    _, cells = feed.project()
    assert f"explore:{runner.run_id}:more" in cells and f"explore:{first}:twice" in cells


async def test_saving_a_chat_from_its_editor_keeps_its_answers(store, monkeypatch, tmp_path):
    app, chat_id, _ = await _ask(store, monkeypatch)
    app._editor.save(title="Renamed")
    stored = _reopened(store, tmp_path)._load_any(chat_id)
    assert stored.title == "Renamed"
    assert _nodes(stored) == ["again", "n", "twice"] and len(stored.turns) == 1


async def test_a_dashboards_explore_answers_stay_in_the_session(store, monkeypatch):
    dashboard = store.create_dashboard("alice", "Board")
    dashboard.items.append(DashboardItem("base", "T/number"))
    store.save_dashboard(dashboard)
    app, _ = _open(
        store,
        monkeypatch,
        dashboard.dashboard_id,
        _agent(
            ("add_node", {"component": "T/doubler", "name": "twice"}),
            ("connect", {"source": "base.value", "target": "twice.value"}),
        ),
    )
    await app._agent_session.explore_runner.run("Twice the base?")
    stored = store._load_any(dashboard.dashboard_id)
    assert _nodes(stored) == ["base"] and stored.turns == []
    assert "twice" in app._agent_session.explorations.exploration()._items()


async def test_an_answer_that_fails_to_rebuild_shows_its_failure_on_its_card(
    store, monkeypatch, tmp_path
):
    agent = _agent(
        ("add_node", {"component": "T/number", "name": "n"}),
        ("add_node", {"component": "T/fragile", "name": "shaky"}),
        ("connect", {"source": "n.value", "target": "shaky.value"}),
        ("add_node", {"component": "T/doubler", "name": "twice"}),
        ("connect", {"source": "n.value", "target": "twice.value"}),
    )
    _, chat_id, run = await _ask(store, monkeypatch, agent, components=_WITH_FRAGILE)
    store = _reopened(store, tmp_path)
    chat = store._load_any(chat_id)
    chat.items.append(DashboardItem("gone", "T/vanished", origin=chat.turns[0].id))
    store.save_dashboard(chat)
    _BROKEN["on"] = True
    try:
        app, feed = _open(store, monkeypatch, chat_id, components=_WITH_FRAGILE)
        _, cells = feed.project()
    finally:
        _BROKEN["on"] = False
    assert {f"explore:{run}:shaky", f"explore:{run}:twice", f"explore:{run}:gone"} <= set(cells)
    exploration = app._agent_session.explorations.exploration()
    assert exploration.editor.graph.get_state("twice").doubled == 42
    assert "Component 'T/vanished' is not available" in _text(feed._render_answer(run, "gone"))
    assert "'Fragile' failed to load" in _text(feed._render_answer(run, "shaky"))
    assert "could not be rebuilt" not in _text(feed._render_answer(run, "twice"))


def _text(card) -> str:
    return " ".join(
        str(o.object) for o in card.select(lambda o: isinstance(getattr(o, "object", None), str))
    )
