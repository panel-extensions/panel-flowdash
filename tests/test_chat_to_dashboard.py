"""A chat's answers added to other dashboards, and dashboards made from a chat."""

import asyncio

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.exploration import OperationError
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND, AssetItem, Permission
from panel_flowdash.auth import Identity
from panel_flowdash.home import ADD_TARGET_SETTING, MADE_SETTING

from .test_agent_tools import _app, scripted


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)
    monkeypatch.delenv("FLOWDASH_AGENT_MODELS", raising=False)


@pytest.fixture
def store():
    return MemoryAssetStore()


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


async def test_the_targets_are_own_then_shared_dashboards_with_the_last_pick_first(
    store, monkeypatch
):
    older = store.create_asset("alice", "Older")
    shared = store.create_asset("bob", "Shared with me")
    shared.permission = Permission(allow_edit_users=frozenset({"alice"}))
    store.save_asset(shared)
    store.create_asset("bob", "Bob's only")
    newer = store.create_asset("alice", "Newer")
    store.create_asset("alice", "Other chat", kind=CHAT_KIND)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    titles = [m.title for m in ops.add_targets()]
    assert titles[:3] == ["Newer", "Older", "Shared with me"]
    assert "Bob's only" not in titles and "Other chat" not in titles
    assert "Wind speeds" not in titles
    assert ops.last_target() is None
    await ops.add_to_other(run, "twice", older.asset_id)
    assert ops.last_target() == older.asset_id
    assert ops.add_targets()[0].title == "Older"
    assert len(ops.add_targets(limit=2)) == 2
    # The pick is stored on the chat, so a new session offers it first too.
    chat = store._load_any(app._editor.dashboard.asset_id)
    assert chat.settings[ADD_TARGET_SETTING] == older.asset_id
    assert newer.asset_id != older.asset_id


async def test_an_answer_is_copied_onto_a_new_dashboard_named_from_its_question(
    store, monkeypatch
):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    model, name = await ops.add_to_other(run, "twice")
    assert name == "twice"
    stored = store._load_any(model.asset_id)
    assert stored.kind == "dashboard" and stored.title == "How windy is it?"
    assert stored.user_id == "alice"
    assert _nodes(stored) == ["n", "twice"]
    assert [(e.source, e.target) for e in stored.edges] == [("n", "twice")]
    (turn,) = stored.turns
    assert (turn.run, turn.question) == (run, "How windy is it?")
    assert any(tile["instance_id"] == "twice" for tile in stored.tile_layout)
    # The chat itself is unchanged, and the answer knows where it went.
    assert app._editor._tile_items == []
    answer = ops.answer(app._editor.dashboard.asset_id, run, "twice")
    assert (answer.added_to, answer.added_to_title) == (model.asset_id, "How windy is it?")
    # A second new dashboard from the same question gets a title of its own.
    again, _ = await ops.add_to_other(run, "again", title="How windy is it?")
    assert again.title == "How windy is it? (2)"


async def test_adding_to_an_existing_dashboard_reuses_the_nodes_it_has(store, monkeypatch):
    target = store.create_asset("alice", "Board")
    target.items.append(AssetItem("base", "T/number"))
    target.items.append(AssetItem("kept", "T/scaled", config={"factor": 7}))
    store.save_asset(target)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    await ops.add_to_other(run, "twice", target.asset_id)
    model, name = await ops.add_to_other(run, "again", target.asset_id)
    assert name == "again" and model.asset_id == target.asset_id
    stored = store._load_any(target.asset_id)
    # The dashboard's own number is the same node as the answers', so both read it.
    assert _nodes(stored) == ["again", "base", "kept", "twice"]
    assert sorted((e.source, e.target) for e in stored.edges) == [
        ("base", "again"),
        ("base", "twice"),
    ]
    # Adding the same answer again changes nothing.
    await ops.add_to_other(run, "twice", target.asset_id)
    assert _nodes(store._load_any(target.asset_id)) == _nodes(stored)


async def test_a_dashboard_the_person_may_not_edit_is_refused(store, monkeypatch):
    theirs = store.create_asset("bob", "Bob's")
    theirs.permission = Permission(allow_users=frozenset({"alice"}))
    store.save_asset(theirs)
    other_chat = store.create_asset("alice", "Another chat", kind=CHAT_KIND)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    for asset_id in (theirs.asset_id, other_chat.asset_id, "missing"):
        with pytest.raises(PermissionError):
            await ops.add_to_other(run, "twice", asset_id)
    assert store._load_any(theirs.asset_id).items == []
    assert ops.last_target() is None


