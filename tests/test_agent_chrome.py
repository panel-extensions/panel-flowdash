"""The agent drawer alongside the inspector, full screen and the command palette."""

import asyncio

import pytest

pytest.importorskip("pydantic_ai")

from panel.tests.util import async_wait_until
from panel_agents import events as ev
from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND
from panel_flowdash.ui.chat_steps import AnswerChat
from tests._helpers.agent import _app, _approval, _scheduled, scripted


@pytest.fixture
async def session(monkeypatch):
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Plant")
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    app = _app(store, monkeypatch, agent=agent)
    app._load_dashboard_sync(model.asset_id)
    return app._agent_session


async def test_leaving_workspace_releases_queued_turns(session):
    editor = session.app._editor
    editor.running_pending = ["queued"]
    session.chrome._queued.append(("Later", "queued"))
    session.chrome.leave_workspace()
    assert editor.running_pending == []


def request(state, call_id="t1", description=None):
    state.apply_many(
        [
            ev.RunStarted(run_id="r"),
            ev.ApprovalRequested(
                tool_call_id=call_id,
                tool_name="save_dashboard",
                run_id="r",
                description=description
                or "Save the open dashboard. The user approves each save.\nIt stores:\n- a",
            ),
        ]
    )


async def test_the_inspector_folds_while_the_drawer_is_open(session):
    inspector = session.app._editor._inspector
    inspector.visible, inspector.collapsed = True, False
    session.drawer.open = True
    assert inspector.collapsed
    session.drawer.open = False
    assert not inspector.collapsed


async def test_an_inspector_shown_while_the_drawer_is_open_is_folded(session):
    inspector = session.app._editor._inspector
    inspector.visible, inspector.collapsed = False, False
    session.drawer.open = True
    assert not inspector.collapsed
    inspector.visible = True
    assert inspector.collapsed
    session.drawer.open = False
    assert not inspector.collapsed


async def test_an_inspector_the_user_reopened_stays_open(session):
    inspector = session.app._editor._inspector
    inspector.visible, inspector.collapsed = True, False
    session.drawer.open = True
    inspector.collapsed = False
    session.drawer.open = True
    session.drawer.open = False
    assert not inspector.collapsed
    inspector.collapsed = True
    session.drawer.open = True
    session.drawer.open = False
    assert inspector.collapsed


async def test_an_approval_in_full_screen_shows_a_notice_that_leads_to_the_drawer(session):
    editor = session.app._editor
    editor.fullscreen = True
    assert editor.fullscreen
    request(session.runner.state)
    chrome = session.chrome
    row = _approval(session)
    assert row["title"] == "Ask is waiting for your approval"
    assert row["text"] == "Save the open dashboard" and row["group"] == "needs_you"
    # Only what is inside the editor can be clicked in full screen, so it floats the notices.
    assert chrome.detached.visible and not session.drawer._detached_notices.visible
    # So it does while the drawer is open but out of sight.
    session.drawer.open = True
    assert chrome.detached.visible and chrome.detached.items == session.drawer.notices.items
    chrome.review()
    assert not editor.fullscreen and _approval(session) is None and not chrome.detached.visible
    assert session.drawer.open and session.drawer.tab == "chat"


async def test_no_notice_outside_full_screen(session):
    request(session.runner.state)
    assert _approval(session) is None


async def test_the_palette_offers_to_ask_the_assistant(session, monkeypatch):
    palette = session.app._command_palette
    assert palette.palette.query_label == "Ask"
    asked = []
    monkeypatch.setattr(session.chrome, "ask", asked.append)
    palette.ask = session.chrome.ask
    palette.run("ask:why is the map empty?")
    assert asked == ["why is the map empty?"]
    palette.ask = None
    assert palette.palette.query_label is None
    palette.run("ask:ignored")
    assert asked == ["why is the map empty?"]


