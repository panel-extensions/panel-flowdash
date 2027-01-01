"""The chat page: "What I did" in plain words, notices, a failed run's Retry, a waiting question, and its chrome."""

import pathlib
from datetime import UTC, datetime, timedelta

import panel as pn
import pytest
from panel.tests.util import async_wait_until
from panel_agents import AgentChat, NoticeStack, RunState, events as ev
from panel_agents.components import step_list as pa_step_list

from panel_flowdash.agent.chrome import TOOL_LABELS
from panel_flowdash.agent.step_text import (
    NOTICE_ACTIONS,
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
from panel_flowdash.ui.chat_page import (
    ChatBar,
    ChatOutline,
    ScopeChip,
    answers_meta,
)
from panel_flowdash.ui.chat_steps import (
    INCOMPLETE_ARGS,
    AnswerChat,
    Notice,
    WhatIDid,
    step_data,
    use_what_i_did,
)

STEP_LIST_SOURCE = pathlib.Path(pa_step_list.__file__).with_suffix(".jsx")


@pytest.fixture(autouse=True)
def _restore_registries():
    saved = [(registry, dict(registry)) for registry in (STEP_TEXT, NOTICES, NOTICE_ACTIONS)]
    yield
    for registry, before in saved:
        registry.clear()
        registry.update(before)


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


def _row(chat, nid):
    """The row *nid* of the notice stack above the chat's input, or None."""
    return next((i for i in chat.notices.items if i["id"] == nid), None)


def _click(chat, nid, action, item=None, **msg):
    row = _row(chat, nid)
    chat.notices._handle_msg(
        {"type": "action", "id": nid, "action": action, "item": item, "rev": row["rev"], **msg}
    )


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


def test_adding_or_changing_a_query_node_is_a_step_that_ran_sql():
    sql = "SELECT 1"
    added = describe(
        _state_call("add_node", {"component": "Test/sql", "name": "q", "config": {"sql": sql}})
    )
    assert (added.title, added.detail, added.sql) == ("Ran a query", "as q", sql)
    changed = describe(_state_call("set_config", {"name": "q", "config": {"sql": sql}}))
    assert (changed.title, changed.summary, changed.sql) == ("Changed q", "", sql)
    assert describe(_state_call("set_config", {"name": "q", "config": {"x": 1}})).sql == ""


def test_an_undescribed_tool_falls_back_on_its_label_then_its_name():
    assert describe(_state_call("get_report", {})).title == "Read the report"
    assert describe(_state_call("frobnicate_rows", {})).title == "Frobnicate rows"


_STEP_ARGS = {
    "name": "q",
    "node": "q",
    "source": "a.x",
    "target": "b.y",
    "component": "Views/kpi",
    "command": "refresh",
    "title": "Sales",
    "template": "flowdash:kpis",
    "column": "region",
    "field": "limit",
    "nodes": ["a", "b"],
    "settings": {"theme": "dark"},
}


@pytest.mark.parametrize("status", ["failed", "denied", "stopped"])
@pytest.mark.parametrize(
    "tool",
    sorted({*STEP_TEXT, *TOOL_LABELS, "frobnicate_rows"}),
)
def test_a_step_that_did_not_finish_says_what_it_could_not_do(tool, status):
    call = _state_call(
        tool, dict(_STEP_ARGS), None, "failed" if status != "stopped" else "running"
    )
    if status == "denied":
        call.status = "denied"
    label = step_data(call, live=status != "stopped")["label"]
    first, verb, *_ = label.split()
    assert first == "Couldn't" and not verb.endswith("ing"), label
    assert verb == verb.lower(), label


@pytest.mark.parametrize(
    ("args", "label"),
    [
        ({"component": "Test/sql", "config": {"sql": "SELECT 1"}}, "Couldn't run the query"),
        ({"component": "Sources/table"}, "Couldn't look at table"),
        ({"component": "Views/kpi"}, "Couldn't draw kpi"),
        ({"component": "Transforms/filter"}, "Couldn't shape the data with filter"),
        ({"component": "Widgets/select"}, "Couldn't add select"),
    ],
    ids=["sql", "sources", "views", "transforms", "other"],
)
def test_a_node_that_could_not_be_added_says_what_kind_it_was(args, label):
    call = _state_call("add_node", {"name": "q", **args}, None, "failed")
    assert step_data(call)["label"] == label


def test_a_host_words_what_its_step_could_not_do():
    register_step_text(
        {
            "add_metric": lambda args, _result: StepText(
                f"Used the metric {args['metric']}",
                running=f"Reading the metric {args['metric']}",
                failed=f"Couldn't read the metric {args['metric']}",
            ),
            "list_tables": StepText("Listed the tables", running="Listing the tables"),
        }
    )
    metric = _state_call("add_metric", {"metric": "transactions"}, None, "failed")
    assert step_data(metric)["label"] == "Couldn't read the metric transactions"
    # Without its own wording the step says it from the tool's name, never from the gerund.
    tables = _state_call("list_tables", {}, None, "failed")
    assert step_data(tables)["label"] == "Couldn't list tables"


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
    assert (
        describe(_state_call("run_sql", {"name": "x", "sql": "S"}, None, "running")).running
        == "Running a query"
    )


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
    view = group.view
    assert len(view.steps) == 2
    assert (view.summary, view.duration, view.status) == (
        "looked at turbines, drew a chart",
        3.6,
        "success",
    )
    assert not group.open and not view.open
    # No usage line under the answer, and no row per call in the feed.
    assert all(not m.footer_objects for m in chat._messages.values())
    assert not any("ToolCallCard" in type(v).__name__ for v in chat._views.values())

    view._handle_msg({"type": "toggle", "open": True})
    assert group.open and view.open
    assert [(s["label"], s.get("detail")) for s in view.steps] == [
        ("Looked at turbines", "as t"),
        ("Drew capacity timeline", "as v"),
    ]
    assert view.model_label == "gpt-test · 1 model call"
    assert len(view.model_calls) == 1 and "50 in" in view.model_calls[0]


def test_a_runs_steps_fold_into_one_block_across_its_messages_and_stay_out_of_the_feed():
    events = _run(
        calls=[
            _call("r1", "c1", "add_node", {"component": "Sources/turbines", "name": "t"}),
            [
                ev.TextMessageStart(
                    message_id="mid", role="assistant", run_id="r1", timestamp=0.5
                ),
                ev.TextMessageContent(
                    message_id="mid", delta="Now the KPI.", run_id="r1", timestamp=0.5
                ),
                ev.TextMessageEnd(message_id="mid", run_id="r1", timestamp=0.5),
            ],
            _model("r1", "r1-m2", at=0.6),
            _call("r1", "c2", "add_node", {"component": "Views/kpi", "name": "k"}),
        ]
    )
    state, chat = _chat(events)
    (group,) = _groups(chat)
    # The message between them does not split the run's steps, and a lone step folds too.
    assert [type(c).__name__ for c in group.calls] == [
        "ModelCallState",
        "ToolCallState",
        "ModelCallState",
        "ToolCallState",
    ]
    assert chat.step_group is WhatIDid and group.message in chat.feed.objects

    group.toggle()
    assert group.open
    # A later event regroups the chat; the open block lists the steps itself, so their own
    # messages stay out of the feed.
    state.apply_many(
        [
            ev.TextMessageStart(message_id="late", role="assistant", run_id="r1", timestamp=4.0),
            ev.TextMessageContent(
                message_id="late", delta="One more thing.", run_id="r1", timestamp=4.0
            ),
            ev.TextMessageEnd(message_id="late", run_id="r1", timestamp=4.0),
        ]
    )
    shown = [m for m in chat.feed.objects if m.visible]
    assert not any(
        id(call) in chat._messages and chat._messages[id(call)] in shown for call in group.calls
    )

    _, single = _chat(_run(calls=[_call("r1", "c1", "add_node", {"component": "Views/kpi"})]))
    (lone,) = _groups(single)
    assert len(lone.tool_calls) == 1


def test_a_failed_step_stays_in_sight_and_says_it_was_fixed():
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
    # The closed block keeps the failed step in sight with its reason.
    assert not group.open
    assert group.view.note == "1 failed and was fixed" and group.view.status == "failed"
    failed = group.view.steps[0]
    assert failed["label"] == "Couldn't connect a to b"
    assert failed["error"] == "Refused: no port x."
    assert failed["note"] == "Retried in a later step, which succeeded."
    assert failed["details"].startswith("connect\n") and '"source": "a.x"' in failed["details"]


def test_a_steps_details_show_its_arguments_with_secrets_masked():
    state = RunState(flush_interval=0)
    state.apply_many(
        _call(
            "r1",
            "c1",
            "add_node",
            {"component": "Sources/api", "name": "s", "config": {"api_key": "sk-live-123"}},
        )
    )
    details = step_data(state.tool_calls["c1"])["details"]
    assert details.startswith("add_node\n") and '"name": "s"' in details
    assert "sk-live-123" not in details


class _Opaque:
    def __str__(self):
        return "postgresql://ada:hunter22@db/x"


_SQL_SECRET = "SELECT * FROM read_csv('s3://bucket/x.csv', s3_secret_access_key='hunter22')"


@pytest.mark.parametrize(
    "tool, args",
    [
        ("add_node", {"config": {"headers": {"Cookie": "session=hunter22"}}}),
        ("add_node", {"config": {"nested": [{"private_key": "hunter22"}]}}),
        ("add_node", {"config": {"url": "postgresql://ada:hunter22@db/x"}}),
        ("add_node", {"config": {"note": "Authorization: Bearer hunter22"}}),
        ("add_node", {"component": "Sources/api", "config": {"apiKey": "hunter22"}}),
        ("add_node", {"config": {"urls": {"postgresql://ada:hunter22@db/x": "main"}}}),
        ("add_node", {"config": {"nested": [{"Authorization: Bearer hunter22": 1}]}}),
        ("add_node", {"config": {"headers": {"Cookie: session=hunter22": "x"}}}),
        ("add_node", {"config": {"keys": {"s3_secret_access_key='hunter22'": 1}}}),
        ("add_node", {"config": {"note": "s3_secret_access_key='hunter22'"}}),
        ("add_node", {"config": {"note": "Cookie: session=hunter22"}}),
        ("run_sql", {"sql": "SELECT * FROM postgres_scan('postgresql://ada:hunter22@db/x', 't')"}),
        ("run_sql", {"sql": _SQL_SECRET}),
    ],
)
@pytest.mark.parametrize("finished", [False, True])
def test_no_credential_reaches_the_step_data(tool, args, finished):
    register_step_text(
        {
            "run_sql": lambda args, result: StepText(
                "Ran a query", running="Running a query", sql=args.get("sql", "")
            )
        }
    )
    state = RunState(flush_interval=0)
    state.apply_many(_call("r1", "c1", tool, args, result="ok" if finished else None))
    step = step_data(state.tool_calls["c1"], live=not finished)
    assert "hunter22" not in repr(step)
    if tool == "run_sql":
        assert "code" not in step


@pytest.mark.parametrize("plain", [False, True])
def test_previews_cut_short_are_derived_from_safe_arguments(plain):
    url = "postgresql://ada:hunter22@db/x"
    cut = len("Title ") + url.index("@")
    register_step_text(
        {
            "set_title": lambda args, result: StepText(
                f"Titled {args['title'][:cut]}", summary=f"named it {args['title'][:cut]}"
            )
        }
    )
    state = RunState(flush_interval=0)
    state.apply_many(_run(calls=[_call("r1", "c1", "set_title", {"title": f"Title {url}"})]))
    if plain:
        chat = AgentChat(state, step_group=WhatIDid)
        use_what_i_did(chat)
    else:
        chat = AnswerChat(state, layout="document")
    (group,) = _groups(chat)
    assert "hunter22" not in _shown(group)
    assert group.view.summary.startswith("named it")


def _shown(group):
    return repr(dict(group.view.param.values()))


@pytest.mark.parametrize("plain", [False, True])
@pytest.mark.parametrize("end", ["finish", "cancel", "truncated"])
def test_streaming_arguments_show_nothing_until_they_are_complete(plain, end):
    import json

    register_step_text(
        {
            "run_sql": lambda args, result: StepText(
                f"Queried {args.get('sql', '')[:40]}", running="Running a query", sql=args["sql"]
            )
        }
    )
    sql = "SELECT * FROM postgres_scan('postgresql://ada:hunter22@db/x', 't')"
    text = json.dumps({"sql": sql})
    cut = text.index("@")
    state = RunState(flush_interval=0)
    state.apply_many(_run(finished=False))
    state.apply(ev.ToolCallStart(tool_call_id="c1", tool_name="run_sql", run_id="r1", timestamp=0))
    if plain:
        chat = AgentChat(state, step_group=WhatIDid)
        use_what_i_did(chat)
    else:
        chat = AnswerChat(state, layout="document")
    (group,) = _groups(chat)
    for delta in (text[: cut - 3], text[cut - 3 : cut]):
        state.apply(ev.ToolCallArgs(tool_call_id="c1", delta=delta, run_id="r1", timestamp=0))
        shown = _shown(group)
        assert "hunter22" not in shown and "postgres_scan" not in shown
        (step,) = group.view.steps
        assert step["label"] == "Run sql…" and step["details"] == "run_sql"
        assert "code" not in step and "detail" not in step
    if end == "cancel":
        state.apply(ev.RunError(message="Stopped", code="cancelled", run_id="r1", timestamp=1))
        (step,) = group.view.steps
        assert step["status"] == "stopped" and step["details"] == "run_sql"
        assert "hunter22" not in _shown(group) and "postgres_scan" not in _shown(group)
        return
    if end == "truncated":
        # The model ends the call with its arguments cut inside the URL.
        state.apply(ev.ToolCallEnd(tool_call_id="c1", run_id="r1", timestamp=0))
        (step,) = group.view.steps
        assert step["label"] == "Run sql…" and step["details"] == "run_sql"
        assert "hunter22" not in _shown(group) and "postgres_scan" not in _shown(group)
        state.apply_many(
            [
                ev.ToolCallResult(
                    tool_call_id="c1",
                    content=f"Invalid arguments: {text[:cut]}",
                    is_error=True,
                    run_id="r1",
                    timestamp=0.1,
                ),
                ev.RunFinished(run_id="r1", timestamp=2.0),
            ]
        )
        (step,) = group.view.steps
        assert step["status"] == "failed" and step["details"] == "run_sql"
        assert step["error"] == INCOMPLETE_ARGS
        assert "hunter22" not in _shown(group) and "postgres_scan" not in _shown(group)
        return
    state.apply_many(
        [
            ev.ToolCallArgs(tool_call_id="c1", delta=text[cut:], run_id="r1", timestamp=0),
            ev.ToolCallEnd(tool_call_id="c1", run_id="r1", timestamp=0),
        ]
    )
    assert "hunter22" not in _shown(group)
    state.apply_many(
        [
            ev.ToolCallResult(tool_call_id="c1", content="ok", run_id="r1", timestamp=0.1),
            *_answer("r1", "Done."),
            ev.RunFinished(run_id="r1", timestamp=2.0),
        ]
    )
    assert "hunter22" not in _shown(group)
    clean = "SELECT * FROM turbines"
    state2 = RunState(flush_interval=0)
    state2.apply_many(_call("r2", "c2", "run_sql", {"sql": clean}))
    assert step_data(state2.tool_calls["c2"], live=False)["code"] == clean


def test_an_opaque_argument_is_named_by_its_type_rather_than_its_text():
    state = RunState(flush_interval=0)
    state.apply_many(_call("r1", "c1", "add_node", {"name": "s"}))
    state.tool_calls["c1"].args = {"name": "s", "engine": _Opaque()}
    details = step_data(state.tool_calls["c1"])["details"]
    assert '"engine": "<_Opaque>"' in details and "hunter22" not in details


def test_ordinary_sql_is_offered_whole_for_copying():
    register_step_text(
        {"run_sql": lambda args, result: StepText("Ran a query", sql=args.get("sql", ""))}
    )
    sql = "SELECT state, SUM(capacity) AS total\nFROM turbines\nGROUP BY state\n" + "-- x\n" * 200
    state = RunState(flush_interval=0)
    state.apply_many(_call("r1", "c1", "run_sql", {"sql": sql}))
    step = step_data(state.tool_calls["c1"], live=False)
    assert step["code"] == sql and step["code_label"] == "Copy the SQL"


def _ask_events(run="r1", cid="q1"):
    return [
        ev.ToolCallStart(tool_call_id=cid, tool_name="ask_user", run_id=run, timestamp=0.5),
        ev.ToolCallEnd(tool_call_id=cid, run_id=run, timestamp=0.5),
        ev.QuestionAsked(
            tool_call_id=cid,
            tool_name="ask_user",
            questions=[{"header": "Year", "question": "Which year?", "options": []}],
            run_id=run,
            timestamp=0.5,
        ),
    ]


@pytest.mark.parametrize("plain", [False, True])
def test_a_question_keeps_its_own_card_beside_the_compact_steps(plain):
    events = _run(
        calls=[
            _call("r1", "c1", "add_node", {"component": "Sources/turbines", "name": "t"}),
            _ask_events(),
        ],
        finished=False,
    )
    state = RunState(flush_interval=0)
    state.apply_many(events)
    if plain:
        chat = AgentChat(state, step_group=WhatIDid)
        use_what_i_did(chat)
    else:
        chat = AnswerChat(state, layout="document")
    (group,) = _groups(chat)
    assert [c.tool_call_id for c in group.tool_calls] == ["c1"]
    question = state.tool_calls["q1"]
    assert chat._messages[id(question)].visible
    state.answer_question("q1", [{"header": "Year", "custom_answer": "2020"}])
    assert question.question.answers and chat._messages[id(question)].visible
    assert [c.tool_call_id for c in group.tool_calls] == ["c1"]


def test_a_docked_question_keeps_the_docks_placeholder_while_the_answer_runs():
    state, chat = _chat(_run(calls=[_ask_events()], finished=False), callback=lambda text: None)
    assert chat.pending_dock.answering == "q1"
    widget = chat.feed._widget
    assert widget.loading and widget.placeholder not in (
        chat.waiting_placeholder,
        chat.approval_placeholder,
    )
    state.answer_question("q1", [{"header": "Year", "custom_answer": "2020"}])
    assert widget.placeholder == chat.waiting_placeholder


def test_the_drawer_offers_only_the_notice_actions_it_can_carry_out():
    from panel_flowdash.agent.step_text import register_notice_action

    done = []
    register_notice_action("open_table", lambda arguments, **kw: done.append(arguments))
    register_chat_notice(
        "list_tables",
        lambda args, result: ChatNotice(
            "info",
            "Outside the scope",
            actions=(
                NoticeAction("Add it", "add_to_scope", {"chip": {"id": "t"}}, primary=True),
                NoticeAction("Open t", "open_table", {"table": "t"}),
                NoticeAction("Ask in a new chat", "new_chat", {"question": "q"}),
                NoticeAction("Ask by state", "ask", {"question": "By state?"}),
            ),
        ),
    )
    state = RunState(flush_interval=0)
    state.apply_many(_run(calls=[_call("r1", "c1", "list_tables", {})]))
    chat = AgentChat(state, step_group=WhatIDid)
    use_what_i_did(chat)
    (group,) = _groups(chat)
    (shown,) = group.view.notices
    assert "actions" not in shown
    (view,) = group.notice_views
    assert [a.label for a in view.notice.actions] == ["Open t", "Ask by state"]
    view.on_stack_action(view.notice.actions[0], None)
    assert done == [{"table": "t"}]


def test_a_drawer_chat_tells_its_owner_when_a_steps_notices_change():
    register_chat_notice(
        "list_tables",
        lambda args, result: ChatNotice(
            "info", "More", actions=(NoticeAction("Open", "details"),)
        ),
    )
    state = RunState(flush_interval=0)
    chat = AgentChat(state, step_group=WhatIDid)
    told = []
    use_what_i_did(chat, lambda: told.append(True))
    state.apply_many(_run(calls=[_call("r1", "c1", "list_tables", {})]))
    assert told
    (group,) = _groups(chat)
    assert [v.notice.title for v in group.notice_views] == ["More"]


def test_a_read_only_drawer_does_not_ask_a_notices_question(monkeypatch):
    register_chat_notice(
        "list_tables",
        lambda args, result: ChatNotice(
            "info", "More", actions=(NoticeAction("Ask", "ask", {"question": "By state?"}),)
        ),
    )
    state = RunState(flush_interval=0)
    state.apply_many(_run(calls=[_call("r1", "c1", "list_tables", {})]))
    chat = AgentChat(state, step_group=WhatIDid, readonly=True)
    use_what_i_did(chat)
    scheduled = []
    monkeypatch.setattr(pn.state, "execute", lambda *a, **kw: scheduled.append(a))
    (group,) = _groups(chat)
    (view,) = group.notice_views
    view.on_stack_action(view.notice.actions[0], None)
    assert scheduled == []


def test_a_plain_chat_folds_a_refused_step_into_what_i_did_with_its_reason():
    # The dashboard drawer's AgentChat: a refused call is a row of the block, not a card of its own.
    from panel_flowdash.agent.steps import mark_refusals

    state = RunState(flush_interval=0)
    mark_refusals(state)
    state.apply_many(
        _run(
            calls=[
                _call("r1", "c1", "remove_node", {"name": "t"}, "Refused: t is locked."),
                _call("r1", "c2", "add_node", {"component": "Views/kpi", "name": "k"}),
            ]
        )
    )
    chat = AgentChat(state, step_group=WhatIDid)
    use_what_i_did(chat)
    (group,) = _groups(chat)
    assert [c.tool_call_id for c in group.tool_calls] == ["c1", "c2"]
    assert not any(chat._messages[id(c)].visible for c in group.calls if id(c) in chat._messages)
    refused = group.view.steps[0]
    assert (refused["status"], refused["error"]) == ("failed", "Refused: t is locked.")
    assert group.view.note == "1 failed" and not group.view.show_trace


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
    view = group.view
    assert view.summary == "" and len(view.steps) == 2
    assert group.open and view.placeholder and view.status == "running"
    # The browser counts the time up from when the run started.
    assert view.started == 0.0 and view.duration is None
    running = view.steps[-1]
    assert running["label"] == "Add kpi…" and running["started"] == 0.0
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
    assert not view.placeholder and not group.open
    assert view.summary == "looked at turbines, drew a chart" and view.status == "success"
    assert view.started is None and view.duration == 2.0
    assert not widget.loading and widget.placeholder == "Ask the agent…"


async def test_a_question_asked_while_answering_waits_and_is_asked_after():
    asked = []
    state, chat = _chat(_run(finished=False), callback=lambda text: asked.append(text))
    await chat.submit("And by state?")
    assert chat.queued == ["And by state?"] and asked == []
    # It waits as the stack's "Next: …" row, whose dismiss button would cancel it.
    assert [i["title"] for i in chat.notices.items] == ["Next: And by state?"]
    state.apply_many([*_answer("r1", "Done."), ev.RunFinished(run_id="r1", timestamp=2.0)])
    await async_wait_until(lambda: bool(asked))
    assert asked == ["And by state?"]
    assert chat.queued == [] and not chat.notices.items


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
    # The answer keeps a one-line marker, without the text or the buttons.
    (marker,) = group.view.notices
    assert marker == {"severity": "info", "title": notice.notice.title, "icon": "filter_alt"}
    # The notice itself, with its actions, is in the stack above the input.
    row = _row(chat, "answer:c1")
    assert row["group"] == "needs_you" and row["text"] == notice.notice.text
    assert row["actions"] == [{"label": "Add windfarm to this chat", "variant": "outlined"}]
    _click(chat, "answer:c1", 0)
    assert handled == [("add_to_scope", "r1")]

    for forged in [
        {"action": 1},
        {"action": -1},
        {"action": "0"},
        {"action": False},
        {"action": 0, "rev": "stale"},
        {"action": 0, "id": "answer:c2"},
    ]:
        _click(chat, "answer:c1", **forged)
    assert handled == [("add_to_scope", "r1")]


async def test_an_answers_notices_leave_the_stack_when_the_next_question_is_asked():
    register_chat_notice("list_tables", lambda args, result: ChatNotice("info", "Outside"))
    _, chat = _chat(_run(calls=[_call("r1", "c1", "list_tables", {})]), callback=lambda text: None)
    assert _row(chat, "answer:c1")["title"] == "Outside"
    await chat.submit("And by state?")
    assert _row(chat, "answer:c1") is None
    (group,) = _groups(chat)
    assert [m["title"] for m in group.view.notices] == ["Outside"]


def test_a_notice_hook_gets_the_call_id_run_id_and_feed():
    seen = []

    def notice(args, result, tool_call_id=None, run_id=None, feed=None):
        seen.append((tool_call_id, run_id, feed))
        return ChatNotice("info", "Refused")

    register_chat_notice("run_sql", notice)
    feed = object()
    _, chat = _chat(_run(calls=[_call("r1", "c1", "run_sql", {})]), notice_feed=feed)
    (group,) = _groups(chat)
    assert [n.notice.title for n in group.notice_views] == ["Refused"]
    assert seen and set(seen) == {("c1", "r1", feed)}


def test_a_notice_hook_for_a_call_in_a_child_run_gets_the_top_level_run():
    seen = []

    def notice(args, result, tool_call_id=None, run_id=None):
        seen.append((tool_call_id, run_id))
        return ChatNotice("info", "Refused")

    register_chat_notice("run_sql", notice)
    events = _run(
        calls=[
            [ev.RunStarted(run_id="child", parent_run_id="r1", timestamp=0.5)],
            _call("child", "c1", "run_sql", {}),
            [ev.RunFinished(run_id="child", timestamp=0.9)],
        ]
    )
    _, chat = _chat(events)
    (group,) = _groups(chat)
    assert [n.notice.title for n in group.notice_views] == ["Refused"]
    assert set(seen) == {("c1", "r1")}


@pytest.mark.parametrize(
    ("notice", "title"),
    [
        (lambda args, result: ChatNotice("info", "Old"), "Old"),
        (lambda args, result, run_id=None: ChatNotice("info", f"Old {run_id}"), "Old r1"),
        (
            lambda args, result, **kwargs: ChatNotice("info", f"Old {sorted(kwargs)}"),
            "Old ['feed', 'run_id', 'tool_call_id']",
        ),
    ],
    ids=["args-and-result", "run-id-only", "kwargs"],
)
def test_a_notice_hook_gets_only_the_keywords_it_takes(notice, title):
    register_chat_notice("run_sql", notice)
    _, chat = _chat(_run(calls=[_call("r1", "c1", "run_sql", {})]), notice_feed="feed")
    (group,) = _groups(chat)
    (view,) = group.notice_views
    assert view.notice.title == title


def test_two_sessions_with_the_same_refusal_get_their_own_notices():
    refusals = {"alice-c1": "Not allowed for alice", "bob-c1": "Not allowed for bob"}
    register_chat_notice(
        "run_sql",
        lambda args, result, tool_call_id=None: ChatNotice("warning", refusals[tool_call_id]),
    )
    titles = {}
    for session in ("alice", "bob"):
        call = _call("r1", f"{session}-c1", "run_sql", {"sql": "SELECT 1"}, "Refused")
        _, chat = _chat(_run(calls=[call]))
        (group,) = _groups(chat)
        titles[session] = [v.notice.title for v in group.notice_views]
    assert titles == {"alice": ["Not allowed for alice"], "bob": ["Not allowed for bob"]}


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
    # The feed keeps a marker; the actions are in the stack above the input.
    (marker,) = notice.__panel__().notices
    assert marker["title"] == notice.notice.title and "actions" not in marker
    nid = "answer:failed:r1"
    shown = _row(chat, nid)
    assert shown["severity"] == "error" and shown["group"] == "needs_you"
    assert [a["label"] for a in shown["actions"]] == [
        "Retry",
        "Retry with another model",
        "Show details",
    ]
    assert shown["actions"][1]["menu"] == ["gpt-other"]
    # Show details opens in the browser, without a round trip.
    assert shown["actions"][2]["details"] and "60 s" in shown["details"]
    (group,) = _groups(chat)
    assert (group.view.status, group.view.duration, len(group.view.steps)) == ("stopped", 3.0, 1)

    for forged in [
        {"action": 3},
        {"action": True},
        {"action": 1},
        {"action": 2},
        {"action": 1, "item": 1},
        {"action": 1, "item": -1},
        {"action": 1, "item": "0"},
        {"action": 1, "item": False},
    ]:
        _click(chat, nid, **forged)
    assert asked == [] and chat.model_id == "gpt-test"

    _click(chat, nid, 1, 0)
    assert chat.model_id == "gpt-other"
    chat.model_id = "gpt-test"
    chat._retry(
        NoticeAction("Retry with another model", "retry_with"),
        _error(chat),
        {"model_id": "gpt-other"},
    )
    assert chat.model_id == "gpt-other"


@pytest.mark.parametrize("then", ["kept", "replaced", "retired"])
async def test_a_retry_is_asked_only_while_the_chat_still_shows_the_failed_answer(
    monkeypatch, then
):
    asked, scheduled = [], []
    monkeypatch.setattr(
        pn.state, "execute", lambda callback, schedule="auto": scheduled.append(callback)
    )
    _, chat = _chat(_run(error="Boom", question="Question from A"), callback=asked.append)
    _click(chat, "answer:failed:r1", 0)
    (retry,) = scheduled
    # E.g. another workspace's runs, between the click and the scheduled ask.
    if then == "replaced":
        chat.state.param.update(runs={}, items=[], messages={})
    elif then == "retired":
        chat.retire()
    await retry()
    assert asked == (["Question from A"] if then == "kept" else [])


def test_a_read_only_chat_offers_no_retry_and_asks_nothing():
    _, chat = _chat(
        _run(error="Boom"), readonly=True, models=["gpt-test", "gpt-other"], model_id="gpt-test"
    )
    (notice,) = [v for v in chat._views.values() if isinstance(v, Notice)]
    assert [a.label for a in notice.notice.actions] == ["Show details"]
    questions = len(chat.state.messages)
    chat._retry(NoticeAction("Retry", "retry"), _error(chat))
    chat.notice_action(NoticeAction("Ask", "ask", {"question": "And by state?"}), "r1")
    assert len(chat.state.messages) == questions


async def test_a_read_only_chat_never_adds_a_question():
    state, chat = _chat(_run(), readonly=True)
    before = len(state.messages)
    await chat.submit("And by state?")
    assert len(state.messages) == before and chat.queued == []


def test_a_tool_error_saying_succeeded_is_not_read_as_fixed():
    _, chat = _chat(
        _run(
            calls=[
                _call(
                    "r1",
                    "c1",
                    "connect",
                    {"source": "a.x", "target": "b.y"},
                    "The connection succeeded but the query failed.",
                    failed=True,
                )
            ]
        )
    )
    (group,) = _groups(chat)
    assert group.view.note == "1 failed"


async def test_a_notice_pointing_at_the_scope_highlights_it_until_the_next_question():
    register_chat_notice(
        "list_tables",
        lambda args, result: ChatNotice("info", "Outside the scope", highlight_scope=True),
    )
    _, chat = _chat(_run(calls=[_call("r1", "c1", "list_tables", {})]), callback=lambda text: None)
    assert chat.scope_notice
    await chat.submit("And by state?")
    assert not chat.scope_notice


_HOSTILE = "<img src=x onerror=alert(1)> <script>alert(2)</script> *x*"


def _assert_inert(text):
    assert "<img" not in text and "<script" not in text and "<em>" not in text
    assert "&lt;img" in text and "&lt;script" in text


def test_model_host_and_user_text_render_as_text():
    register_step_text({"list_tables": StepText(_HOSTILE, detail=_HOSTILE)})
    register_chat_notice(
        "list_tables", lambda args, result: ChatNotice("warning", _HOSTILE, _HOSTILE)
    )
    events = [
        *_run(calls=[_call("r1", "c1", "list_tables", {})], finished=False, question=_HOSTILE),
        *_answer("r1", _HOSTILE),
        ev.RunFinished(run_id="r1", timestamp=3.6),
        *_run("r2", error=_HOSTILE),
    ]
    state, chat = _chat(events, models=["gpt-test"], model_id="gpt-test")
    group = next(g for g in _groups(chat) if g.run_id == "r1")
    group.toggle()
    # The steps and notices travel as data, which the component renders as text.
    (step,) = group.view.steps
    assert step["label"] == _HOSTILE and step["detail"] == _HOSTILE
    (notice,) = group.view.notices
    assert notice["title"] == _HOSTILE
    (failed,) = [v for v in chat._views.values() if isinstance(v, Notice)]
    assert failed.__panel__().notices[0]["title"] == "The answer stopped with an error"
    assert _row(chat, "answer:failed:r2")["details"] == _HOSTILE
    assert "dangerouslySetInnerHTML" not in pa_step_list.StepList._bundle.read_text(
        encoding="utf-8"
    )
    # The stack above the input, the queued question's row included, renders text as text too.
    assert "dangerouslySetInnerHTML" not in NoticeStack._bundle.read_text(encoding="utf-8")
    if STEP_LIST_SOURCE.exists():
        assert "dangerouslySetInnerHTML" not in STEP_LIST_SOURCE.read_text(encoding="utf-8")
    answer = chat._messages[id(state.messages["r1-a"])].object
    _assert_inert(answer._transform_object(answer.object)["object"].replace("&amp;", "&"))
    bar = ChatBar(make=pn.ui.Button(label="Make"), title=_HOSTILE)
    _assert_inert(bar.heading.object)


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


def test_find_sits_after_the_privacy_badge_and_before_make():
    find = pn.ui.IconButton(icon="search")
    make = pn.ui.Button(label="Make a dashboard")
    bar = ChatBar(make, find=find, privacy="Private")
    objects = bar._layout.objects
    assert bar.privacy_badge.visible and bar.privacy_badge.label == "Private"
    badge, find_at = objects.index(bar.privacy_badge), objects.index(find)
    assert isinstance(objects[badge + 1], pn.ui.HSpacer)
    assert badge + 1 < find_at == objects.index(make) - 1


def test_the_title_is_renamed_in_place():
    renamed = []
    bar = ChatBar(pn.ui.Button(label="Make a dashboard"), on_rename=renamed.append, title="Old")
    assert bar.rename.visible
    bar.start_rename()
    assert bar.field.visible and not bar.heading.visible and bar.field.value == "Old"
    bar.field._process_events({"value_input": "New title"})
    bar.field.param.trigger("enter_pressed")
    assert renamed == ["New title"] and bar.heading.visible and not bar.field.visible
    bar.editable = False
    assert not bar.rename.visible


def test_the_check_beside_the_title_field_keeps_the_new_title():
    renamed = []
    bar = ChatBar(pn.ui.Button(label="Make a dashboard"), on_rename=renamed.append, title="Old")
    assert not bar.save_title.visible
    bar.start_rename()
    assert bar.save_title.visible
    bar.field._process_events({"value_input": "New title"})
    bar.save_title.clicks += 1
    assert renamed == ["New title"] and bar.heading.visible
    assert not bar.field.visible and not bar.save_title.visible


def test_the_outline_lists_answers_and_reports_the_one_picked():
    picked = []
    outline = ChatOutline(on_pick=picked.append)
    outline.items = [{"label": "Capacity", "key": "a"}]
    # One answer needs no outline.
    assert not outline.__panel__().visible
    outline.items = [{"label": "Capacity", "key": "a"}, {"label": "Makers", "key": "b"}]
    outline.active = 1
    assert outline.__panel__().visible and outline.list.active == (1,)
    outline.list._handle_msg({"type": "click", "item": 0})
    assert picked == [{"label": "Capacity", "key": "a"}] and outline.active == 0
    # The answer already marked in view is still picked, e.g. to bring it fully into view.
    outline.list._handle_msg({"type": "click", "item": 0})
    assert len(picked) == 2


def test_the_scope_chip_uses_the_icon_of_a_single_selection():
    file = DataChip("file", "Report", kind="file", icon="description")
    quote = DataChip("part", "Opening", kind="excerpt", icon="format_quote")
    chip = ScopeChip(scope=[file])
    assert chip.button.icon == "description"
    chip.scope = [quote]
    assert chip.button.icon == "format_quote"
    chip.scope = [file, quote]
    assert chip.button.icon == "dataset"
    chip.scope = [DataChip("table", "Sales")]
    assert chip.button.icon == "dataset"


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


def test_a_settled_block_is_not_redrawn_for_later_turns_but_follows_its_own_run(monkeypatch):
    state, chat = _chat(_run(calls=[_call("r1", "c1", "add_node", {"component": "Views/kpi"})]))
    (first,) = _groups(chat)
    synced = []
    original = WhatIDid._sync

    def counting(self):
        synced.append(self)
        original(self)

    monkeypatch.setattr(WhatIDid, "_sync", counting)
    for i in range(2, 5):
        run = f"r{i}"
        state.apply_many(
            _run(run, calls=[_call(run, f"{run}-c", "add_node", {"component": "Views/kpi"})])
        )
    # Every later turn regroups the chat, which leaves the first, settled block alone.
    assert len(_groups(chat)) == 4
    assert first not in synced

    # A block whose run stops after its steps settled still shows that it stopped.
    state.apply_many(
        _run(
            "r5", calls=[_call("r5", "c5", "add_node", {"component": "Views/kpi"})], finished=False
        )
    )
    last = _groups(chat)[-1]
    assert last.view.status == "running"
    state.apply(ev.RunError(message="boom", run_id="r5", timestamp=3.0))
    assert last.view.status == "stopped"
