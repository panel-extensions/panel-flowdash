"""A chat's answers added to other dashboards, and dashboards made from a chat."""

import asyncio

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash import MemoryDashboardStore
from panel_flowdash.agent.exploration import OperationError
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.auth import Identity
from panel_flowdash.dashboard_store import CHAT_KIND, DashboardItem, Permission
from panel_flowdash.home import ADD_TARGET_SETTING, MADE_SETTING

from .test_agent_tools import _app, scripted


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)
    monkeypatch.delenv("FLOWDASH_AGENT_MODELS", raising=False)


@pytest.fixture
def store():
    return MemoryDashboardStore()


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
    chat = store.create_dashboard(user, "Wind speeds", kind=CHAT_KIND)
    app = _app(
        store, monkeypatch, user=user, agent=_agent(), explore_agent=explore_agent, chats=True
    )
    app._load_dashboard_sync(chat.dashboard_id)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    return app, session.explore_runner.run_id


def _nodes(model):
    return sorted(item.instance_id for item in model.items)


async def test_the_targets_are_own_then_shared_dashboards_with_the_last_pick_first(
    store, monkeypatch
):
    older = store.create_dashboard("alice", "Older")
    shared = store.create_dashboard("bob", "Shared with me")
    shared.permission = Permission(allow_edit_users=frozenset({"alice"}))
    store.save_dashboard(shared)
    store.create_dashboard("bob", "Bob's only")
    newer = store.create_dashboard("alice", "Newer")
    store.create_dashboard("alice", "Other chat", kind=CHAT_KIND)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    titles = [m.title for m in ops.add_targets()]
    assert titles[:3] == ["Newer", "Older", "Shared with me"]
    assert "Bob's only" not in titles and "Other chat" not in titles
    assert "Wind speeds" not in titles
    assert ops.last_target() is None
    await ops.add_to_other(run, "twice", older.dashboard_id)
    assert ops.last_target() == older.dashboard_id
    assert ops.add_targets()[0].title == "Older"
    assert len(ops.add_targets(limit=2)) == 2
    # The pick is stored on the chat, so a new session offers it first too.
    chat = store._load_any(app._editor.dashboard.dashboard_id)
    assert chat.settings[ADD_TARGET_SETTING] == older.dashboard_id
    assert newer.dashboard_id != older.dashboard_id


async def test_an_answer_is_copied_onto_a_new_dashboard_named_from_its_question(
    store, monkeypatch
):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    model, name = await ops.add_to_other(run, "twice")
    assert name == "twice"
    stored = store._load_any(model.dashboard_id)
    assert stored.kind == "dashboard" and stored.title == "How windy is it?"
    assert stored.user_id == "alice"
    assert _nodes(stored) == ["n", "twice"]
    assert [(e.source, e.target) for e in stored.edges] == [("n", "twice")]
    (turn,) = stored.turns
    assert (turn.run, turn.question) == (run, "How windy is it?")
    assert any(tile["instance_id"] == "twice" for tile in stored.tile_layout)
    # The chat itself is unchanged, and the answer knows where it went.
    assert app._editor._tile_items == []
    answer = ops.answer(app._editor.dashboard.dashboard_id, run, "twice")
    assert (answer.added_to, answer.added_to_title) == (model.dashboard_id, "How windy is it?")
    # A second new dashboard from the same question gets a title of its own.
    again, _ = await ops.add_to_other(run, "again", title="How windy is it?")
    assert again.title == "How windy is it? (2)"


async def test_adding_to_an_existing_dashboard_reuses_the_nodes_it_has(store, monkeypatch):
    target = store.create_dashboard("alice", "Board")
    target.items.append(DashboardItem("base", "T/number"))
    target.items.append(DashboardItem("kept", "T/scaled", config={"factor": 7}))
    store.save_dashboard(target)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    await ops.add_to_other(run, "twice", target.dashboard_id)
    model, name = await ops.add_to_other(run, "again", target.dashboard_id)
    assert name == "again" and model.dashboard_id == target.dashboard_id
    stored = store._load_any(target.dashboard_id)
    # The dashboard's own number is the same node as the answers', so both read it.
    assert _nodes(stored) == ["again", "base", "kept", "twice"]
    assert sorted((e.source, e.target) for e in stored.edges) == [
        ("base", "again"),
        ("base", "twice"),
    ]
    # Adding the same answer again changes nothing.
    await ops.add_to_other(run, "twice", target.dashboard_id)
    assert _nodes(store._load_any(target.dashboard_id)) == _nodes(stored)


