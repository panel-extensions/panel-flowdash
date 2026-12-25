"""Private turns never become ordinary messages, even temporarily."""

import asyncio
import inspect
from dataclasses import replace
from types import SimpleNamespace

import panel as pn
import pytest

pytest.importorskip("pydantic_ai")

from panel_agents import StepList
from panel_agents.components.step_list import StepItem
from panel_agents.security import untrusted_markdown
from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.chat_policy import (
    PUBLIC,
    ChatPolicyApp,
    PrivateAnswer,
    ResolvedTurn,
)
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND, AssetStore, Permission
from panel_flowdash.auth import Identity
from panel_flowdash.editor import export_model, export_text
from panel_flowdash.explore import ExploreFeed
from panel_flowdash.home import DataChip, chat_scope
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.turns import AssetTurn, strip_questions
from panel_flowdash.ui.chat_page import READING_WIDTH
from panel_flowdash.ui.chat_turn import parse_turn_timestamp, render_turn, view_message
from panel_flowdash.ui.launcher import chat_answers, chat_question, chat_thumbnail, copy_dashboard
from tests._helpers.agent import _app
from tests._helpers.chat_policy import CANARY, Host, Vault
from tests._helpers.chat_to_dashboard import _agent

CHIP = DataChip("selected", f"Scope {CANARY}")


def _turn_of(container):
    return next(o for o in container.objects if "fd-chat-turn" in o.css_classes)


def _message_by_class(turn, css_class):
    return next(
        o for o in turn.objects if isinstance(o, pn.ui.ChatMessage) and css_class in o.css_classes
    )


def _question_text(turn):
    return _message_by_class(turn, "fd-question").object.object


def _answer_text(turn):
    return _message_by_class(turn, "fd-turn-answer").object.object


def _view_of(turn):
    return _message_by_class(turn, "fd-turn-view").object


def _progress_text(turn):
    return _message_by_class(turn, "fd-turn-progress").object[0].object


def _unavailable_text(turn):
    return _message_by_class(turn, "fd-unavailable-turn").object.object


def _privacy_label(app, surface):
    if surface == "explore" and app._editor.explore_feed._in_chat():
        return app._editor.explore_feed._chat_bar.privacy
    slot = app._chat_turns.slots[surface]
    return next(o.object for o in slot.objects if "fd-private-status" in o.css_classes)


def _open(monkeypatch, store, host, asset_id=None, **params):
    monkeypatch.setattr("tests._helpers.agent.FlowDashApp", ChatPolicyApp)
    agent = Agent(FunctionModel(stream_function=host.stream))
    app = _app(
        store,
        monkeypatch,
        agent=agent,
        explore_agent=agent,
        chat_policy=host.policy,
        home="explore",
        **params,
    )
    if asset_id:
        app._load_dashboard_sync(asset_id)
    return app


def _assert_clean(app, runner):
    feed = app._editor.explore_feed
    for value in (
        runner.messages,
        runner.transcript,
        runner.state.events,
        runner._threads,
        feed.state.events,
        feed._recorded,
        feed.runner.questions,
        app._editor.turns,
        app._current_dashboard.to_dict(),
        app._editor.export_dashboard(questions=True),
    ):
        assert CANARY not in repr(value)


@pytest.mark.parametrize("surface", ["explore", "assistant"])
async def test_private_turn_is_not_recorded_or_replayed(surface, tmp_path, monkeypatch, caplog):
    store = JSONFolderAssetStore(tmp_path)
    kind = CHAT_KIND if surface == "explore" else "dashboard"
    asset = store.create_asset("alice", "Notes", kind=kind)
    host = Host()
    app = _open(monkeypatch, store, host, asset.asset_id)
    session = app._agent_session
    if surface == "explore":
        app._editor.explore_feed._set_scope([CHIP])
    runner = session.explore_runner if surface == "explore" else session.runner
    await runner.run(f"Question {CANARY}")
    (run,) = host.started
    assert run.surface == surface and run.chat_id == asset.asset_id
    assert run.scope == ((CHIP,) if surface == "explore" else ())
    assert host.calls == [(run, CANARY)]
    assert host.finished == [(run, f"Draft {CANARY} and final {CANARY}")]
    assert host.cleaned == [run]
    slot = session.chat_turns.slots[surface]
    turn = _turn_of(slot)
    assert _privacy_label(app, surface) == "Private · Not saved"
    assert _question_text(turn) == run.question
    assert _answer_text(turn) == f"Verified {CANARY}"
    footer = _view_of(turn)
    assert footer.label == "Checked"
    assert not runner.state.runs
    _assert_clean(app, runner)
    assert CANARY not in caplog.text
    assert all(
        CANARY.encode() not in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()
    )

    other = _open(monkeypatch, JSONFolderAssetStore(tmp_path), Host(), asset.asset_id)
    assert not other._chat_turns.slots[surface].visible
    assert other._chat_turns.scope(other._current_dashboard) == ()
    assert slot.visible
    await runner.run("replace")
    assert footer not in slot.select() and host.started[-1].run_id != run.run_id
    app.clear_private_chat()
    assert not slot.visible and not slot.objects
    if surface == "explore":
        assert app._editor.explore_feed._chat_bar.privacy == ""
    await runner.run("public question")
    assert len(host.public) == 1 and CANARY not in repr(host.public)
    assert "public question" in repr(runner.messages)
    _assert_clean(app, runner)


