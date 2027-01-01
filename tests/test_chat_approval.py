"""The approval card of a chat or Explore answer: who may decide, and what the feed shows."""

import pytest
from panel_agents import RunState, events as ev

from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.approval import ChatApprovalCard, tool_parts, why_it_asks
from panel_flowdash.ui.chat_steps import approval_text
from panel_flowdash.ui.text import escape_markdown
from tests._helpers.chat_approval import ARGS, TOOL, _ask
from tests._helpers.editors import COMPONENTS


@pytest.fixture
def editor():
    editor = FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        store=MemoryAssetStore(),
        user="alice",
    )
    editor.new_dashboard("Mine")
    return editor


class _Runner:
    def __init__(self):
        self.state = RunState(flush_interval=0)


def _feed(editor):
    runner = _Runner()
    feed = editor.explore_feed
    feed.attach(runner)
    feed.shown = True
    return feed, runner


def _card(feed, call_id="c1"):
    return feed._approval(feed.state.approvals[call_id], feed.state)


def test_the_person_who_asked_approves_and_the_decision_names_them(editor):
    feed, runner = _feed(editor)
    _ask(runner.state)
    card = _card(feed)
    assert isinstance(card, ChatApprovalCard)
    assert card.mine and card.asked_by == "alice"
    assert card._note.object == escape_markdown("Only you can approve: you asked for it.")
    assert card._waiting_chip.label == "Needs your OK"
    assert {"fd-chip-status", "fd-approval-status"} <= set(card._waiting_chip.css_classes)
    assert card._approve.visible and card._deny.visible
    assert card.approve()
    request = runner.state.approvals["c1"]
    assert request.status == "approved" and request.user == "alice"
    assert feed.state.approvals["c1"].status == "approved"


def test_the_person_who_asked_denies_with_a_reason(editor):
    feed, runner = _feed(editor)
    _ask(runner.state)
    card = _card(feed)
    card._reason.value = "Not this channel"
    assert card.deny()
    request = runner.state.approvals["c1"]
    assert request.status == "denied" and request.reason == "Not this channel"


def test_the_person_who_asked_edits_the_arguments_before_approving(editor):
    feed, runner = _feed(editor)
    _ask(runner.state)
    card = _card(feed)
    card.editing = True
    card.form.value = {**ARGS, "channel": "#wind-team"}
    assert card.approve()
    request = runner.state.approvals["c1"]
    assert request.final_args["channel"] == "#wind-team" and request.edited


def test_a_read_only_chat_shows_the_request_without_buttons(editor):
    feed, runner = _feed(editor)
    editor.read_only = True
    _ask(runner.state)
    card = _card(feed)
    assert not card.mine
    assert not any(w.visible for w in (card._approve, card._deny, card._edit_toggle, card._reason))
    assert "read-only" in card._note.object
    assert not card.approve()
    assert runner.state.approvals["c1"].status == "pending"


def test_a_feed_without_a_composer_shows_even_this_sessions_request_without_buttons(editor):
    feed, runner = _feed(editor)
    _ask(runner.state)
    chat = feed._build_chat(composer=False)
    card = chat.approval_factory(runner.state.approvals["c1"], runner.state)
    assert card.asked_by == "alice" and not card.mine
    assert not card._approve.visible and not card.approve()
    assert runner.state.approvals["c1"].status == "pending"


def test_someone_elses_approval_waits_for_them(editor):
    state = RunState(flush_interval=0)
    _ask(state)
    card = ChatApprovalCard(
        request=state.approvals["c1"], state=state, asked_by="bob", you="alice"
    )
    assert not card.mine and not card._approve.visible
    assert card._note.object == escape_markdown("Only bob can approve: they asked for it.")
    assert card._waiting_chip.label == "Waiting for bob"
    assert not card.deny()
    assert state.approvals["c1"].status == "pending"


def test_an_approval_the_session_did_not_ask_for_has_no_buttons(editor):
    feed, _runner = _feed(editor)
    # A run of the feed itself, not of this session's runner, e.g. one replayed.
    _ask(feed.state, call_id="c9", run_id="explore-other")
    card = _card(feed, "c9")
    assert card.asked_by is None and not card.mine
    assert card._note.object == "Only the person who asked can approve."


def test_an_mcp_call_names_its_server_and_why_it_asks():
    assert tool_parts(TOOL) == ("slack", "post_message")
    assert tool_parts("save_dashboard") == (None, "save_dashboard")
    assert "slack MCP server" in why_it_asks(TOOL)
    state = RunState(flush_interval=0)
    _ask(state)
    card = ChatApprovalCard(request=state.approvals["c1"], state=state, asked_by="a", you="a")
    assert "slack · post_message" in card._tool_chip.object
    assert card._why in card._pending_view.objects


def test_an_argument_naming_an_answer_shows_as_a_chip():
    state = RunState(flush_interval=0)
    _ask(state, args={**ARGS, "attachment": "capacity_chart", "other": '@"Fleet map"(map_1)'})
    titles = {"capacity_chart": "New capacity by year online"}
    card = ChatApprovalCard(
        request=state.approvals["c1"],
        state=state,
        asked_by="a",
        you="a",
        attachments=titles.get,
    )
    markup = card._args_pane.object
    assert markup.count('class="fd-approval-chip"') == 2
    assert "New capacity by year online" in markup and "Fleet map" in markup
    assert "#wind-ops" in markup


def test_the_composer_holds_the_reason_while_an_approval_is_docked(editor):
    feed, runner = _feed(editor)
    composer = feed.chat.feed._widget
    _ask(runner.state)
    assert feed.state.pending_approvals
    # The dock decides the approval above the composer, whose text is sent as the reason.
    assert feed.chat.pending_dock.deciding == "c1"
    assert composer.placeholder == "Reason (optional), sent with your decision"
    runner.state.resolve_approval("c1", True)
    assert composer.placeholder == feed.chat.waiting_placeholder
    runner.state.apply(ev.RunFinished(run_id="run-1"))
    assert composer.placeholder == feed.chat._idle_placeholder


def test_what_i_did_says_how_each_approval_was_decided():
    state = RunState(flush_interval=0)
    _ask(state, call_id="c1")
    _ask(state, call_id="c2", run_id="run-2")
    call = state.tool_calls["c1"]
    assert approval_text(call) is None
    state.resolve_approval("c1", True, user="alice")
    assert approval_text(call) == "Approved by alice"
    state.resolve_approval("c2", False, user="alice", reason="Wrong channel")
    assert approval_text(state.tool_calls["c2"]) == "Denied by alice: “Wrong channel”"


class _AskingRunner(_Runner):
    def __init__(self):
        super().__init__()
        self.asked = []

    def run(self, text):
        self.asked.append(text)
        _ask(self.state)


def test_a_sent_question_does_not_come_back_once_its_approval_is_decided(editor):
    runner = _AskingRunner()
    feed = editor.explore_feed
    feed.attach(runner)
    feed.shown = True
    composer = feed.chat.feed.active_widget
    question = "Post the summary to Slack"
    composer._process_events({"value_input": question})
    # Enter as the browser sends it; the browser's own clearing of the input has not arrived yet.
    composer._handle_msg({"type": "input", "value": question})
    assert runner.asked == [question]
    assert feed.chat.pending_dock.deciding == "c1"
    runner.state.resolve_approval("c1", True)
    assert feed.chat.pending_dock.deciding is None
    assert composer.value_input == ""
