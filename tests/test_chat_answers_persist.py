"""A chat's answers are stored on the chat and rebuilt when it is opened again."""

import pytest

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryAssetStore
from panel_flowdash.asset_store import CHAT_KIND, AssetItem, AssetStore
from panel_flowdash.json_store import JSONFolderAssetStore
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
        return AssetStore(tmp_path / "test.db")
    if request.param == "json":
        return JSONFolderAssetStore(tmp_path / "dashboards")
    return MemoryAssetStore()


def _reopened(store, tmp_path):
    if isinstance(store, AssetStore):
        return AssetStore(tmp_path / "test.db")
    if isinstance(store, JSONFolderAssetStore):
        return JSONFolderAssetStore(tmp_path / "dashboards")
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
    chat = store.create_asset("alice", "Wind speeds", kind=CHAT_KIND)
    app, _ = _open(store, monkeypatch, chat.asset_id, explore_agent, **params)
    runner = app._agent_session.explore_runner
    await runner.run("How windy is it?")
    return app, chat.asset_id, runner.run_id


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
    assert _nodes(store._load_any(model.asset_id)) == ["n", "twice"]
    made = await ops.make_dashboard([(run, "twice"), (run, "again")])
    assert _nodes(store._load_any(made.asset_id)) == ["again", "n", "twice"]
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


async def test_a_follow_up_that_asks_nothing_is_titled_by_what_it_shows(
    store, monkeypatch, tmp_path
):
    _, chat_id, first = await _ask(store, monkeypatch)
    follow_up = _agent(
        ("add_node", {"component": "T/scaled", "name": "five_times", "config": {"factor": 5}}),
        ("connect", {"source": "n.value", "target": "five_times.value"}),
    )
    store = _reopened(store, tmp_path)
    app, feed = _open(store, monkeypatch, chat_id, follow_up)
    runner = app._agent_session.explore_runner
    await runner.run("The chart isn't connected")
    exploration = app._agent_session.explorations.exploration()
    assert feed._answer_card(exploration, first, "twice").title == "How windy is it"
    assert feed._answer_card(exploration, runner.run_id, "five_times").title == "Five times"


async def test_an_unnamed_follow_up_node_is_titled_by_its_name_not_its_id(
    store, monkeypatch, tmp_path
):
    _, chat_id, _ = await _ask(store, monkeypatch)
    store = _reopened(store, tmp_path)
    app, feed = _open(store, monkeypatch, chat_id, _agent(("add_node", {"component": "T/number"})))
    runner = app._agent_session.explore_runner
    await runner.run("Add another number")
    exploration = app._agent_session.explorations.exploration()
    (node,) = exploration.made_by(runner.run_id)
    assert node.startswith("T__number")
    title = feed._answer_card(exploration, runner.run_id, node).title
    assert title.startswith("Number ") and "T " not in title and "  " not in title


async def test_saving_a_chat_from_its_editor_keeps_its_answers(store, monkeypatch, tmp_path):
    app, chat_id, _ = await _ask(store, monkeypatch)
    app._editor.save(title="Renamed")
    stored = _reopened(store, tmp_path)._load_any(chat_id)
    assert stored.title == "Renamed"
    assert _nodes(stored) == ["again", "n", "twice"] and len(stored.turns) == 1


async def test_a_dashboards_explore_answers_stay_in_the_session(store, monkeypatch):
    dashboard = store.create_asset("alice", "Board")
    dashboard.items.append(AssetItem("base", "T/number"))
    store.save_asset(dashboard)
    app, _ = _open(
        store,
        monkeypatch,
        dashboard.asset_id,
        _agent(
            ("add_node", {"component": "T/doubler", "name": "twice"}),
            ("connect", {"source": "base.value", "target": "twice.value"}),
        ),
    )
    await app._agent_session.explore_runner.run("Twice the base?")
    stored = store._load_any(dashboard.asset_id)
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
    chat.items.append(AssetItem("gone", "T/vanished", origin=chat.turns[0].id))
    store.save_asset(chat)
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


def _asks(prefix):
    return _agent(
        ("add_node", {"component": "T/number", "name": prefix}),
        ("add_node", {"component": "T/doubler", "name": "both"}),
        ("connect", {"source": f"{prefix}.value", "target": "both.value"}),
    )