@pytest.mark.parametrize("surface", ["explore", "assistant"])
async def test_a_private_answer_replaces_the_shown_one_without_hiding_it(
    surface, tmp_path, monkeypatch
):
    # Hiding and re-showing the slot in one tick has left the new answer
    # hidden in the browser on CI.
    store = JSONFolderAssetStore(tmp_path)
    kind = CHAT_KIND if surface == "explore" else "dashboard"
    asset = store.create_asset("alice", "Notes", kind=kind)
    app = _open(monkeypatch, store, Host(), asset.asset_id)
    session = app._agent_session
    runner = session.explore_runner if surface == "explore" else session.runner
    slot = session.chat_turns.slots[surface]
    await runner.run("First")
    assert slot.visible

    shown = []
    slot.param.watch(lambda event: shown.append(event.new), "visible")
    await runner.run("Again")
    assert shown == [] and slot.visible
    assert _question_text(_turn_of(slot)) == "Again"

    await runner.run("public question")
    assert shown == [False] and not slot.objects
    _assert_clean(app, runner)


@pytest.mark.parametrize("fail", ["begin", "deny", "final"])
@pytest.mark.parametrize("surface", ["explore", "assistant"])
async def test_a_failing_request_clears_the_private_answer_that_was_shown(
    surface, fail, tmp_path, monkeypatch
):
    store = JSONFolderAssetStore(tmp_path)
    kind = CHAT_KIND if surface == "explore" else "dashboard"
    asset = store.create_asset("alice", "Notes", kind=kind)
    host = Host()
    failing = False
    begin, final = host.begin, host.final

    def error(*args):
        raise RuntimeError(CANARY)

    host.begin = lambda run: (
        (None if fail == "deny" else error()) if failing and fail != "final" else begin(run)
    )
    host.final = lambda *args: error() if failing and fail == "final" else final(*args)
    app = _open(monkeypatch, store, host, asset.asset_id)
    session = app._agent_session
    runner = session.explore_runner if surface == "explore" else session.runner
    slot = session.chat_turns.slots[surface]
    await runner.run("First")
    assert slot.visible and slot.objects

    failing = True
    await runner.run("Again")
    assert not slot.visible and not slot.objects
    _assert_clean(app, runner)


async def test_home_does_not_save_the_question_or_chips_before_dispatch(monkeypatch):
    store = MemoryAssetStore()
    host = Host()
    app = _open(monkeypatch, store, host)
    monkeypatch.setattr(app, "_navigate_to", lambda path: None)
    assert app._ask_from_home(f"Ask {CANARY}", [CHIP])
    (chat,) = store.list_assets("alice", CHAT_KIND)
    assert CANARY not in repr(store._load_any(chat.asset_id).to_dict())
    app._load_dashboard_sync(chat.asset_id)
    await asyncio.wait_for(host.done.wait(), 10)
    assert host.cleaned[0].scope == (CHIP,)
    assert host.cleaned[0].question == f"Ask {CANARY}"
    _assert_clean(app, app._agent_session.explore_runner)


async def test_cancelling_a_stream_discards_the_draft_before_verification(monkeypatch, caplog):
    streaming = asyncio.Event()

    async def stream(messages, info):
        yield f"Draft {CANARY}"
        streaming.set()
        await asyncio.Event().wait()

    host = Host()
    host.stream = stream
    store = MemoryAssetStore()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    runner = app._agent_session.explore_runner
    task = asyncio.create_task(runner.run(CANARY))
    await asyncio.wait_for(streaming.wait(), 10)
    _assert_clean(app, runner)
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not host.finished and host.cleaned == host.started
    assert not app._chat_turns.slots["explore"].objects
    assert CANARY not in caplog.text
    _assert_clean(app, runner)


@pytest.mark.parametrize("question", ["public question", CANARY])
async def test_a_busy_chat_never_queues_a_question_under_a_new_scope(monkeypatch, question):
    streaming = asyncio.Event()
    release = asyncio.Event()

    async def stream(messages, info):
        yield "Draft"
        streaming.set()
        await release.wait()
        yield " answer"

    host = Host()
    host.stream = stream
    store = MemoryAssetStore()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    feed = app._editor.explore_feed
    normal = DataChip("table", "table")
    feed._set_scope([normal])
    task = asyncio.create_task(feed.runner.run(question))
    try:
        await asyncio.wait_for(streaming.wait(), 10)
        await feed.runner.run("second")
        await feed.chat.submit("third")
        assert feed.chat.queued is None
        if question == "public question":
            assert feed.chat.state.running
            feed._set_scope([CHIP])
            assert feed.runner.deps.scope == [normal]
    finally:
        release.set()
        await task
    assert [run.question for run in host.started] == [question]
    assert feed.runner.deps.scope == []
    if question == "public question":
        await feed.runner.run(CANARY)
        assert host.started[-1].scope == (CHIP,)
    assert host.finished and host.cleaned == host.started
    _assert_clean(app, feed.runner)


@pytest.mark.parametrize(
    "stop", ["cancel", "scope", "identity", "workspace", "permission", "retire", "model"]
)
async def test_late_verification_cannot_restore_an_invalidated_turn(monkeypatch, stop):
    started = asyncio.Event()
    release = asyncio.Event()

    async def final(run, text):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass  # Even a validator that ignores cancellation must not restore its view.
        return PrivateAnswer(CANARY)

    store = MemoryAssetStore()
    asset = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    host = Host()
    host.final = final
    app = _open(monkeypatch, store, host, asset.asset_id)
    runner = app._agent_session.explore_runner
    task = asyncio.create_task(runner.run(CANARY))
    await asyncio.wait_for(started.wait(), 10)
    slot = app._chat_turns.slots["explore"]
    assert _progress_text(_turn_of(slot)) == "Checking the sources"
    _assert_clean(app, runner)
    if stop == "cancel":
        runner.cancel()
    elif stop == "scope":
        app._editor.explore_feed._set_scope([CHIP])
    elif stop == "identity":
        app._identity = Identity(user="bob")
    elif stop == "workspace":
        app._load_dashboard_sync(store.create_asset("alice", "Next").asset_id)
    elif stop == "permission":
        monkeypatch.setattr(app, "_assistant_still_allowed", lambda: False)
    elif stop == "retire":
        app._retire_session()
    else:
        runner.model = "test"
    release.set()
    await task
    assert not slot.visible and not slot.objects
    assert host.cleaned == host.started
    _assert_clean(app, runner)