async def test_palette_starts_one_chat_and_follows_up_in_it(monkeypatch):
    store = MemoryAssetStore()
    app = _app(
        store, monkeypatch, agent=create_agent("test"), explore_agent=create_explore_agent("test")
    )
    app._command_palette.run("ask:How many plants?")
    (chat,) = store.list_assets("alice", kind=CHAT_KIND)
    assert chat.title == "How many plants?"
    sent = asyncio.Queue()
    monkeypatch.setattr(AnswerChat, "submit", sent.put)
    app._load_dashboard_sync(chat.asset_id)
    assert await asyncio.wait_for(sent.get(), timeout=5) == "How many plants?"
    app._command_palette.run("ask:And last year?")
    assert len(store.list_assets("alice", kind=CHAT_KIND)) == 1
    assert await asyncio.wait_for(sent.get(), timeout=5) == "And last year?"


@pytest.mark.parametrize(
    "explore,reason", [(False, "Ask needs a model for Explore."), (True, "Chats are turned off.")]
)
async def test_palette_explains_why_it_cannot_start_a_chat(monkeypatch, explore, reason):
    app = _app(MemoryAssetStore(), monkeypatch, agent=create_agent("test"), explore_agent=explore)
    if explore:
        app._asset_kinds = {DASHBOARD_KIND}
    notices = []
    monkeypatch.setattr(app, "_notify", lambda level, message: notices.append(message))
    app._command_palette.run("ask:How many plants?")
    assert notices == [reason]
    assert not app.store.list_assets("alice", kind=CHAT_KIND)


async def test_drawer_uses_the_current_approval_and_answer_checks(session):
    source = session.runner.state
    source._decision_check = lambda *args: "Cannot approve"
    source._answer_check = lambda *args: "Cannot answer"
    assert session.drawer.state._decision_check(None, None, {}, True) == "Cannot approve"
    assert session.drawer.state._answer_check(None, None) == "Cannot answer"


async def test_asking_opens_the_drawer_and_sends_the_question(session):
    sent = []

    async def submit(text):
        sent.append(text)

    session.drawer.chat.submit = submit
    session.chrome.ask("  Why is the map empty?  ")
    assert session.drawer.open and session.drawer.tab == "chat"
    for _ in range(5):
        await asyncio.sleep(0)
    assert sent == ["Why is the map empty?"]


async def test_the_notice_shows_a_tools_description_as_text(session):
    session.app._editor.fullscreen = True
    request(session.runner.state, description='<img src=x onerror="alert(1)"> Fetch. More.')
    # The stack renders its text as text, so it is passed on as it is.
    assert _approval(session)["text"] == '<img src=x onerror="alert(1)"> Fetch'


async def test_an_approval_pending_when_entering_full_screen_shows_the_notice(session):
    request(session.runner.state)
    assert _approval(session) is None
    session.app._editor.fullscreen = True
    assert _approval(session) is not None
    session.app._editor.fullscreen = False
    assert _approval(session) is None


async def test_a_question_asked_while_the_assistant_is_busy_is_sent_after(session, monkeypatch):
    sent = []

    async def submit(text):
        sent.append(text)

    session.drawer.chat.submit = submit
    scheduled = _scheduled(monkeypatch)
    state = session.runner.state
    state.running = True
    session.chrome.ask("And the table?")
    assert not scheduled and session.drawer.open
    state.running = False
    await scheduled.run()
    assert sent == ["And the table?"]


def _drawer_row(session, nid):
    return next((i for i in session.drawer.notices.items if i["id"] == nid), None)


async def test_a_question_waiting_for_the_busy_assistant_is_next_and_can_be_dropped(
    session, monkeypatch
):
    from panel_flowdash.agent.chrome import QUEUED_NOTICE

    sent = []

    async def submit(text):
        sent.append(text)

    session.drawer.chat.submit = submit
    scheduled = _scheduled(monkeypatch)
    editor = session.app._editor
    editor.running_pending = ["turn"]
    state = session.runner.state
    state.running = True
    session.chrome.ask("And the table?", "turn")
    session.chrome.ask("And the chart?")
    row = _drawer_row(session, QUEUED_NOTICE)
    assert row["title"] == "Next: And the table?" and row["text"] == "1 more after it"
    assert row["group"] == "needs_you" and row["dismissible"]
    session.drawer.notices._handle_msg({"type": "dismiss", "id": QUEUED_NOTICE, "rev": row["rev"]})
    assert editor.running_pending == []
    assert _drawer_row(session, QUEUED_NOTICE)["title"] == "Next: And the chart?"
    state.running = False
    await scheduled.run()
    assert sent == ["And the chart?"]
    assert _drawer_row(session, QUEUED_NOTICE) is None


