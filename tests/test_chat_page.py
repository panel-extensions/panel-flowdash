"""The chat page: "What I did" in plain words, notices, a failed run's Retry, a waiting question, and its chrome."""

from datetime import UTC, datetime, timedelta

import pytest
from panel_agents import RunState, events as ev

from panel_flowdash.agent.step_text import (
    NOTICES,
    STEP_TEXT,
    ChatNotice,
    NoticeAction,
    StepText,
    describe,
    format_duration,
    register_chat_notice,
    register_step_text,
    summary_parts,
)
from panel_flowdash.home import DataChip
from panel_flowdash.ui.chat_page import ChatBar, ChatOutline, ScopeChip, answers_meta
from panel_flowdash.ui.chat_steps import AnswerChat, Notice, WhatIDid


@pytest.fixture(autouse=True)
def _restore_registries():
    steps, notices = dict(STEP_TEXT), dict(NOTICES)
    yield
    STEP_TEXT.clear()
    STEP_TEXT.update(steps)
    NOTICES.clear()
    NOTICES.update(notices)


def _call(run, cid, tool, args, result="ok", at=0.0, took=0.1, failed=False):
    import json

    events = [
        ev.ToolCallStart(tool_call_id=cid, tool_name=tool, run_id=run, timestamp=at),
        ev.ToolCallArgs(tool_call_id=cid, delta=json.dumps(args), run_id=run, timestamp=at),
        ev.ToolCallEnd(tool_call_id=cid, run_id=run, timestamp=at),
    ]
    if result is not None:
        events.append(
            ev.ToolCallResult(
                tool_call_id=cid, content=result, is_error=failed, run_id=run, timestamp=at + took
            )
        )
    return events


def _question(run, text, at=0.0):
    mid = f"{run}-q"
    return [
        ev.TextMessageStart(message_id=mid, role="user", run_id=run, timestamp=at),
        ev.TextMessageContent(message_id=mid, delta=text, run_id=run, timestamp=at),
        ev.TextMessageEnd(message_id=mid, run_id=run, timestamp=at),
    ]


def _answer(run, text, at=1.0):
    mid = f"{run}-a"
    return [
        ev.TextMessageStart(message_id=mid, role="assistant", run_id=run, timestamp=at),
        ev.TextMessageContent(message_id=mid, delta=text, run_id=run, timestamp=at),
        ev.TextMessageEnd(message_id=mid, run_id=run, timestamp=at),
    ]


def _model(run, rid, at=0.0, took=0.5):
    return [
        ev.ModelRequestStarted(request_id=rid, model="gpt-test", run_id=run, timestamp=at),
        ev.Usage(
            request_id=rid,
            model="gpt-test",
            input_tokens=50,
            output_tokens=8,
            cost_usd=0.0001,
            run_id=run,
            timestamp=at + took,
        ),
    ]


def _run(run="r1", calls=(), finished=True, error=None, question="How much capacity?"):
    events = [ev.RunStarted(run_id=run, agent_name="Assistant", timestamp=0.0)]
    events += _question(run, question)
    events += _model(run, f"{run}-m1")
    for call in calls:
        events += call
    if error is not None:
        events.append(ev.RunError(message=error, run_id=run, timestamp=3.0))
    elif finished:
        events += _answer(run, "Capacity peaked in **2020**.")
        events.append(ev.RunFinished(run_id=run, timestamp=3.6))
    return events


def _chat(events, **params):
    state = RunState(flush_interval=0)
    state.apply_many(events)
    return state, AnswerChat(state, layout="document", **params)


def _groups(chat):
    return [g for g in chat._groups.values() if isinstance(g, WhatIDid)]


# ----------------------------------------------------------------------
# Steps in plain words
# ----------------------------------------------------------------------


def _state_call(tool, args, result="ok", status="success"):
    from panel_agents.state import ToolCallState

    return ToolCallState(tool_call_id="c", tool_name=tool, args=args, result=result, status=status)


def test_flowdash_tools_are_described_in_plain_words():
    source = describe(_state_call("add_node", {"component": "Sources/turbines", "name": "t"}))
    assert (source.title, source.detail, source.summary) == (
        "Looked at turbines",
        "as t",
        "looked at turbines",
    )
    view = describe(_state_call("add_node", {"component": "Views/capacity_timeline", "name": "c"}))
    assert view.title == "Drew capacity timeline" and view.summary == "drew a chart"
    connect = describe(_state_call("connect", {"source": "t.turbines", "target": "c.turbines"}))
    assert connect.title == "Connected t to c"


def test_an_undescribed_tool_falls_back_on_its_label_then_its_name():
    assert describe(_state_call("get_report", {})).title == "Read the report"
    assert describe(_state_call("frobnicate_rows", {})).title == "Frobnicate rows"


