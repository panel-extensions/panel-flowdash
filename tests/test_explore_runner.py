"""The Explore view's own agent runner, apart from the assistant's in the drawer."""

import pytest

pytest.importorskip("pydantic_ai")

from panel_agents import ModelChoice
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash.agent.assistant import (
    EDITING,
    EXPLORE_INSTRUCTIONS,
    EXPLORE_TOOLS,
    create_explore_agent,
)
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.explore import EXPLORE_RUN_PREFIX, is_explore_run
from tests._helpers.agent import _app, _approval
from tests._helpers.exploration import _exploring, _open as _seeded
from tests._helpers.explore_runner import _adding, _gated, _open

HISTORY_RUN = "dashboard-earlier"
HISTORY_CELL = f"{HISTORY_RUN}:nodes"


def answering(text):
    async def stream(messages, info):
        yield text

    return FunctionModel(stream_function=stream, model_name="answering")


def _tools(agent):
    return {name for toolset in agent.toolsets for name in getattr(toolset, "tools", {})}


def _questions(state):
    return [m.content for m in state.items if getattr(m, "role", None) == "user"]


async def test_explore_asks_its_own_runner_with_its_own_state(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session = app._agent_session
    editor = app._editor
    explore = session.explore_runner
    assert explore is not None and explore is not session.runner
    assert explore.state is not session.runner.state
    assert session.runner.state is editor.edit_history.state
    assert editor.explore_feed.runner is explore
    assert session.runners == [session.runner, explore]


async def test_each_surface_shows_only_its_own_runs(store, monkeypatch):
    app, _ = _seeded(
        store, monkeypatch, agent=_adding("drawn"), explore_agent=_exploring("explored")
    )
    session = app._agent_session
    feed = app._editor.explore_feed
    feed.shown = True
    await session.explore_runner.run("How many are there?")
    await session.runner.run("Add a number")
    explore_run, drawer_run = session.explore_runner.run_id, session.runner.run_id
    assert is_explore_run(explore_run) and not is_explore_run(drawer_run)

    assert _questions(session.runner.state) == ["Add a number"]
    assert explore_run not in session.runner.state.runs
    feed.sync()
    assert _questions(feed.state) == ["How many are there?"]
    assert explore_run in feed.state.runs and drawer_run not in feed.state.runs
    cells = {a.artifact_id: a for a in feed.state.artifacts}
    assert set(cells) == {f"explore:{explore_run}:explored", HISTORY_CELL}
    # The drawer's request is listed, collapsed, among the turns made outside Explore.
    (drawn,) = app._editor.turns
    assert drawn.run == drawer_run
    assert cells[HISTORY_CELL].value == {"nodes": ["base"], "turns": [drawn.id]}


async def test_turns_and_versions_are_recorded_per_runner(store, monkeypatch):
    app, _ = _seeded(
        store, monkeypatch, agent=_adding("drawn"), explore_agent=_exploring("explored")
    )
    session = app._agent_session
    editor = app._editor
    await session.explore_runner.run("How many are there?")
    await session.runner.run("Add a number")
    # The Explore run made no turn of the dashboard; adding its answer does.
    (drawn,) = editor.turns
    await session.add_answer(session.explore_runner.run_id, "explored")
    drawn, added = editor.turns
    assert (added.actor, added.question) == ("agent", "How many are there?")
    assert added.run == session.explore_runner.run_id
    assert added.run.startswith(EXPLORE_RUN_PREFIX)
    assert (drawn.run, drawn.question) == (session.runner.run_id, "Add a number")
    assert editor.node_origin("explored") == added.id
    assert editor.node_origin("drawn") == drawn.id

    # The request and the added answer are a version each of the edit history, which the drawer lists.
    (artifact,) = session.runner.state.artifacts
    requests = [v for v in artifact.versions if v.actor == "agent"]
    assert [v.run_id for v in requests] == [drawn.run, added.run]
    assert all(v.metadata["op"] == "request" for v in requests)
    assert editor.undo() and [i["instance_id"] for i in editor._tile_items] == ["base", "drawn"]
    assert editor.undo() and [i["instance_id"] for i in editor._tile_items] == ["base"]

    # "How was this made?" reads each run's steps from the runner that ran it.
    assert editor._run_state(added.run) is session.explore_runner.state
    assert editor._run_state(drawn.run) is session.runner.state


async def test_explore_turns_are_told_apart_after_a_reload(store, monkeypatch):
    app, model = _seeded(
        store, monkeypatch, agent=_adding("drawn"), explore_agent=_exploring("explored")
    )
    session = app._agent_session
    await session.explore_runner.run("How many are there?")
    await session.add_answer(session.explore_runner.run_id, "explored")
    await session.runner.run("Add a number")
    app._editor.end_turn()
    app._editor.add_component("T/number", instance_id="by_hand")
    assert session.ops.save() == model.asset_id

    again = _app(store, monkeypatch, agent=_adding("drawn"), explore_agent=_exploring("explored"))
    again._load_dashboard_sync(model.asset_id)
    editor = again._editor
    feed = editor.explore_feed
    feed.shown = True
    added, drawn, by_hand = editor.turns
    # Answers are kept for the session; the one added shows as the dashboard recorded it.
    assert list(feed.state.runs) == [HISTORY_RUN, f"turn-{added.id}"]
    assert _questions(feed.state) == ["How many are there?"]
    cells = {a.artifact_id: a for a in feed.state.artifacts}
    assert set(cells) == {"node:explored", HISTORY_CELL}
    assert cells[HISTORY_CELL].value["turns"] == [drawn.id, by_hand.id]


async def test_turns_asked_before_explore_had_its_own_agent_stay_in_a_collapsed_entry(
    store, monkeypatch
):
    from panel_flowdash.turns import agent_edits

    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    editor = app._editor
    with agent_edits(run="run-old", question="An old question"):
        editor.add_component("T/number", instance_id="old")
    editor.end_agent_turns()
    feed = editor.explore_feed
    feed.shown = True
    assert list(feed.state.runs) == [HISTORY_RUN]
    (old,) = editor.turns
    cell = next(a for a in feed.state.artifacts if a.artifact_id == HISTORY_CELL)
    assert cell.value == {"nodes": [], "turns": [old.id]}
    body = feed._render(cell)
    toggle, shown = body.objects
    assert not shown.visible and shown.objects == []
    toggle.clicks += 1
    assert shown.visible
    text, nodes = shown.objects
    assert text.object == "**Ask**: An old question\n\n- Added old"
    assert nodes.objects[0].objects[0].label == "old"


async def test_without_explore_asking_the_feed_records_every_turn(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=False)
    session = app._agent_session
    feed = app._editor.explore_feed
    assert session.explore_runner is None and feed.runner is None
    assert session.runners == [session.runner]
    await session.runner.run("Add a number")
    feed.shown = True
    assert feed.chat.readonly
    (drawn,) = app._editor.turns
    assert list(feed.state.runs) == [f"turn-{drawn.id}"]


async def test_the_default_explore_agent_shares_the_assistants_model(store, monkeypatch):
    monkeypatch.setenv("FLOWDASH_AGENT_MODEL", "test")
    app, _ = _open(store, monkeypatch)
    session = app._agent_session
    explore = session.explore_runner.agent
    assert explore.name == "Explore"
    assert explore.model is not None and explore.model.model_name == "test"
    assert _tools(explore) == set(EXPLORE_TOOLS)
    assert EXPLORE_INSTRUCTIONS.splitlines()[0] in await _told(explore, session.explore_runner)
    # The assistant is told that analysis questions belong in the Explore view.
    assert EDITING.splitlines()[0] in await _told(session.runner.agent, session.runner)


async def _told(agent, runner):
    """Return the instructions *agent* is given at a run with *runner*'s deps."""
    seen = {}

    def respond(messages, info):
        seen["instructions"] = info.instructions or ""
        return ModelResponse(parts=[TextPart("ok")])

    with agent.override(model=FunctionModel(respond)):
        await agent.run("Hi", deps=runner.deps)
    return seen["instructions"]


async def test_turning_explore_off_leaves_the_assistant_as_it_was(store, monkeypatch):
    monkeypatch.setenv("FLOWDASH_AGENT_MODEL", "test")
    app, _ = _open(store, monkeypatch, explore_agent=False)
    session = app._agent_session
    assert session.explore_runner is None
    assert EDITING.splitlines()[0] not in await _told(session.runner.agent, session.runner)


async def test_an_explore_agent_passed_in_is_used_as_is(store, monkeypatch):
    mine = _adding("explored")
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=mine)
    assert app._agent_session.explore_runner.agent is mine