async def test_a_failed_copy_keeps_no_new_dashboard(store, monkeypatch):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    before = {m.asset_id for m in store.all_assets()}

    def fail(*_args, **_kwargs):
        raise OperationError("no room")

    monkeypatch.setattr(type(ops), "_write", fail)
    with pytest.raises(OperationError, match="no room"):
        await ops.add_to_other(run, "twice")
    assert {m.asset_id for m in store.all_assets()} == before


async def test_a_dashboards_answer_goes_to_another_dashboard_noting_nothing_on_it(
    store, monkeypatch
):
    model = store.create_asset("alice", "Plain")
    other = store.create_asset("alice", "Other")
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True)
    app._load_dashboard_sync(model.asset_id)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    ops = session.explorations
    assert [m.title for m in ops.add_targets()] == ["Other"] and ops.chat_answers() == []
    run = session.explore_runner.run_id
    saved, name = await ops.add_to_other(run, "twice", other.asset_id)
    assert name == "twice" and "twice" in _nodes(store._load_any(other.asset_id))
    assert store._load_any(model.asset_id).settings == model.settings
    assert ops.last_target() is None
    ops.undo_add_to_other(run, "twice", saved, other)
    assert _nodes(store._load_any(other.asset_id)) == []
    with pytest.raises(OperationError):
        await ops.add_to_other(run, "nothing")


async def test_a_dashboard_is_made_from_the_picked_answers_and_linked_from_the_chat(
    store, monkeypatch
):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    answers = ops.chat_answers()
    assert [(a.run, a.node) for a in answers] == [(run, "twice"), (run, "again")]
    model = await ops.make_dashboard([(a.run, a.node) for a in answers])
    stored = store._load_any(model.asset_id)
    assert stored.title == "Wind speeds" and stored.kind == "dashboard"
    assert _nodes(stored) == ["again", "n", "twice"]
    # Laid out like the agent lays out a dashboard: both answers are tiles.
    shown = {tile["instance_id"] for tile in stored.tile_layout}
    assert {"twice", "again"} <= shown
    chat_id = app._editor.dashboard.asset_id
    assert store._load_any(chat_id).settings[MADE_SETTING] == [model.asset_id]
    assert [m.asset_id for m in ops.made_dashboards()] == [model.asset_id]
    # The chat stays as it was: its stored answers, and no tiles.
    assert app._editor._tile_items == []
    assert _nodes(store._load_any(chat_id)) == ["again", "n", "twice"]
    assert store._load_any(chat_id).tile_layout == []
    # Picking one answer makes a dashboard of it alone, under the title given.
    one = await ops.make_dashboard([(run, "again")], title="Just again")
    assert _nodes(store._load_any(one.asset_id)) == ["again", "n"]
    assert [m.title for m in ops.made_dashboards()] == ["Wind speeds", "Just again"]
    with pytest.raises(OperationError):
        await ops.make_dashboard([])