async def test_a_dashboard_the_person_may_not_edit_is_refused(store, monkeypatch):
    theirs = store.create_dashboard("bob", "Bob's")
    theirs.permission = Permission(allow_users=frozenset({"alice"}))
    store.save_dashboard(theirs)
    other_chat = store.create_dashboard("alice", "Another chat", kind=CHAT_KIND)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    for dashboard_id in (theirs.dashboard_id, other_chat.dashboard_id, "missing"):
        with pytest.raises(PermissionError):
            await ops.add_to_other(run, "twice", dashboard_id)
    assert store._load_any(theirs.dashboard_id).items == []
    assert ops.last_target() is None


async def test_a_failed_copy_keeps_no_new_dashboard(store, monkeypatch):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    before = {m.dashboard_id for m in store.all_dashboards()}

    def fail(*_args, **_kwargs):
        raise OperationError("no room")

    monkeypatch.setattr(type(ops), "_write", fail)
    with pytest.raises(OperationError, match="no room"):
        await ops.add_to_other(run, "twice")
    assert {m.dashboard_id for m in store.all_dashboards()} == before


async def test_only_a_chat_adds_to_another_dashboard(store, monkeypatch):
    model = store.create_dashboard("alice", "Plain")
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True)
    app._load_dashboard_sync(model.dashboard_id)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    ops = session.explorations
    assert ops.add_targets() == [] and ops.chat_answers() == []
    with pytest.raises(OperationError):
        await ops.add_to_other(session.explore_runner.run_id, "twice")


async def test_a_dashboard_is_made_from_the_picked_answers_and_linked_from_the_chat(
    store, monkeypatch
):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    answers = ops.chat_answers()
    assert [(a.run, a.node) for a in answers] == [(run, "twice"), (run, "again")]
    model = await ops.make_dashboard([(a.run, a.node) for a in answers])
    stored = store._load_any(model.dashboard_id)
    assert stored.title == "Wind speeds" and stored.kind == "dashboard"
    assert _nodes(stored) == ["again", "n", "twice"]
    # Laid out like the agent lays out a dashboard: both answers are tiles.
    shown = {tile["instance_id"] for tile in stored.tile_layout}
    assert {"twice", "again"} <= shown
    chat_id = app._editor.dashboard.dashboard_id
    assert store._load_any(chat_id).settings[MADE_SETTING] == [model.dashboard_id]
    assert [m.dashboard_id for m in ops.made_dashboards()] == [model.dashboard_id]
    # The chat stays as it was: its stored answers, and no tiles.
    assert app._editor._tile_items == []
    assert _nodes(store._load_any(chat_id)) == ["again", "n", "twice"]
    assert store._load_any(chat_id).tile_layout == []
    # Picking one answer makes a dashboard of it alone, under the title given.
    one = await ops.make_dashboard([(run, "again")], title="Just again")
    assert _nodes(store._load_any(one.dashboard_id)) == ["again", "n"]
    assert [m.title for m in ops.made_dashboards()] == ["Wind speeds", "Just again"]
    with pytest.raises(OperationError):
        await ops.make_dashboard([])


async def test_saving_the_chat_after_adding_keeps_what_it_remembers(store, monkeypatch):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    model, _ = await ops.add_to_other(run, "twice")
    app._editor.save()
    chat = store._load_any(app._editor.dashboard.dashboard_id)
    assert chat.kind == CHAT_KIND
    assert chat.settings[ADD_TARGET_SETTING] == model.dashboard_id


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