async def test_an_assistant_passed_in_gets_an_explore_agent_on_its_model(store, monkeypatch):
    drawer = Agent(answering("Hi"), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    app, _ = _open(store, monkeypatch, agent=drawer)
    explore = app._agent_session.explore_runner.agent
    assert explore is not drawer and explore.model is drawer.model


async def test_no_explore_agent_without_a_model(store, monkeypatch):
    drawer = Agent(None, deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    app, _ = _open(store, monkeypatch, agent=drawer)
    assert app._agent_session.explore_runner is None


async def test_the_picked_model_is_shared_by_both_surfaces(store, monkeypatch):
    models = [
        ModelChoice("fast-model", label="Fast", model=answering("fast")),
        ModelChoice("deep-model", label="Deep", model=answering("deep")),
    ]
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), agent_models=models)
    session = app._agent_session
    feed = app._editor.explore_feed
    feed.shown = True
    drawer_chat, explore_chat = session.drawer.chat, feed.chat
    assert explore_chat.runner is session.explore_runner
    drawer_chat.model_id = "deep-model"
    assert explore_chat.model_id == "deep-model"
    assert session.runner.model is session.explore_runner.model is models[1].model
    explore_chat.model_id = "fast-model"
    assert drawer_chat.model_id == "fast-model"
    assert session.runner.model is session.explore_runner.model is models[0].model