def test_a_host_describes_its_own_tools():
    register_step_text(
        {
            "run_sql": lambda args, result: StepText(
                "Ran a query",
                detail=f"{args['name']}: {result}",
                running="Running a query",
                sql=args["sql"],
            )
        }
    )
    text = describe(_state_call("run_sql", {"name": "by_year", "sql": "SELECT 1"}, "13 rows"))
    assert (text.title, text.detail, text.sql) == ("Ran a query", "by_year: 13 rows", "SELECT 1")
    assert describe(
        _state_call("run_sql", {"name": "x", "sql": "S"}, None, "running")
    ).running == ("Running a query")


def test_the_summary_says_each_fragment_once_and_counts_queries():
    register_step_text({"run_sql": lambda a, r: StepText("Ran a query", sql="SELECT 1")})
    calls = [
        _state_call("add_node", {"component": "Sources/turbines"}),
        _state_call("add_node", {"component": "Sources/turbines"}),
        _state_call("run_sql", {}),
        _state_call("run_sql", {}),
        _state_call("add_node", {"component": "Views/kpi"}),
    ]
    assert summary_parts(calls) == ["looked at turbines", "drew a chart", "ran 2 queries"]


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0.121, "121 ms"), (3.62, "3.6 s"), (64, "1 min 4 s"), (120, "2 min"), (None, "")],
)
def test_durations_read_as_people_say_them(seconds, text):
    assert format_duration(seconds) == text


# ----------------------------------------------------------------------
# What I did
# ----------------------------------------------------------------------


def test_a_runs_steps_fold_into_one_sentence_without_tokens_or_cost():
    _, chat = _chat(
        _run(
            calls=[
                _call("r1", "c1", "add_node", {"component": "Sources/turbines", "name": "t"}),
                _call(
                    "r1", "c2", "add_node", {"component": "Views/capacity_timeline", "name": "v"}
                ),
            ]
        )
    )
    (group,) = _groups(chat)
    assert group.header.label == "Looked at turbines · drew a chart · 3.6 s"
    assert not group.expanded and not group.body.visible
    # No usage line under the answer, and no row per call in the feed.
    assert all(not m.footer_objects for m in chat._messages.values())
    assert not any("ToolCallCard" in type(v).__name__ for v in chat._views.values())

    group.toggle()
    assert group.expanded and group.body.visible
    html = group.steps.object
    assert "Looked at turbines" in html and "as t" in html and "Drew capacity timeline" in html
    assert group.model_label.object == "gpt-test · 1 model call"
    assert group.models_button.visible and not group.model_calls.visible
    group._toggle_models()
    assert group.model_calls.visible and "50 in" in group.model_calls.object


def test_a_failed_step_opens_the_steps_and_says_it_was_fixed():
    from panel_flowdash.agent.steps import mark_refusals

    events = _run(
        calls=[
            _call(
                "r1", "c1", "connect", {"source": "a.x", "target": "b.y"}, "Refused: no port x."
            ),
            _call("r1", "c2", "connect", {"source": "a.z", "target": "b.y"}),
        ]
    )
    state = RunState(flush_interval=0)
    mark_refusals(state)
    state.apply_many(events)
    chat = AnswerChat(state, layout="document")
    (group,) = _groups(chat)
    assert group.expanded
    assert group.failed_note.visible and group.failed_note.object == "· 1 failed and was fixed"
    assert "Tried to connect a to b" in group.steps.object
    assert "Refused: no port x." in group.steps.object


def test_while_running_the_steps_show_live_with_a_placeholder_for_the_answer():
    events = _run(
        calls=[
            _call("r1", "c1", "add_node", {"component": "Sources/turbines", "name": "t"}),
            _call("r1", "c2", "add_node", {"component": "Views/kpi", "name": "k"}, result=None),
        ],
        finished=False,
    )
    state, chat = _chat(events)
    (group,) = _groups(chat)
    assert group.header.label.startswith("Working · step 2 · ")
    assert group.expanded and group.placeholder.visible
    assert "running" in group.header.css_classes
    assert "Add kpi…" in group.steps.object
    # Send is Stop, and a question typed meanwhile can be sent.
    widget = chat.feed._widget
    assert widget.loading and not widget.disabled_enter
    assert widget.placeholder == chat.waiting_placeholder

    state.apply_many(
        [
            ev.ToolCallResult(tool_call_id="c2", content="ok", run_id="r1", timestamp=1.0),
            *_answer("r1", "Done."),
            ev.RunFinished(run_id="r1", timestamp=2.0),
        ]
    )
    assert not group.placeholder.visible and not group.expanded
    assert group.header.label == "Looked at turbines · drew a chart · 2.0 s"
    assert not widget.loading and widget.placeholder == "Ask the agent…"


async def test_a_question_asked_while_answering_waits_and_is_asked_after():
    asked = []
    state, chat = _chat(_run(finished=False), callback=lambda text: asked.append(text))
    await chat.submit("And by state?")
    assert chat.queued == "And by state?" and chat.queue_note.visible and asked == []
    state.apply_many([*_answer("r1", "Done."), ev.RunFinished(run_id="r1", timestamp=2.0)])
    assert chat.queued is None and not chat.queue_note.visible
    for _ in range(10):
        if asked:
            break
        import asyncio

        await asyncio.sleep(0.01)
    assert asked == ["And by state?"]