def _failing_session(monkeypatch, gate=None):
    """A session on a dashboard *A*, whose drawer's model fails while ``failing[0]`` is true.

    With *gate*, a pair of events, the model sets the first once asked and fails once the second is set.
    """
    from pydantic_ai.models.function import FunctionModel

    failing = [True]

    async def fail(messages, info):
        if gate is not None:
            gate[0].set()
            await gate[1].wait()
        if failing[0]:
            raise RuntimeError("The model failed")
        yield "Added."

    store = MemoryAssetStore()
    model = store.create_asset("alice", "A")
    agent = Agent(
        FunctionModel(stream_function=fail), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()]
    )
    app = _app(store, monkeypatch, agent=agent)
    app._load_dashboard_sync(model.asset_id)
    return app._agent_session, store, failing


def _asked(session):
    """The questions the drawer shows, in order."""
    state = session.drawer.state
    return [m.content for m in state.messages.values() if m.role == "user" and m.content]


async def test_a_failed_drawer_answer_shows_in_the_stack_until_the_next_question(monkeypatch):
    from panel_flowdash.agent.session import FAILED_NOTICE

    session, _, failing = _failing_session(monkeypatch)
    chat = session.drawer.chat
    await chat.submit("How many turbines?")
    row = _drawer_row(session, FAILED_NOTICE)
    assert row["severity"] == "error" and row["title"] == "The answer stopped with an error"
    assert row["group"] == "needs_you"
    assert [a["label"] for a in row["actions"]] == ["Retry", "Show details"]

    scheduled = _scheduled(monkeypatch)
    late = session.drawer.notices._entries[FAILED_NOTICE].on_action
    session.drawer.notices._handle_msg(
        {"type": "action", "id": FAILED_NOTICE, "action": 0, "rev": row["rev"]}
    )
    await scheduled.run()
    assert _asked(session) == ["How many turbines?", "How many turbines?"]
    # The retry failed as well and shows in its place; a late click on the first one is dropped.
    assert _drawer_row(session, FAILED_NOTICE) is not None
    late({"type": "action", "id": FAILED_NOTICE, "action": 0, "item": None})
    assert not scheduled

    failing[0] = False
    await chat.submit("Then add a note")
    assert _drawer_row(session, FAILED_NOTICE) is None


@pytest.mark.parametrize("order", ["click, then switch", "switch, then click"])
async def test_a_failed_drawer_answer_is_not_retried_in_another_workspace(monkeypatch, order):
    from panel_flowdash.agent.session import FAILED_NOTICE

    session, store, _ = _failing_session(monkeypatch)
    app = session.app
    await session.drawer.chat.submit("Question from A")
    row = _drawer_row(session, FAILED_NOTICE)
    on_action = session.drawer.notices._entries[FAILED_NOTICE].on_action
    scheduled = _scheduled(monkeypatch)
    if order == "click, then switch":
        session.drawer.notices._handle_msg(
            {"type": "action", "id": FAILED_NOTICE, "action": 0, "rev": row["rev"]}
        )
        assert len(scheduled) == 1
    app._load_dashboard_sync(store.create_asset("alice", "B").asset_id)
    assert _drawer_row(session, FAILED_NOTICE) is None
    if order == "switch, then click":
        on_action({"type": "action", "id": FAILED_NOTICE, "action": 0, "item": None})
    await scheduled.run()
    assert _asked(session) == [] and not session.drawer.state.runs