async def test_a_chats_add_to_dashboard_asks_where_and_offers_to_open_it(store, monkeypatch):
    mine = store.create_dashboard("alice", "Mine")
    _, run, feed, opened = await _feed(store, monkeypatch)
    card = _card(feed, run, "twice")
    placement = feed._placement(card)
    assert placement == {"exploration": run, "node": "twice"}
    assert feed._placed(card) is None and feed._openable(card) is None
    await feed.actions.invoke("add_to_dashboard", placement)
    dialog = feed.add_target
    assert dialog.dialog.open and dialog.answer == (run, "twice")
    # New dashboard first, named from the question, then the recent dashboards.
    assert list(dialog.target.options.values()) == ["__new__", mine.dashboard_id]
    assert dialog.target.value == "__new__" and dialog.title.visible
    assert dialog.title.value == "How windy is it?"
    dialog.title.value = "Wind"
    await dialog.submit()
    (made,) = [m for m in store.all_dashboards() if m.title == "Wind"]
    assert _nodes(made) == ["n", "twice"]
    assert dialog.status.object == "Added twice to Wind."
    assert dialog.open_button.visible and not dialog.confirm.visible
    assert dialog.target.disabled and dialog.title.disabled
    # The card keeps Add to dashboard and offers to open where it went.
    assert feed._placement(card) is not None and feed._placed(card) is None
    assert feed._openable(card) == {"dashboard_id": made.dashboard_id}
    await feed.actions.invoke("open_added", feed._openable(card))
    assert opened == [f"/dash/{made.dashboard_id}"]
    dialog.open_result()
    assert opened[-1] == f"/dash/{made.dashboard_id}" and not dialog.dialog.open
    # Next time the chat offers the last pick first, already chosen.
    await feed.actions.invoke("add_to_dashboard", feed._placement(_card(feed, run, "again")))
    assert dialog.target.value == made.dashboard_id and not dialog.title.visible
    assert list(dialog.target.options.values())[:2] == ["__new__", made.dashboard_id]
    await dialog.submit()
    assert _nodes(store._load_any(made.dashboard_id)) == ["again", "n", "twice"]


async def test_the_add_dialog_shows_why_nothing_was_added(store, monkeypatch):
    theirs = store.create_dashboard("bob", "Bob's")
    theirs.permission = Permission(allow_edit_users=frozenset({"alice"}))
    store.save_dashboard(theirs)
    _, run, feed, _ = await _feed(store, monkeypatch)
    await feed.actions.invoke("add_to_dashboard", feed._placement(_card(feed, run, "twice")))
    dialog = feed.add_target
    dialog.target.value = theirs.dashboard_id
    # Edit access is taken away after the dialog opened.
    theirs.permission = Permission(allow_users=frozenset({"alice"}))
    store.save_dashboard(theirs)
    await dialog.submit()
    assert "may not edit" in dialog.status.object and dialog.confirm.visible
    assert store._load_any(theirs.dashboard_id).items == []


async def test_inside_a_dashboard_add_to_dashboard_is_unchanged(store, monkeypatch):
    model = store.create_dashboard("alice", "Plain")
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True)
    app._load_dashboard_sync(model.dashboard_id)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    feed = app._editor.explore_feed
    feed.shown = True
    card = _card(feed, session.explore_runner.run_id, "twice")
    await feed.actions.invoke("add_to_dashboard", feed._placement(card))
    assert not feed.add_target.dialog.open
    assert "twice" in [i["instance_id"] for i in app._editor._tile_items]
    assert feed._placed(card) == "On dashboard as twice" and feed._openable(card) is None
    assert not feed._make.visible and feed._chat_bar not in feed._layout.objects