@pytest.mark.parametrize(
    "fail", ["begin", "model", "final", "view", "approval", "deny", "decline", "cleanup"]
)
async def test_private_failures_are_inert_and_do_not_log_the_evidence(monkeypatch, caplog, fail):
    def error(*args):
        raise RuntimeError(CANARY)

    async def failed_stream(messages, info):
        yield f"Draft {CANARY}"
        raise RuntimeError(CANARY)

    store = MemoryAssetStore()
    asset = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    host = Host()
    if fail == "model":
        host.stream = failed_stream
    elif fail == "begin":
        host.begin = error
    elif fail == "final":
        host.final = error
    elif fail == "view":
        host.final = lambda *_: PrivateAnswer("wrong", {"action": "save_dashboard"})
    elif fail == "deny":
        host.begin = lambda run: None
    elif fail == "decline":
        host.final = lambda *_: None
    elif fail == "cleanup":

        def cleanup(run):
            host.cleaned.append(run)
            raise RuntimeError(CANARY)

        host.cleanup = cleanup
    rules = ["lookup"] if fail == "approval" else []
    app = _open(monkeypatch, store, host, asset.asset_id, agent_approval_rules=rules)
    runner = app._agent_session.explore_runner
    await runner.run(CANARY)
    assert len(host.cleaned) == 1
    assert not app._chat_turns.slots["explore"].objects
    assert not runner.state.runs and not host.public
    if fail in ("deny", "approval", "begin"):
        assert not host.calls
    if fail == "cleanup":
        assert host.finished
    assert CANARY not in caplog.text
    _assert_clean(app, runner)


async def test_retirement_cancels_the_stream_and_clears_all_private_state(monkeypatch):
    streaming = asyncio.Event()

    async def stream(messages, info):
        yield "draft"
        if "waiting" in str(messages[-1]):
            streaming.set()
            await asyncio.Event().wait()

    store = MemoryAssetStore()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    host = Host()
    host.stream = stream
    app = _open(monkeypatch, store, host, chat.asset_id)
    session = app._agent_session
    app._editor.explore_feed._set_scope([CHIP])
    await session.runner.run(CANARY)
    assert session.chat_turns.slots["assistant"].visible
    runner = session.explore_runner
    task = asyncio.create_task(runner.run("waiting"))
    await asyncio.wait_for(streaming.wait(), 10)
    app._home_question = (chat.asset_id, CANARY, None)
    app._retire_session("/no-access")
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert app._access_ended and app._home_question is None
    assert not session.chat_turns.scopes
    assert all(not slot.visible and not slot.objects for slot in session.chat_turns.slots.values())
    assert not app._ask_from_home("another question")
    await runner.run("another question")
    assert runner._last_refusal and len(host.started) == 2
    assert len(host.finished) == 1 and host.cleaned == host.started


async def test_permission_lost_during_streaming_skips_verification(monkeypatch):
    async def stream(messages, info):
        yield "draft"
        monkeypatch.setattr(app, "_assistant_still_allowed", lambda: False)
        yield CANARY

    host = Host()
    host.stream = stream
    app = _open(monkeypatch, MemoryAssetStore(), host)
    await app._agent_session.runner.run(CANARY)
    assert host.started and host.cleaned == host.started and not host.finished
    assert not app._chat_turns.slots["assistant"].objects


def test_clearing_private_chat_releases_the_visible_inspector(monkeypatch):
    store = MemoryAssetStore()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, Host(), chat.asset_id)
    feed = app.editor.explore_feed
    closed = []
    feed.configure_chat(inspector=True, on_close=lambda: closed.append(True))
    feed.open_inspector(pn.ui.Markdown(CANARY), title=CANARY)
    assert feed.inspector.opened

    app.clear_private_chat()

    assert not feed.inspector.opened
    assert not feed.inspector.body.objects
    assert not feed.inspector.title
    assert closed == [True]


def test_clearing_private_chat_refreshes_home_after_scope_revocation(monkeypatch):
    offered = [CHIP, DataChip("table", "table")]
    app = _open(monkeypatch, MemoryAssetStore(), Host(), data_chips=lambda _: offered)
    ask = app._home_content("/").ask
    ask.pick([CHIP.id])
    monkeypatch.setattr(app, "_navigate_to", lambda path: None)
    assert ask.ask(CANARY) and ask.composer.disabled
    offered.remove(CHIP)
    app.clear_private_chat()
    assert CHIP not in ask.chips and CHIP.id not in ask.selected
    assert not ask.composer.disabled and app._home_question is None