async def test_two_sessions_asking_in_one_chat_keep_each_others_answers(
    store, monkeypatch, tmp_path
):
    _, chat_id, first = await _ask(store, monkeypatch)
    store = _reopened(store, tmp_path)
    app_a, _ = _open(store, monkeypatch, chat_id, _asks("from_a"))
    app_b, _ = _open(store, monkeypatch, chat_id, _asks("from_b"))
    runner_a = app_a._agent_session.explore_runner
    await runner_a.run("A asks")
    runner_b = app_b._agent_session.explore_runner
    await runner_b.run("B asks")
    stored = _reopened(store, tmp_path)._load_any(chat_id)
    assert [(t.run, t.question) for t in stored.turns] == [
        (first, "How windy is it?"),
        (runner_a.run_id, "A asks"),
        (runner_b.run_id, "B asks"),
    ]
    # Both named an answer "both"; the one stored by the other session is renamed.
    assert _nodes(stored) == ["again", "both", "both_2", "from_a", "from_b", "n", "twice"]
    edges = sorted((e.source, e.target) for e in stored.edges)
    assert ("from_b", "both") in edges and ("from_a", "both_2") in edges
    # A saving again keeps B's answers.
    await runner_a.run("A asks again")
    stored = store._load_any(chat_id)
    assert {"from_a", "from_b", "twice"} <= set(_nodes(stored))
    assert {"A asks", "B asks"} <= {t.question for t in stored.turns}
    _, feed = _open(_reopened(store, tmp_path), monkeypatch, chat_id)
    messages = [m.content for m in feed.state.messages.values()]
    assert {"How windy is it?", "A asks", "B asks"} <= set(messages)


async def test_a_chat_whose_answers_failed_to_load_never_overwrites_them(
    store, monkeypatch, tmp_path
):
    _, chat_id, _ = await _ask(store, monkeypatch)
    store = _reopened(store, tmp_path)
    from panel_flowdash.agent.exploration import _ExplorationEditor

    def broken(self, model):
        raise RuntimeError("the store hiccuped")

    monkeypatch.setattr(_ExplorationEditor, "load_model", broken, raising=False)
    app, feed = _open(store, monkeypatch, chat_id, _asks("later"))
    feed.project()
    assert not app._agent_session.explorations.exploration().restored
    await app._agent_session.explore_runner.run("And now?")
    stored = store._load_any(chat_id)
    assert _nodes(stored) == ["again", "n", "twice"]
    assert [t.question for t in stored.turns] == ["How windy is it?"]


async def test_a_chat_that_fails_to_load_from_its_store_still_shows_its_feed(
    store, monkeypatch, tmp_path
):
    _, chat_id, _ = await _ask(store, monkeypatch)
    store = _reopened(store, tmp_path)
    app, feed = _open(store, monkeypatch, chat_id)
    load_any = type(store)._load_any

    def flaky(self, asset_id):
        raise OSError("the store is unreachable")

    monkeypatch.setattr(type(store), "_load_any", flaky)
    ops = app._agent_session.explorations
    ops._explorations.clear()
    feed.project()
    monkeypatch.setattr(type(store), "_load_any", load_any)
    assert not ops.exploration().restored
    assert _nodes(store._load_any(chat_id)) == ["again", "n", "twice"]


async def test_a_reopened_chat_preselects_the_answers_already_added(store, monkeypatch, tmp_path):
    from panel_flowdash.ui.chat_dashboards import MakeDashboardDialog

    _, chat_id, run = await _ask(store, monkeypatch)
    store = _reopened(store, tmp_path)
    app, _ = _open(store, monkeypatch, chat_id)
    model, _ = await app._agent_session.explorations.add_to_other(run, "twice")
    app, _ = _open(_reopened(store, tmp_path), monkeypatch, chat_id)
    ops = app._agent_session.explorations
    (added,) = [a for a in ops.chat_answers() if a.added_to is not None]
    assert (added.node, added.added_to, added.added_to_title) == (
        "twice",
        model.asset_id,
        model.title,
    )
    dialog = MakeDashboardDialog(lambda: ops)
    dialog.offer()
    assert dialog.picked.value == [f"{run}:twice"]
    # The answers stored are kept when the chat notes where one went.
    assert _nodes(store._load_any(chat_id)) == ["again", "n", "twice"]