async def test_saving_the_chat_after_adding_keeps_what_it_remembers(store, monkeypatch):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    model, _ = await ops.add_to_other(run, "twice")
    app._editor.save()
    chat = store._load_any(app._editor.dashboard.asset_id)
    assert chat.kind == CHAT_KIND
    assert chat.settings[ADD_TARGET_SETTING] == model.asset_id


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
    mine = store.create_asset("alice", "Mine")
    _, run, feed, opened = await _feed(store, monkeypatch)
    card = _card(feed, run, "twice")
    placement = feed._placement(card)
    assert placement == {"exploration": run, "node": "twice"}
    assert feed._placed(card) is None and feed._openable(card) is None
    await feed.actions.invoke("add_to_dashboard", placement)
    dialog = feed.add_target
    assert dialog.dialog.open and dialog.answer == (run, "twice")
    # New dashboard first, named from the question, then the recent dashboards.
    assert dialog.target.values == ["__new__", "__new_report__", mine.asset_id]
    assert dialog.target.value == "__new__" and dialog.title.visible
    assert dialog.title.value == "How windy is it?"
    dialog.title.value = "Wind"
    await dialog.submit()
    (made,) = [m for m in store.all_assets() if m.title == "Wind"]
    assert _nodes(made) == ["n", "twice"]
    assert dialog.status.object == "Added twice to Wind."
    assert dialog.open_button.visible and not dialog.confirm.visible
    assert dialog.target.disabled and dialog.title.disabled
    # The card keeps Add to dashboard and offers to open where it went.
    assert feed._placement(card) is not None and feed._placed(card) is None
    assert feed._openable(card) == {"asset_id": made.asset_id}
    await feed.actions.invoke("open_added", feed._openable(card))
    assert opened == [f"/asset/{made.asset_id}"]
    dialog.open_result()
    assert opened[-1] == f"/asset/{made.asset_id}" and not dialog.dialog.open
    # Next time the chat offers the last pick first, already chosen.
    await feed.actions.invoke("add_to_dashboard", feed._placement(_card(feed, run, "again")))
    assert dialog.target.value == made.asset_id and not dialog.title.visible
    assert dialog.target.values[:3] == ["__new__", "__new_report__", made.asset_id]
    await dialog.submit()
    assert _nodes(store._load_any(made.asset_id)) == ["again", "n", "twice"]


async def test_the_add_dialog_shows_why_nothing_was_added(store, monkeypatch):
    theirs = store.create_asset("bob", "Bob's")
    theirs.permission = Permission(allow_edit_users=frozenset({"alice"}))
    store.save_asset(theirs)
    _, run, feed, _ = await _feed(store, monkeypatch)
    await feed.actions.invoke("add_to_dashboard", feed._placement(_card(feed, run, "twice")))
    dialog = feed.add_target
    dialog.target.value = theirs.asset_id
    # Edit access is taken away after the dialog opened.
    theirs.permission = Permission(allow_users=frozenset({"alice"}))
    store.save_asset(theirs)
    await dialog.submit()
    assert "may not edit" in dialog.status.object and dialog.confirm.visible
    assert store._load_any(theirs.asset_id).items == []


async def test_inside_a_dashboard_add_to_dashboard_is_unchanged(store, monkeypatch):
    model = store.create_asset("alice", "Plain")
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True)
    app._load_dashboard_sync(model.asset_id)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    feed = app._editor.explore_feed
    feed.shown = True
    card = _card(feed, session.explore_runner.run_id, "twice")
    await feed.actions.invoke("add_to_dashboard", feed._placement(card))
    assert not feed.add_target.dialog.open
    assert "twice" in [i["instance_id"] for i in app._editor._tile_items]
    assert feed._placed(card) == "On dashboard as twice" and feed._openable(card) is None
    assert not feed._make.visible and feed._chat_bar.__panel__() not in feed._layout.objects


async def test_make_a_dashboard_picks_the_added_answers_and_links_the_result(store, monkeypatch):
    app, run, feed, opened = await _feed(store, monkeypatch)
    feed.sync()
    assert feed._chat_bar.__panel__() in feed._layout.objects and feed._make.visible
    assert not any(item and item["action"] == "open" for item in feed._chat_bar.menu.items)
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
    # The chat's menu opens what was made from it.
    (item,) = [i for i in feed._chat_bar.menu.items if i and i["action"] == "open"]
    assert item["label"] == "Open Wind speeds"
    feed._on_chat_menu(item)
    assert opened == [f"/asset/{made}"]


async def test_a_chat_without_answers_has_nothing_to_make_a_dashboard_from(store, monkeypatch):
    chat = store.create_asset("alice", "Empty", kind=CHAT_KIND)
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True)
    app._load_dashboard_sync(chat.asset_id)
    feed = app._editor.explore_feed
    feed.shown = True
    feed.make_dashboard()
    assert feed.maker.empty.visible and feed.maker.confirm.disabled


