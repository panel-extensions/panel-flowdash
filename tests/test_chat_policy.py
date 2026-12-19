"""Private turns never become ordinary messages, even temporarily."""

import asyncio
import inspect
import json
from dataclasses import replace
from types import SimpleNamespace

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
    ProtectedTurns,
    ResolvedTurn,
)
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND, AssetStore, Permission
from panel_flowdash.auth import Identity
from panel_flowdash.editor import export_model, export_text
from panel_flowdash.explore import ExploreFeed
from panel_flowdash.home import DataChip, chat_scope
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.turns import AssetTurn, strip_questions
from panel_flowdash.ui.launcher import chat_answers, chat_question, chat_thumbnail, copy_dashboard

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


class Vault(Host):
    """The host keeps the verified answer, not the agent's steps or scope labels."""

    def __init__(self):
        super().__init__()
        self.records = {}
        self.requests = []
        self.lookups = []
        self.deleted = []
        self.allowed = True
        self.reuse = True

    def policy(self, identity):
        def save(ref, run, answer):
            self.records[ref] = (identity.user, run.question, answer.text)
            return True

        def lookup(ref, followup):
            self.lookups.append((ref, identity.user, followup))
            user, question, text = self.records[ref]
            if self.allowed and user == identity.user:
                return ResolvedTurn(ref, question, PrivateAnswer(text))
            return None

        def delete(ref):
            if self.records[ref][0] == identity.user:
                self.deleted.append(ref)
                del self.records[ref]

        return ChatPolicy(
            self.begin, self.final, self.cleanup, ProtectedTurns("mock.v1", save, lookup, delete)
        )

    def begin(self, run):
        decision = super().begin(run)
        if decision is PUBLIC:
            return PUBLIC
        return replace(decision, reuse=self.reuse)

    def final(self, run, text):
        if run.question == "Follow up":
            return PrivateAnswer("Follow-up result")
        return PrivateAnswer(f"Verified yield: **42 MWh** ({CANARY})", save=True)

    async def stream(self, messages, info):
        self.requests.append(messages.copy())
        if "Follow up" in str(messages[-1]):
            yield "Follow-up result"
            return
        async for part in super().stream(messages, info):
            yield part


async def _save_protected(store, monkeypatch, host):
    chat = store.create_asset("alice", "Notes", kind=CHAT_KIND)
    app = _open(monkeypatch, store, host, chat.asset_id)
    feed = app._editor.explore_feed
    feed._set_scope([CHIP])
    await feed.runner.run(f"Question and title {CANARY}")
    assert app._chat_turns.slots["explore"][1].object == "Private"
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
    assert feed._protected[0].object == "Private answer unavailable"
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
    assert feed.runner is None and feed._protected[0].object == "Private answer unavailable"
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
    assert turns.slots[runner.deps.surface][1].object == "Private · Not saved"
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
    assert first[0].object == "First" and last[0].object == "Last"
    assert denied.object == invalid.object == "Private answer unavailable"
    assert not turns.slots["explore"].visible
    host.reuse = True
    host.requests.clear()
    await feed.runner.run("Follow up")
    messages = host.requests[0]
    assert [m.parts[0].content for m in messages[::2]] == ["First", "Last", "Follow up"]
    app._editor._reload_from_store()
    assert [view.object for view in feed._protected] == ["Private answer unavailable"] * 4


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
        assert feed._protected[0].object == "Private answer unavailable"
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
    assert app._chat_turns.slots["explore"][1].object == "Private · Not saved"
    assert not store._load_any(chat.asset_id).turns