def test_the_explore_agent_reads_the_dashboard_and_adds_nodes_only():
    agent = create_explore_agent(answering("Hi"))
    assert agent.name == "Explore"
    assert _tools(agent) == set(EXPLORE_TOOLS)


async def test_the_explore_agent_is_told_which_dashboard_is_open(store, monkeypatch):
    seen = []

    async def stream(messages, info):
        seen.append(messages[0].instructions)
        yield "Fine."

    app, _ = _open(store, monkeypatch, agent=_adding("drawn"))
    session = app._agent_session
    session.explore_runner.agent = create_explore_agent(FunctionModel(stream_function=stream))
    await session.explore_runner.run("What is this?")
    assert "A dashboard is open." in seen[0]
    assert "T/number" in seen[0]


async def test_a_request_never_waits_for_itself(store, monkeypatch):
    app, _ = _open(
        store,
        monkeypatch,
        agent=_gated([("a1", None), ("a2", None)]),
        explore_agent=_adding("explored"),
    )
    await app._agent_session.runner.run("A please")
    assert [i["instance_id"] for i in app._editor._tile_items] == ["a1", "a2"]
    assert app._agent_session.edit_lock._holders == {}


def _ask_approval(state, run_id, call_id):
    from panel_agents import events as ev

    state.apply_many(
        [
            ev.RunStarted(run_id=run_id),
            ev.ToolCallStart(tool_call_id=call_id, tool_name="save_dashboard", run_id=run_id),
            ev.ToolCallEnd(tool_call_id=call_id, run_id=run_id),
            ev.ApprovalRequested(
                tool_call_id=call_id,
                tool_name="save_dashboard",
                args={},
                description="Save the dashboard. It is shared.",
                run_id=run_id,
            ),
        ]
    )


