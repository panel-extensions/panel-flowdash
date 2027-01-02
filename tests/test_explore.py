import asyncio

import panel as pn
import pytest
from panel.io.state import set_curdoc
from panel_agents import RunState, events as ev
from panel_agents.components.approval import ApprovalCard

from panel_flowdash import register
from panel_flowdash.asset_store import CHAT_KIND, AssetItem, MemoryAssetStore
from panel_flowdash.editor import FlowDash
from panel_flowdash.explore import EARLIER_AGENT, EARLIER_KIND, ExploreFeed
from panel_flowdash.turns import agent_edits
from panel_flowdash.ui.tokens import SURFACE_CARD
from tests._helpers.agent import _scheduled
from tests._helpers.components import _session_doc
from tests._helpers.editors import COMPONENTS, _editor


@register(page=False, component=True, title="Note", tags=["view"])
def note(config):
    return pn.pane.Markdown("A note", name="note-view")


@pytest.fixture
def editor():
    editor = FlowDash(
        components={**COMPONENTS, "T/note": note},
        include_builtin_components=False,
        notifications=False,
        store=MemoryAssetStore(),
        user="alice",
    )
    editor.new_dashboard("Mine")
    editor.add_component("T/number", instance_id="mine")
    with agent_edits(run="run-1", question="Double it"):
        editor.add_component("T/doubler", instance_id="double")
    yield editor
    editor.dispose()


class _Runner:
    """Stands in for an AgentRunner: its state, whose requests the feed decides, and the questions sent to it."""

    def __init__(self):
        self.state = RunState(flush_interval=0)
        self.asked = []

    def run(self, prompt):
        self.asked.append(prompt)


def _feed(editor, runner=None) -> ExploreFeed:
    feed = editor.explore_feed
    if runner is not None:
        feed.attach(runner)
    feed.shown = True
    return feed


@pytest.mark.parametrize("callback", ["on_open", "on_close"])
def test_inspector_callbacks_require_an_inspector(editor, callback):
    with pytest.raises(ValueError, match="inspector=True"):
        editor.explore_feed.configure_chat(**{callback: lambda *args: None})


def test_empty_chat_configuration_does_not_register_session_callbacks(editor):
    feed = editor.explore_feed
    doc, _ = _session_doc()
    with set_curdoc(doc):
        feed.configure_chat()
        feed.configure_chat()
    assert not doc.session_destroyed_callbacks
    assert not feed.chat_configured


def test_composer_action_is_hidden_in_a_read_only_chat(editor):
    chat = editor.store.create_asset("alice", "Notes", kind=CHAT_KIND)
    editor.load(chat.asset_id)
    feed = _feed(editor, _Runner())
    assert not feed.chat.readonly
    editor.read_only = True
    feed.configure_chat(composer_action=pn.ui.Button(label="Attach"))
    assert feed.chat.readonly
    assert not feed.chat.footer_lead


@pytest.mark.parametrize("leave", ["hide", "dashboard"])
def test_inspector_only_opens_and_stays_open_in_a_visible_chat(editor, leave):
    chat = editor.store.create_asset("alice", "Notes", kind=CHAT_KIND)
    editor.load(chat.asset_id)
    feed = _feed(editor, _Runner())
    opened, closed = [], []
    feed.configure_chat(
        inspector=True, on_open=opened.append, on_close=lambda: closed.append(True)
    )
    view = pn.ui.Markdown("Excerpt")
    feed.open_inspector(view)
    if leave == "hide":
        feed.shown = False
    else:
        editor.new_dashboard("Other")
    feed.open_inspector(view)
    assert opened == [view]
    assert closed == [True]
    assert not feed.inspector.opened
    assert not feed.inspector.body.objects


def test_inspector_stays_with_its_chat_and_releases_content_on_change(editor):
    first = editor.store.create_asset("alice", "First", kind=CHAT_KIND)
    second = editor.store.create_asset("alice", "Second", kind=CHAT_KIND)
    editor.load(first.asset_id)
    feed = _feed(editor, _Runner())
    opened, closed = [], []
    feed.configure_chat(
        inspector=True, on_open=opened.append, on_close=lambda: closed.append(True)
    )
    view = pn.ui.TextInput(value="Private")
    feed.open_inspector(view, title="Selection")
    assert opened == [view]
    assert feed.outline.folded
    editor.load(first.asset_id)
    assert not closed
    editor.load(second.asset_id)
    assert closed == [True]
    assert not feed.outline.folded
    assert not feed.inspector.body.objects
    assert not feed.inspector.title
    feed.close_inspector()
    assert closed == [True]


def test_end_of_session_discards_the_host_controls_and_open_view(editor):
    chat = editor.store.create_asset("alice", "Notes", kind=CHAT_KIND)
    editor.load(chat.asset_id)
    feed = _feed(editor, _Runner())
    doc, context = _session_doc()
    closed = []
    with set_curdoc(doc):
        feed.configure_chat(
            inspector=True,
            composer_action=pn.ui.Button(label="Attach"),
            on_close=lambda: closed.append(True),
        )
    feed.open_inspector(pn.ui.Markdown("First"))
    feed.open_inspector(pn.ui.Markdown("Second"))
    slot = feed.inspector.body
    assert len(slot) == 1 and slot[0].object == "Second"
    for callback in doc.session_destroyed_callbacks:
        callback(context)
    assert not slot.objects
    assert closed == [True]
    assert feed.inspector is None
    assert not feed.chat_configured
    assert feed.chat.footer_lead == [feed.scope_chip]


