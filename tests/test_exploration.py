"""Explore's answers, built in a hidden exploration beside the dashboard, and adding one to it."""

import asyncio
import contextlib
import copy
import cProfile
import pstats
import threading
import weakref
from contextlib import nullcontext

import pytest
import yaml

pytest.importorskip("pydantic_ai")


from panel_flowdash import FlowDash, register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.agent.exploration import ADD_LABEL, REMOVED, ExplorationOps
from panel_flowdash.asset_store import AssetEdge, AssetItem
from panel_flowdash.ui import tile_layout
from tests._helpers.agent import _app
from tests._helpers.collect import collect_garbage
from tests._helpers.components import Inverse
from tests._helpers.editors import COMPONENTS
from tests._helpers.exploration import _agent, _exploring, _follow_up, _nodes, _open


@pytest.fixture
def explore(request):
    """Operations on a dashboard with a number feeding an inverse, and on its exploration.

    Failures are carried along edges in tests marked ``failures``.
    """
    editor = FlowDash(
        components={**COMPONENTS, "Demo/inverse": Inverse},
        include_builtin_components=False,
        notifications=False,
        user="alice",
        propagate_failures=request.node.get_closest_marker("failures") is not None,
    )
    editor.new_dashboard("Mine")
    ops = DashboardOps(editor)
    ops.add_node("T/number", name="base")
    ops.add_node("Demo/inverse", name="inv")
    ops.connect("base.value", "inv.value")
    yield ops, ExplorationOps(ops)
    editor.dispose()


def test_the_exploration_reads_the_dashboard_through_mirrors(explore):
    ops, ex = explore
    assert ex.nodes() == ops.nodes()
    assert ex.node_config("inv") == ops.node_config("inv")
    # The mirrors are the dashboard's nodes, but not made by any of the exploration's turns.
    theirs = yaml.safe_load(ops.get_dashboard())["nodes"]
    for node in theirs.values():
        node.pop("origin")
    assert yaml.safe_load(ex.get_dashboard())["nodes"] == theirs
    assert ex.editor is not ops.editor
    # Nothing was instantiated: the mirror's output is the dashboard node's.
    assert ex.node_output("inv.inverse") == ops.node_output("inv.inverse")


@pytest.mark.failures
def test_answers_follow_the_dashboards_values_and_failures(explore):
    ops, ex = explore
    ex.add_node("T/doubler", name="twice")
    ex.connect("base.value", "twice.value")
    ex.add_node("Demo/inverse", name="back")
    ex.connect("inv.inverse", "back.value")
    graph = ex.editor.graph
    assert graph.get_state("twice").doubled == 42
    ops.editor.graph.get_state("base").value = 4
    assert graph.get_state("twice").doubled == 8
    assert graph.get_state("back").inverse == 4
    # A failure on the dashboard reaches the answers built on it, and they recover with it.
    ops.editor.graph.get_state("base").value = 0
    report = ex.preview()["nodes"]
    assert report["inv"]["status"] == "failed" and report["back"]["status"] == "failed"
    ops.editor.graph.get_state("base").value = 2
    assert ex.preview()["nodes"]["back"]["status"] == "ok"
    assert graph.get_state("back").inverse == 2
    # The dashboard has none of it.
    assert _nodes(ops.editor) == ["base", "inv"]


def test_a_removed_dashboard_node_leaves_a_frozen_mirror(explore):
    ops, ex = explore
    ex.add_node("T/doubler", name="twice")
    ex.connect("base.value", "twice.value")
    ops.editor.graph.get_state("base").value = 5
    state = ops.editor.graph.get_state("base")
    ops.remove_node("base")
    ex.sync()
    exploration = ex.exploration()
    assert exploration.mirrors["base"].status == REMOVED
    assert not state.param.watchers.get("value", {}).get("value")
    state.value = 6
    assert ex.editor.graph.get_state("twice").doubled == 10


def test_nodes_and_edges_added_to_the_dashboard_later_are_mirrored(explore):
    ops, ex = explore
    ex.exploration()
    ops.add_node("T/number", name="other")
    ops.add_node("T/doubler", name="dbl")
    ops.connect("other.value", "dbl.value")
    ex.sync()
    assert [n["name"] for n in ex.nodes()] == ["base", "inv", "other", "dbl"]
    edges = {(e["source"], e["target"]) for e in ex.editor.graph.edges}
    assert edges == {("base", "inv"), ("other", "dbl")}
    assert ex.editor.graph.get_state("dbl").doubled == 42


def test_a_reloaded_dashboard_is_followed_again(explore):
    ops, ex = explore
    ex.add_node("T/doubler", name="twice")
    ex.connect("base.value", "twice.value")
    ops.editor.load_model(ops.editor.to_model())
    ex.sync()
    ops.editor.graph.get_state("base").value = 7
    assert ex.editor.graph.get_state("twice").doubled == 14


def test_disposing_lets_go_of_the_dashboard(explore):
    ops, ex = explore
    state = ops.editor.graph.get_state("base")
    watchers = lambda: len(state.param.watchers.get("value", {}).get("value", []))
    ex.exploration()
    before = watchers()
    ex.dispose()
    assert watchers() == before - 1


def test_a_disposed_exploration_is_not_kept_alive_by_the_dashboard(explore):
    ops, _ex = explore
    ex = ExplorationOps(ops)
    ex.exploration()
    ref = weakref.ref(ex)
    ex.dispose()
    del ex
    collect_garbage()
    assert ref() is None
    ops.editor.new_dashboard("Next")


@pytest.mark.parametrize(
    "call",
    [
        lambda ex: ex.set_config("base", {}),
        lambda ex: ex.connect("base.value", "inv.value"),
        lambda ex: ex.remove_node("inv"),
        lambda ex: ex.place_tile("inv"),
        lambda ex: ex.set_settings({}),
        lambda ex: ex.save(),
        lambda ex: ex.replace_yaml("nodes: {}"),
        lambda ex: ex.set_title("Explored"),
        lambda ex: ex.add_filter("value"),
        lambda ex: ex.remove_filter("value"),
        lambda ex: ex.edit_report([{"op": "insert", "block": {"text": "Note"}}]),
        lambda ex: ex.set_report("- text: Note"),
        lambda ex: ex.ask_in_report("Why?"),
        lambda ex: ex.run_pending("turn"),
    ],
    ids=[
        "config",
        "connect",
        "remove",
        "layout",
        "settings",
        "save",
        "replace",
        "title",
        "add_filter",
        "remove_filter",
        "edit_report",
        "set_report",
        "ask_in_report",
        "run_pending",
    ],
)
def test_explore_cannot_change_the_dashboard(explore, call):
    ops, ex = explore
    before = ops.get_dashboard()
    scratch = ex.editor.export_dashboard()
    with pytest.raises(PermissionError):
        call(ex)
    assert ops.get_dashboard() == before
    assert ex.editor.export_dashboard() == scratch


def test_drafts_are_not_previewed(explore):
    from panel_flowdash.agent import OperationError

    _, ex = explore
    with pytest.raises(OperationError, match="without YAML"):
        ex.preview("nodes: {}")


def _scaled_chain():
    """An Explore agent scaling base twice: sc reads base, s2 reads sc."""
    return _agent(
        ("add_node", {"component": "T/scaled", "name": "sc"}),
        ("connect", {"source": "base.value", "target": "sc.value"}),
        ("add_node", {"component": "T/scaled", "name": "s2"}),
        ("connect", {"source": "sc.out", "target": "s2.value"}),
    )


def _config(exploration, node):
    return next(i for i in exploration.editor._tile_items if i["instance_id"] == node)["config"]