@pytest.mark.parametrize("case", ["insert", "pending", "identity"])
async def test_private_report_requests_are_refused_not_completed(monkeypatch, case):
    store = MemoryAssetStore()
    report = store.create_asset("alice", "Notes", kind=REPORT_KIND)
    host = Host()
    app = _open(monkeypatch, store, host, report.asset_id)
    session = app._agent_session
    if case == "pending":
        turn = app._editor.ask_in_report("Question")
        session.run_pending(turn)
        await asyncio.wait_for(host.done.wait(), 10)
        assert session.runner._last_refusal
        assert not app._editor.running_pending
        assert app._editor.turns[0].status == "pending"
    else:
        if case == "identity":
            app._identity = Identity(user="bob")
        result = asyncio.get_running_loop().create_future()
        session.ask_report(
            CANARY, 0, on_error=result.set_result, on_done=lambda: result.set_result(None)
        )
        assert await asyncio.wait_for(result, 10)
    assert len(host.started) == (0 if case == "identity" else 1)
    assert host.cleaned == host.started and not host.calls and not host.finished
    assert not session.chat_turns.slots["assistant"].objects


@pytest.mark.parametrize("prompt", [None, [CANARY]])
async def test_policy_requires_text_before_begin(monkeypatch, prompt):
    host = Host()
    app = _open(monkeypatch, MemoryAssetStore(), host)
    runner = app._agent_session.runner
    await runner.run(prompt)
    assert runner._last_refusal and not host.started


async def test_coroutine_returned_by_begin_is_closed_and_refused(monkeypatch):
    async def begin(run):
        return PUBLIC

    host = Host()
    decision = begin(None)
    host.begin = lambda run: decision
    app = _open(monkeypatch, MemoryAssetStore(), host)
    runner = app._agent_session.runner
    try:
        await runner.run(CANARY)
        assert runner._last_refusal and len(host.cleaned) == 1
        assert inspect.getcoroutinestate(decision) == inspect.CORO_CLOSED
    finally:
        decision.close()


async def test_no_policy_keeps_the_home_title_scope_and_saved_history(monkeypatch):
    store = MemoryAssetStore()
    monkeypatch.setattr("tests._helpers.agent.FlowDashApp", ChatPolicyApp)
    agent = _agent(("add_node", {"component": "T/number", "name": "n"}))
    app = _app(
        store, monkeypatch, agent=agent, explore_agent=agent, home="explore", chat_policy=None
    )
    monkeypatch.setattr(app, "_navigate_to", lambda path: None)
    assert app._ask_from_home("How many?", [CHIP])
    (chat,) = store.list_assets("alice", CHAT_KIND)
    other = _app(
        store, monkeypatch, agent=agent, explore_agent=agent, home="explore", chat_policy=None
    )
    other._load_dashboard_sync(chat.asset_id)
    runner = other._agent_session.explore_runner
    await runner.run("Show the number")
    saved = store._load_any(chat.asset_id)
    assert saved.title == "How many?" and chat_scope(saved) == [CHIP]
    assert [turn.question for turn in saved.turns] == ["Show the number"]
    assert "Show the number" in repr(runner.messages)


def test_already_visible_feed_mounts_the_private_slot_on_attach(monkeypatch):
    attach = ExploreFeed.attach
    mounted = []

    def attach_while_shown(feed, runner, **kwargs):
        feed.shown = True
        attach(feed, runner, **kwargs)
        mounted.extend(feed._layout.objects)

    monkeypatch.setattr(ExploreFeed, "attach", attach_while_shown)
    app = _open(monkeypatch, MemoryAssetStore(), Host())
    assert app._chat_turns.slots["explore"] in mounted


async def test_two_identities_sharing_one_asset_do_not_share_private_answers(monkeypatch):
    store = MemoryAssetStore()
    shared = store.create_asset("alice", "Notes")
    shared.permission = Permission(allow_edit_users=frozenset({"bob"}))
    store.save_asset(shared)
    alice, bob = Host(), Host()
    first = _open(monkeypatch, store, alice, shared.asset_id)
    await first._agent_session.runner.run(CANARY)
    second = _open(monkeypatch, store, bob, shared.asset_id, user="bob")
    assert second._current_dashboard.asset_id == shared.asset_id
    assert not second._chat_turns.slots["assistant"].objects
    await second._agent_session.runner.run("public question")
    assert alice.started[0].identity.user == "alice" and bob.started[0].identity.user == "bob"
    assert bob.public and CANARY not in repr(bob.public)
    assert first._chat_turns.slots["assistant"].visible


async def _save_protected(store, monkeypatch, host):
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    feed = app._editor.explore_feed
    feed._set_scope([CHIP])
    await feed.runner.run(f"Question and title {CANARY}")
    assert feed._chat_bar.privacy == "Private"
    _assert_clean(app, feed.runner)
    return chat.asset_id