async def test_make_a_dashboard_picks_the_added_answers_and_links_the_result(store, monkeypatch):
    app, run, feed, opened = await _feed(store, monkeypatch)
    feed.sync()
    assert feed._chat_bar in feed._layout.objects and feed._make.visible
    assert feed._made.objects == []
    feed.make_dashboard()
    maker = feed.maker
    assert maker.dialog.open
    # Nothing was added anywhere yet, so every answer is picked.
    keys = [f"{run}:twice", f"{run}:again"]
    assert list(maker.picked.options.values()) == keys and maker.picked.value == keys
    assert maker.title.value == "Wind speeds"
    maker.close()
    await app._agent_session.explorations.add_to_other(run, "again")
    feed.make_dashboard()
    assert maker.picked.value == [f"{run}:again"]
    maker.picked.value = keys
    await maker.submit()
    made = maker.done
    assert _nodes(store._load_any(made)) == ["again", "n", "twice"]
    assert maker.status.object == "Made Wind speeds from 2 answers."
    labels = [getattr(o, "label", None) for o in feed._made.objects]
    assert labels == [None, "Wind speeds"]
    feed._made.objects[1].clicks += 1
    assert opened == [f"/dash/{made}"]


async def test_a_chat_without_answers_has_nothing_to_make_a_dashboard_from(store, monkeypatch):
    chat = store.create_dashboard("alice", "Empty", kind=CHAT_KIND)
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True)
    app._load_dashboard_sync(chat.dashboard_id)
    feed = app._editor.explore_feed
    feed.shown = True
    feed.make_dashboard()
    assert feed.maker.empty.visible and feed.maker.confirm.disabled


async def test_an_admin_is_offered_their_own_and_shared_dashboards_not_everyones(
    store, monkeypatch
):
    shared = store.create_dashboard("bob", "Shared")
    shared.permission = Permission(allow_edit_users=frozenset({"alice"}))
    store.save_dashboard(shared)
    bobs = store.create_dashboard("bob", "Bob's only")
    store.create_dashboard("alice", "Mine")
    app, run = await _chat(store, monkeypatch)
    app._identity = Identity(user="alice", oauth_user="alice", groups=frozenset({"admins"}))
    monkeypatch.setattr(app, "_session_admin_groups", lambda: frozenset({"admins"}))
    ops = app._agent_session.explorations
    assert [m.title for m in ops.add_targets()] == ["Mine", "Shared"]
    # Picked by id, an admin may still add to any dashboard.
    model, _ = await ops.add_to_other(run, "twice", bobs.dashboard_id)
    assert _nodes(store._load_any(model.dashboard_id)) == ["n", "twice"]
    # Without an identity, only the person's own dashboards are offered.
    ops.identity = None
    assert [m.title for m in ops.add_targets()] == ["Mine"]


async def test_a_read_only_chat_copies_nothing(store, monkeypatch):
    mine = store.create_dashboard("alice", "Mine")
    app, run, feed, _ = await _feed(store, monkeypatch)
    placement = feed._placement(_card(feed, run, "twice"))
    app._editor.read_only = True
    ops = app._agent_session.explorations
    with pytest.raises(PermissionError):
        await ops.add_to_other(run, "twice", mine.dashboard_id)
    with pytest.raises(PermissionError):
        await ops.make_dashboard([(run, "twice")])
    assert await feed.actions.invoke("add_to_dashboard", placement) == (
        "This chat is read-only here."
    )
    assert not feed.add_target.dialog.open
    chat = store._load_any(app._editor.dashboard.dashboard_id)
    assert ADD_TARGET_SETTING not in chat.settings and MADE_SETTING not in chat.settings
    assert store._load_any(mine.dashboard_id).items == []


async def test_a_double_click_on_add_makes_one_dashboard(store, monkeypatch):
    _, run, feed, _ = await _feed(store, monkeypatch)
    await feed.actions.invoke("add_to_dashboard", feed._placement(_card(feed, run, "twice")))
    dialog = feed.add_target
    dialog.title.value = "Gusts"
    await asyncio.gather(dialog.submit(), dialog.submit())
    assert [m.title for m in store.all_dashboards() if m.title.startswith("Gusts")] == ["Gusts"]
    chat = store._load_any(feed.editor.dashboard.dashboard_id)
    assert chat.settings[ADD_TARGET_SETTING] is not None