async def test_a_click_on_a_left_workspaces_failed_answer_is_not_taken_for_the_same_row_now(
    monkeypatch,
):
    from panel_flowdash.agent.session import FAILED_NOTICE

    session, store, _ = _failing_session(monkeypatch)
    await session.drawer.chat.submit("How many turbines?")
    row_a = _drawer_row(session, FAILED_NOTICE)
    session.app._load_dashboard_sync(store.create_asset("alice", "B").asset_id)
    await session.drawer.chat.submit("How many turbines?")
    row_b = _drawer_row(session, FAILED_NOTICE)
    assert {k: v for k, v in row_b.items() if k not in ("rev", "key")} == {
        k: v for k, v in row_a.items() if k not in ("rev", "key")
    }

    scheduled = _scheduled(monkeypatch)
    session.drawer.notices._handle_msg(
        {"type": "action", "id": FAILED_NOTICE, "action": 0, "rev": row_a["rev"]}
    )
    assert not scheduled
    session.drawer.notices._handle_msg(
        {"type": "action", "id": FAILED_NOTICE, "action": 0, "rev": row_b["rev"]}
    )
    await scheduled.run()
    assert _asked(session) == ["How many turbines?"] * 2


async def test_a_drawer_answer_failing_after_leaving_its_workspace_stays_with_it(monkeypatch):
    from panel_flowdash.agent.session import FAILED_NOTICE

    asked, release = asyncio.Event(), asyncio.Event()
    session, store, _ = _failing_session(monkeypatch, gate=(asked, release))
    app = session.app
    a = app._current_dashboard.asset_id
    answer = asyncio.ensure_future(session.drawer.chat.submit("Question from A"))
    await asked.wait()
    app._load_dashboard_sync(store.create_asset("alice", "B").asset_id)
    release.set()
    await answer
    (run,) = session.runner.state.runs.values()
    assert run.status == "error"
    assert _drawer_row(session, FAILED_NOTICE) is None
    app._load_dashboard_sync(a)
    assert _drawer_row(session, FAILED_NOTICE) is not None


async def test_a_new_conversation_takes_the_failed_answer_out_of_the_stack(monkeypatch):
    from panel_flowdash.agent.session import FAILED_NOTICE

    session, _, _ = _failing_session(monkeypatch)
    await session.drawer.chat.submit("How many turbines?")
    on_action = session.drawer.notices._entries[FAILED_NOTICE].on_action
    scheduled = _scheduled(monkeypatch)
    session.drawer.state.reset()
    assert _drawer_row(session, FAILED_NOTICE) is None
    on_action({"type": "action", "id": FAILED_NOTICE, "action": 0, "item": None})
    assert not scheduled


async def test_steps_are_labelled_and_a_narrow_window_overlays_the_drawer(session):
    from panel_flowdash.agent.chrome import OVERLAY_BELOW, TOOL_LABELS

    assert session.drawer.overlay_below == OVERLAY_BELOW
    labels = session.drawer.chat.tool_labels
    assert labels is TOOL_LABELS
    assert labels["set_config"]({"name": "kpi", "config": {"label": "x"}}) == "Change kpi: label"
    assert (
        labels["connect"]({"source": "filter.filtered", "target": "map.turbines"})
        == "Connect filter to map"
    )
    assert labels["add_node"]({"component": "Views/kpi"}) == "Add kpi"


def test_tool_labels_tolerate_incomplete_arguments():
    from panel_flowdash.agent.chrome import TOOL_LABELS

    for name, label in TOOL_LABELS.items():
        if callable(label):
            keys = ["name", "title", "kind", "command", "component", "nodes", "config", "inputs"]
            for args in ({}, dict.fromkeys(keys), {"config": "{}", "inputs": 3, "nodes": 123}):
                text = label(args)
                assert text and text == text.strip() and "None" not in text, (name, args, text)
    assert TOOL_LABELS["group_nodes"]({"nodes": "foo"}) == "Group nodes"
    assert TOOL_LABELS["group_nodes"]({"nodes": ["a", None, "b"]}) == "Group a, b"
    assert TOOL_LABELS["set_config"]({"name": "x", "config": "{}"}) == "Change x: its config"
    assert TOOL_LABELS["set_title"]({}) == "Title the dashboard"
    assert TOOL_LABELS["set_config"]({"name": "top5"}) == "Change top5: its config"


async def test_every_tool_and_palette_action_has_a_label(session):
    from panel_flowdash.agent.chrome import TOOL_LABELS

    names = set(dashboard_toolset().tools) | {action.name for action in session.actions}
    assert names <= set(TOOL_LABELS)