async def test_editing_an_earlier_answer_edits_a_copy(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    first = runner.run_id
    second = await _follow_up(runner, ("set_config", {"name": "s2", "config": {"factor": 3}}))
    exploration = session.explorations.exploration()
    # The earlier answer is untouched; the edit went to copies of it and the node it reads.
    assert _config(exploration, "s2") == {} and exploration.leaves(first) == ["s2"]
    assert _config(exploration, "s2_2") == {"factor": 3}
    assert sorted(exploration.made_by(second)) == ["s2_2", "sc_2"]
    assert exploration.leaves(second) == ["s2_2"]
    edges = {(e["source"], e["target"]) for e in exploration.editor.graph.edges}
    assert {("base", "sc_2"), ("sc_2", "s2_2"), ("base", "sc"), ("sc", "s2")} <= edges
    result = str(runner.state.tool_calls["call-1"].result)
    assert "copied 'sc' as 'sc_2', 's2' as 's2_2'" in result and "Use 's2_2'" in result
    # Each answer has its card.
    feed = app._editor.explore_feed
    feed.shown = True
    cards = {a.artifact_id for a in feed.state.artifacts}
    assert {f"explore:{first}:s2", f"explore:{second}:s2_2"} <= cards


@pytest.mark.parametrize("factor", [3, 99], ids=["allowed", "refused"])
async def test_config_and_inputs_of_an_earlier_answer_go_to_a_copy(store, monkeypatch, factor):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    call = {"name": "s2", "config": {"factor": factor}, "inputs": {"value": 7}}
    second = await _follow_up(runner, ("set_config", call))
    exploration = session.explorations.exploration()
    graph = exploration.editor.graph
    assert _config(exploration, "s2") == {} and graph.literals("s2") == {}
    if factor == 3:
        assert _config(exploration, "s2_2") == {"factor": 3}
        assert graph.literals("s2_2") == {"value": 7}
    else:
        assert _nodes(exploration.editor) == ["base", "sc", "s2"]
        assert exploration.made_by(second) == []


async def test_an_earlier_chain_is_copied_once_per_request(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    second = await _follow_up(
        runner,
        ("set_config", {"name": "s2", "config": {"factor": 3}}),
        ("set_config", {"name": "sc", "config": {"factor": 2}}),
        ("set_config", {"name": "s2", "config": {"factor": 4}}),
    )
    exploration = session.explorations.exploration()
    assert sorted(exploration.made_by(second)) == ["s2_2", "sc_2"]
    assert _config(exploration, "sc_2") == {"factor": 2}
    assert _config(exploration, "s2_2") == {"factor": 4}
    assert _config(exploration, "sc") == {} and _config(exploration, "s2") == {}


async def test_only_runs_with_answers_remember_the_dashboard_nodes_they_read(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    first = runner.run_id
    exploration = session.explorations.exploration()
    assert exploration.seen == {first: {"base": exploration.mirrors["base"].config_hash}}
    for _ in range(3):
        await _follow_up(runner, ("list_nodes", {}))
    second = await _follow_up(runner, ("set_config", {"name": "s2", "config": {"factor": 3}}))
    assert set(exploration.seen) == {first, second}
    # The run's question lives on in its answers, and its copies are forgotten once it ends.
    assert runner.questions == {} and session.explorations._copies == {}
    assert [a.question for a in session.explorations.answers(exploration.asset_id, second)] == [
        "Follow up"
    ]
    assert exploration.known_runs() >= {first, second}
    app._editor._set_config("base", {"start": 3})
    exploration.sync()
    assert exploration.changed_since(first, "s2") == [("base", "changed")]


async def test_a_kept_answer_on_an_evicted_runs_nodes_still_sees_dashboard_changes(
    store, monkeypatch
):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    session.explorations.MAX_RUNS = 1
    runner = session.explore_runner
    await runner.run("Scale it")
    first = runner.run_id
    second = await _follow_up(
        runner,
        ("add_node", {"component": "T/scaled", "name": "s3"}),
        ("connect", {"source": "s2.out", "target": "s3.value"}),
    )
    exploration = session.explorations.exploration()
    assert {"sc", "s2", "s3"} <= set(_nodes(exploration.editor))
    assert first not in exploration.seen
    assert exploration.seen[second] == {"base": exploration.mirrors["base"].config_hash}
    app._editor._set_config("base", {"start": 3})
    exploration.sync()
    assert exploration.changed_since(second, "s3") == [("base", "changed")]


async def test_a_cancelled_run_forgets_its_question_and_copies(store, monkeypatch):
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    reached = asyncio.Event()

    async def stream(messages, info):
        if len(messages) == 1:
            args = '{"name": "s2", "config": {"factor": 3}}'
            yield {0: DeltaToolCall(name="set_config", json_args=args, tool_call_id="edit")}
            return
        reached.set()
        await asyncio.Event().wait()
        yield "never"

    runner.agent = _agent()
    runner.agent._model = FunctionModel(stream_function=stream)
    runner.messages = []
    task = asyncio.ensure_future(runner.run("Rescale"))
    await reached.wait()
    assert runner.questions and session.explorations._copies
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert runner.questions == {} and session.explorations._copies == {}


async def test_closing_the_session_lets_go_of_the_explorations(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    await session.explore_runner.run("Double it")
    state = app._editor.graph.get_state("base")
    following = lambda: len(state.param.watchers.get("value", {}).get("value", []))
    watching = lambda: len(app._editor.param.watchers.get("dashboard", {}).get("value", []))
    before, dashboard = following(), watching()
    session._destroy(None)
    assert following() == before - 1 and watching() == dashboard - 1
    assert session.explorations.explorations() == {}


async def test_a_node_of_the_current_request_is_edited_in_place(store, monkeypatch):
    app, _ = _open(
        store,
        monkeypatch,
        explore_agent=_agent(
            ("add_node", {"component": "T/scaled", "name": "sc"}),
            ("connect", {"source": "base.value", "target": "sc.value"}),
            ("set_config", {"name": "sc", "config": {"factor": 2}}),
        ),
    )
    session = app._agent_session
    await session.explore_runner.run("Scale it")
    exploration = session.explorations.exploration()
    assert _nodes(exploration.editor) == ["base", "sc"]
    assert _config(exploration, "sc") == {"factor": 2}


async def test_removing_an_earlier_answer_keeps_it(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Double it")
    await _follow_up(runner, ("remove_node", {"name": "twice"}))
    assert "twice" in _nodes(session.explorations.exploration().editor)
    result = str(runner.state.tool_calls["call-1"].result)
    assert result.startswith("Nothing was removed: 'twice' belongs to an earlier answer")
    assert "Removed" not in result


def _edges(exploration):
    return {(e["source"], e["target"]) for e in exploration.editor.graph.edges}


_STEPS = [{"op": "column", "column": "x"}]


@pytest.mark.parametrize("tool", ["set_transform", "disconnect"])
async def test_an_edge_between_earlier_nodes_is_changed_on_the_copies(store, monkeypatch, tool):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    args = {"source": "sc.out", "target": "s2.value"}
    if tool == "set_transform":
        args["transform"] = []
    second = await _follow_up(runner, (tool, args))
    exploration = session.explorations.exploration()
    result = str(runner.state.tool_calls["call-1"].result)
    assert "copied 'sc' as 'sc_2', 's2' as 's2_2'" in result, result
    assert {("base", "sc"), ("sc", "s2")} <= _edges(exploration)
    assert (("sc_2", "s2_2") in _edges(exploration)) == (tool == "set_transform")
    assert sorted(exploration.made_by(second)) == ["s2_2", "sc_2"]


async def test_an_edge_from_a_mirror_into_an_earlier_node_is_changed_on_its_copy(
    store, monkeypatch
):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    await _follow_up(runner, ("disconnect", {"source": "base.value", "target": "sc.value"}))
    exploration = session.explorations.exploration()
    assert ("base", "sc") in _edges(exploration)
    assert ("base", "sc_2") not in _edges(exploration)
    assert "sc_2" in _nodes(exploration.editor)


async def test_an_edge_into_a_mirror_is_refused_without_copies(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    await _follow_up(runner, ("connect", {"source": "s2.out", "target": "base.value"}))
    exploration = session.explorations.exploration()
    assert "node of the dashboard" in str(runner.state.tool_calls["call-1"].result)
    assert not any(n.endswith("_2") for n in _nodes(exploration.editor))


@pytest.mark.parametrize(
    "call",
    [
        ("set_config", {"name": "s2", "config": {"factor": 99}}),
        ("set_config", {"name": "s2", "config": {"nope": 1}}),
        ("connect", {"source": "base.value", "target": "s2.value"}),
    ],
    ids=["out-of-bounds", "unknown-field", "taken-input"],
)
async def test_a_failed_edit_of_an_earlier_answer_leaves_no_copies(store, monkeypatch, call):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    second = await _follow_up(runner, call)
    exploration = session.explorations.exploration()
    assert _nodes(exploration.editor) == ["base", "sc", "s2"]
    assert exploration.made_by(second) == [] and not session.explorations._copies.get(second)
    assert "copied" not in str(runner.state.tool_calls["call-1"].result)


async def test_this_requests_nodes_read_the_copy_of_an_earlier_node(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    second = await _follow_up(
        runner,
        ("add_node", {"component": "T/scaled", "name": "d"}),
        ("connect", {"source": "s2.out", "target": "d.value"}),
        ("set_config", {"name": "s2", "config": {"factor": 3}}),
    )
    exploration = session.explorations.exploration()
    edges = _edges(exploration)
    assert ("s2_2", "d") in edges and ("s2", "d") not in edges
    assert ("sc", "s2") in edges
    assert "now read the copy" in str(runner.state.tool_calls["call-3"].result)
    assert exploration.leaves(second) == ["d"]


async def test_a_copy_of_a_copy_is_named_after_the_original(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    await _follow_up(runner, ("set_config", {"name": "s2", "config": {"factor": 3}}))
    third = await _follow_up(runner, ("set_config", {"name": "s2_2", "config": {"factor": 4}}))
    exploration = session.explorations.exploration()
    assert "s2_3" in exploration.made_by(third)
    assert "s2_2_2" not in _nodes(exploration.editor)


async def test_without_freezing_a_follow_up_edits_in_place(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    session.explorations.freeze_answers = False
    runner = session.explore_runner
    await runner.run("Scale it")
    await _follow_up(runner, ("set_config", {"name": "s2", "config": {"factor": 3}}))
    exploration = session.explorations.exploration()
    assert _config(exploration, "s2") == {"factor": 3} and "s2_2" not in _nodes(exploration.editor)


async def test_adding_a_copy_reuses_what_the_dashboard_has(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    editor = app._editor
    runner = session.explore_runner
    await runner.run("Scale it")
    first = runner.run_id
    second = await _follow_up(runner, ("set_config", {"name": "s2", "config": {"factor": 3}}))
    assert await session.add_answer(first, "s2") == "s2"
    # The copy's unchanged upstream is the dashboard's sc now; only the changed node is new.
    assert await session.add_answer(second, "s2_2") == "s2_2"
    assert _nodes(editor) == ["base", "sc", "s2", "s2_2"]
    assert ("sc", "s2_2") in {(e["source"], e["target"]) for e in editor.graph.edges}


async def test_an_explore_run_leaves_the_dashboard_and_its_history_alone(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    editor = app._editor
    busy = []
    session.explore_runner.state.param.watch(
        lambda e: busy.append(editor.edit_history.busy), "running"
    )
    await session.explore_runner.run("Double it")
    assert busy == [False, False]
    assert _nodes(editor) == ["base"] and editor.turns == [] and not editor.dirty
    assert not session.runner.state.artifacts
    # Its turn is the exploration's: what was asked and the nodes it made.
    exploration = session.explorations.exploration()
    (turn,) = exploration.editor.turns
    assert (turn.run, turn.question) == (session.explore_runner.run_id, "Double it")
    assert exploration.leaves(turn.run) == ["twice"]
    # The tools answer with their message and publish no version of the dashboard.
    assert not session.explore_runner.state.artifacts


async def test_answers_are_cards_of_the_exploration(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    feed = app._editor.explore_feed
    feed.shown = True
    await session.explore_runner.run("Double it")
    feed.sync()
    run = session.explore_runner.run_id
    cells = {a.artifact_id: a for a in feed.state.artifacts}
    card = cells[f"explore:{run}:twice"]
    assert card.value == {"exploration": run, "node": "twice"}
    assert card.title == "twice"
    feed._render(card)
    value = feed.answer_card(run, "twice").object
    assert value.objects[0].object == 42
    # The card follows the dashboard's data.
    app._editor.graph.get_state("base").value = 3
    assert value.objects[0].object == 6
    assert feed._placement(card) == {"exploration": run, "node": "twice"}
    assert feed._placed(card) is None and feed._showable(card) is None


async def test_adding_an_answer_is_one_turn_and_one_undo(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    editor = app._editor
    feed = editor.explore_feed
    feed.shown = True
    await session.explore_runner.run("Double it")
    feed.sync()
    run = session.explore_runner.run_id
    card = next(a for a in feed.state.artifacts if a.artifact_id == f"explore:{run}:twice")
    await feed.actions.invoke("add_to_dashboard", feed._placement(card))
    assert _nodes(editor) == ["base", "twice"]
    assert editor.graph.get_state("twice").doubled == 42
    assert {(e["source"], e["target"]) for e in editor.graph.edges} == {("base", "twice")}
    assert "twice" in [i["instance_id"] for i in tile_layout.grid_tiles(editor)]
    (turn,) = editor.turns
    assert (turn.actor, turn.run, turn.question) == ("agent", run, "Double it")
    assert editor.node_origin("twice") == turn.id
    (artifact,) = session.runner.state.artifacts
    assert [v.run_id for v in artifact.versions if v.actor == "agent"] == [run]
    assert feed._placed(card) == "On dashboard as twice"
    assert feed._placement(card) is None
    # The card says so, and a click on that shows the tile.
    assert feed._placed_label((run, "twice")) == "On this dashboard"
    assert editor.undo() and _nodes(editor) == ["base"]
    feed.refresh()
    assert feed._placed(card) is None and feed._placement(card) is not None


async def test_an_answer_built_from_a_chain_is_added_with_it_and_reuses_the_dashboards_nodes(
    store, monkeypatch
):
    app, _ = _open(
        store,
        monkeypatch,
        explore_agent=_agent(
            ("add_node", {"component": "T/doubler", "name": "twice"}),
            ("connect", {"source": "base.value", "target": "twice.value"}),
            ("add_node", {"component": "T/doubler", "name": "quad"}),
            ("connect", {"source": "twice.doubled", "target": "quad.value"}),
        ),
    )
    session = app._agent_session
    editor = app._editor
    await session.explore_runner.run("Quadruple it")
    # The dashboard gets a node like the chain's first, and a node named like its answer.
    ops = session.ops
    ops.add_node("T/doubler", name="dbl")
    ops.connect("base.value", "dbl.value")
    ops.add_node("T/scaled", name="quad")
    editor.end_turn()
    run = session.explore_runner.run_id
    exploration = session.explorations.exploration()
    assert exploration.leaves(run) == ["quad"]
    name = await session.add_answer(run, "quad")
    assert name == "quad_2"
    assert _nodes(editor) == ["base", "dbl", "quad", "quad_2"]
    assert ("dbl", "quad_2") in {(e["source"], e["target"]) for e in editor.graph.edges}
    assert editor.graph.get_state("quad_2").doubled == 84
    grid = [i["instance_id"] for i in tile_layout.grid_tiles(editor)]
    assert "quad_2" in grid
    assert editor.undo() and _nodes(editor) == ["base", "dbl", "quad"]


async def test_an_answer_on_a_removed_dashboard_node_brings_its_last_copy(store, monkeypatch):
    app, _ = _open(
        store,
        monkeypatch,
        explore_agent=_exploring("twice", source="mid.doubled"),
    )
    session = app._agent_session
    editor = app._editor
    session.ops.add_node("T/doubler", name="mid")
    session.ops.connect("base.value", "mid.value")
    editor.end_turn()
    await session.explore_runner.run("Double it again")
    run = session.explore_runner.run_id
    session.ops.remove_node("mid")
    editor.end_turn()
    feed = editor.explore_feed
    feed.shown = True
    card = next(a for a in feed.state.artifacts if a.artifact_id == f"explore:{run}:twice")
    note = feed._render(card).objects[0]
    assert note.visible and "mid was removed from the dashboard" in note.object
    await session.add_answer(run, "twice")
    assert _nodes(editor) == ["base", "mid", "twice"]
    assert {(e["source"], e["target"]) for e in editor.graph.edges} == {
        ("base", "mid"),
        ("mid", "twice"),
    }
    grid = [i["instance_id"] for i in tile_layout.grid_tiles(editor)]
    assert "twice" in grid and "mid" not in grid


@pytest.mark.parametrize("ending", ["finished", "cancelled", "failed"])
async def test_adding_waits_for_the_assistants_edits(store, monkeypatch, ending):
    from tests._helpers.explore_runner import _gated, _until

    a2, a_end = asyncio.Event(), asyncio.Event()
    second = {"finished": "a2", "cancelled": "a2", "failed": "FAIL"}[ending]
    app, _ = _open(
        store,
        monkeypatch,
        explore_agent=_exploring("twice"),
        agent=_gated([("a1", None), (second, a2)], end=a_end),
    )
    session = app._agent_session
    editor = app._editor
    feed = editor.explore_feed
    await session.explore_runner.run("Double it")
    run = session.explore_runner.run_id
    drawer = asyncio.ensure_future(session.runner.run("A please"))
    await _until(lambda: "a1" in _nodes(editor), drawer)
    adding = asyncio.ensure_future(session.add_answer(run, "twice"))
    await _until(lambda: "waiting" in feed.notices, adding)
    row = next(i for i in feed.notices.stack.items if i["id"] == "waiting")
    assert row["title"] == "Waiting for the assistant's edit to finish…" and not row["dismissible"]
    assert _nodes(editor) == ["base", "a1"]
    if ending == "cancelled":
        drawer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await drawer
    else:
        a2.set()
        a_end.set()
        await drawer
    assert await adding == "twice"
    assert "waiting" not in feed.notices
    a_nodes = ["a1", "a2"] if ending == "finished" else ["a1"]
    assert _nodes(editor) == ["base", *a_nodes, "twice"]
    a_run = session.runner.run_id
    assert [(t.run, t.question) for t in editor.turns] == [(a_run, "A please"), (run, "Double it")]
    assert editor.undo() and _nodes(editor) == ["base", *a_nodes]
    assert editor.undo() and _nodes(editor) == ["base"]


async def test_the_drawer_says_when_it_waits_for_an_answer_being_added(store, monkeypatch):
    from tests._helpers.explore_runner import _gated, _until

    app, model = _open(
        store, monkeypatch, explore_agent=_exploring("twice"), agent=_gated([("a1", None)])
    )
    session = app._agent_session
    await session.edit_lock.acquire(model.asset_id, "add-x", ADD_LABEL)
    drawer = asyncio.ensure_future(session.runner.run("A please"))
    await _until(lambda: "waiting" in session.drawer.notices, drawer)
    row = next(i for i in session.drawer.notices.items if i["id"] == "waiting")
    assert row["title"] == f"Waiting for {ADD_LABEL} to finish…" and not row["dismissible"]
    session.edit_lock.release("add-x")
    await drawer
    assert "waiting" not in session.drawer.notices and _nodes(app._editor) == ["base", "a1"]


async def test_adding_while_the_assistant_edits_too_long_is_refused(store, monkeypatch):
    from tests._helpers.explore_runner import _gated, _until

    a_end = asyncio.Event()
    app, _ = _open(
        store,
        monkeypatch,
        explore_agent=_exploring("twice"),
        agent=_gated([("a1", None)], end=a_end),
    )
    session = app._agent_session
    session.edit_lock.timeout = 0.2
    await session.explore_runner.run("Double it")
    run = session.explore_runner.run_id
    drawer = asyncio.ensure_future(session.runner.run("A please"))
    await _until(lambda: "a1" in _nodes(app._editor), drawer)
    with pytest.raises(
        PermissionError,
        match="busy with the assistant's edit, which did not finish within 1 second",
    ):
        await session.add_answer(run, "twice")
    a_end.set()
    await drawer
    assert await session.add_answer(run, "twice") == "twice"
    assert session.edit_lock._holders == {}


async def test_show_leaves_explore_and_marks_the_tile(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    editor = app._editor
    editor.explore = True
    await session.explore_runner.run("Double it")
    await session.add_answer(session.explore_runner.run_id, "twice")
    shown = []
    monkeypatch.setattr(session.highlighter, "show", shown.append)
    await editor.explore_feed.actions.invoke("show_on_dashboard", {"name": "twice"})
    # Adding switched to edit mode; the tiles are shown rather than the canvas.
    assert not editor.explore and editor.editable and editor.mode == "dashboard"
    assert shown == [{"twice": "add"}]


def test_a_mirror_follows_its_node_again_once_it_is_back(explore):
    ops, ex = explore
    ex.add_node("Demo/inverse", name="back")
    ex.connect("inv.inverse", "back.value")
    model = ops.editor.to_model()
    ops.remove_node("inv")
    ex.sync()
    exploration = ex.exploration()
    assert exploration.mirrors["inv"].status == REMOVED
    # Undone, e.g. by the history, which loads the dashboard as it was.
    ops.editor.load_model(model)
    ex.sync()
    assert exploration.mirrors["inv"].status == "live"
    assert {(e["source"], e["target"]) for e in ex.editor.graph.edges} == {
        ("base", "inv"),
        ("inv", "back"),
    }
    ops.editor.graph.get_state("base").value = 4
    assert ex.editor.graph.get_state("back").inverse == 4


def test_a_replaced_node_is_mirrored_apart_from_the_frozen_copy(explore):
    ops, ex = explore
    ex.add_node("Demo/inverse", name="back")
    ex.connect("inv.inverse", "back.value")
    ops.remove_node("inv")
    ops.add_node("T/doubler", name="inv")
    ops.connect("base.value", "inv.value")
    ex.sync()
    mirrors = ex.exploration().mirrors
    assert mirrors["inv"].status == "replaced"
    assert (mirrors["dashboard_inv"].source, mirrors["dashboard_inv"].status) == ("inv", "live")
    assert "dashboard_inv" in [n["name"] for n in ex.nodes()]
    assert ex.node_output("dashboard_inv.doubled") == 42
    # The replacement undone: the original follows again and the other mirror stops.
    ops.remove_node("inv")
    ops.add_node("Demo/inverse", name="inv")
    ops.connect("base.value", "inv.value")
    ex.sync()
    assert mirrors["inv"].status == "live" and mirrors["dashboard_inv"].status == "replaced"


def test_a_dashboard_node_named_like_an_answer_is_mirrored_under_another_name(explore):
    ops, ex = explore
    ex.add_node("T/doubler", name="twice")
    ex.connect("base.value", "twice.value")
    ops.add_node("T/doubler", name="twice")
    ops.connect("base.value", "twice.value")
    ex.sync()
    assert "dashboard_twice" in [n["name"] for n in ex.nodes()]
    assert ex.exploration().mirrors["dashboard_twice"].source == "twice"
    assert not ex.exploration().is_mirror("twice")


async def test_an_answer_the_dashboard_shows_already_adds_nothing(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    editor = app._editor
    session.ops.add_node("T/doubler", name="dbl")
    session.ops.connect("base.value", "dbl.value")
    session.ops.place_tile("dbl", visible=True)
    editor.end_turn()
    turns = list(editor.turns)
    await session.explore_runner.run("Double it")
    run = session.explore_runner.run_id
    (artifact,) = session.runner.state.artifacts
    versions = len(artifact.versions)
    feed = editor.explore_feed
    feed.shown = True
    card = next(a for a in feed.state.artifacts if a.artifact_id == f"explore:{run}:twice")
    await feed.actions.invoke("add_to_dashboard", feed._placement(card))
    assert _nodes(editor) == ["base", "dbl"] and editor.turns == turns
    assert len(artifact.versions) == versions
    assert feed._placed(card) == "Already on dashboard as dbl"
    assert feed._placed_label((run, "twice")) == "Already on this dashboard"


async def test_an_answer_the_dashboard_has_but_hides_is_shown_as_one_turn(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    editor = app._editor
    session.ops.add_node("T/doubler", name="dbl")
    session.ops.connect("base.value", "dbl.value")
    session.ops.place_tile("dbl", visible=False)
    editor.end_turn()
    await session.explore_runner.run("Double it")
    run = session.explore_runner.run_id
    assert await session.add_answer(run, "twice") == "dbl"
    assert _nodes(editor) == ["base", "dbl"]
    assert "dbl" in [i["instance_id"] for i in tile_layout.grid_tiles(editor)]
    assert editor.turns[-1].run == run


async def test_adding_twice_at_once_adds_once(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    await session.explore_runner.run("Double it")
    run = session.explore_runner.run_id
    first, second = await asyncio.gather(
        session.add_answer(run, "twice"), session.add_answer(run, "twice")
    )
    assert first == second == "twice"
    assert _nodes(app._editor) == ["base", "twice"]
    assert len(app._editor.turns) == 1
    # Adding it again later changes nothing either.
    assert await session.add_answer(run, "twice") == "twice"
    assert len(app._editor.turns) == 1


async def test_a_failed_add_takes_back_what_it_wrote(store, monkeypatch):
    app, _ = _open(
        store,
        monkeypatch,
        explore_agent=_agent(
            ("add_node", {"component": "T/doubler", "name": "twice"}),
            ("connect", {"source": "base.value", "target": "twice.value"}),
            ("add_node", {"component": "T/doubler", "name": "quad"}),
            ("connect", {"source": "twice.doubled", "target": "quad.value"}),
        ),
    )
    session = app._agent_session
    editor = app._editor
    await session.explore_runner.run("Quadruple it")
    run = session.explore_runner.run_id
    connect = session.ops._connect

    def failing(source, target, transform=None):
        if target.startswith("quad"):
            raise RuntimeError("The connection failed")
        return connect(source, target, transform)

    monkeypatch.setattr(session.ops, "_connect", failing)
    with pytest.raises(RuntimeError, match="connection failed"):
        await session.add_answer(run, "quad")
    assert _nodes(editor) == ["base"]
    assert {(e["source"], e["target"]) for e in editor.graph.edges} == set()
    versions = [
        v for a in session.runner.state.artifacts for v in a.versions if v.actor == "agent"
    ]
    assert versions == [] and editor.turns == []
    assert session.edit_lock._holders == {}
    monkeypatch.setattr(session.ops, "_connect", connect)
    assert await session.add_answer(run, "quad") == "quad"
    assert _nodes(editor) == ["base", "twice", "quad"]


async def test_only_the_latest_answers_stay_live(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    session.explorations.MAX_RUNS = 1
    runner = session.explore_runner
    await runner.run("Double it")
    first = runner.run_id
    runner.agent = _exploring("again")
    runner.messages = []
    await runner.run("Double it again")
    exploration = session.explorations.exploration()
    assert exploration.made_by(first) == [] and exploration.leaves(runner.run_id) == ["again"]


async def test_opening_another_dashboard_drops_the_exploration(store, monkeypatch):
    app, model = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    await session.explore_runner.run("Double it")
    exploration = session.explorations.exploration()
    state = app._editor.graph.get_state("base")
    other = store.create_asset("alice", "Other")
    app._load_dashboard_sync(other.asset_id)
    assert model.asset_id not in session.explorations.explorations()
    assert exploration.editor._tile_items == []
    assert not state.param.watchers.get("value", {}).get("value")


def _with_sources(store, monkeypatch, *calls):
    from tests._helpers.agent import WITH_FETCH

    return _open(store, monkeypatch, explore_agent=_agent(*calls), components=WITH_FETCH)


async def test_explore_checks_source_changes(store, monkeypatch):
    app, _ = _with_sources(
        store,
        monkeypatch,
        ("add_node", {"component": "P/srca", "name": "srca"}),
        ("set_config", {"name": "srca", "config": {"value": "different"}}),
    )
    runner = app._agent_session.explore_runner
    await runner.run("Change source")
    assert str(runner.state.tool_calls["call-2"].result).startswith("Refused:")


def test_explore_checks_source_changes_under_a_former_id(store, monkeypatch):
    app, _ = _with_sources(store, monkeypatch)
    ops = app._agent_session.explorations
    ops.add_node("P/srca", name="srca")
    monkeypatch.setattr(ops.editor, "_component_aliases", lambda: {"Old/srca": "P/srca"})
    ops._item(ops.instance_id("srca"))["component_id"] = "Old/srca"
    with pytest.raises(PermissionError, match="does not offer"):
        ops._config_patch("srca", {"value": "different"})


async def test_explore_approval_uses_its_own_nodes(store, monkeypatch):
    from tests._helpers.agent import WITH_FETCH

    app, _ = _open(
        store,
        monkeypatch,
        explore_agent=_agent(),
        components=WITH_FETCH,
        agent_sensitive_components=["T/query"],
    )
    session = app._agent_session
    session.explorations.add_node("T/query", name="q")
    policy = session.explore_runner.approval_policy
    assert policy.requires_approval("set_config", {"name": "q", "config": {"sql": "select 1"}})


def test_scratch_editor_inherits_placement_policy(explore):
    ops, _ = explore
    ops.editor.refuse_placement = lambda cid: "Disabled" if cid == "T/doubler" else None
    scratch = ops._scratch_editor()
    try:
        assert scratch.refuse_placement("T/doubler") == "Disabled"
    finally:
        scratch.dispose()


async def test_explore_adds_a_source_the_host_offers_as_it_is(store, monkeypatch):
    app, _ = _with_sources(
        store,
        monkeypatch,
        ("add_node", {"component": "P/srca", "name": "srca"}),
        ("add_node", {"component": "T/query", "name": "rows"}),
        ("connect", {"source": "srca.text", "target": "rows.table"}),
    )
    session = app._agent_session
    editor = app._editor
    runner = session.explore_runner
    await runner.run("Query source A")
    run = runner.run_id
    exploration = session.explorations.exploration()
    assert exploration.leaves(run) == ["rows"]
    assert _nodes(editor) == ["base"]
    assert await session.add_answer(run, "rows") == "rows"
    assert _nodes(editor) == ["base", "srca", "rows"]
    # Now on the dashboard, the source is not added again: the agent is told to build on it.
    # Its mirror takes another name, since the exploration's own node keeps "srca".
    runner.agent = _agent(("add_node", {"component": "P/srca"}))
    runner.messages = []
    await runner.run("Again")
    assert "The dashboard's node 'dashboard_srca' is this source already" in str(
        runner.state.tool_calls["call-1"].result
    )


async def test_explore_cannot_add_a_source_with_config_of_its_own(store, monkeypatch):
    app, _ = _with_sources(
        store, monkeypatch, ("add_node", {"component": "P/srca", "config": {"value": "x"}})
    )
    runner = app._agent_session.explore_runner
    await runner.run("Load something else")
    assert str(runner.state.tool_calls["call-1"].result).startswith(
        "Refused: 'Source A' with this"
    )
    assert app._agent_session.explorations.exploration().made_by(runner.run_id) == []


async def test_a_source_the_dashboard_has_is_not_loaded_again(store, monkeypatch):
    app, _ = _with_sources(store, monkeypatch, ("add_node", {"component": "T/number"}))
    runner = app._agent_session.explore_runner
    await runner.run("Load the number")
    assert "The dashboard's node 'base' is this source already" in str(
        runner.state.tool_calls["call-1"].result
    )


async def test_an_answer_follows_a_dashboard_node_brought_back_by_undo(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("twice", source="mid.doubled"))
    session = app._agent_session
    editor = app._editor
    session.ops.add_node("T/doubler", name="mid")
    session.ops.connect("base.value", "mid.value")
    editor.end_turn()
    await session.explore_runner.run("Double it again")
    run = session.explore_runner.run_id
    session.ops.remove_node("mid")
    editor.end_turn()
    feed = editor.explore_feed
    feed.shown = True
    exploration = session.explorations.exploration()
    assert exploration.mirrors["mid"].status == REMOVED
    assert editor.undo()
    feed.sync()
    assert exploration.mirrors["mid"].status == "live"
    assert exploration.changed_since(run, "twice") == []
    editor.graph.get_state("base").value = 5
    assert exploration.editor.graph.get_state("twice").doubled == 20
    # Added now, it reads the dashboard's node rather than a frozen copy.
    await session.add_answer(run, "twice")
    assert _nodes(editor) == ["base", "mid", "twice"]
    assert ("mid", "twice") in {(e["source"], e["target"]) for e in editor.graph.edges}


async def test_opening_another_dashboard_during_an_add_leaves_it_alone(store, monkeypatch):
    app, model = _open(
        store,
        monkeypatch,
        explore_agent=_agent(
            ("add_node", {"component": "T/doubler", "name": "twice"}),
            ("connect", {"source": "base.value", "target": "twice.value"}),
            ("add_node", {"component": "T/doubler", "name": "quad"}),
            ("connect", {"source": "twice.doubled", "target": "quad.value"}),
        ),
    )
    session = app._agent_session
    editor = app._editor
    await session.explore_runner.run("Quadruple it")
    run = session.explore_runner.run_id
    other = store.create_asset("alice", "Other")
    other.items.append(AssetItem("twice", "T/number"))
    store.save_asset(other)
    place = session.ops._place_node

    def switching(spec, config, position, name, *args, **kwargs):
        added = place(spec, config, position, name, *args, **kwargs)
        if added == "quad":
            # As if the person opened another dashboard between two writes.
            editor.load_model(store._load_any(other.asset_id))
        return added

    monkeypatch.setattr(session.ops, "_place_node", switching)
    with pytest.raises(Exception, match="Another dashboard was opened"):
        await session.add_answer(run, "quad")
    assert editor.dashboard.asset_id == other.asset_id
    assert _nodes(editor) == ["twice"] and editor.graph.get_state("twice").value == 21
    assert [i.instance_id for i in store._load_any(model.asset_id).items] == ["base"]
    assert session.edit_lock._holders == {}


async def test_a_pruned_answer_keeps_a_card_and_an_added_one_its_place(store, monkeypatch):
    app, _ = _open(store, monkeypatch, explore_agent=_exploring("first"))
    session = app._agent_session
    session.explorations.MAX_RUNS = 1
    runner = session.explore_runner
    await runner.run("One")
    first = runner.run_id
    runner.agent = _exploring("second")
    runner.messages = []
    await runner.run("Two")
    second = runner.run_id
    runner.agent = _exploring("third")
    runner.messages = []
    await session.add_answer(second, "second")
    await runner.run("Three")
    feed = app._editor.explore_feed
    feed.shown = True
    cells = {a.artifact_id: a for a in feed.state.artifacts}
    pruned, added = cells[f"explore:{first}:first"], cells[f"explore:{second}:second"]
    text = feed._render(pruned).object
    assert "no longer live; ask the question again" in text and text.endswith("One")
    assert feed._placement(pruned) is None
    assert feed._placed(added) == "On dashboard as second"
    assert feed._showable(added) == {"name": "second"}
    from panel_flowdash.agent import OperationError

    with pytest.raises(OperationError, match="no longer available"):
        await session.add_answer(first, "first")


def _sources_dashboard(store, monkeypatch, configs, explore_agent):
    from tests._helpers.agent import WITH_FETCH

    model = store.create_asset("alice", "Live")
    for name, config in configs.items():
        model.items.append(AssetItem(name, "P/srca", config=config))
    store.save_asset(model)
    app = _app(
        store, monkeypatch, agent=_agent(), explore_agent=explore_agent, components=WITH_FETCH
    )
    app._load_dashboard_sync(model.asset_id)
    return app


_QUERY_A = (
    ("add_node", {"component": "P/srca", "name": "source_a"}),
    ("add_node", {"component": "T/query", "name": "rows"}),
    ("connect", {"source": "source_a.text", "target": "rows.table"}),
)


async def test_a_source_the_dashboard_has_with_the_same_config_is_reused(store, monkeypatch):
    app = _sources_dashboard(
        store, monkeypatch, {"custom": {"value": "x"}, "plain": {}}, _agent(*_QUERY_A[:1])
    )
    runner = app._agent_session.explore_runner
    await runner.run("Load A")
    # Of the two, the one with the same config is named.
    assert "The dashboard's node 'plain' is this source already" in str(
        runner.state.tool_calls["call-1"].result
    )


async def test_a_source_with_other_config_on_the_dashboard_is_added_apart(store, monkeypatch):
    app = _sources_dashboard(store, monkeypatch, {"srca": {"value": "x"}}, _agent(*_QUERY_A))
    session = app._agent_session
    editor = app._editor
    await session.explore_runner.run("Query A")
    run = session.explore_runner.run_id
    exploration = session.explorations.exploration()
    # The answer reads its own Source A, with the default config, not the dashboard's.
    assert exploration.leaves(run) == ["rows"]
    assert ("source_a", "rows") in {
        (e["source"], e["target"]) for e in exploration.editor.graph.edges
    }
    assert await session.add_answer(run, "rows") == "rows"
    assert _nodes(editor) == ["srca", "source_a", "rows"]
    assert ("source_a", "rows") in {(e["source"], e["target"]) for e in editor.graph.edges}
    assert next(i for i in editor._tile_items if i["instance_id"] == "source_a")["config"] == {}


async def test_adding_reuses_the_dashboards_source_with_the_same_config(store, monkeypatch):
    app = _sources_dashboard(store, monkeypatch, {"custom": {"value": "x"}}, _agent(*_QUERY_A))
    session = app._agent_session
    editor = app._editor
    await session.explore_runner.run("Query A")
    run = session.explore_runner.run_id
    # The dashboard gets Source A as offered after the answer was built.
    session.ops.add_node("P/srca", name="plain")
    editor.end_turn()
    assert await session.add_answer(run, "rows") == "rows"
    assert _nodes(editor) == ["custom", "plain", "rows"]
    assert ("plain", "rows") in {(e["source"], e["target"]) for e in editor.graph.edges}


async def test_a_source_nothing_reads_is_not_an_answer(store, monkeypatch):
    app, _ = _with_sources(store, monkeypatch, ("add_node", {"component": "P/srca"}))
    runner = app._agent_session.explore_runner
    await runner.run("Load A")
    exploration = app._agent_session.explorations.exploration()
    assert len(exploration.made_by(runner.run_id)) == 1
    assert exploration.leaves(runner.run_id) == []


#: The event loop of the test running the slow checks.
_CHECK_LOOP: asyncio.AbstractEventLoop | None = None
#: For each run of the slow check, whether the event loop ran a callback while it held its thread.
_SLOW_CHECKS: list[bool] = []


def _slow_check(config, inputs):
    turned = threading.Event()
    _CHECK_LOOP.call_soon_threadsafe(turned.set)
    _SLOW_CHECKS.append(turned.wait(5))
    return []


@register(
    page=False,
    component=True,
    title="Slow",
    provides=[{"key": "doubled", "type": "int"}],
    requires=[{"key": "value", "type": "int", "required": True}],
    check_config=_slow_check,
)
def slow(config):
    def update(*_):
        config.doubled = None if config.value is None else config.value * 2

    config.param.watch(update, "value")
    update()
    return "slow"


async def test_adding_runs_the_config_checks_off_the_event_loop(store, monkeypatch):
    calls = [("add_node", {"component": "T/slow", "name": "s0"})]
    calls.append(("connect", {"source": "base.value", "target": "s0.value"}))
    for i in range(1, 4):
        calls.append(("add_node", {"component": "T/slow", "name": f"s{i}"}))
        calls.append(("connect", {"source": f"s{i - 1}.doubled", "target": f"s{i}.value"}))
    app, _ = _open(
        store,
        monkeypatch,
        explore_agent=_agent(*calls),
        components={**COMPONENTS, "T/slow": slow},
    )
    session = app._agent_session
    monkeypatch.setitem(globals(), "_CHECK_LOOP", asyncio.get_running_loop())
    await session.explore_runner.run("Slowly")
    run = session.explore_runner.run_id
    _SLOW_CHECKS.clear()
    assert await session.add_answer(run, "s3") == "s3"
    assert _nodes(app._editor) == ["base", "s0", "s1", "s2", "s3"]
    # Each check blocks its thread until the loop runs a callback it schedules: a check
    # run on the loop would wait out its five seconds and report that the loop never turned.
    assert _SLOW_CHECKS == [True] * 4


def _large(store, monkeypatch, explore_agent, nodes=150, tiles=40, edits=20, placed=True):
    """Open a dashboard of *nodes* chained doublers, *tiles* of them shown, after *edits* edits.

    Unless *placed*, the dashboard stores no tile layout and its grid is auto-arranged.
    """
    model = store.create_asset("alice", "Large")
    model.items.append(AssetItem("base", "T/number"))
    for i in range(nodes - 1):
        model.items.append(AssetItem(f"d{i}", "T/doubler", x=200 * (i % 10), y=100 * (i // 10)))
        source = ("base", "value") if i % 10 == 0 else (f"d{i - 1}", "doubled")
        model.edges.append(AssetEdge(*source, f"d{i}", "value"))
    model.tile_layout = [
        {"instance_id": item.instance_id, **({} if i < tiles else {"visible": False})}
        for i, item in enumerate(model.items)
        if placed
    ]
    store.save_asset(model)
    app = _app(store, monkeypatch, agent=_agent(), explore_agent=explore_agent)
    app._load_dashboard_sync(model.asset_id)
    ops = app._agent_session.ops
    for i in range(edits):
        ops.place_tile(f"d{i}", height=200 + i)
        app._editor.end_turn()
    return app


def _deeper(nodes):
    """Script an Explore run that chains four doublers onto the last node of a :func:`_large` dashboard."""
    calls = [("add_node", {"component": "T/doubler", "name": "a0"})]
    calls.append(("connect", {"source": f"d{nodes - 2}.doubled", "target": "a0.value"}))
    for i in range(1, 4):
        calls.append(("add_node", {"component": "T/doubler", "name": f"a{i}"}))
        calls.append(("connect", {"source": f"a{i - 1}.doubled", "target": f"a{i}.value"}))
    return _agent(*calls)


async def _add_profiled(app, run, monkeypatch):
    """Add the answer ``a3`` of Explore run *run* to *app*'s dashboard.

    Return the number of Python calls made from the first write until the
    add next yields to the event loop, and the number of turns the loop took
    during the add before that first write.
    """
    session = app._agent_session
    loop = asyncio.get_running_loop()
    adding, ticks, ticks_at_write = False, 0, None
    writing = cProfile.Profile()
    write = ExplorationOps._write

    def profiled_write(self, *args, **kwargs):
        nonlocal ticks_at_write
        ticks_at_write = ticks
        writing.enable()
        loop.call_soon(writing.disable)
        return write(self, *args, **kwargs)

    async def tick():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.001)
            if adding:
                ticks += 1

    with monkeypatch.context() as patch:
        patch.setattr(ExplorationOps, "_write", profiled_write)
        ticker = asyncio.ensure_future(tick())
        await asyncio.sleep(0)
        adding = True
        try:
            assert await session.add_answer(run, "a3") == "a3"
        finally:
            adding = False
            ticker.cancel()
            writing.disable()
    stats = pstats.Stats(writing).stats
    calls = sum(n for (path, *_), (_, n, *_) in stats.items() if path != "~")
    return calls, ticks_at_write


async def test_adding_to_a_large_dashboard_takes_the_version_once_and_keeps_the_loop_turning(
    store, monkeypatch
):
    from panel_flowdash.agent import yaml_format

    small = _large(store, monkeypatch, _deeper(40), nodes=40, tiles=10)
    await small._agent_session.explore_runner.run("Deeper")
    small_calls, _ = await _add_profiled(
        small, small._agent_session.explore_runner.run_id, monkeypatch
    )
    app = _large(store, monkeypatch, _deeper(150))
    session, editor = app._agent_session, app._editor
    before = _nodes(editor)
    versions = len(editor.edit_history.versions)
    await session.explore_runner.run("Deeper")
    written = []
    dump = yaml_format.dict_to_yaml

    def counted(data):
        written.append(data)
        return dump(data)

    monkeypatch.setattr(yaml_format, "dict_to_yaml", counted)
    calls, ticks_at_write = await _add_profiled(app, session.explore_runner.run_id, monkeypatch)
    # Nine edits, and the whole dashboard is written as YAML once, for its one version,
    # rather than after each edit.
    assert len(written) == 1
    # The add yields to the loop while it checks the answer, before its writes.
    assert ticks_at_write
    # The writes, the grid rebuild and the version do not yield, so they stay close to the
    # size of what is added: on almost four times the nodes and tiles, the same add does
    # less than twice the work, where one more pass over every node per edit takes it over.
    assert calls < 2 * small_calls
    assert _nodes(editor) == [*before, "a0", "a1", "a2", "a3"]
    assert len(editor.edit_history.versions) == versions + 1
    assert "a3:" in editor.edit_history.versions[-1].value
    assert editor.undo() and _nodes(editor) == before


@pytest.mark.parametrize("placed", [True, False], ids=["placed", "auto-arranged"])
@pytest.mark.parametrize("viewing", [False, True], ids=["layout-tab", "view-mode"])
async def test_adding_an_answer_rebuilds_the_tile_grid_once_with_the_same_layout(
    store, monkeypatch, viewing, placed
):
    from panel_flowdash.editor import FlowDash

    calls = [("add_node", {"component": "T/doubler", "name": "a0"})]
    calls.append(("connect", {"source": "d28.doubled", "target": "a0.value"}))
    for i in range(1, 4):
        calls.append(("add_node", {"component": "T/doubler", "name": f"a{i}"}))
        calls.append(("connect", {"source": f"a{i - 1}.doubled", "target": f"a{i}.value"}))
    rebuild = FlowDash._rebuild_tile_grid

    async def add(held):
        app = _large(
            store,
            monkeypatch,
            _agent(*calls),
            nodes=30,
            tiles=10,
            edits=5 if placed else 0,
            placed=placed,
        )
        session, editor = app._agent_session, app._editor
        await session.explore_runner.run("Deeper")
        editor.mode = "dashboard"
        if viewing:
            editor.editable = False
        if not held:
            monkeypatch.setattr(editor, "_holding_tile_grid", nullcontext)
        rebuilds, held_configs = [], []

        def counted(self):
            if not self._grid_holds:
                rebuilds.append(self)
                return rebuild(self)
            rebuild(self)
            # What a save made while the rebuild waits would store.
            held_configs.append(copy.deepcopy(self._grid_config()))

        monkeypatch.setattr(FlowDash, "_rebuild_tile_grid", counted)
        if viewing:
            await editor.explore_feed._add_to_dashboard(
                exploration=session.explore_runner.run_id, node="a3"
            )
        else:
            await session.add_answer(session.explore_runner.run_id, "a3")
        monkeypatch.setattr(FlowDash, "_rebuild_tile_grid", rebuild)
        assert editor.editable and _nodes(editor)[-4:] == ["a0", "a1", "a2", "a3"]
        if held:
            assert held_configs and held_configs[-1] == editor._grid_config()
        return len(rebuilds), editor.layout, editor._tile_grid.layout, editor._grid_config()

    count, *result = await add(held=True)
    unheld, *expected = await add(held=False)
    # One rebuild per added node, one as the waiting tiles are laid out and one as the answer's tile shows.
    assert unheld >= 6
    assert count == 1
    assert result == expected


def test_an_edit_that_fails_inside_a_grid_hold_still_rebuilds_the_grid_once(store, monkeypatch):
    from panel_flowdash.editor import FlowDash

    app = _large(store, monkeypatch, _agent(), nodes=12, tiles=4, edits=0)
    editor = app._editor
    editor.mode = "dashboard"
    rebuild, rebuilds = FlowDash._rebuild_tile_grid, []

    def counted(self):
        if not self._grid_holds:
            rebuilds.append(self)
        return rebuild(self)

    monkeypatch.setattr(FlowDash, "_rebuild_tile_grid", counted)
    with pytest.raises(RuntimeError), editor._holding_tile_grid():
        app._agent_session.ops.place_tile("d5")
        editor._rebuild_tile_grid()
        assert not rebuilds and editor._grid_rebuild_held
        raise RuntimeError("edit failed")
    assert len(rebuilds) == 1
    assert not editor._grid_holds and not editor._grid_rebuild_held
    assert "d5" in editor._grid_ids


def test_the_grid_config_read_inside_a_grid_hold_is_the_one_the_rebuild_applies(
    store, monkeypatch
):
    app = _large(store, monkeypatch, _agent(), nodes=12, tiles=4, edits=0)
    editor = app._editor
    editor.mode = "dashboard"
    narrow = [{"instance_id": "d1", "x": 0, "y": 0, "w": 100, "h": 300}]
    with editor._holding_tile_grid():
        editor._set_tile_layout(editor.layout, {"sm": narrow})
        assert editor._grid_rebuild_held
        held = copy.deepcopy(editor._grid_config())
    assert held["responsive_layouts"] == {"sm": narrow}
    applied = editor._grid_config()["responsive_layouts"]["sm"]
    entry = next(e for e in applied if e["instance_id"] == "d1")
    assert {key: entry[key] for key in narrow[0]} == narrow[0]


def _extension_follow_up(adapter, factor):
    """An Explore agent whose own tool sets s2's factor, through FlowDash's tool-call lifecycle."""
    from pydantic_ai import Agent, FunctionToolset

    from panel_flowdash.agent import DashboardToolCalls, FlowDashDeps, OperationError, guarded
    from tests._helpers.agent import scripted

    def rescale(ctx, factor: int) -> str:
        ctx.deps.ops.set_config("s2", {"factor": factor})
        if factor > 5:
            raise OperationError("A factor above 5 hides the trend; use at most 5.")
        return f"Scaled by {factor}."

    toolset = FunctionToolset(max_retries=0)
    capabilities = []
    if adapter == "guarded":
        toolset.add_function(guarded(rescale, lock=True, listen=True), takes_ctx=True)
    else:
        toolset.add_function(rescale, takes_ctx=True)
        capabilities.append(DashboardToolCalls([], editing=["rescale"]))
    return Agent(
        scripted(("rescale", {"factor": factor})),
        deps_type=FlowDashDeps,
        toolsets=[toolset],
        capabilities=capabilities,
    )


@pytest.mark.parametrize("adapter", ["guarded", "capability"])
@pytest.mark.parametrize("factor", [3, 7], ids=["kept", "taken-back"])
async def test_an_extension_tool_edits_a_copy_and_takes_it_back_when_it_fails(
    store, monkeypatch, adapter, factor
):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    runner.agent = _extension_follow_up(adapter, factor)
    runner.messages = []
    await runner.run("Rescale")
    exploration = session.explorations.exploration()
    assert _config(exploration, "s2") == {}
    call = runner.state.tool_calls["call-1"]
    if factor == 3:
        assert _config(exploration, "s2_2") == {"factor": 3}
        assert "Scaled by 3." in str(call.result) and "Use 's2_2'" in str(call.result)
    else:
        # The copies the failed call made are gone, and its retry ran out.
        assert _nodes(exploration.editor) == ["base", "sc", "s2"]
        assert call.status == "failed"


def _parallel_follow_up(adapter, factor):
    """An Explore agent whose own async edit of s2 yields to its own read, both in one step."""
    from pydantic_ai import Agent, FunctionToolset

    from panel_flowdash.agent import DashboardToolCalls, FlowDashDeps, OperationError, guarded
    from tests._helpers.agent import responses

    async def rescale(ctx, factor: int) -> str:
        ctx.deps.ops.set_config("s2", {"factor": factor})
        await asyncio.sleep(0.01)
        if factor > 5:
            raise OperationError("A factor above 5 hides the trend; use at most 5.")
        return f"Scaled by {factor}."

    async def peek(ctx) -> str:
        return "Peeked."

    toolset = FunctionToolset(max_retries=0)
    capabilities = []
    if adapter == "capability":
        toolset.add_function(rescale, takes_ctx=True)
        toolset.add_function(peek, takes_ctx=True)
        capabilities.append(DashboardToolCalls(["peek"], editing=["rescale"]))
    else:
        # Registered without sequential=True, the helper alone keeps the calls apart.
        toolset.add_function(guarded(rescale, lock=True, listen=True), takes_ctx=True)
        toolset.add_function(guarded(peek), takes_ctx=True)
    return Agent(
        responses([("rescale", {"factor": factor}), ("peek", {})]),
        deps_type=FlowDashDeps,
        toolsets=[toolset],
        capabilities=capabilities,
    )


@pytest.mark.parametrize("adapter", ["guarded", "capability"])
@pytest.mark.parametrize("factor", [3, 7], ids=["kept", "taken-back"])
async def test_a_read_alongside_an_extension_edit_keeps_its_copies_apart(
    store, monkeypatch, adapter, factor
):
    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    runner = session.explore_runner
    await runner.run("Scale it")
    runner.agent = _parallel_follow_up(adapter, factor)
    runner.messages = []
    await runner.run("Rescale and look")
    exploration = session.explorations.exploration()
    edit, read = runner.state.tool_calls["call-0-0"], runner.state.tool_calls["call-0-1"]
    assert _config(exploration, "s2") == {}
    # The read neither takes the edit's rollback nor its note about the copies.
    assert "s2_2" not in str(read.result)
    if factor == 3:
        assert str(read.result) == "Peeked."
        assert _config(exploration, "s2_2") == {"factor": 3}
        assert "Use 's2_2'" in str(edit.result)
    else:
        assert _nodes(exploration.editor) == ["base", "sc", "s2"]
        assert edit.status == "failed"


async def test_a_cancelled_edit_takes_back_its_copies_while_a_read_waits(store, monkeypatch):
    from panel_flowdash.agent import FlowDashDeps, run_tool_call

    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    await session.explore_runner.run("Scale it")
    exploration = session.explorations.exploration()
    deps = FlowDashDeps(session.explorations)
    copied = asyncio.Event()

    async def rescale():
        deps.ops.set_config("s2", {"factor": 3})
        copied.set()
        await asyncio.sleep(10)

    edit = asyncio.ensure_future(run_tool_call(deps, rescale, run_id="next", lock=True))
    await copied.wait()
    read = asyncio.ensure_future(run_tool_call(deps, lambda: "Peeked.", run_id="next"))
    await asyncio.sleep(0)
    assert not read.done()
    edit.cancel()
    with pytest.raises(asyncio.CancelledError):
        await edit
    assert await read == "Peeked."
    assert _nodes(exploration.editor) == ["base", "sc", "s2"]


@pytest.mark.parametrize("nesting", ["await", "task"])
async def test_a_read_inside_a_failing_edit_leaves_its_copies_to_take_back(
    store, monkeypatch, nesting
):
    from pydantic_ai import ModelRetry

    from panel_flowdash.agent import FlowDashDeps, OperationError, run_tool_call

    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    await session.explore_runner.run("Scale it")
    exploration = session.explorations.exploration()
    deps = FlowDashDeps(session.explorations)
    reads = []

    async def rescale():
        deps.ops.set_config("s2", {"factor": 7})
        read = run_tool_call(deps, deps.ops.get_dashboard, run_id="next")
        if nesting == "task":
            read = asyncio.create_task(read)
        reads.append(await read)
        raise OperationError("A factor above 5 hides the trend; use at most 5.")

    with pytest.raises(ModelRetry):
        await run_tool_call(deps, rescale, run_id="next", lock=True)
    assert "s2_2" in reads[0]
    assert _nodes(exploration.editor) == ["base", "sc", "s2"]


async def test_a_read_inside_an_edit_leaves_its_note_to_the_edit(store, monkeypatch):
    from panel_flowdash.agent import FlowDashDeps, run_tool_call

    app, _ = _open(store, monkeypatch, explore_agent=_scaled_chain())
    session = app._agent_session
    await session.explore_runner.run("Scale it")
    exploration = session.explorations.exploration()
    deps = FlowDashDeps(session.explorations)

    async def rescale():
        deps.ops.set_config("s2", {"factor": 3})
        read = await run_tool_call(deps, lambda: "Peeked.", run_id="next")
        assert read == "Peeked."
        return "Scaled by 3."

    result = await run_tool_call(deps, rescale, run_id="next", lock=True)
    assert "Use 's2_2'" in result
    assert _config(exploration, "s2_2") == {"factor": 3}


async def test_cancelling_first_add_lets_waiter_retry():
    from panel_flowdash.agent.exploration import ExplorationOps

    ops = ExplorationOps.__new__(ExplorationOps)
    ops._adding = {}
    calls = 0
    first_started = asyncio.Event()

    async def fake_add(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            first_started.set()
            await asyncio.sleep(10)
        return "added_name"

    ops._add = fake_add
    first = asyncio.create_task(ops.add_to_dashboard("run-1", "ans-1"))
    await first_started.wait()
    second = asyncio.create_task(ops.add_to_dashboard("run-1", "ans-1"))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert await second == "added_name"
    assert not second.cancelled()
    assert calls == 2


async def test_cancelling_waiter_does_not_cancel_first_add():
    from panel_flowdash.agent.exploration import ExplorationOps

    ops = ExplorationOps.__new__(ExplorationOps)
    ops._adding = {}
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_add(*args, **kwargs):
        started.set()
        await release.wait()
        return "added_name"

    ops._add = fake_add
    first = asyncio.create_task(ops.add_to_dashboard("run-1", "ans-1"))
    await started.wait()
    second = asyncio.create_task(ops.add_to_dashboard("run-1", "ans-1"))
    await asyncio.sleep(0)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    release.set()
    assert await first == "added_name"


async def test_cancelling_first_add_lets_waiter_retry_through_real_add(store, monkeypatch):
    app, model = _open(store, monkeypatch, explore_agent=_exploring("twice"))
    session = app._agent_session
    editor = app._editor
    await session.explore_runner.run("Double it")
    run = session.explore_runner.run_id
    ops = session.explorations

    waiting = asyncio.Event()
    await session.edit_lock.acquire(model.asset_id, "hold", ADD_LABEL)
    try:
        first = asyncio.create_task(
            ops.add_to_dashboard(
                run,
                "twice",
                question="Double it",
                edit_lock=session.edit_lock,
                on_wait=lambda _label: waiting.set(),
            )
        )
        await waiting.wait()
        second = asyncio.create_task(
            ops.add_to_dashboard(
                run,
                "twice",
                question="Double it",
                edit_lock=session.edit_lock,
            )
        )
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    finally:
        session.edit_lock.release("hold")

    assert await second == "twice"
    assert not second.cancelled()
    assert _nodes(editor) == ["base", "twice"]
    assert len(editor.turns) == 1


def test_exploration_editor_forwards_defer_to_base():
    from panel_flowdash.agent.exploration import _ExplorationEditor

    class Base:
        def _instantiate_for_node(self, entry, node_state, config_state=None, *, defer=None):
            return ("base", defer)

    class Editor(_ExplorationEditor, Base):
        pass

    marker = object()
    assert Editor()._instantiate_for_node(None, None, defer=marker) == ("base", marker)