async def test_an_admin_is_offered_their_own_and_shared_dashboards_not_everyones(
    store, monkeypatch
):
    shared = store.create_asset("bob", "Shared")
    shared.permission = Permission(allow_edit_users=frozenset({"alice"}))
    store.save_asset(shared)
    bobs = store.create_asset("bob", "Bob's only")
    store.create_asset("alice", "Mine")
    app, run = await _chat(store, monkeypatch)
    app._identity = Identity(user="alice", oauth_user="alice", groups=frozenset({"admins"}))
    monkeypatch.setattr(app, "_session_admin_groups", lambda: frozenset({"admins"}))
    ops = app._agent_session.explorations
    assert [m.title for m in ops.add_targets()] == ["Mine", "Shared"]
    # Picked by id, an admin may still add to any dashboard.
    model, _ = await ops.add_to_other(run, "twice", bobs.asset_id)
    assert _nodes(store._load_any(model.asset_id)) == ["n", "twice"]
    # Without an identity, only the person's own dashboards are offered.
    ops.identity = None
    assert [m.title for m in ops.add_targets()] == ["Mine"]


async def test_a_read_only_chat_copies_nothing(store, monkeypatch):
    mine = store.create_asset("alice", "Mine")
    app, run, feed, _ = await _feed(store, monkeypatch)
    placement = feed._placement(_card(feed, run, "twice"))
    app._editor.read_only = True
    ops = app._agent_session.explorations
    with pytest.raises(PermissionError):
        await ops.add_to_other(run, "twice", mine.asset_id)
    with pytest.raises(PermissionError):
        await ops.make_dashboard([(run, "twice")])
    assert await feed.actions.invoke("add_to_dashboard", placement) == (
        "This chat is read-only here."
    )
    assert not feed.add_target.dialog.open
    chat = store._load_any(app._editor.dashboard.asset_id)
    assert ADD_TARGET_SETTING not in chat.settings and MADE_SETTING not in chat.settings
    assert store._load_any(mine.asset_id).items == []


async def test_a_double_click_on_add_makes_one_dashboard(store, monkeypatch):
    _, run, feed, _ = await _feed(store, monkeypatch)
    await feed.actions.invoke("add_to_dashboard", feed._placement(_card(feed, run, "twice")))
    dialog = feed.add_target
    dialog.title.value = "Gusts"
    await asyncio.gather(dialog.submit(), dialog.submit())
    assert [m.title for m in store.all_assets() if m.title.startswith("Gusts")] == ["Gusts"]
    chat = store._load_any(feed.editor.dashboard.asset_id)
    assert chat.settings[ADD_TARGET_SETTING] is not None


async def test_a_read_only_session_copies_no_answer_from_a_dashboard_hiding_outputs(
    store, monkeypatch
):
    shared = store.create_asset("bob", "Shared")
    shared.permission = Permission(allow_edit_users=frozenset({"alice"}))
    store.save_asset(shared)
    mine = store.create_asset("alice", "Mine")
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True)
    app._editor.inspect_outputs = True
    app._load_dashboard_sync(shared.asset_id)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    run = session.explore_runner.run_id
    ops = session.explorations
    # A session showing the dashboard read-only copies as a viewer would.
    app._editor.read_only = True
    before = {m.asset_id for m in store.all_assets()}
    for asset_id in (mine.asset_id, None):
        with pytest.raises(PermissionError, match="hides its outputs"):
            await ops.add_to_other(run, "twice", asset_id)
    assert _nodes(store._load_any(mine.asset_id)) == []
    assert {m.asset_id for m in store.all_assets()} == before
    # Nor through the answer's card, which offers no Add on a read-only dashboard.
    feed = app._editor.explore_feed
    feed.shown = True
    assert feed._answer_placement((run, "twice")) is None
    target = next(t for t in feed._add_targets() if t.asset_id == mine.asset_id)
    await feed._add_answer((run, "twice"), target)
    assert "Nothing was added" in feed.snackbar._text.object
    assert _nodes(store._load_any(mine.asset_id)) == []
    # Once the dashboard lets viewers inspect its outputs, a copy is theirs to take.
    app._editor.settings.viewers_can_inspect = True
    await ops.add_to_other(run, "twice", mine.asset_id)
    assert "twice" in _nodes(store._load_any(mine.asset_id))


async def test_an_answer_is_not_added_elsewhere_onto_its_own_dashboard(store, monkeypatch):
    model = store.create_asset("alice", "Plain")
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True)
    app._load_dashboard_sync(model.asset_id)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    with pytest.raises(OperationError, match="already on Plain"):
        await session.explorations.add_to_other(
            session.explore_runner.run_id, "twice", model.asset_id
        )