async def test_narrowing_the_window_leaves_one_of_the_drawer_and_the_sidecar_open(session):
    editor = session.app._editor
    inspector, drawer = editor._inspector, session.drawer
    inspector.visible = True
    editor._split_view.storage.window_width = 1920
    drawer.open = True
    assert not inspector.collapsed
    # Opened last, beside the drawer, while both fit.
    inspector.collapse_button.clicks += 1
    inspector.expand_button.clicks += 1
    assert drawer.open and not inspector.collapsed
    editor._split_view.storage.window_width = 1280
    assert drawer.open and inspector.collapsed
    # Opening the sidecar again takes the slot from the drawer.
    inspector.expand_button.clicks += 1
    assert not drawer.open and not inspector.collapsed


async def test_below_1600_px_opening_one_folds_the_other(session):
    editor = session.app._editor
    inspector, drawer = editor._inspector, session.drawer
    inspector.visible = True
    editor._split_view.storage.window_width = 1280
    drawer.open = True
    assert inspector.collapsed
    inspector.expand_button.clicks += 1
    assert not drawer.open and not inspector.collapsed
    drawer.open = True
    assert inspector.collapsed
    drawer.open = False
    assert not inspector.collapsed


async def test_the_drawer_closed_in_view_mode_leaves_ask_off_after_editing(session):
    editor, drawer = session.app._editor, session.drawer
    editor.param.update(editable=False, ask=True)
    drawer.open = True
    assert not editor.ask
    drawer.open = False
    assert not editor.ask
    editor.editable = True
    editor.editable = False
    assert not editor.ask and not drawer.open


async def test_view_mode_gets_ask_back_after_the_assistant_edits_from_the_drawer(session):
    editor, drawer = session.app._editor, session.drawer
    editor.param.update(editable=False, ask=True)
    drawer.open = True
    # The assistant's first edit starts edit mode with the drawer as Ask.
    editor.editable = True
    assert editor.ask and drawer.open
    editor.editable = False
    assert editor.ask and not drawer.open


def _drawer_asked(session):
    """Every question sent to the drawer's runner, in any workspace, in order."""
    state = session.runner.state
    return [m.content for m in state.messages.values() if m.role == "user" and m.content]


async def test_a_follow_up_typed_during_a_drawer_answer_is_sent_once_after_it(monkeypatch):
    gate = (asyncio.Event(), asyncio.Event())
    session, _, failing = _failing_session(monkeypatch, gate)
    failing[0] = False
    chat = session.drawer.chat
    first = asyncio.create_task(chat.submit("How many turbines?"))
    await asyncio.wait_for(gate[0].wait(), 10)
    assert chat.state.running
    await chat.submit("And by year?")
    assert chat.queued == ["And by year?"]
    assert [i["title"] for i in session.drawer.notices.items] == ["Next: And by year?"]
    gate[1].set()
    await first
    await async_wait_until(lambda: _drawer_asked(session)[-1:] == ["And by year?"])
    await async_wait_until(lambda: not chat.state.running)
    assert _drawer_asked(session) == ["How many turbines?", "And by year?"]
    assert chat.queued == []


async def test_a_follow_up_queued_in_the_drawer_is_not_sent_in_another_workspace(monkeypatch):
    gate = (asyncio.Event(), asyncio.Event())
    session, store, failing = _failing_session(monkeypatch, gate)
    failing[0] = False
    chat = session.drawer.chat
    first = asyncio.create_task(chat.submit("How many turbines?"))
    await asyncio.wait_for(gate[0].wait(), 10)
    await chat.submit("And by year?")
    scheduled = _scheduled(monkeypatch)
    session.app._load_dashboard_sync(store.create_asset("alice", "B").asset_id)
    assert chat.queued == [] and not session.drawer.notices.items
    gate[1].set()
    await first
    await scheduled.run()
    assert _drawer_asked(session) == ["How many turbines?"]