def test_action_alone_keeps_the_chat_row_and_only_appears_in_chat(editor):
    feed = _feed(editor, _Runner())
    action = pn.ui.Button(label="Attach")
    feed.configure_chat(composer_action=action)
    assert feed.chat_configured
    with pytest.raises(RuntimeError, match="already configured"):
        feed.configure_chat(inspector=True)
    assert not feed.chat.footer_lead
    chat = editor.store.create_asset("alice", "Notes", kind=CHAT_KIND)
    editor.load(chat.asset_id)
    feed.open_inspector(pn.ui.Markdown("Ignored"))
    assert feed.inspector is None
    assert feed._chat_row in feed.__panel__().objects
    scope, attachment = feed.chat.footer_lead
    assert scope is feed.scope_chip and attachment.control is action


def _messages(feed, run_id):
    return [
        (m.role, m.content)
        for m in feed.state.items
        if getattr(m, "run_id", None) == run_id and hasattr(m, "role")
    ]


def _cells(feed):
    return {a.artifact_id: a for a in feed.state.artifacts}


def _turn(editor, instance_id):
    return editor.node_origin(instance_id)


def test_each_turn_is_a_run_with_its_question_summary_and_cards(editor):
    feed = _feed(editor)
    mine, double = _turn(editor, "mine"), _turn(editor, "double")
    assert list(feed.state.runs) == [f"turn-{mine}", f"turn-{double}"]
    assert feed.state.runs[f"turn-{mine}"].agent_name == "Edited by hand"
    assert _messages(feed, f"turn-{mine}") == [("assistant", "- Added mine")]
    assert _messages(feed, f"turn-{double}") == [
        ("user", "Double it"),
        ("assistant", "- Added double"),
    ]
    cells = _cells(feed)
    assert cells["node:mine"].value == {"node": "mine"}
    assert cells["node:mine"].versions[0].run_id == f"turn-{mine}"
    assert cells["node:double"].versions[0].run_id == f"turn-{double}"
    assert feed.state.running is False


def test_nodes_without_a_recorded_turn_are_listed_in_a_leading_cell():
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Old")
    model.items = [AssetItem("old", "T/number"), AssetItem("older", "T/number")]
    store.save_asset(model)
    editor = _editor(store)
    editor.load_model(store.find_by_id_or_title(model.asset_id))
    feed = _feed(editor)
    (run_id,) = feed.state.runs
    (earlier,) = feed.state.artifacts
    assert earlier.kind == EARLIER_KIND and earlier.value == {"nodes": ["old", "older"]}
    assert "came with 2 outputs" in _messages(feed, run_id)[0][1]
    body = feed._render(earlier)
    toggle, output = body.objects[0].objects
    assert not output.visible and output.objects == []
    toggle.clicks += 1
    assert output.visible and output.objects
    editor.dispose()