@pytest.mark.parametrize("backend", ["json", "sqlite"])
async def test_protected_chat_saves_only_a_reference_and_rechecks_context(
    backend, tmp_path, monkeypatch
):
    def open_store():
        if backend == "json":
            return JSONFolderAssetStore(tmp_path)
        return AssetStore(tmp_path / "test.db")

    host = Vault()
    chat_id = await _save_protected(open_store(), monkeypatch, host)
    store = open_store()
    saved = store._load_any(chat_id)
    (ref,) = host.records
    (turn,) = saved.turns
    assert ref.chat_id == chat_id and ref.run_id == host.started[0].run_id == turn.id
    assert ref.key.startswith("mock.v1:") and turn.protected == ref.key
    assert set(turn.to_dict()) == {"id", "protected", "actor", "at"}
    assert saved.title == chat_question(saved) == "Notes" and not chat_scope(saved)
    assert not chat_answers(saved) and CANARY not in repr(chat_thumbnail(saved))
    assert CANARY not in repr(store.list_assets("alice", CHAT_KIND))
    marker = {**turn.to_dict(), "protected": ""}
    assert strip_questions([turn.to_dict()]) == [marker]
    assert export_model(saved, questions=False)["turns"] == [marker]
    for questions in (True, False):
        data = export_model(saved, questions=questions)
        assert CANARY not in repr(data)
        yaml = export_text(data, "yaml")
        assert CANARY not in yaml and ref.key not in yaml
    assert turn.protected == ref.key
    assert all(
        CANARY.encode() not in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()
    )
    # Outside a live browser session even an installed host cannot render an export.
    app = _open(monkeypatch, store, host, chat_id)
    feed = app._editor.explore_feed
    feed.shown = True
    assert _unavailable_text(feed._protected[0]) == "Private answer unavailable"
    assert not host.lookups
    await feed.runner.run("public question")
    assert not host.lookups and CANARY not in repr(host.public)
    assert store._load_any(chat_id).turns == [turn]
    assert not feed.explorations.editor.turns
    host.requests.clear()
    await feed.runner.run("Follow up")
    assert host.lookups == [(ref, "alice", host.started[-1])]
    history = repr(host.requests[0])
    assert f"Question and title {CANARY}" in history and "Verified yield" in history
    assert "Draft" not in history and "Evidence" not in history and ref.key not in history
    _assert_clean(app, feed.runner)
    host.allowed = False
    host.requests.clear()
    await feed.runner.run("Follow up")
    assert len(host.lookups) == 2 and CANARY not in repr(host.requests[0])
    _assert_clean(app, feed.runner)


@pytest.mark.parametrize(
    "case", ["owner", "chat", "run", "namespace", "deleted", "stale", "opt-out"]
)
async def test_an_unexpected_record_cannot_supply_history(monkeypatch, case):
    store, host = MemoryAssetStore(), Vault()
    chat_id = await _save_protected(store, monkeypatch, host)
    (ref,) = host.records
    chat = store._load_any(chat_id)
    user = "alice"
    if case == "owner":
        user = "bob"
        assert store.set_owner(chat_id, user)
    elif case == "chat":
        copy = copy_dashboard(store, chat, user, "Copy")
        assert CANARY not in repr(copy.to_dict())
        chat_id = copy.asset_id
    elif case in ("namespace", "run"):
        if case == "namespace":
            chat.turns[0].protected = ref.key.replace("mock", "other")
        else:
            chat.turns[0].id = "explore-" + "0" * 16
        store.save_asset(chat)
    elif case == "deleted":
        host.records.clear()
    elif case == "opt-out":
        host.reuse = False
    app = _open(monkeypatch, store, host, chat_id, user=user)
    if case == "stale":
        policy = app._chat_turns.policy
        stale = ResolvedTurn(ref, CANARY, PrivateAnswer(CANARY))
        app._chat_turns.policy = replace(
            policy, protected=replace(policy.protected, resolve=lambda *_: stale)
        )
    host.requests.clear()
    await app._agent_session.explore_runner.run("Follow up")
    assert CANARY not in repr(host.requests[0])
    if case in ("namespace", "opt-out"):
        assert not host.lookups


async def test_without_an_agent_the_feed_shows_only_an_inert_marker(monkeypatch):
    store, host = MemoryAssetStore(), Vault()
    chat_id = await _save_protected(store, monkeypatch, host)
    app = _app(store, monkeypatch, agent=False, chats=True)
    app._load_dashboard_sync(chat_id)
    feed = app._editor.explore_feed
    feed.shown = True
    assert (
        feed.runner is None
        and _unavailable_text(feed._protected[0]) == "Private answer unavailable"
    )
    assert CANARY not in repr(feed.state.events) and not host.lookups


async def test_late_context_resolution_after_revocation_never_starts_a_model(monkeypatch):
    store, host = MemoryAssetStore(), Vault()
    chat_id = await _save_protected(store, monkeypatch, host)
    app = _open(monkeypatch, store, host, chat_id)
    started = asyncio.Event()

    async def late(ref, followup):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return ResolvedTurn(ref, CANARY, PrivateAnswer(CANARY))

    policy = app._chat_turns.policy
    app._chat_turns.policy = replace(policy, protected=replace(policy.protected, resolve=late))
    host.requests.clear()
    task = asyncio.create_task(app._agent_session.explore_runner.run("Follow up"))
    await asyncio.wait_for(started.wait(), 5)
    app.clear_private_chat()
    await task
    assert not host.requests and not app._chat_turns.slots["explore"].visible


async def test_delete_notifies_host_only_after_removing_the_chat(monkeypatch):
    store, host = MemoryAssetStore(), Vault()
    chat_id = await _save_protected(store, monkeypatch, host)
    (ref,) = host.records
    app = _open(monkeypatch, store, host, chat_id)
    monkeypatch.setattr(app, "_navigate_to", lambda path: None)
    with monkeypatch.context() as patch:
        patch.setattr(store, "delete_asset", lambda *_: False)
        assert not app._delete_dashboard(chat_id) and not host.deleted
    assert app._delete_dashboard(chat_id)
    assert host.deleted == [ref] and not host.records


@pytest.mark.parametrize(
    "extra", [{"question": CANARY}, {"summary": CANARY}, {"protected": {"title": CANARY}}]
)
def test_a_malformed_marker_never_becomes_a_public_turn(extra):
    marker = AssetTurn.protected_turn("explore-" + "0" * 16, "mock.v1:" + "1" * 32)
    loaded = AssetTurn.from_dict({**marker.to_dict(), **extra})
    assert loaded.protected == "" and CANARY not in repr(loaded.to_dict())


@pytest.mark.parametrize("namespace", ["", "Upper", "host:other", "a" * 64, None])
def test_invalid_namespace_is_rejected_when_configuring_storage(namespace):
    with pytest.raises(ValueError, match="namespace"):
        replace(Vault().policy(Identity(user="alice")).protected, namespace=namespace)