def test_a_follow_up_has_a_divider_and_every_question_keeps_its_time():
    events = _run("r1") + _run("r2", question="And by state?")
    _, chat = _chat(events)
    questions = [m for m in chat._messages.values() if "fd-question" in m.css_classes]
    assert len(questions) == 2
    assert ["fd-follow-up" in m.css_classes for m in questions] == [False, True]


# ----------------------------------------------------------------------
# Notices and a failed run
# ----------------------------------------------------------------------


def test_a_step_raises_a_notice_with_actions_handed_to_the_host():
    register_chat_notice(
        "list_tables",
        lambda args, result: (
            ChatNotice(
                "info",
                "That needs a table outside this chat's scope",
                "windfarm.manufacturers is not in this chat's scope.",
                actions=(
                    NoticeAction("Add windfarm to this chat", "add_to_scope", {"chip": "w"}),
                ),
                highlight_scope=True,
            )
            if "windfarm" in str(result)
            else None
        ),
    )
    handled = []
    _, chat = _chat(
        _run(calls=[_call("r1", "c1", "list_tables", {}, "windfarm.manufacturers")]),
        on_notice_action=lambda action, run, picked: handled.append((action.action, run)),
    )
    (group,) = _groups(chat)
    (notice,) = group.notice_views
    assert isinstance(notice, Notice) and notice.notice.title.startswith("That needs a table")
    notice.buttons[0].clicks += 1
    assert handled == [("add_to_scope", "r1")]


def test_a_failed_run_says_nothing_changed_and_offers_retry():
    asked = []
    _, chat = _chat(
        _run(
            calls=[_call("r1", "c1", "list_components", {})],
            error="Request timed out after 60 s",
        ),
        callback=lambda text: asked.append(text),
        models=["gpt-test", "gpt-other"],
        model_id="gpt-test",
    )
    (notice,) = [v for v in chat._views.values() if isinstance(v, Notice)]
    assert notice.notice.severity == "error"
    assert notice.notice.title == "The model didn't answer in time"
    assert notice.notice.text.endswith("Nothing in this chat was changed.")
    labels = [b.label for b in notice.buttons]
    assert labels == ["Retry", "Retry with another model", "Show details"]
    assert [i["model_id"] for i in notice.buttons[1].items] == ["gpt-other"]
    (group,) = _groups(chat)
    assert group.header.label.startswith("Stopped after 1 step")

    notice.buttons[2].clicks += 1
    assert notice.details.visible and "60 s" in notice.details.object
    chat._retry(
        NoticeAction("Retry with another model", "retry_with"),
        _error(chat),
        {"model_id": "gpt-other"},
    )
    assert chat.model_id == "gpt-other"


def _error(chat):
    return next(m for m in chat.state.messages.values() if m.kind == "error")


# ----------------------------------------------------------------------
# The chat bar, the outline and the scope chip
# ----------------------------------------------------------------------


def test_the_bar_says_how_many_answers_and_when():
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    today = now - timedelta(hours=1)
    assert answers_meta(1, today, False, now).startswith("1 answer · today ")
    assert answers_meta(3, None, True, now) == "3 answers · working"
    assert answers_meta(0, None, False, now) == ""


def test_the_title_is_renamed_in_place():
    import panel_material_ui as pmui

    renamed = []
    bar = ChatBar(pmui.Button(label="Make a dashboard"), on_rename=renamed.append, title="Old")
    assert bar.rename.visible
    bar.start_rename()
    assert bar.field.visible and not bar.heading.visible and bar.field.value == "Old"
    bar.field._process_events({"value_input": "New title"})
    bar.field.param.trigger("enter_pressed")
    assert renamed == ["New title"] and bar.heading.visible and not bar.field.visible
    bar.editable = False
    assert not bar.rename.visible


def test_the_outline_lists_answers_and_reports_the_one_picked():
    picked = []
    outline = ChatOutline(on_pick=picked.append)
    outline.items = [{"label": "Capacity", "key": "a"}]
    # One answer needs no outline.
    assert not outline.__panel__().visible
    outline.items = [{"label": "Capacity", "key": "a"}, {"label": "Makers", "key": "b"}]
    outline.active = 1
    assert outline.__panel__().visible and outline.list.active == (1,)
    outline.list.active = (0,)
    assert picked == [{"label": "Capacity", "key": "a"}] and outline.active == 0


def test_the_scope_chip_adds_and_takes_out_data():
    changes = []
    turbines, windfarm = DataChip("t", "turbines"), DataChip("w", "windfarm")
    chip = ScopeChip(on_change=changes.append, scope=[turbines], offered=[turbines, windfarm])
    assert chip.button.label == "turbines" and chip.button.visible
    chip.highlighted = True
    assert "boxShadow" in chip.button.sx
    chip._picked({"chip": "w"})
    assert changes[-1] == [turbines, windfarm] and not chip.highlighted
    chip._picked({"chip": "t"})
    assert changes[-1] == []
    chip._picked({"chip": None})
    assert changes[-1] == []
    assert not ScopeChip().button.visible