async def test_an_assistant_approval_waiting_behind_explore_shows_a_notice(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    chrome = session.chrome
    editor.explore = True
    _ask_approval(session.runner.state, "run-a", "c1")
    assert not session.drawer.open
    assert _approval(session) is not None
    assert _approval(session)["title"].startswith("Ask is waiting for your approval")
    chrome.review()
    assert not editor.explore and session.drawer.open and _approval(session) is None


async def test_an_explore_approval_left_behind_shows_a_notice(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    chrome = session.chrome
    editor.explore = True
    _ask_approval(session.explore_runner.state, "explore-a", "c2")
    # Answered in the feed while Explore is shown.
    assert _approval(session) is None
    editor.explore = False
    assert _approval(session) is not None and not session.drawer.open
    assert _approval(session)["title"].startswith("Explore is waiting for your approval")
    chrome.review()
    # In view mode the feed comes back docked in Ask, beside the dashboard.
    assert editor.feed_shown and _approval(session) is None
    assert editor.ask_docked
    session.explore_runner.state.resolve_approval("c2", False)
    editor.param.update(explore=False, ask=False)
    assert _approval(session) is None


async def test_a_run_id_given_to_the_explore_runner_still_marks_it_as_explores(store, monkeypatch):
    app, _ = _seeded(
        store, monkeypatch, agent=_adding("drawn"), explore_agent=_exploring("explored")
    )
    runner = app._agent_session.explore_runner
    await runner.run("How many are there?", run_id="mine")
    assert runner.run_id == f"{EXPLORE_RUN_PREFIX}mine"
    (turn,) = app._agent_session.explorations.exploration().editor.turns
    assert turn.run == runner.run_id


async def test_a_dismissed_approval_notice_stays_dismissed_and_counts_the_rest(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    chrome = session.chrome
    editor.explore = True
    _ask_approval(session.runner.state, "run-a", "c1")
    chrome.dismiss()
    assert _approval(session) is None
    editor.explore = False
    editor.explore = True
    assert _approval(session) is None
    # Another approval shows the notice again, counting the waiting ones it has not told of.
    _ask_approval(session.runner.state, "run-b", "c2")
    assert _approval(session) is not None
    assert _approval(session)["title"].startswith("Ask is waiting for your approval")
    _ask_approval(session.runner.state, "run-c", "c3")
    assert _approval(session)["title"].startswith("Ask is waiting for 2 approvals")


async def test_the_earlier_entry_stays_at_the_top_while_older_pages_are_hidden(store, monkeypatch):
    from panel_flowdash.turns import agent_edits

    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    editor = app._editor
    with agent_edits(run="run-old", question="An old question"):
        editor.add_component("T/number", instance_id="old")
    for i in range(4):
        editor.end_agent_turns()
        with agent_edits(run=f"explore-q{i}", question=f"Question {i}"):
            editor.add_component("T/number", instance_id=f"q{i}")
    editor.end_agent_turns()
    feed = editor.explore_feed
    feed.page_size = 2
    feed.shown = True
    runs = list(feed.state.runs)
    assert runs[0] == HISTORY_RUN and len(runs) == 3
    assert feed._earlier.label == "Show earlier requests (2 more)"
    feed.show_earlier()
    assert next(iter(feed.state.runs)) == HISTORY_RUN and len(feed.state.runs) == 5


async def test_a_drawer_run_is_never_taken_for_an_explore_question(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session = app._agent_session
    await session.runner.run("Add a number", run_id="explore-looking")
    feed = app._editor.explore_feed
    feed.shown = True
    (drawn,) = app._editor.turns
    assert drawn.run == "explore-looking"
    assert list(feed.state.runs) == [HISTORY_RUN]


async def test_the_drawer_is_ask_in_edit_mode(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    assert editor.assistant
    editor.editable = False
    editor.ask = True
    assert editor.ask_docked and not session.drawer.open
    editor.editable = True
    assert session.drawer.open and not editor.ask_docked
    session.drawer.open = False
    assert not editor.ask
    editor.ask = True
    assert session.drawer.open
    editor.editable = False
    assert editor.ask_docked and not session.drawer.open


async def test_the_drawer_opened_in_view_mode_stays_open_as_edit_mode_starts(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    editor.param.update(editable=False, ask=False)
    # Asked from the command palette; the assistant's first edit switches to edit mode.
    session.drawer.open = True
    editor.editable = True
    assert session.drawer.open and editor.ask
    # Done gives view mode back its Ask, which was off: the drawer closes and nothing docks.
    app._on_dashboard_bar_mode("view")
    assert not editor.ask and not editor.ask_docked and not session.drawer.open


async def test_the_assistant_opened_in_edit_mode_leaves_ask_in_view_mode_as_it_was(
    store, monkeypatch
):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    editor.param.update(editable=False, ask=False)
    app._on_dashboard_bar_mode("edit")
    editor.ask = True
    assert session.drawer.open
    app._on_dashboard_bar_mode("view")
    assert not editor.ask and not editor.ask_docked and not session.drawer.open
    # Docked before edit mode, Ask comes back however the assistant was left.
    editor.ask = True
    app._on_dashboard_bar_mode("edit")
    assert session.drawer.open
    session.drawer.open = False
    assert not editor.ask
    app._on_dashboard_bar_mode("view")
    assert editor.ask_docked and not session.drawer.open


async def test_ask_set_as_edit_mode_ends_is_kept(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    editor.param.update(editable=False, ask=False)
    editor.editable = True
    editor.param.update(editable=False, ask=True)
    assert editor.ask_docked and not session.drawer.open


async def test_the_drawer_opens_at_the_width_last_dragged_to(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    preferences = editor._split_view.preferences
    assert session.drawer.width == preferences.assistant_width == 360
    session.drawer.width = 480
    assert preferences.assistant_width == 480
    preferences.assistant_width = 400
    assert session.drawer.width == 400


async def test_the_drawer_keeps_to_half_the_window_beside_the_page(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    preferences, storage = editor._split_view.preferences, editor._split_view.storage
    storage.window_width = 1440
    session.drawer.width = 720
    widths = []
    for window in (1000, 700, 640, 390, 1440):
        storage.window_width = window
        widths.append(session.drawer.width)
    # At least as wide as the Ask panel can get, and as dragged on a phone, which it covers.
    assert widths == [500, 350, 320, 720, 720]
    assert preferences.assistant_width == 720


async def test_review_opens_the_drawer_in_place_of_the_docked_feed(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    chrome = session.chrome
    editor.param.update(editable=False, ask=True)
    _ask_approval(session.runner.state, "run-a", "c1")
    assert editor.ask_docked and not session.drawer.open and _approval(session) is not None
    # It is on the docked feed's composer, the one on screen, rather than floating.
    assert "approval" in editor.explore_feed.notices and "approval" not in session.drawer.notices
    chrome.review()
    assert session.drawer.open and _approval(session) is None
    assert not editor.ask and not editor.ask_docked


async def test_the_drawer_and_the_docked_feed_take_turns_in_view_mode(store, monkeypatch):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    editor.param.update(editable=False, ask=True)
    # Opened by asking from the command palette, say.
    session.drawer.open = True
    assert not editor.ask and not editor.ask_docked
    editor.ask = True
    assert editor.ask_docked and not session.drawer.open


async def test_a_drawer_taking_the_docks_place_leaves_ask_to_come_back_after_edit_mode(
    store, monkeypatch
):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session, editor = app._agent_session, app._editor
    editor.param.update(editable=False, ask=True)
    # Asked from the command palette; the assistant's first edit switches to edit mode.
    session.drawer.open = True
    assert not editor.ask
    editor.editable = True
    assert session.drawer.open and editor.ask
    app._on_dashboard_bar_mode("view")
    assert editor.ask_docked and not session.drawer.open


async def test_an_approval_waiting_as_an_add_from_the_dock_starts_edit_mode_opens_the_drawer(
    store, monkeypatch
):
    app, _ = _seeded(
        store, monkeypatch, agent=_adding("drawn"), explore_agent=_exploring("explored")
    )
    session, editor = app._agent_session, app._editor
    feed = editor.explore_feed
    editor.param.update(editable=False, ask=True)
    await session.explore_runner.run("How many are there?")
    run = session.explore_runner.run_id
    _ask_approval(session.runner.state, "run-a", "c1")
    await feed.actions.invoke("add_to_dashboard", {"exploration": run, "node": "explored"})
    assert editor.editable and editor.ask and session.drawer.open


async def test_an_explore_agent_passed_in_shows_the_configured_label_for_its_own_model(
    store, monkeypatch
):
    def agent(name):
        model = answering("Hi")
        model._model_name = name
        return Agent(model, deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])

    luna = [ModelChoice("function:luna", label="Luna")]
    app, _ = _open(
        store, monkeypatch, agent=agent("luna"), explore_agent=agent("luna"), agent_models=luna
    )
    (shown,) = app._editor.explore_feed._chat_params["models"]
    assert (shown.id, shown.label) == ("function:luna", "Luna")

    app, _ = _open(
        store, monkeypatch, agent=agent("luna"), explore_agent=agent("other"), agent_models=luna
    )
    (shown,) = app._editor.explore_feed._chat_params["models"]
    assert shown.id == "function:other" and shown.label != "Luna"


async def test_a_host_shows_and_clears_a_notice_above_the_explore_composer(store, monkeypatch):
    from panel_flowdash.agent.step_text import NOTICE_ACTIONS, ChatNotice, NoticeAction

    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    feed = app._editor.explore_feed
    feed.shown = True
    opened = []
    # As register_notice_action("open_data", ...) does, undone after the test.
    monkeypatch.setitem(
        NOTICE_ACTIONS, "open_data", lambda arguments, **kw: opened.append((arguments, kw))
    )
    feed.notices.show(
        "indexing",
        ChatNotice(
            "info",
            "Indexing 3 of 5 PDFs",
            actions=(NoticeAction("Open in Data", "open_data", {"source": "docs"}),),
        ),
    )
    chat = feed.chat
    (row,) = chat.notices.items
    assert row["id"] == "indexing" and row["group"] == "environment"
    chat.notices._handle_msg({"type": "action", "id": "indexing", "action": 0, "rev": row["rev"]})
    assert opened == [({"source": "docs"}, {"picked": None, "run_id": None, "feed": feed})]
    # Built anew, e.g. for a viewer turned editor, the chat shows the feed's notices still.
    feed._chat_key = None
    assert feed.chat is not chat and [i["id"] for i in feed.chat.notices.items] == ["indexing"]
    feed.notices.clear("indexing")
    assert not feed.chat.notices.items


@pytest.mark.parametrize("surface", ["assistant", "explore"])
async def test_an_mcp_server_to_sign_in_to_shows_above_the_composer_while_it_lasts(
    store, monkeypatch, surface
):
    from types import SimpleNamespace

    import panel_flowdash.agent.mcp as mcp

    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    session = app._agent_session
    toolsets = [SimpleNamespace(config=SimpleNamespace(name="Drive"), needs_oauth=True)]
    monkeypatch.setattr(app, "_mcp_configs", lambda: [SimpleNamespace(is_oauth=False)])
    monkeypatch.setattr(mcp, "build_mcp_toolsets", lambda configs, **kw: list(toolsets))
    stack = session.surface_notices(surface).stack
    session._mcp_toolsets(surface)
    (row,) = stack.items
    assert row["id"] == "mcp-sign-in" and row["title"] == "Connect Drive to use its tools"
    toolsets[0].needs_oauth = False
    session._mcp_toolsets(surface)
    assert not stack.items


def _answer_rows(feed):
    return [i["id"] for i in feed.notices.stack.items if i["id"].startswith("answer:")]


@pytest.fixture
def _scope_notice():
    """An ``add_node`` notice with an action, as a host registers with ``register_chat_notice``."""
    from types import SimpleNamespace

    from panel_flowdash.agent.step_text import (
        NOTICE_ACTIONS,
        NOTICES,
        ChatNotice,
        NoticeAction,
        register_chat_notice,
    )

    saved = [(registry, dict(registry)) for registry in (NOTICES, NOTICE_ACTIONS)]
    probe = SimpleNamespace(handled=[], raise_notice=True)
    NOTICE_ACTIONS["probe"] = lambda arguments, **kw: probe.handled.append(kw)
    register_chat_notice(
        "add_node",
        lambda args, result: (
            ChatNotice("info", "Outside the scope", actions=(NoticeAction("Probe", "probe"),))
            if probe.raise_notice
            else None
        ),
    )
    yield probe
    for registry, before in saved:
        registry.clear()
        registry.update(before)


async def _ask(app, question):
    session = app._agent_session
    feed = app._editor.explore_feed
    await session.explore_runner.run(question)
    feed.sync()
    return session.explore_runner.run_id


@pytest.mark.parametrize("other", ["empty", "clean answer"])
async def test_an_answer_notice_leaves_with_its_workspace(
    store, monkeypatch, _scope_notice, other
):
    from panel_flowdash.agent.step_text import ChatNotice

    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    feed = app._editor.explore_feed
    feed.shown = True
    assert feed.chat.notices.source is feed.notices.stack
    run_a = await _ask(app, "Add one")
    (nid,) = _answer_rows(feed)
    feed.notices.show("indexing", ChatNotice("info", "Indexing 3 of 5 PDFs"))
    late = feed.notices.stack._entries[nid].on_action

    other_model = store.create_asset("alice", "Other")
    app._load_dashboard_sync(other_model.asset_id)
    assert not _answer_rows(feed)
    feed.sync()
    if other == "clean answer":
        _scope_notice.raise_notice = False
        await _ask(app, "Add another")
    assert run_a not in feed.state.runs
    assert not _answer_rows(feed) and not feed.chat.scope_notice
    # A click the browser sent before the row went is not carried out for the new workspace.
    late({"type": "action", "id": nid, "action": 0, "item": None})
    assert _scope_notice.handled == []
    assert [i["id"] for i in feed.notices.stack.items] == ["indexing"]


async def test_a_click_on_a_left_workspaces_answer_notice_is_not_taken_for_the_same_row_now(
    store, monkeypatch, _scope_notice
):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    feed = app._editor.explore_feed
    feed.shown = True
    stack = feed.notices.stack
    await _ask(app, "Add one")
    (nid,) = _answer_rows(feed)
    row_a = next(i for i in stack.items if i["id"] == nid)

    app._load_dashboard_sync(store.create_asset("alice", "B").asset_id)
    feed.sync()
    run_b = await _ask(app, "Add one")
    assert _answer_rows(feed) == [nid]
    row_b = next(i for i in stack.items if i["id"] == nid)
    assert row_b["title"] == row_a["title"] and row_b["rev"] != row_a["rev"]

    stack._handle_msg({"type": "action", "id": nid, "action": 0, "rev": row_a["rev"]})
    assert _scope_notice.handled == []
    stack._handle_msg({"type": "action", "id": nid, "action": 0, "rev": row_b["rev"]})
    assert [kw["run_id"] for kw in _scope_notice.handled] == [run_b]


async def test_an_answer_notice_comes_back_with_its_workspace_after_a_hidden_round_trip(
    store, monkeypatch, _scope_notice
):
    from panel_flowdash.agent.step_text import NOTICES, ChatNotice, NoticeAction

    NOTICES["add_node"] = lambda args, result: ChatNotice(
        "info",
        "Outside the scope",
        actions=(NoticeAction("Probe", "probe"),),
        highlight_scope=True,
    )
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    a = app._editor.dashboard.asset_id
    feed = app._editor.explore_feed
    feed.shown = True
    run_a = await _ask(app, "Add one")
    (nid,) = _answer_rows(feed)
    assert feed.chat.scope_notice and feed.scope_chip.highlighted

    feed.shown = False
    app._load_dashboard_sync(store.create_asset("alice", "B").asset_id)
    assert not _answer_rows(feed) and not feed.chat.scope_notice
    app._load_dashboard_sync(a)
    feed.shown = True
    feed.sync()
    assert _answer_rows(feed) == [nid] and feed.chat.scope_notice and feed.scope_chip.highlighted
    stack = feed.notices.stack
    row = next(i for i in stack.items if i["id"] == nid)
    stack._handle_msg({"type": "action", "id": nid, "action": 0, "rev": row["rev"]})
    assert [kw["run_id"] for kw in _scope_notice.handled] == [run_a]


async def test_a_retry_scheduled_before_a_hidden_switch_is_not_asked_in_the_other_workspace(
    store, monkeypatch, _scope_notice
):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    feed = app._editor.explore_feed
    feed.shown = True
    run_a = await _ask(app, "Add one")
    scheduled = []
    import inspect

    import panel as pn

    monkeypatch.setattr(pn.state, "execute", lambda fn, schedule=False: scheduled.append(fn))
    asked = []

    async def submit(text):
        asked.append(text)

    feed.chat.submit = submit
    feed.chat._ask("Add one", run_a)
    feed.shown = False
    app._load_dashboard_sync(store.create_asset("alice", "B").asset_id)
    for fn in scheduled:
        result = fn()
        if inspect.isawaitable(result):
            await result
    assert asked == []


async def test_a_rebuilt_chat_keeps_the_answer_notices_and_acts_on_them_once(
    store, monkeypatch, _scope_notice
):
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    feed = app._editor.explore_feed
    feed.shown = True
    old = feed.chat
    run_id = await _ask(app, "Add one")
    (nid,) = _answer_rows(feed)
    stale = feed.notices.stack._entries[nid].on_action

    for read_only in (True, False):
        app._editor.read_only = read_only
        feed.sync()
        chat = feed.chat
        assert chat is not old
        old = chat
        if read_only:
            assert not _answer_rows(feed)
    # The chat on screen shows the feed's stack, the answer's notice in it.
    assert [i["id"] for i in chat.notices.items] == [nid] == _answer_rows(feed)
    row = next(i for i in chat.notices.items if i["id"] == nid)
    chat.notices._handle_msg({"type": "action", "id": nid, "action": 0, "rev": row["rev"]})
    assert [(kw["run_id"], kw["feed"]) for kw in _scope_notice.handled] == [(run_id, feed)]
    # The chats it replaced neither act nor write to the stack any more.
    stale({"type": "action", "id": nid, "action": 0, "item": None})
    assert len(_scope_notice.handled) == 1


def _adding_per_question():
    """An Explore agent adding a node for each question asked."""
    from pydantic_ai.messages import ModelRequest, ToolCallPart, UserPromptPart

    from tests._helpers.agent import _streaming

    def model(messages, info):
        parts = [p for m in messages if isinstance(m, ModelRequest) for p in m.parts]
        if isinstance(parts[-1], UserPromptPart):
            count = sum(isinstance(p, UserPromptPart) for p in parts)
            args = {"component": "T/number", "name": f"n{count}"}
            return ModelResponse(parts=[ToolCallPart("add_node", args, tool_call_id=f"c{count}")])
        return ModelResponse(parts=[TextPart("Added.")])

    return Agent(_streaming(model), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])


@pytest.mark.parametrize("noticed", ["older", "latest"])
async def test_showing_earlier_requests_keeps_the_latest_answers_notices(
    store, monkeypatch, _scope_notice, noticed
):
    app, _ = _open(
        store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding_per_question()
    )
    feed = app._editor.explore_feed
    feed.page_size = 1
    _scope_notice.raise_notice = noticed == "older"
    await _ask(app, "Add one")
    _scope_notice.raise_notice = noticed == "latest"
    latest = await _ask(app, "Add another")
    feed.shown = True
    assert list(feed.state.runs) == [latest]
    before = _answer_rows(feed)
    assert len(before) == (noticed == "latest")
    feed.show_earlier()
    # The older request is shown above, the latest answer's notices stay and act for it.
    assert len(feed.state.runs) == 2 and _answer_rows(feed) == before
    stack = feed.notices.stack
    for nid in before:
        row = next(i for i in stack.items if i["id"] == nid)
        stack._handle_msg({"type": "action", "id": nid, "action": 0, "rev": row["rev"]})
    assert [kw["run_id"] for kw in _scope_notice.handled] == [latest] * len(before)


async def test_a_rebuilt_chat_keeps_the_scope_highlight_until_the_next_question(
    store, monkeypatch, _scope_notice
):
    from panel_flowdash.agent.step_text import NOTICES, ChatNotice

    NOTICES["add_node"] = lambda args, result: ChatNotice(
        "info", "Outside the scope", highlight_scope=True
    )
    app, _ = _open(store, monkeypatch, agent=_adding("drawn"), explore_agent=_adding("explored"))
    feed = app._editor.explore_feed
    feed.shown = True
    await _ask(app, "Add one")
    assert feed.chat.scope_notice and feed.scope_chip.highlighted
    for read_only in (True, False):
        app._editor.read_only = read_only
        feed.sync()
        assert feed.chat.scope_notice == feed.scope_chip.highlighted
    assert feed.scope_chip.highlighted
    _scope_notice.raise_notice = False
    NOTICES.pop("add_node")
    await _ask(app, "Add another")
    assert not feed.chat.scope_notice and not feed.scope_chip.highlighted
