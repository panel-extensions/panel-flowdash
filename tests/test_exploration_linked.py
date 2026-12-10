"""An Explore answer wired from several nodes: the views it is worked through show, and are added, with it."""

import pytest

pytest.importorskip("pydantic_ai")

from panel_flowdash import register
from panel_flowdash.ui import tile_layout

from .test_agent_ops import COMPONENTS
from .test_exploration import _agent, _nodes, _open


@register(
    page=False,
    component=True,
    title="Picker",
    tags=["view"],
    requires=[{"key": "value", "type": "int", "required": True}],
    provides=[{"key": "picked", "type": "int"}],
)
def picker(config):
    """A view whose selection is an output, like a map's lasso."""

    def update(*_):
        config.picked = config.value

    config.param.watch(update, "value")
    update()
    return "picker"


LINKED = {**COMPONENTS, "T/picker": picker}


def _linked_run(*more):
    """An Explore agent placing a picker on ``base`` and a summary of its selection."""
    return _agent(
        ("add_node", {"component": "T/picker", "name": "cells"}),
        ("connect", {"source": "base.value", "target": "cells.value"}),
        ("add_node", {"component": "T/doubler", "name": "summary"}),
        ("connect", {"source": "cells.picked", "target": "summary.value"}),
        *more,
    )


async def _asked(store, monkeypatch, agent, question="Map it and summarize what I pick"):
    app, _model = _open(store, monkeypatch, explore_agent=agent, components=LINKED)
    session = app._agent_session
    await session.explore_runner.run(question)
    run = session.explore_runner.run_id
    return app, session, run, session.explorations.exploration()


@pytest.fixture
def store():
    from panel_flowdash import MemoryAssetStore

    return MemoryAssetStore()


async def test_a_view_feeding_the_answer_is_an_answer_too(store, monkeypatch):
    app, session, run, exploration = await _asked(store, monkeypatch, _linked_run())
    assert exploration.leaves(run) == ["summary"]
    assert exploration.answer_nodes(run) == ["cells", "summary"]
    assert exploration.linked(run, "summary") == ["cells", "summary"]
    answers = session.explorations.answers(app._editor.dashboard.asset_id, run)
    assert [(a.node, a.linked) for a in answers] == [
        ("cells", ("cells", "summary")),
        ("summary", ("cells", "summary")),
    ]
    feed = app._editor.explore_feed
    feed.shown = True
    feed.sync()
    cards = [a.artifact_id for a in feed.state.artifacts if a.artifact_id.startswith("explore:")]
    assert cards == [f"explore:{run}:cells", f"explore:{run}:summary"]
    assert feed._answer_note(exploration, run, "cells")["object"] == (
        "Selecting here updates 'summary'."
    )
    assert feed._answer_note(exploration, run, "summary")["object"] == (
        "Follows the selection on 'cells' above."
    )


async def test_answers_that_only_read_the_same_data_are_apart(store, monkeypatch):
    agent = _agent(
        ("add_node", {"component": "T/number", "name": "n"}),
        ("add_node", {"component": "T/doubler", "name": "twice"}),
        ("connect", {"source": "n.value", "target": "twice.value"}),
        ("add_node", {"component": "T/scaled", "name": "other"}),
        ("connect", {"source": "n.value", "target": "other.value"}),
    )
    app, _session, run, exploration = await _asked(store, monkeypatch, agent)
    assert exploration.answer_nodes(run) == ["twice", "other"]
    assert exploration.linked(run, "twice") == ["twice"]
    assert app._editor.explore_feed._answer_note(exploration, run, "twice")["visible"] is False


async def test_a_chain_without_a_view_in_it_is_still_one_answer(store, monkeypatch):
    agent = _agent(
        ("add_node", {"component": "T/doubler", "name": "twice"}),
        ("connect", {"source": "base.value", "target": "twice.value"}),
        ("add_node", {"component": "T/doubler", "name": "quad"}),
        ("connect", {"source": "twice.doubled", "target": "quad.value"}),
    )
    _app, _session, run, exploration = await _asked(store, monkeypatch, agent)
    assert exploration.answer_nodes(run) == ["quad"]


async def test_adding_a_linked_answer_adds_its_group_in_one_undo(store, monkeypatch):
    app, session, run, _exploration = await _asked(store, monkeypatch, _linked_run())
    editor = app._editor
    name = await session.add_answer(run, "summary")
    assert name == "summary"
    assert _nodes(editor) == ["base", "cells", "summary"]
    assert {(e["source"], e["target"]) for e in editor.graph.edges} == {
        ("base", "cells"),
        ("cells", "summary"),
    }
    grid = [i["instance_id"] for i in tile_layout.grid_tiles(editor)]
    assert "cells" in grid and "summary" in grid
    (turn,) = editor.turns
    assert turn.run == run
    asset_id = editor.dashboard.asset_id
    assert [a.added for a in session.explorations.answers(asset_id, run)] == ["cells", "summary"]
    # Adding the other card of the group adds nothing more.
    assert await session.add_answer(run, "cells") == "cells"
    assert _nodes(editor) == ["base", "cells", "summary"]
    assert editor.undo() and _nodes(editor) == ["base"]


async def test_adding_a_linked_answer_to_a_report_shows_each_of_its_views(store, monkeypatch):
    app, session, run, exploration = await _asked(store, monkeypatch, _linked_run())
    explorations = session.explorations
    plan = explorations._plan(exploration, exploration.linked(run, "summary"))
    assert [iid for iid, _ in plan.create] == ["cells", "summary"]
    shown = []
    monkeypatch.setattr(type(app._editor), "is_report", property(lambda self: True))
    monkeypatch.setattr(
        type(app._editor),
        "show_in_report",
        lambda self, instance_id, label=None: shown.append(instance_id),
    )
    await session.add_answer(run, "summary")
    assert shown == ["cells", "summary"]