@pytest.mark.parametrize("case", ["declined", "error", "opt-out", "assistant", "different-chat"])
async def test_private_answer_stays_ephemeral_without_a_successful_save(monkeypatch, case, caplog):
    store, host = MemoryAssetStore(), Vault()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    if case == "opt-out":
        host.final = lambda *_: PrivateAnswer(CANARY)
    app = _open(monkeypatch, store, host, chat.asset_id)
    if case == "different-chat":
        monkeypatch.setattr(app, "_open_chat_id", lambda: "other")
    calls = []

    def save(ref, run, answer):
        calls.append(ref)
        if case == "error":
            raise RuntimeError(CANARY)
        return False

    turns = app._chat_turns
    turns.policy = replace(turns.policy, protected=replace(turns.policy.protected, save=save))
    session = app._agent_session
    runner = session.runner if case == "assistant" else session.explore_runner
    await runner.run(CANARY)
    assert len(calls) == (1 if case in ("declined", "error") else 0)
    assert _privacy_label(app, runner.deps.surface) == "Private · Not saved"
    assert not store._load_any(chat.asset_id).turns and CANARY not in caplog.text


@pytest.mark.parametrize("hook", ["save", "delete"])
async def test_synchronous_storage_hooks_close_unexpected_coroutines(monkeypatch, hook):
    async def invalid():
        return True

    store, host = MemoryAssetStore(), Vault()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    turns = app._chat_turns
    result = invalid()
    storage = replace(turns.policy.protected, **{hook: lambda *_: result})
    turns.policy = replace(turns.policy, protected=storage)
    try:
        await app._agent_session.explore_runner.run(CANARY)
        if hook == "delete":
            turns.delete(next(iter(host.records)))
        else:
            assert not store._load_any(chat.asset_id).turns
        assert inspect.getcoroutinestate(result) == inspect.CORO_CLOSED
    finally:
        result.close()


def _schedule_restores(monkeypatch):
    """Run the served-session display callbacks under the test's event loop."""
    tasks = []

    def execute(callback, *, schedule):
        tasks.append(asyncio.create_task(callback()))

    state = SimpleNamespace(curdoc=SimpleNamespace(session_context=object()), execute=execute)
    monkeypatch.setattr(
        "panel_flowdash.agent.chat_policy.pn", SimpleNamespace(state=state, ui=pn.ui)
    )
    return tasks


async def test_reopening_explore_restores_new_turns_in_order_and_rechecks_history(monkeypatch):
    store, host = MemoryAssetStore(), Vault()
    host.reuse = False
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    feed = app._editor.explore_feed
    feed.shown = True
    for question in ("First", "Denied", "Invalid view", "Last"):
        await feed.runner.run(question)
    turns = app._chat_turns
    storage = turns.policy.protected

    def lookup(ref, followup):
        result = storage.resolve(ref, followup)
        if result.question == "Denied":
            return None
        if result.question == "Invalid view":
            return replace(result, answer=PrivateAnswer(CANARY, view={}))
        return result

    turns.policy = replace(turns.policy, protected=replace(storage, resolve=lookup))
    with monkeypatch.context() as patch:
        tasks = _schedule_restores(patch)
        feed.shown = False
        feed.shown = True
        await asyncio.gather(*tasks)
    first, denied, invalid, last = feed._protected.objects
    assert _question_text(first) == "First" and _question_text(last) == "Last"
    assert _unavailable_text(denied) == _unavailable_text(invalid) == "Private answer unavailable"
    assert not turns.slots["explore"].visible
    assert feed._chat_bar.privacy == "Private"
    host.reuse = True
    host.requests.clear()
    await feed.runner.run("Follow up")
    messages = host.requests[0]
    assert [m.parts[0].content for m in messages[::2]] == ["First", "Last", "Follow up"]
    app._editor._reload_from_store()
    assert [_unavailable_text(view) for view in feed._protected] == [
        "Private answer unavailable"
    ] * 4


async def test_a_new_restore_supersedes_running_and_queued_lookups(monkeypatch):
    store, host = MemoryAssetStore(), Vault()
    chat_id = await _save_protected(store, monkeypatch, host)
    app = _open(monkeypatch, store, host, chat_id)
    feed = app._editor.explore_feed
    feed.shown = True
    turns = app._chat_turns
    started = asyncio.Event()
    cancelled = asyncio.Event()
    calls = []

    async def lookup(ref, followup):
        calls.append(ref)
        if len(calls) == 1:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                return ResolvedTurn(ref, CANARY, PrivateAnswer(CANARY))
        return None

    turns.policy = replace(turns.policy, protected=replace(turns.policy.protected, resolve=lookup))
    tasks = _schedule_restores(monkeypatch)
    turns.restore(app._agent_session)
    await asyncio.wait_for(started.wait(), 5)
    turns.restore(app._agent_session)
    turns.restore(app._agent_session)
    await asyncio.gather(*tasks[1:])
    try:
        assert tasks[0].done() and cancelled.is_set()
        assert len(calls) == 2
        assert _unavailable_text(feed._protected[0]) == "Private answer unavailable"
    finally:
        tasks[0].cancel()
        await tasks[0]


async def test_asset_write_failure_releases_the_private_record(monkeypatch, caplog):
    store, host = MemoryAssetStore(), Vault()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)

    def fail(_):
        raise RuntimeError(CANARY)

    monkeypatch.setattr(store, "save_asset", fail)
    await app._agent_session.explore_runner.run(CANARY)
    assert len(host.deleted) == 1 and not host.records and CANARY not in caplog.text
    assert app._editor.explore_feed._chat_bar.privacy == "Private · Not saved"
    assert not store._load_any(chat.asset_id).turns