@pytest.mark.parametrize("change", ["new_conversation", "leave_and_return"])
async def test_a_drawer_question_waiting_for_the_runner_is_dropped_when_the_conversation_changes(
    monkeypatch, change
):
    gate = (asyncio.Event(), asyncio.Event())
    session, store, failing = _failing_session(monkeypatch, gate)
    failing[0] = False
    app, chat, lock = session.app, session.drawer.chat, session.runner._run_lock
    first = asyncio.create_task(chat.submit("How many turbines?"))
    await asyncio.wait_for(gate[0].wait(), 10)
    a = app._current_dashboard.asset_id
    b = store.create_asset("alice", "B").asset_id
    app._load_dashboard_sync(b)
    # B's question waits for A's answer to release the runner.
    second = asyncio.create_task(chat.submit("And in B?"))
    await async_wait_until(lambda: bool(lock._waiters))
    if change == "new_conversation":
        session.drawer.new_conversation()
    else:
        app._load_dashboard_sync(a)
        app._load_dashboard_sync(b)
    gate[1].set()
    await first
    await second
    assert _drawer_asked(session) == ["How many turbines?"]


def _waiting_approval(source, run_id="r1"):
    source.apply_many(
        [
            ev.RunStarted(run_id=run_id),
            ev.ToolCallStart(tool_call_id="c1", tool_name="save_dashboard", run_id=run_id),
            ev.ToolCallEnd(tool_call_id="c1", run_id=run_id),
            ev.ApprovalRequested(
                tool_call_id="c1", tool_name="save_dashboard", args={}, run_id=run_id
            ),
        ]
    )


async def test_a_denial_in_the_session_holds_the_drawers_follow_ups():
    from panel_agents import AgentChat, RunState

    from panel_flowdash.agent.workspace import WorkspaceState

    source = RunState(flush_interval=0)
    state = WorkspaceState(source)
    state.select("A")
    chat = AgentChat(state, callback=lambda text: None, queue_while_running=True)
    _waiting_approval(source)
    await chat.submit("And by year?")
    assert chat.queued == ["And by year?"] and not chat.paused
    source.resolve_approval("c1", False, user="alice")
    assert chat.paused and chat.queued == ["And by year?"]


@pytest.mark.parametrize("change", ["new conversation", "other workspace"])
async def test_the_drawers_queued_follow_ups_belong_to_its_conversation(change):
    from panel_agents import AgentChat, RunState

    from panel_flowdash.agent.workspace import WorkspaceState

    source = RunState(flush_interval=0)
    state = WorkspaceState(source)
    state.select("A")
    chat = AgentChat(state, callback=lambda text: None, queue_while_running=True)
    _waiting_approval(source)
    await chat.submit("And by year?")
    source.resolve_approval("c1", False, user="alice")
    source.apply(ev.RunFinished(run_id="r1"))
    assert chat.paused and chat.queued == ["And by year?"]
    state.select("A")
    assert chat.queued == ["And by year?"]
    if change == "new conversation":
        state.reset()
    else:
        state.select("B")
    assert chat.queued == [] and not chat.paused


async def test_the_drawer_docks_approvals_with_the_move_proposal_card(session):
    from panel_agents import ApprovalCard

    from panel_flowdash.ui.move_dialog import MoveProposalCard

    dock = session.drawer.chat.pending_dock
    assert dock.kinds == ["approval", "question"]
    state = session.runner.state
    state.apply_many(
        [
            ev.RunStarted(run_id="r"),
            ev.ApprovalRequested(
                tool_call_id="m1", tool_name="move_nodes", args={"nodes": []}, run_id="r"
            ),
        ]
    )
    assert isinstance(dock.card, MoveProposalCard) and dock.card.preview is not None
    assert dock.deny()
    assert state.approvals["m1"].status == "denied"
    request(state, "t2")
    assert type(dock.card) is ApprovalCard
    assert dock.approve()
    assert state.approvals["t2"].status == "approved"
    assert state.approvals["t2"].user == session.app._editor.user


async def test_the_drawers_dock_follows_the_editors_user(session):
    editor = session.app._editor
    dock = session.drawer.chat.pending_dock
    assert dock.user == editor.user
    editor.user = "bob"
    assert dock.user == "bob"