def test_a_recorded_run_replaces_its_projection_and_streams(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    source = runner.state
    source.add_user_message("Scale it", run_id="run-2")
    source.apply_many(
        [
            ev.RunStarted(run_id="run-2", agent_name="Assistant"),
            ev.ToolCallStart(tool_call_id="c1", tool_name="add_node", run_id="run-2"),
            ev.ToolCallEnd(tool_call_id="c1", run_id="run-2"),
        ]
    )
    assert "run-2" in feed.state.runs and feed.state.running
    assert "c1" in feed.state.tool_calls
    with agent_edits(run="run-2", question="Scale it"):
        editor.add_component("T/scaled", instance_id="scaled")
    source.publish_artifact(
        "dashboard:x", "yaml", kind="flowdash-dashboard", run_id="run-2", applied=True
    )
    source.apply_many(
        [
            ev.ToolCallResult(tool_call_id="c1", content="ok", run_id="run-2"),
            ev.RunFinished(run_id="run-2"),
        ]
    )
    assert "dashboard:x" not in feed.state.artifacts
    assert _cells(feed)["node:scaled"].versions[0].run_id == "run-2"
    assert f"turn-{_turn(editor, 'scaled')}" not in feed.state.runs
    assert list(feed.state.runs)[-1] == "run-2"
    assert feed.state.runs["run-2"].status == "finished"


def test_questions_show_as_bubbles_without_avatars(editor):
    chat = _feed(editor, _Runner()).chat
    assert chat.user_placement == "right"
    assert chat.message_params == {"show_avatar": False, "show_user": False}
    assert chat.avatars == {EARLIER_AGENT: "📊"}


def test_a_refused_step_keeps_its_retry_note_when_the_feed_is_rebuilt(editor):
    from panel_flowdash.agent.steps import RETRIED

    runner = _Runner()
    feed = _feed(editor, runner)
    runner.state.apply_many(
        [
            ev.RunStarted(run_id="run-2", agent_name="Assistant"),
            ev.ToolCallStart(tool_call_id="c1", tool_name="remove_node", run_id="run-2"),
            ev.ToolCallArgs(tool_call_id="c1", delta='{"name": "double"}', run_id="run-2"),
            ev.ToolCallEnd(tool_call_id="c1", run_id="run-2"),
            ev.ToolCallResult(tool_call_id="c1", content="Refused: not yet.", run_id="run-2"),
            ev.ToolCallStart(tool_call_id="c2", tool_name="remove_node", run_id="run-2"),
            ev.ToolCallArgs(tool_call_id="c2", delta='{"name": "double"}', run_id="run-2"),
            ev.ToolCallEnd(tool_call_id="c2", run_id="run-2"),
            ev.ToolCallResult(tool_call_id="c2", content="Removed double.", run_id="run-2"),
            ev.RunFinished(run_id="run-2"),
        ]
    )
    assert feed.state.tool_calls["c1"].error == f"Refused: not yet.\n{RETRIED}"
    old = feed.state.tool_calls["c1"]
    feed._rebuild(*feed.project())
    assert feed.state.tool_calls["c1"] is not old
    assert feed.state.tool_calls["c1"].error == f"Refused: not yet.\n{RETRIED}"
    assert feed.state.tool_calls["c2"].status == "success"


def test_runs_recorded_while_hidden_show_once_the_feed_is(editor):
    runner = _Runner()
    feed = editor.explore_feed
    feed.attach(runner)
    runner.state.add_user_message("Hello", run_id="run-9")
    runner.state.apply_many([ev.RunStarted(run_id="run-9"), ev.RunFinished(run_id="run-9")])
    assert "run-9" not in feed.state.runs
    feed.shown = True
    assert "run-9" in feed.state.runs


def test_runs_of_another_dashboard_are_left_out(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    runner.state.apply_many([ev.RunStarted(run_id="run-3"), ev.RunFinished(run_id="run-3")])
    assert "run-3" in feed.state.runs
    editor.new_dashboard("Other")
    assert "run-3" not in feed.state.runs


def test_read_only_viewers_do_not_see_questions_or_summaries(editor):
    editor.read_only = True
    feed = _feed(editor)
    double = _turn(editor, "double")
    assert _messages(feed, f"turn-{double}") == [("assistant", "Changed the dashboard.")]
    assert feed._placement(_cells(feed)["node:double"]) is None


def test_a_removed_node_rebuilds_the_feed_without_its_card(editor):
    feed = _feed(editor)
    assert "node:double" in _cells(feed)
    editor.remove_component("double")
    feed.sync()
    assert "node:double" not in _cells(feed)
    assert "node:mine" in _cells(feed)


def test_a_data_cards_value_is_live(editor):
    from panel_flowdash.ui import tile_layout

    tile_layout.update_tile(editor, "mine", visible=False)
    feed = _feed(editor)
    assert _cells(feed)["node:mine"].kind == "output"
    body = feed._render(_cells(feed)["node:mine"])
    note, value = body.objects
    assert not note.visible
    assert "21" in str(value.objects[0].object)
    feed.editor._dataflow_graph.get_state("mine").value = 5
    assert "5" in str(value.objects[0].object) and "21" not in str(value.objects[0].object)


def test_a_number_on_the_dashboard_shows_its_tile_and_a_hidden_one_its_value(editor):
    from panel_flowdash.ui import tile_layout

    feed = _feed(editor)
    cell = _cells(feed)["node:mine"]
    assert cell.kind == "output"
    view = feed._render(cell).objects[1]
    assert view.objects[0] is editor._tile_objects[0]
    tile_layout.update_tile(editor, "mine", visible=False)
    feed.sync()
    assert _cells(feed)["node:mine"] is cell
    assert "21" in str(feed._render(cell).objects[1].objects[0].object)


def test_a_view_card_shows_the_tiles_view(editor):
    with agent_edits(run="run-4", question="Note it"):
        editor.add_component("T/note", instance_id="memo")
    feed = _feed(editor)
    index = [i["instance_id"] for i in editor._tile_items].index("memo")
    body = feed._render(_cells(feed)["node:memo"])
    assert _cells(feed)["node:memo"].kind == "view"
    assert body.objects[1].objects[0] is editor._tile_objects[index]


def test_a_later_change_marks_the_card(editor):
    feed = _feed(editor)
    body = feed._render(_cells(feed)["node:mine"])
    note = body.objects[0]
    assert not note.visible
    editor.end_turn()
    with agent_edits(run="run-5", question="Connect"):
        editor.connect("mine", "value", "double", "value")
    feed.sync()
    assert note.visible and note.object == "Changed later by 1 request."


def test_add_to_dashboard_shows_a_hidden_tile(editor):
    feed = _feed(editor)
    cell = _cells(feed)["node:mine"]
    from panel_flowdash.ui import tile_layout

    tile_layout.update_tile(editor, "mine", visible=False)
    editor._rebuild_tile_grid()
    assert feed._placed(cell) is None
    assert feed._placement(cell) == {"name": "mine"}
    asyncio.run(feed.actions.invoke("add_to_dashboard", {"name": "mine"}))
    assert feed._placed(cell) == "On dashboard"


def test_approvals_are_decided_on_the_agent_sessions_request(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    runner.state.apply_many(
        [
            ev.RunStarted(run_id="run-6"),
            ev.ToolCallStart(tool_call_id="c6", tool_name="save_dashboard", run_id="run-6"),
            ev.ToolCallEnd(tool_call_id="c6", run_id="run-6"),
            ev.ApprovalRequested(
                tool_call_id="c6", tool_name="save_dashboard", args={}, run_id="run-6"
            ),
        ]
    )
    request = feed.state.approvals["c6"]
    card = feed._approval(request, feed.state)
    assert isinstance(card, ApprovalCard)
    # The card shows the feed's request, as the chat's dock requires, and decides it on the runner.
    assert card.request is request and card.state is feed.state
    card.approve()
    assert runner.state.approvals["c6"].status == "approved"
    assert feed.state.approvals["c6"].status == "approved"


def _waiting(
    runner, kind: str, run_id: str = "run-7", question: str = "Which year?", request_id=None
):
    """Start *run_id* on *runner*, waiting on the call c7 for an approval or an answer."""
    tool = "save_dashboard" if kind == "approval" else "ask_user"
    if kind == "approval":
        asked = ev.ApprovalRequested(tool_call_id="c7", tool_name=tool, args={}, run_id=run_id)
    else:
        asked = ev.QuestionAsked(
            tool_call_id="c7",
            tool_name=tool,
            request_id=request_id,
            questions=[{"header": "Year", "question": question, "options": []}],
            run_id=run_id,
        )
    runner.state.apply_many(
        [
            ev.RunStarted(run_id=run_id),
            ev.ToolCallStart(tool_call_id="c7", tool_name=tool, run_id=run_id),
            ev.ToolCallEnd(tool_call_id="c7", run_id=run_id),
            asked,
        ]
    )


@pytest.mark.parametrize("approved", [True, False])
def test_an_approval_decided_in_the_feed_reaches_the_run(editor, approved):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    feed.state.resolve_approval("c7", approved, reason="why", user="alice")
    request = runner.state.approvals["c7"]
    assert request.status == ("approved" if approved else "denied")
    assert (request.reason, request.user) == ("why", "alice")
    assert feed.state.approvals["c7"].status == request.status


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_question_answered_in_the_feed_reaches_the_run(editor, cancelled):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "question")
    if cancelled:
        feed.state.cancel_question("c7", reason="not now", user="alice")
    else:
        feed.state.answer_question(
            "c7", [{"header": "Year", "custom_answer": "2020"}], user="alice"
        )
    request = runner.state.questions["c7"]
    assert request.status == ("cancelled" if cancelled else "answered")
    assert feed.state.questions["c7"].status == request.status
    if not cancelled:
        assert request.answers[0]["custom_answer"] == "2020"


@pytest.mark.parametrize("kind", ["approval", "question"])
def test_replaying_a_decision_never_decides_a_later_run_reusing_its_call_id(editor, kind):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, kind, "run-7")
    if kind == "approval":
        feed.state.resolve_approval("c7", True, reason="first", user="alice")
    else:
        feed.state.answer_question(
            "c7", [{"header": "Year", "custom_answer": "2020"}], user="alice"
        )
    runner.state.apply(ev.RunFinished(run_id="run-7"))
    # A runner's state keeps its first question for c7, so the later one is asked by a fresh
    # runner; the feed keeps the first run's events it recorded.
    later = runner if kind == "approval" else _Runner()
    if later is not runner:
        feed.attach(later)
    _waiting(later, kind, "run-8")
    requests = later.state.approvals if kind == "approval" else later.state.questions
    assert (requests["c7"].run_id, requests["c7"].status) == ("run-8", "pending")
    decided = []
    later.state.subscribe(
        lambda e: (
            decided.append(e) if isinstance(e, ev.ApprovalResolved | ev.QuestionAnswered) else None
        )
    )
    # Docking redraws the feed from history, the first run's decision included.
    feed.docked = not feed.docked
    assert decided == []
    assert requests["c7"].status == "pending"


def test_a_decision_on_a_request_the_run_no_longer_waits_on_is_refused(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval", "run-7")
    # The feed still shows run-7's call while the runner's c7 now belongs to run-8.
    feed.shown = False
    runner.state.apply(ev.RunFinished(run_id="run-7"))
    _waiting(runner, "approval", "run-8")
    with pytest.raises(ValueError, match="no longer waiting"):
        feed.state.resolve_approval("c7", True, user="alice")
    assert runner.state.approvals["c7"].status == "pending"


def test_a_refused_decision_tells_the_card_and_leaves_the_request_waiting(editor, caplog):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    runner.state._decision_check = lambda request, user, args, approved: "Only admins decide."
    card = ApprovalCard(request=feed.state.approvals["c7"], state=feed.state, user=editor.user)
    card.approve("why")
    assert card.error == "Only admins decide."
    assert runner.state.approvals["c7"].status == "pending"
    assert feed.state.approvals["c7"].status == "pending"
    assert not caplog.records


def test_a_shown_question_never_decides_another_runners_request_for_the_same_call(editor):
    first = _Runner()
    feed = _feed(editor, first)
    _waiting(first, "question", request_id="q-a")
    feed.shown = False
    # Another runner waits on the same call of the same run with another question.
    second = _Runner()
    feed.attach(second)
    _waiting(second, "question", question="Which month?", request_id="q-b")
    assert feed.state.questions["c7"].questions[0]["question"] == "Which year?"
    with pytest.raises(ValueError, match="no longer waiting"):
        feed.state.answer_question(
            "c7", [{"header": "Year", "custom_answer": "2020"}], user="alice"
        )
    assert first.state.questions["c7"].status == "pending"
    assert second.state.questions["c7"].status == "pending"


def test_an_approval_card_shown_before_the_dashboard_became_read_only_cannot_decide(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    card = feed._approval(feed.state.approvals["c7"], feed.state)
    editor.read_only = True
    card.approve()
    assert card.error
    assert runner.state.approvals["c7"].status == "pending"


def test_only_the_person_who_asked_decides_in_the_feed(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    assert editor.user == "alice"
    with pytest.raises(PermissionError):
        feed.state.resolve_approval("c7", True, user="bob")
    assert runner.state.approvals["c7"].status == "pending"


def test_a_read_only_viewer_cannot_decide_in_the_feed(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    editor.read_only = True
    with pytest.raises(PermissionError):
        feed.state.resolve_approval("c7", True, user="alice")
    assert runner.state.approvals["c7"].status == "pending"


def test_explore_docks_approvals_and_questions_deciding_as_the_sessions_user(editor):
    feed = _feed(editor, _Runner())
    dock = feed.chat.pending_dock
    assert dock.kinds == ["approval", "question"]
    assert dock.user == "alice"


@pytest.mark.parametrize("approved", [True, False])
def test_an_approval_docked_in_explore_reaches_the_run(editor, approved):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    dock = feed.chat.pending_dock
    assert dock.current is feed.state.approvals["c7"]
    assert dock.approve() if approved else dock.deny()
    request = runner.state.approvals["c7"]
    assert (request.status, request.user) == ("approved" if approved else "denied", "alice")


def test_a_question_docked_in_explore_is_answered_from_the_composer(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "question")
    assert feed.chat.pending_dock.enter("2022")
    request = runner.state.questions["c7"]
    assert (request.status, request.user) == ("answered", "alice")
    assert request.answers[0]["custom_answer"] == "2022"


@pytest.mark.parametrize("action", ["approve", "answer", "skip"])
def test_the_dock_never_decides_for_someone_else_once_the_user_changed(editor, action):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval" if action == "approve" else "question")
    dock = feed.chat.pending_dock
    editor.user = "bob"
    assert dock.user == "bob"
    if action == "approve":
        assert not dock.approve()
        assert runner.state.approvals["c7"].status == "pending"
        with pytest.raises(PermissionError):
            feed.state.resolve_approval("c7", True, user="bob")
    else:
        if action == "answer":
            dock.enter("2022")
        else:
            dock.card.cancel()
        assert runner.state.questions["c7"].status == "pending"
        with pytest.raises(PermissionError):
            feed.state.answer_question(
                "c7", [{"header": "Year", "custom_answer": "1"}], user="bob"
            )
    assert runner.state.approvals.get("c7", runner.state.questions.get("c7")).status == "pending"


def test_an_approval_card_of_an_earlier_run_never_decides_a_later_one_reusing_its_call(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval", "run-7")
    card = feed._approval(feed.state.approvals["c7"], feed.state)
    runner.state.apply(ev.RunFinished(run_id="run-7"))
    _waiting(runner, "approval", "run-8")
    feed.sync()
    assert runner.state.approvals["c7"].run_id == "run-8"
    # Clicked late, after the feed shows the later run too.
    assert not card.approve("for first only")
    assert runner.state.approvals["c7"].status == "pending"
    editor.new_dashboard("Other")
    assert not card.approve("for first only")
    assert runner.state.approvals["c7"].status == "pending"


def test_a_later_run_reusing_a_question_id_can_be_answered_in_the_dock(editor):
    first = _Runner()
    feed = _feed(editor, first)
    _waiting(first, "question", "run-7")
    feed.state.answer_question("c7", [{"header": "Year", "custom_answer": "2020"}], user="alice")
    first.state.apply(ev.RunFinished(run_id="run-7"))
    later = _Runner()
    feed.attach(later)
    _waiting(later, "question", "run-8", question="Which month?")
    dock = feed.chat.pending_dock
    assert dock.current is not None and dock.current.questions[0]["question"] == "Which month?"
    assert dock.enter("March")
    assert later.state.questions["c7"].answers[0]["custom_answer"] == "March"
    # The earlier run's record keeps its own answer.
    assert feed.state.questions["c7"].answers[0]["custom_answer"] == "2020"
    assert first.state.questions["c7"].answers[0]["custom_answer"] == "2020"


def test_a_decision_stays_as_taken_when_the_runners_policy_changes_later(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    feed.state.resolve_approval("c7", True, user="alice")
    runner.state.apply(ev.RunFinished(run_id="run-7"))
    runner.state._decision_check = lambda request, user, args, approved: "Only admins decide."
    feed.docked = not feed.docked
    assert runner.state.approvals["c7"].status == "approved"
    assert feed.state.approvals["c7"].status == "approved"


async def test_a_denial_holds_the_queue_even_when_a_redraw_shows_it_first(editor, monkeypatch):
    scheduled = _scheduled(monkeypatch)
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval", "run-7")
    chat = feed.chat
    await chat.submit("next")
    doc, _ = _session_doc()
    with set_curdoc(doc):
        # Under a session the feed syncs later, so docking redraws the denial before any sync.
        runner.state.resolve_approval("c7", False, user="alice")
        feed.docked = not feed.docked
    assert chat.paused and chat.queued == ["next"]
    runner.state.apply(ev.RunFinished(run_id="run-7"))
    await scheduled.run()
    assert runner.asked == []


@pytest.mark.parametrize("denied_before", [False, True])
async def test_a_follow_up_queued_during_an_answer_survives_docking_and_is_sent_once(
    editor, monkeypatch, denied_before
):
    scheduled = _scheduled(monkeypatch)
    runner = _Runner()
    feed = _feed(editor, runner)
    if denied_before:
        # A denial in an earlier run is history: redrawing it must not hold the queue.
        _waiting(runner, "approval", "run-6")
        feed.state.resolve_approval("c7", False, user="alice")
        runner.state.apply(ev.RunFinished(run_id="run-6"))
    runner.state.apply(ev.RunStarted(run_id="run-7"))
    chat = feed.chat
    await chat.submit("And by year?")
    assert chat.queued == ["And by year?"]
    feed.docked = not feed.docked
    assert feed.chat is chat and chat.queued == ["And by year?"] and not chat.paused
    assert runner.asked == []
    runner.state.apply(ev.RunFinished(run_id="run-7"))
    await scheduled.run()
    assert runner.asked == ["And by year?"]
    assert chat.queued == []


async def test_a_queue_held_by_a_denial_stays_held_after_docking(editor, monkeypatch):
    scheduled = _scheduled(monkeypatch)
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval", "run-7")
    chat = feed.chat
    await chat.submit("And by year?")
    feed.state.resolve_approval("c7", False, user="alice")
    assert chat.paused
    feed.docked = not feed.docked
    assert chat.paused and chat.queued == ["And by year?"]
    runner.state.apply(ev.RunFinished(run_id="run-7"))
    await scheduled.run()
    assert runner.asked == []


async def test_a_follow_up_queued_in_one_dashboard_is_not_sent_in_another(editor, monkeypatch):
    scheduled = _scheduled(monkeypatch)
    runner = _Runner()
    feed = _feed(editor, runner)
    runner.state.apply(ev.RunStarted(run_id="run-7"))
    chat = feed.chat
    await chat.submit("And by year?")
    assert chat.queued == ["And by year?"]
    editor.new_dashboard("Other")
    assert chat.queued == []
    runner.state.apply(ev.RunFinished(run_id="run-7"))
    await scheduled.run()
    assert runner.asked == []


def test_the_composer_needs_an_agent_and_edit_rights(editor):
    feed = _feed(editor)
    assert feed.chat.readonly
    feed.attach(_Runner())
    assert not feed.chat.readonly
    editor.read_only = True
    feed.sync()
    assert feed.chat.readonly


def test_the_feed_is_the_page_and_its_cells_and_composer_are_cards(editor):
    feed = _feed(editor, _Runner())
    chat = feed.chat
    # No raised card around the answers: at elevation 0 MUI adds no dark-mode overlay.
    assert chat.feed.card_params["elevation"] == 0
    assert chat.feed.sx["bgcolor"] == "transparent"
    assert chat.cells
    for cell in chat.cells.values():
        assert any(SURFACE_CARD in css for css in cell.__panel__().stylesheets)
    assert any(SURFACE_CARD in css for css in chat.feed.active_widget.stylesheets)


def test_explore_takes_the_place_of_the_canvas_and_grid(editor):
    row = editor._ask_row
    assert row[1] is editor._editor_row
    editor.explore = True
    assert row[1] is editor.explore_feed.__panel__() and editor.explore_feed.shown
    assert not editor._status_bar.visible
    assert not editor._grid_on_screen
    editor.explore = False
    assert row[1] is editor._editor_row and not editor.explore_feed.shown


def test_ask_docks_the_feed_beside_the_dashboard_without_moving_it(editor):
    editor.editable = False
    row = editor._ask_row
    dashboard = row[1]
    editor.ask = True
    assert editor.ask_docked and editor._ask_dock.visible
    assert row[1] is dashboard
    assert list(editor._ask_body) == [editor.explore_feed.__panel__()]
    assert editor.explore_feed.shown and editor.explore_feed.docked
    editor.surface = "report"
    assert row[1] is editor.report_view.__panel__() and editor.explore_feed.docked
    # In edit mode Ask is the host's assistant; the feed leaves the dock.
    editor.editable = True
    assert not editor.ask_docked and not editor._ask_dock.visible
    assert not editor.explore_feed.shown and not editor.explore_feed.docked
    editor.editable = False
    assert editor.ask_docked and editor.explore_feed.shown
    editor.ask = False
    assert not editor._ask_dock.visible and not editor.explore_feed.shown


def _views_in(root, views) -> int:
    """Count the dashboard *views* rendered inside *root*, e.g. the dock's cards."""
    found, seen, stack = 0, set(), [root]
    while stack:
        obj = stack.pop()
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        found += any(obj is view for view in views)
        if isinstance(obj, pn.viewable.Viewer):
            stack.append(obj.__panel__())
        stack.extend(o for o in getattr(obj, "objects", None) or [] if o is not None)
        for name in ("object", "_composite"):
            child = getattr(obj, name, None)
            if isinstance(child, pn.viewable.Viewable | pn.viewable.Viewer):
                stack.append(child)
    return found


@pytest.mark.parametrize("away", ["ask", "edit", "fullscreen", "explore"])
def test_the_docked_feed_never_shows_a_dashboard_view_beside_the_dashboard(editor, away):
    # An agent's turn without an Explore agent: its node's card is rendered eagerly.
    with agent_edits(run="run-4", question="Note it"):
        editor.add_component("T/note", instance_id="memo")
    editor.param.update(editable=False, ask=True)
    views = [view for view in editor._tile_objects if view is not None]
    dock = editor._ask_dock
    assert editor.ask_docked and _views_in(dock, views) == 0
    if away == "ask":
        editor.ask = False
        editor.ask = True
    elif away == "edit":
        editor.editable = True
        editor.editable = False
    elif away == "fullscreen":
        editor.fullscreen = True
        editor.fullscreen = False
    else:
        # Shown in place of the dashboard, the feed shows the views, until docked again.
        editor.surface = "explore"
        assert _views_in(editor.explore_feed, views) > 0
        editor.surface = "canvas"
    assert editor.ask_docked and _views_in(dock, views) == 0


def test_a_docked_card_names_the_dashboard_view_it_cannot_show(editor):
    editor.param.update(editable=False, ask=True)
    feed = editor.explore_feed
    instance_id = next(i["instance_id"] for i in editor._tile_items if feed._shows_view(i))
    caption = feed._output(instance_id)
    assert caption.object == "Shown on the dashboard."
    # Beside the report the dashboard is out of sight.
    editor.surface = "report"
    assert caption.object == "On the dashboard; switch to Dashboard to see it."
    editor.surface = "canvas"
    assert caption.object == "Shown on the dashboard."
    editor.surface = "explore"
    assert feed._output(instance_id).objects[0] in editor._tile_objects


def test_the_bar_follows_changes_made_in_one_update(editor):
    bar = editor._dashboard_bar
    editor.editable = False
    editor.param.update(surface="report", ask=True)
    assert bar.ask_button.value
    editor.param.update(assistant=True, read_only=True)
    assert bar.edit_button not in bar.shown(bar._actions)
    bar.param.update(layout="full", placement="header")
    assert bar.ask_button in bar.shown(bar._actions)


def test_the_phone_menu_shows_explore_as_ask(editor):
    bar = editor._dashboard_bar
    editor.editable = False
    bar.breakpoint = "xs"
    (ask,) = [item for item in bar.overflow.items if item and item["action"] == "mode:explore"]
    assert ask["label"] == "Ask"
    bar._on_overflow(ask)
    assert editor.explore
    editor.editable = True
    bar._on_overflow({"action": "tab:dashboard"})
    assert not editor.explore and editor.mode == "dashboard"


def test_a_manual_edit_while_shown_updates_the_feed_in_place(editor):
    feed = _feed(editor)
    editor.end_turn()
    editor.add_component("T/number", instance_id="second")
    feed.sync()
    run_id = f"turn-{_turn(editor, 'second')}"
    message = next(m for m in feed.state.items if getattr(m, "run_id", None) == run_id)
    cells = _cells(feed)
    resets = []
    feed.state.param.watch(lambda e: resets.append(e), "runs")
    editor.add_component("T/number", instance_id="third")
    feed.sync()
    assert message.content == "- Added second\n- Added third"
    assert _cells(feed)["node:second"] is cells["node:second"]
    assert "node:third" in _cells(feed)
    assert not resets


def test_add_to_dashboard_is_not_a_later_change_of_the_card(editor):
    from panel_flowdash.ui import tile_layout

    tile_layout.update_tile(editor, "mine", visible=False)
    feed = _feed(editor)
    asyncio.run(feed.actions.invoke("add_to_dashboard", {"name": "mine"}))
    assert editor.later_turns("mine") == []


def test_value_watchers_are_released_when_rendered_anew_and_when_hidden(editor):
    from panel_flowdash.ui import tile_layout

    tile_layout.update_tile(editor, "mine", visible=False)
    feed = _feed(editor)
    state = editor._dataflow_graph.get_state("mine")
    cell = _cells(feed)["node:mine"]

    def watchers():
        return sum(len(w) for w in state.param.watchers.get("value", {}).values())

    before = watchers()
    first = feed._render(cell).objects[1]
    second = feed._render(cell).objects[1]
    assert watchers() == before
    feed.shown = False
    assert watchers() == before - 1
    state.value = 3
    feed.shown = True
    assert watchers() == before
    assert "3" in str(second.objects[0].object)
    assert "21" in str(first.objects[0].object)


def test_viewers_do_not_see_the_names_of_restricted_nodes(editor):
    editor._node_restricted = lambda instance_id: instance_id == "double"
    feed = _feed(editor)
    assert _cells(feed)["node:double"].title == "Restricted output"
    assert _cells(feed)["node:mine"].title == "mine"


def test_the_narrow_breakpoint_matches_the_shells():
    import panel_flowdash.app  # noqa: F401
    from panel_flowdash.ui.compiled import AssetSheet
    from panel_flowdash.ui.shell import NARROW_BREAKPOINT

    css = AssetSheet("explore-feed").text()
    assert f"(max-width: {NARROW_BREAKPOINT - 0.05}px)" in css
    assert f"(min-width: {NARROW_BREAKPOINT}px)" in css


def test_the_feed_shows_the_latest_page_and_earlier_pages_on_request(editor):
    for i in range(5):
        editor.end_turn()
        with agent_edits(run=f"run-p{i}", question=f"Note {i}"):
            editor.add_component("T/number", instance_id=f"n{i}")
    feed = editor.explore_feed
    feed.page_size = 3
    feed.shown = True
    runs = list(feed.state.runs)
    assert len(runs) == 3 and runs[-1] == f"turn-{_turn(editor, 'n4')}"
    assert set(_cells(feed)) == {"node:n2", "node:n3", "node:n4"}
    assert feed._earlier.visible and feed._earlier.label == "Show earlier requests (4 more)"
    editor.end_turn()
    with agent_edits(run="run-p5", question="Note 5"):
        editor.add_component("T/number", instance_id="n5")
    feed.sync()
    assert len(feed.state.runs) == 4 and feed._earlier.label == "Show earlier requests (4 more)"
    before = list(feed.chat.feed.objects)
    feed.show_earlier()
    assert len(feed.state.runs) == 7 and feed._earlier.label == "Show earlier requests (1 more)"
    after = list(feed.chat.feed.objects)
    # The entries shown stay, after the older ones.
    assert after[len(after) - len(before) :] == before
    assert feed.state.items[0].content == "Double it"
    assert {"node:n0", "node:n1"} <= set(_cells(feed))
    feed.show_earlier()
    assert len(feed.state.runs) == 8 and not feed._earlier.visible
    editor.new_dashboard("Other")
    assert not feed._earlier.visible


def test_find_counts_and_pages_in_requests_paged_out_above_the_feed(editor):
    words = ["alpha", "bravo", "charlie", "delta", "echo"]
    for i, word in enumerate(words):
        editor.end_turn()
        with agent_edits(run=f"run-f{i}", question=f"Note {word}"):
            editor.add_component("T/number", instance_id=f"f{i}")
    feed = editor.explore_feed
    feed.page_size = 1
    feed.shown = True
    navigator = feed.navigator

    def asked():
        return [
            i.content
            for i in feed.state.items
            if str(getattr(i, "content", "")).startswith("Note")
        ]

    assert asked() == ["Note echo"]
    hidden = navigator.earlier
    assert hidden == 5, "the fixture's request and four of the five notes"
    # Only the paged-out requests are counted; the shown one is the browser's to find.
    navigator._handle_msg({"find_older": "BRAVO"})
    assert (navigator.older_hits, navigator.older_query) == (1, "BRAVO")
    navigator._handle_msg({"find_older": "echo"})
    assert navigator.older_hits == 0
    navigator._handle_msg({"find_older": "note"})
    assert navigator.older_hits == 4

    # Paging in the latest match shows it and those after it, not the older ones.
    navigator._handle_msg({"show_older": "bravo"})
    assert asked() == ["Note bravo", "Note charlie", "Note delta", "Note echo"]
    assert (navigator.older_hits, navigator.earlier) == (0, hidden - 3)
    navigator._handle_msg({"find_older": "alpha"})
    assert navigator.older_hits == 1


def test_find_in_older_requests_joins_a_streamed_message_but_not_separate_ones(editor):
    from panel_agents import events as ev

    def delta(message_id, text):
        return ev.TextMessageContent(message_id=message_id, delta=text, run_id="r", timestamp=0.0)

    feed = editor.explore_feed
    feed._older = [
        [
            ev.RunStarted(run_id="r", agent_name="Ask", timestamp=0.0),
            delta("r-q", "Where is the"),
            delta("r-a", "The har"),
            delta("r-a", "bour is busy."),
        ]
    ]
    feed._older_titles = {"r": ["Ships by"]}
    assert feed._older_matches("harbour") == [0]
    assert feed._older_matches("the the") == [], "a question and its answer are not one text"
    assert feed._older_matches("by the") == [], "a title and a message are not one text"
    assert feed._older_matches("ships by") == [0]


@pytest.mark.parametrize(
    ("text", "query", "found"),
    [
        ("Straße", "strasse", False),
        ("Straße", "STRAßE", True),
        ("İzmir", "izmir", False),
        ("İzmir", "İZMIR", True),
        ("Σοφία", "ΣΟΦΊΑ", True),
    ],
)
def test_find_in_older_requests_folds_case_as_find_on_the_page_does(editor, text, query, found):
    from panel_agents import events as ev

    from panel_flowdash.explore import fold

    feed = editor.explore_feed
    feed._older = [
        [
            ev.RunStarted(run_id="r", agent_name="Ask", timestamp=0.0),
            ev.TextMessageContent(
                message_id="q", delta=f"Ships in {text}", run_id="r", timestamp=0.0
            ),
        ]
    ]
    assert (feed._older_matches(query) == [0]) is found
    # One character for one, so offsets into the original text hold.
    assert len(fold(text)) == len(text)


def test_the_feed_hands_itself_to_the_chat_notice_hooks(editor, monkeypatch):
    from panel_flowdash.agent.step_text import NOTICES, ChatNotice

    seen = []

    def notice(args, result, tool_call_id=None, run_id=None, feed=None):
        seen.append((tool_call_id, run_id, feed))
        return ChatNotice("info", "Refused")

    monkeypatch.setitem(NOTICES, "run_sql", notice)
    runner = _Runner()
    feed = _feed(editor, runner)
    assert feed.chat.notice_feed is feed
    runner.state.apply_many(
        [
            ev.RunStarted(run_id="run-7"),
            ev.ToolCallStart(tool_call_id="c1", tool_name="run_sql", run_id="run-7"),
            ev.ToolCallEnd(tool_call_id="c1", run_id="run-7"),
            ev.ToolCallResult(tool_call_id="c1", content="refused", run_id="run-7"),
            ev.RunFinished(run_id="run-7"),
        ]
    )
    assert ("c1", "run-7", feed) in seen


def test_trace_dialog_is_built_when_first_opened(editor):
    feed = _feed(editor, _Runner())
    assert feed._trace_obj is None
    assert not any(isinstance(o, pn.ui.Dialog) for o in feed._layout.objects)
    feed._open_trace("run-7")
    assert feed._trace_obj.open and feed._trace_obj in feed._layout.objects
    feed.sync()
    assert feed._trace_obj in feed._layout.objects


def test_trace_dialog_stays_mounted_outside_chat(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    assert not feed._in_chat()
    assert feed._trace in feed._layout.objects

    feed.docked = True
    feed.sync()
    assert feed._trace in feed._layout.objects
    assert feed._layout.min_width == 0


@pytest.mark.parametrize("kind", ["approval", "question"])
def test_a_request_of_an_earlier_dashboard_is_never_decided_before_the_feed_syncs(editor, kind):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, kind)
    dock = feed.chat.pending_dock
    feed.shown = False
    editor.new_dashboard("Other")
    assert not (dock.approve() if kind == "approval" else dock.enter("2022"))
    assert (runner.state.approvals if kind == "approval" else runner.state.questions)[
        "c7"
    ].status == "pending"


def test_a_hidden_feed_never_decides_the_request_of_another_runner(editor):
    first, second = _Runner(), _Runner()
    feed = _feed(editor, first)
    _waiting(first, "approval")
    card = feed._approval(feed.state.approvals["c7"], feed.state)
    feed.shown = False
    feed.attach(second)
    _waiting(second, "approval")
    assert not card.approve()
    assert first.state.approvals["c7"].status == "pending"
    assert second.state.approvals["c7"].status == "pending"


def test_a_card_built_for_an_earlier_user_cannot_decide_as_that_user(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    card = feed._approval(feed.state.approvals["c7"], feed.state)
    editor.user = "bob"
    assert not card.approve()
    with pytest.raises(PermissionError):
        feed.state.resolve_approval("c7", True, user="alice")
    assert runner.state.approvals["c7"].status == "pending"


def test_a_docked_approval_is_built_without_a_user_of_its_own(editor, caplog):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    assert feed._approval(feed.state.approvals["c7"], feed.state, docked=True).user is None
    feed.attach(_Runner())
    assert "cannot show it" not in caplog.text


def test_someone_who_may_not_decide_is_told_why_in_the_dock(editor):
    runner = _Runner()
    feed = _feed(editor, runner)
    _waiting(runner, "approval")
    editor.user = "bob"
    card = feed.chat.pending_dock.card
    assert card._dock_note.visible
    assert "alice" in card._dock_note.object