async def test_restored_and_live_turns_produce_the_same_component_structure(monkeypatch):
    """Restored private, live private, saved public and live public turns share one turn tree."""
    store = MemoryAssetStore()
    host = Vault()

    def build_citation_view():
        sources = pn.ui.Column(
            pn.ui.Button(label="[1] report.pdf, page 1", variant="text", margin=0),
            sizing_mode="stretch_width",
        )
        return pn.ui.Column(
            pn.ui.Column(
                untrusted_markdown(
                    "Based on the passages I could check:", sizing_mode="stretch_width"
                ),
                pn.ui.FlexBox(
                    untrusted_markdown("“45,000 tons of REO.”", margin=0),
                    pn.ui.Button(label="1", size="small", margin=0),
                    sizing_mode="stretch_width",
                ),
                pn.ui.Accordion(
                    ("Sources", sources),
                    active=[],
                    elevation=0,
                    sizing_mode="stretch_width",
                ),
                sizing_mode="stretch_width",
            ),
            pn.ui.Typography("Index search · 3 of 3 PDFs indexed", variant="caption"),
            sizing_mode="stretch_width",
        )

    base_policy = host.policy

    def resolve_with_steps(identity):
        original = base_policy(identity)

        def final(run, text):
            return PrivateAnswer(
                "Summary paragraph.",
                view=build_citation_view(),
                save=True,
                steps=("Read a passage", "Checked a quote"),
            )

        def lookup(ref, followup):
            result = original.protected.resolve(ref, followup)
            if result is None:
                return None
            return replace(
                result,
                answer=PrivateAnswer(
                    "Summary paragraph.",
                    view=build_citation_view(),
                    steps=("Read a passage", "Checked a quote"),
                ),
            )

        return replace(
            original,
            final=final,
            protected=replace(original.protected, resolve=lookup),
        )

    host.policy = resolve_with_steps
    chat = store.create_asset("alice", "USGS", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    feed = app._editor.explore_feed
    feed.shown = True
    await feed.runner.run("What was U.S. domestic production in 2024?")

    # Live private turn structure
    live_turn = _turn_of(app._chat_turns.slots["explore"])
    live_q = _message_by_class(live_turn, "fd-question")
    live_steps = _message_by_class(live_turn, "fd-what-i-did-message")
    live_answer = _message_by_class(live_turn, "fd-turn-answer")
    live_view = _message_by_class(live_turn, "fd-turn-view")
    assert live_q.placement == "right" and live_q.show_timestamp is True
    assert live_q.max_width == READING_WIDTH and live_q.margin == (4, 0, 4, 0)
    assert isinstance(live_steps.object, StepList) and live_steps.object.open is False
    assert live_answer.margin == (4, 0, 4, 0) and live_answer.object.margin == (4, 0, 4, 0)
    assert "fd-turn-markdown" in live_answer.object.css_classes
    assert live_view.margin == (4, 0, 4, 0) and live_view.max_width == READING_WIDTH
    assert feed._chat_bar.privacy == "Private"
    assert not any(
        isinstance(o, pn.ui.Typography) and o.object == "Private" for o in live_turn.select()
    )

    # Restore the saved private turn and verify identical structure + stored timestamp + aligned view
    with monkeypatch.context() as patch:
        tasks = _schedule_restores(patch)
        feed.shown = False
        feed.shown = True
        await asyncio.gather(*tasks)

    (restored_turn,) = feed._protected.objects
    restored_q = _message_by_class(restored_turn, "fd-question")
    restored_steps = _message_by_class(restored_turn, "fd-what-i-did-message")
    restored_answer = _message_by_class(restored_turn, "fd-turn-answer")
    restored_view = _message_by_class(restored_turn, "fd-turn-view")
    assert [type(o) for o in restored_turn.objects] == [type(o) for o in live_turn.objects]
    assert [o.css_classes for o in restored_turn.objects] == [
        o.css_classes for o in live_turn.objects
    ]
    assert restored_q.placement == "right" and restored_q.show_timestamp is True
    assert restored_q.timestamp is not None
    assert isinstance(restored_steps.object, StepList) and restored_steps.object.open is False
    assert restored_steps.object.summary == "Read a passage · Checked a quote"
    assert restored_answer.object.margin == (4, 0, 4, 0)
    # Direct vertical children of host-provided views lose Panel's default 10px horizontal margin.
    inner_col, caption = restored_view.object.objects
    assert inner_col.objects[0].margin == (4, 0, 4, 0)
    assert caption.margin == (4, 0, 4, 0)
    assert feed._chat_bar.privacy == "Private"
    assert not any(
        isinstance(o, pn.ui.Typography) and o.object == "Private" for o in restored_turn.select()
    )

    # Live public turn in AnswerChat shares the exact same ChatMessage classes and margins.
    await feed.runner.run("public question")
    chat_messages = [o for o in feed.chat.feed.objects if isinstance(o, pn.ui.ChatMessage)]
    pub_q = next(m for m in chat_messages if "fd-question" in m.css_classes)
    pub_a = next(m for m in chat_messages if "fd-turn-answer" in m.css_classes)
    assert (pub_q.placement, pub_q.show_timestamp, pub_q.max_width, pub_q.margin) == (
        restored_q.placement,
        restored_q.show_timestamp,
        restored_q.max_width,
        restored_q.margin,
    )
    assert (pub_a.placement, pub_a.max_width, pub_a.margin, pub_a.object.margin) == (
        restored_answer.placement,
        restored_answer.max_width,
        restored_answer.margin,
        restored_answer.object.margin,
    )
    assert "fd-turn-markdown" in pub_a.object.css_classes


@pytest.mark.parametrize(
    "bad",
    [
        "not-a-sequence",
        123,
        ["ok", object()],
        [{"status": "bogus"}],
        [{"duration": "bad"}],
        [{"duration": True}],
        [{"started": False}],
        [{"duration": float("inf")}],
        [{"started": float("nan")}],
        [StepItem(id="1", label="Check", duration=float("inf"))],
    ],
)
async def test_malformed_private_steps_fail_closed(monkeypatch, bad):
    store, host = MemoryAssetStore(), Vault()
    host.final = lambda *_: PrivateAnswer("Text", save=True, steps=bad)
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    await app._agent_session.explore_runner.run("Check")
    assert not app._chat_turns.slots["explore"].visible
    assert not app._chat_turns.slots["explore"].objects
    assert app._chat_turns._saved_in_slot is False
    assert not host.records
    assert not store._load_any(chat.asset_id).turns


async def test_private_render_failure_does_not_persist_orphan_record(monkeypatch):
    store, host = MemoryAssetStore(), Vault()
    host.final = lambda *_: PrivateAnswer("Text", save=True)
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)

    def broken_render(**kwargs):
        if kwargs.get("answer") is not None:
            raise RuntimeError("boom")
        return render_turn(**kwargs)

    monkeypatch.setattr("panel_flowdash.agent.chat_policy.render_turn", broken_render)
    await app._agent_session.explore_runner.run("Check")
    assert not app._chat_turns.slots["explore"].visible
    assert app._chat_turns._saved_in_slot is False
    assert not host.records
    assert not store._load_any(chat.asset_id).turns


