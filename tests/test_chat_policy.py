"""Private turns never become ordinary messages, even temporarily."""

import asyncio
import inspect
import json

import panel as pn
import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent, RunContext
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.chat_policy import (
    PUBLIC,
    ChatPolicy,
    ChatPolicyApp,
    ChatRun,
    PrivateAnswer,
    PrivateRun,
)
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND, Permission
from panel_flowdash.auth import Identity
from panel_flowdash.explore import ExploreFeed
from panel_flowdash.home import DataChip, chat_scope
from panel_flowdash.json_store import JSONFolderAssetStore

from .test_agent_tools import _app, _results
from .test_chat_to_dashboard import _agent

CANARY = "private-canary-0ef41"
CHIP = DataChip("selected", f"Scope {CANARY}")


class Host:
    def __init__(self):
        self.calls = []
        self.started = []
        self.finished = []
        self.cleaned = []
        self.done = asyncio.Event()
        self.public = []
        self.agent = Agent(deps_type=ChatRun)

        @self.agent.tool
        async def lookup(ctx: RunContext[ChatRun], query: str) -> str:
            self.calls.append((ctx.deps, query))
            return f"Evidence {CANARY}"

    async def stream(self, messages, info):
        if "public question" in str(messages[-1]):
            self.public.append(messages.copy())
            yield "public answer"
        elif not _results(messages):
            yield {0: DeltaToolCall(name="lookup", json_args=json.dumps({"query": CANARY}))}
        else:
            yield f"Draft {CANARY}"
            yield f" and final {CANARY}"

    def begin(self, run):
        self.started.append(run)
        if run.question == "public question":
            return PUBLIC
        return PrivateRun(self.agent, progress="Checking the sources")

    def final(self, run, text):
        self.finished.append((run, text))
        return PrivateAnswer(f"Verified {CANARY}", pn.ui.Chip(label="Checked"))

    def cleanup(self, run):
        self.cleaned.append(run)
        self.done.set()

    def policy(self, identity):
        return ChatPolicy(self.begin, self.final, self.cleanup)


def _open(monkeypatch, store, host, asset_id=None, **params):
    monkeypatch.setattr("tests.test_agent_tools.FlowDashApp", ChatPolicyApp)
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
    question, label, answer, footer = slot.objects
    assert label.object == "Private · Not saved"
    assert question.object == run.question and answer.object == f"Verified {CANARY}"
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
    assert footer not in slot.objects and host.started[-1].run_id != run.run_id
    app.clear_private_chat()
    assert not slot.visible and not slot.objects
    await runner.run("public question")
    assert len(host.public) == 1 and CANARY not in repr(host.public)
    assert "public question" in repr(runner.messages)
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
    assert slot.objects[-1][0].object == "Checking the sources"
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
    monkeypatch.setattr("tests.test_agent_tools.FlowDashApp", ChatPolicyApp)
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