@pytest.mark.parametrize(
    "mutate",
    [
        lambda result: replace(result, answer=PrivateAnswer(CANARY, steps=[{"status": "bogus"}])),
        lambda result: replace(result, answer=PrivateAnswer(CANARY, steps=[{"duration": "bad"}])),
        lambda result: replace(
            result, answer=PrivateAnswer(CANARY, steps=[{"duration": float("nan")}])
        ),
        lambda result: replace(result, at=True),
        lambda result: replace(result, at=float("inf")),
        lambda result: replace(result, at=float("nan")),
    ],
)
async def test_restore_rejects_malformed_turn_without_aborting_valid_turns(monkeypatch, mutate):
    store, host = MemoryAssetStore(), Vault()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    feed = app._editor.explore_feed
    feed.shown = True
    await feed.runner.run("Valid turn")
    await feed.runner.run("Broken turn")
    turns = app._chat_turns
    storage = turns.policy.protected

    def lookup(ref, followup):
        result = storage.resolve(ref, followup)
        if result is not None and result.question == "Broken turn":
            return mutate(result)
        return result

    turns.policy = replace(turns.policy, protected=replace(storage, resolve=lookup))
    with monkeypatch.context() as patch:
        tasks = _schedule_restores(patch)
        feed.shown = False
        feed.shown = True
        await asyncio.gather(*tasks)
    first, second = feed._protected.objects
    assert _question_text(first) == "Valid turn"
    assert _unavailable_text(second) == "Private answer unavailable"


@pytest.mark.parametrize(
    "raw",
    [None, True, False, 0, -5, float("inf"), float("-inf"), float("nan"), 1e20, "", "not-a-date"],
)
def test_parse_turn_timestamp_rejects_invalid_and_out_of_range_values(raw):
    assert parse_turn_timestamp(raw) is None


async def test_restore_handles_out_of_range_finite_timestamp(monkeypatch):
    store, host = MemoryAssetStore(), Vault()
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    feed = app._editor.explore_feed
    feed.shown = True
    await feed.runner.run("Valid turn")
    await feed.runner.run("Huge timestamp")
    turns = app._chat_turns
    storage = turns.policy.protected

    def lookup(ref, followup):
        result = storage.resolve(ref, followup)
        if result is not None and result.question == "Huge timestamp":
            return replace(result, at=1e20)
        return result

    turns.policy = replace(turns.policy, protected=replace(storage, resolve=lookup))
    with monkeypatch.context() as patch:
        tasks = _schedule_restores(patch)
        feed.shown = False
        feed.shown = True
        await asyncio.gather(*tasks)
    first, second = feed._protected.objects
    assert _question_text(first) == "Valid turn"
    assert _question_text(second) == "Huge timestamp"


def test_view_message_stretches_default_host_column_without_overriding_fixed_width():
    default_col = pn.ui.Column(pn.ui.Typography("Note", variant="caption"))
    assert default_col.sizing_mode is None and default_col.width is None
    view_message(default_col, column_width=READING_WIDTH)
    assert default_col.sizing_mode == "stretch_width"
    assert default_col.min_width == 0

    fixed_col = pn.ui.Column(pn.ui.Typography("Fixed", variant="caption"), width=320)
    view_message(fixed_col, column_width=READING_WIDTH)
    assert fixed_col.sizing_mode is None and fixed_col.width == 320


@pytest.mark.parametrize(
    "kwargs",
    [
        {"summary": "   "},
        {"steps": ("   ", "")},
        {"steps": ({"label": "   "},)},
        {"summary": "   ", "steps": ("   ",)},
    ],
)
def test_render_turn_omits_empty_step_list_for_blank_summary_or_steps(kwargs):
    turn = render_turn(question="Q", answer="A", **kwargs)
    assert not any(isinstance(o, StepList) for o in turn.select())
