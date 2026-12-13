"""Tests for moving and copying nodes between assets, see graph_ops.move_nodes and copy_into."""

from __future__ import annotations

import importlib.util

import pytest

from panel_flowdash import AssetEdge, AssetItem, AssetModel
from panel_flowdash.asset_store import REPORT_KIND
from panel_flowdash.graph_ops import (
    DEFAULT_DOWNSTREAM,
    copy_into,
    move_nodes,
    plan_move,
)
from panel_flowdash.groups import DashboardGroup
from panel_flowdash.parameters import DashboardParameter

needs_pydantic_ai = pytest.mark.skipif(
    importlib.util.find_spec("pydantic_ai") is None, reason="needs pydantic_ai"
)


def _item(iid, component="comp", y=0, **config):
    return AssetItem(instance_id=iid, component_id=component, x=0, y=y, config=dict(config))


def _edge(src, dst):
    return AssetEdge(source=src, source_port="out", target=dst, target_port="in")


def _source(**kwargs):
    """``sql -> chart``, ``sql -> table``, ``chart`` and ``table`` are tiles."""
    return AssetModel(
        asset_id="src",
        user_id="u",
        title="Source",
        items=[
            _item("sql", "sql", query="select 1"),
            _item("chart", y=100),
            _item("table", y=200),
        ],
        edges=[_edge("sql", "chart"), _edge("sql", "table")],
        tile_layout=[
            {"instance_id": "chart", "index": 0, "width": 600, "height": 300, "frame": "card"},
            {"instance_id": "table", "index": 1, "width": 400},
        ],
        **kwargs,
    )


def _target(**kwargs):
    return AssetModel(asset_id="dst", user_id="u", title="Target", **kwargs)


def _ids(model):
    return [item.instance_id for item in model.nodes()]


def test_default_downstream_keeps_a_copy():
    assert DEFAULT_DOWNSTREAM == "copy"


def test_shared_upstream_is_copied_and_the_selection_moves():
    source, target = _source(), _target()
    chart_uid, sql_uid = source.node("chart").uid, source.node("sql").uid

    result = move_nodes(source, ["chart"], target)

    assert result.plan.moved == ["chart"]
    assert result.plan.copied == ["sql"]
    assert _ids(source) == ["sql", "table"]
    assert source.node("sql").uid == sql_uid
    assert sorted(_ids(target)) == ["chart", "sql"]
    moved = target.node("chart")
    assert moved.uid == chart_uid
    assert moved.copied_from is None
    copied = target.node("sql")
    assert copied.uid != sql_uid
    assert copied.copied_from == {"asset": "src", "uid": sql_uid}
    assert [(e.source, e.target) for e in target.edges] == [("sql", "chart")]
    assert [(e.source, e.target) for e in source.edges] == [("sql", "table")]


def test_upstream_nothing_else_uses_moves_with_its_uid():
    source, target = _source(), _target()
    uids = {item.instance_id: item.uid for item in source.nodes()}

    result = move_nodes(source, ["chart", "table"], target)

    assert result.plan.moved == ["sql", "chart", "table"]
    assert result.plan.copied == []
    assert source.nodes() == []
    assert {item.instance_id: item.uid for item in target.nodes()} == uids


def test_downstream_left_behind_keeps_a_copy_by_default():
    source = AssetModel(
        asset_id="src",
        user_id="u",
        title="Source",
        items=[_item("sql"), _item("agg"), _item("kpi")],
        edges=[_edge("sql", "agg"), _edge("agg", "kpi")],
    )
    target = _target()
    agg_uid = source.node("agg").uid

    result = move_nodes(source, ["agg"], target)

    assert result.plan.readers == ["kpi"]
    assert result.plan.kept == ["agg"]
    assert result.plan.copied == ["sql"]
    assert target.node("agg").uid == agg_uid
    kept = source.node("agg")
    assert kept.uid != agg_uid
    assert kept.copied_from == {"asset": "dst", "uid": agg_uid}
    assert [(e.source, e.target) for e in source.edges] == [("sql", "agg"), ("agg", "kpi")]


def test_downstream_left_behind_can_be_included():
    source = AssetModel(
        asset_id="src",
        user_id="u",
        title="Source",
        items=[_item("sql"), _item("agg"), _item("kpi")],
        edges=[_edge("sql", "agg"), _edge("agg", "kpi")],
    )
    target = _target()

    result = move_nodes(source, ["agg"], target, downstream="include")

    assert result.plan.included == ["kpi"]
    assert source.nodes() == []
    assert sorted(_ids(target)) == ["agg", "kpi", "sql"]


def test_downstream_left_behind_can_be_disconnected():
    source = AssetModel(
        asset_id="src",
        user_id="u",
        title="Source",
        items=[_item("sql"), _item("agg"), _item("kpi")],
        edges=[_edge("sql", "agg"), _edge("agg", "kpi")],
    )
    target = _target()

    result = move_nodes(source, ["agg"], target, downstream="disconnect")

    assert [(e.source, e.target) for e in result.plan.disconnected] == [("agg", "kpi")]
    assert result.plan.moved == ["sql", "agg"]
    assert _ids(source) == ["kpi"]
    assert source.edges == []


def test_unknown_downstream_choice_is_refused():
    with pytest.raises(ValueError, match="downstream"):
        plan_move(_source(), ["chart"], downstream="drop")


def test_nothing_to_move_is_refused():
    with pytest.raises(ValueError):
        move_nodes(_source(), ["missing"], _target())


def test_moving_to_the_same_asset_is_refused():
    source = _source()
    with pytest.raises(ValueError, match="another asset"):
        move_nodes(source, ["chart"], source)


def test_target_reuses_an_equivalent_upstream_node():
    source = _source()
    target = _target(items=[_item("orders", "sql", query="select 1")])

    result = move_nodes(source, ["chart"], target)

    assert result.id_map["sql"] == "orders"
    assert sorted(_ids(target)) == ["chart", "orders"]
    assert [(e.source, e.target) for e in target.edges] == [("orders", "chart")]


def test_colliding_instance_ids_are_renamed_but_uids_kept():
    source = _source()
    uid = source.node("chart").uid
    target = _target(items=[_item("chart", "other")])

    result = move_nodes(source, ["chart"], target)

    assert result.id_map["chart"] == "chart_2"
    assert target.node("chart_2").uid == uid


def test_tiles_keep_their_size_and_go_after_the_target_tiles():
    source = _source()
    target = _target(
        items=[_item("existing", "other")],
        tile_layout=[{"instance_id": "existing", "index": 0, "width": 1200}],
    )

    move_nodes(source, ["table", "chart"], target)

    assert target.tile_layout == [
        {"instance_id": "existing", "index": 0, "width": 1200},
        {"instance_id": "chart", "index": 1, "width": 600, "height": 300, "frame": "card"},
        {"instance_id": "table", "index": 2, "width": 400},
    ]
    assert source.tile_layout == []


def test_canvas_positions_go_below_the_target_graph():
    source = _source()
    target = _target(items=[_item("existing", "other", y=500)])

    move_nodes(source, ["chart"], target)

    moved = {item.instance_id: item.y for item in target.nodes()}
    assert min(moved["chart"], moved["sql"]) > 500
    assert moved["chart"] - moved["sql"] == 100


def test_report_blocks_are_appended_in_order():
    source = _source(report={"blocks": [{"text": "Intro"}, {"node": "table"}, {"node": "chart"}]})
    target = _target(kind=REPORT_KIND, report={"blocks": [{"text": "Existing"}]})

    move_nodes(source, ["chart", "table"], target)

    assert target.report["blocks"] == [{"text": "Existing"}, {"node": "table"}, {"node": "chart"}]
    assert target.tile_layout == []
    assert source.report["blocks"] == [{"text": "Intro"}]


def test_a_dashboard_without_a_report_moves_its_tiles_as_blocks():
    source = _source()
    target = _target(kind=REPORT_KIND, report={"blocks": []})

    move_nodes(source, ["table", "chart"], target)

    assert target.report["blocks"] == [{"node": "chart"}, {"node": "table"}]


def test_a_group_moves_only_when_all_its_members_move():
    source = _source(
        groups=[
            DashboardGroup(id="views", label="Views", nodes=["chart", "table"]),
            DashboardGroup(id="pair", nodes=["sql", "chart"]),
        ]
    )
    target = _target()

    result = move_nodes(source, ["chart", "table"], target)

    assert result.groups == ["views"]
    assert [(g.id, g.label, g.nodes) for g in target.groups] == [
        ("views", "Views", ["chart", "table"])
    ]
    assert source.groups == []


def test_partially_moved_group_loses_its_moving_members():
    source = _source(groups=[DashboardGroup(id="views", nodes=["chart", "table"])])
    target = _target()

    move_nodes(source, ["chart"], target)

    assert [(g.id, g.nodes) for g in source.groups] == [("views", ["table"])]
    assert target.groups == []


def test_parameters_go_with_their_node_or_are_reused():
    source = _source(
        parameters={
            "query": DashboardParameter(node="sql", field="query"),
            "title": DashboardParameter(node="chart", field="title"),
            "other": DashboardParameter(node="table", field="title"),
        }
    )
    target = _target(parameters={"title": DashboardParameter(node="kpi", field="label")})

    result = move_nodes(source, ["chart"], target)

    assert result.parameters == ["query", "title_2"]
    assert target.parameters["title_2"].node == "chart"
    assert target.parameters["query"].node == "sql"
    assert sorted(source.parameters) == ["other", "query"]


def test_global_filters_are_copied_or_reused():
    source = _source(
        filters=[
            {"column": "region", "label": "Region", "widget": "select"},
            {"column": "year", "widget": "range", "exclude": ["chart"]},
            {"column": "state", "widget": "select", "exclude": ["table"]},
        ]
    )
    target = _target(filters=[{"column": "state", "widget": "select"}])

    result = move_nodes(source, ["chart"], target)

    assert result.filters == ["Region", "state"]
    assert target.filters == [
        {"column": "state", "widget": "select"},
        {"column": "region", "label": "Region", "widget": "select"},
    ]
    assert source.filters[1] == {"column": "year", "widget": "range"}


def test_turns_that_made_the_nodes_go_along():
    from panel_flowdash.turns import AssetTurn

    source = _source(turns=[AssetTurn(id="t1", actor="agent"), AssetTurn(id="t2")])
    source.node("chart").origin = "t1"
    target = _target()

    move_nodes(source, ["chart"], target)

    assert [turn.id for turn in target.turns] == ["t1"]
    assert [turn.id for turn in source.turns] == ["t1", "t2"]


def test_copy_leaves_the_source_alone_and_gives_fresh_uids():
    source = _source()
    before = source.to_dict()
    target = _target()

    result = copy_into(source, ["chart"], target)

    assert source.to_dict() == before
    assert result.plan.mode == "copy"
    assert result.plan.copied == ["sql", "chart"]
    for item in target.nodes():
        assert item.uid != source.node(item.instance_id).uid
        assert item.copied_from == {"asset": "src", "uid": source.node(item.instance_id).uid}
    assert [e["instance_id"] for e in target.tile_layout] == ["chart"]


def test_moved_nodes_survive_a_store_round_trip(tmp_path):
    from panel_flowdash import AssetStore

    store = AssetStore(tmp_path / "assets.db")
    source = store.create_asset("u", "Source")
    target = store.create_asset("u", "Target")
    model = _source()
    model.asset_id, model.revision = source.asset_id, source.revision
    store.save_asset(model)
    uid = model.node("chart").uid
    loaded = store.load_asset("u", source.asset_id)

    move_nodes(loaded, ["chart"], target)
    store.save_asset(loaded)
    store.save_asset(target)

    reloaded = store.load_asset("u", target.asset_id)
    assert reloaded.node("chart").uid == uid
    assert store.load_asset("u", source.asset_id).node("chart") is None


# --------------------------------------------------------------------------
# Moving from an editor, through a store
# --------------------------------------------------------------------------

import param

from panel_flowdash import (
    FlowDash,
    JSONFolderAssetStore,
    MemoryAssetStore,
    move as move_mod,
    register,
)
from panel_flowdash.asset_store import AssetStore


class _NumConfig(param.Parameterized):
    amount = param.Integer(default=1)


@register(
    page=False,
    component=True,
    title="Number",
    config_schema=_NumConfig,
    provides=[{"key": "value", "type": "int"}],
)
def _mv_num(config):
    config.value = 1
    return "num"


@register(
    page=False,
    component=True,
    title="Doubler",
    requires=[{"key": "value", "type": "int", "required": True}],
    provides=[{"key": "doubled", "type": "int"}],
)
def _mv_doubler(config):
    config.doubled = (config.value or 0) * 2
    return f"doubled={config.doubled}"


_COMPONENTS = {"M/num": _mv_num, "M/doubler": _mv_doubler}


@pytest.fixture(params=["sqlite", "json", "sql", "memory"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return AssetStore(tmp_path / "move.db")
    if request.param == "sql":
        from panel_flowdash.sql_store import SQLAssetStore

        return SQLAssetStore(request.getfixturevalue("sql_database"))
    if request.param == "json":
        return JSONFolderAssetStore(tmp_path / "assets")
    return MemoryAssetStore()


@pytest.fixture
def editor(store):
    editor = FlowDash(
        components=_COMPONENTS,
        include_builtin_components=False,
        store=store,
        user="alice",
        notifications=False,
    )
    editor.new_dashboard("Sales")
    editor.add_component("M/num", instance_id="src")
    editor.add_component("M/doubler", instance_id="double")
    editor.add_component("M/doubler", instance_id="other")
    editor.connect("src", "value", "double", "value")
    editor.connect("src", "value", "other", "value")
    editor.save()
    yield editor
    editor.dispose()


def _stored_ids(store, asset_id):
    return sorted(item.instance_id for item in store.get_asset(asset_id).nodes())


def test_move_to_a_new_dashboard_saves_both_with_history(editor, store):
    uid = editor.to_model().node("double").uid

    done = editor.move_to(["double"], kind="dashboard", title="Doubles")

    source_id = editor.dashboard.asset_id
    assert _stored_ids(store, source_id) == ["other", "src"]
    assert _stored_ids(store, done.target.asset_id) == ["double", "src"]
    assert store.get_asset(done.target.asset_id).node("double").uid == uid
    assert done.label == "Moved 1 node to Doubles"
    target_history = store.load_history(done.target.asset_id)
    assert any(
        r.get("metadata", {}).get("label") == "Moved 1 node from Sales" for r in target_history
    )
    assert editor._history.undo_label == "Moved 1 node to Doubles"


def test_undo_takes_the_nodes_back_out_of_the_target(editor, store):
    target = store.create_asset("alice", "Existing")
    done = editor.move_to(["double"], target.asset_id)
    assert _stored_ids(store, target.asset_id) == ["double", "src"]

    assert editor.undo()

    assert sorted(item.instance_id for item in editor.to_model().nodes()) == [
        "double",
        "other",
        "src",
    ]
    assert _stored_ids(store, target.asset_id) == []
    assert _stored_ids(store, editor.dashboard.asset_id) == ["double", "other", "src"]

    assert editor.redo()

    assert _stored_ids(store, target.asset_id) == ["double", "src"]
    assert _stored_ids(store, editor.dashboard.asset_id) == ["other", "src"]
    assert done.taken_back is None


def test_undo_deletes_a_target_the_move_created(editor, store):
    done = editor.move_to(["double"], kind="report", title="Doubles report")
    assert store.get_asset(done.target.asset_id).kind == "report"

    assert editor.undo()

    assert store.get_asset(done.target.asset_id) is None


def test_undo_leaves_a_target_edited_since(editor, store):
    target = store.create_asset("alice", "Existing")
    done = editor.move_to(["double"], target.asset_id)
    edited = store.get_asset(target.asset_id)
    edited.title = "Existing, renamed"
    store.save_asset(edited)

    assert editor.undo()

    assert _stored_ids(store, done.target.asset_id) == ["double", "src"]
    assert "double" in {item.instance_id for item in editor.to_model().nodes()}


def test_copy_to_leaves_the_source_unchanged(editor, store):
    target = store.create_asset("alice", "Existing")
    before = editor.to_model().to_dict()

    done = editor.move_to(["double"], target.asset_id, mode="copy")

    assert editor.to_model().to_dict()["items"] == before["items"]
    assert not editor.dirty
    copied = store.get_asset(target.asset_id).node("double")
    assert copied.copied_from["asset"] == editor.dashboard.asset_id
    assert done.label == "Copied 1 node to Existing"


def test_comments_on_moved_nodes_move_with_them(editor, store):
    source_id = editor.dashboard.asset_id
    store.update_comments(
        source_id,
        lambda doc: {
            "comments": [
                {
                    "id": "c1",
                    "author": "alice",
                    "body": "hi",
                    "created": "2026-12-13T00:00:00Z",
                    "anchor": {"kind": "node", "id": "double"},
                },
                {
                    "id": "c2",
                    "author": "bob",
                    "body": "re",
                    "created": "2026-12-13T00:01:00Z",
                    "thread": "c1",
                },
                {
                    "id": "c3",
                    "author": "bob",
                    "body": "other",
                    "created": "2026-12-13T00:02:00Z",
                    "anchor": {"kind": "node", "id": "other"},
                },
            ]
        },
    )
    target = store.create_asset("alice", "Existing")

    done = editor.move_to(["double"], target.asset_id)

    assert done.comments == ["c1"]
    assert [c["id"] for c in store.load_comments(source_id)["comments"]] == ["c3"]
    assert [c["id"] for c in store.load_comments(target.asset_id)["comments"]] == ["c1", "c2"]

    editor.undo()

    assert sorted(c["id"] for c in store.load_comments(source_id)["comments"]) == [
        "c1",
        "c2",
        "c3",
    ]


def test_targets_are_editable_assets_other_than_the_open_one(editor, store):
    mine = store.create_asset("alice", "B mine")
    report = store.create_asset("alice", "A report", kind="report")
    store.create_asset("bob", "Not mine")

    found = move_mod.targets(editor)

    assert [m.asset_id for m in found] == [report.asset_id, mine.asset_id]


def test_preview_explains_shared_upstream():
    source = _source()
    step = move_mod.plan(source, ["chart"])

    lines = move_mod.describe(source, step, "Fraud")

    assert lines[0] == "1 node moves to *Fraud*."
    assert lines[1] == "1 upstream node is copied because *table* still uses it."


class _Ctx:
    def __init__(self, editor, approved=False):
        from types import SimpleNamespace

        from panel_flowdash.agent.ops import DashboardOps

        self.deps = SimpleNamespace(ops=DashboardOps(editor))
        self.tool_call_approved = approved


@needs_pydantic_ai
def test_the_agent_only_proposes_until_the_person_confirms(editor, store):
    from pydantic_ai.exceptions import ApprovalRequired

    from panel_flowdash.agent.tools import move_nodes as move_tool

    with pytest.raises(ApprovalRequired):
        move_tool(_Ctx(editor), ["double"], new="report", title="Doubles")

    assert store.all_assets("report") == []
    assert _stored_ids(store, editor.dashboard.asset_id) == ["double", "other", "src"]

    message = move_tool(_Ctx(editor, approved=True), ["double"], new="report", title="Doubles")

    assert message == "Moved 1 node to Doubles."
    assert [m.title for m in store.all_assets("report")] == ["Doubles"]


@needs_pydantic_ai
def test_a_proposal_naming_an_unknown_node_or_target_fails_before_asking(editor, store):
    from panel_flowdash.agent.ops import OperationError
    from panel_flowdash.agent.tools import copy_nodes as copy_tool

    with pytest.raises(OperationError):
        copy_tool(_Ctx(editor), ["nope"], new="dashboard")
    with pytest.raises(OperationError, match="No dashboard or report"):
        copy_tool(_Ctx(editor), ["double"], target="Nowhere")


class _State:
    def __init__(self):
        self.decisions = []

    def resolve_approval(self, tool_call_id, approved, args=None, reason=None, user=None):
        self.decisions.append((approved, reason))
        self.request.param.update(status="approved" if approved else "denied", reason=reason)


def _proposal(editor, tool, **args):
    from panel_agents.state import ApprovalRequest

    from panel_flowdash.ui.move_dialog import move_approvals

    state = _State()
    state.request = ApprovalRequest(tool_call_id="c1", tool_name=tool, args=args)
    return move_approvals(editor)(state.request, state), state


def test_the_proposal_card_previews_and_confirms(editor, store):
    target = store.create_asset("alice", "Fraud overview")
    card, state = _proposal(editor, "copy_nodes", nodes=["double"], target="Fraud overview")

    assert card.preview.object.startswith("**Copy to *Fraud overview*?**")
    assert "1 node is copied to *Fraud overview*" in card.preview.object
    card.decide(True)

    assert state.decisions == [(True, None)]
    assert not card.actions.visible
    assert card.outcome.object == "Confirmed."
    assert store.get_asset(target.asset_id).nodes() == []


def test_change_opens_the_dialog_prefilled_and_cancels_the_call(editor, store):
    card, state = _proposal(editor, "move_nodes", nodes=["double"], new="report", title="Doubles")

    card.decide(False, change=True)

    assert state.decisions[0][0] is False
    assert "Move to… dialog" in state.decisions[0][1]
    assert card.outcome.object == "Changed in the Move to… dialog."
    dialog = editor._move_dialog
    assert dialog.dialog.open
    assert dialog.target.value == "New report"
    assert dialog.title.value == "Doubles"
    assert store.all_assets("report") == []


def test_other_approvals_keep_their_own_card(editor):
    from panel_agents import RunState
    from panel_agents.components.approval import ApprovalCard
    from panel_agents.state import ApprovalRequest

    from panel_flowdash.ui.move_dialog import move_approvals

    request = ApprovalRequest(tool_call_id="c1", tool_name="save_dashboard", args={})
    card = move_approvals(editor)(request, RunState())

    assert isinstance(card, ApprovalCard)


@needs_pydantic_ai
def test_agent_tools_are_offered_where_assets_are_edited():
    from panel_flowdash.agent.tools import PROFILE_TOOLS

    for name in ("move_nodes", "copy_nodes"):
        assert name in PROFILE_TOOLS["dashboard_edit"]
        assert name in PROFILE_TOOLS["report_edit"]
        assert name not in PROFILE_TOOLS["chat"]


def test_dialog_previews_and_moves(editor, store):
    target = store.create_asset("alice", "Fraud overview")
    dialog = editor._move_dialog

    editor.offer_move(["double"], "move")
    assert dialog.confirm.disabled
    dialog.target.value = next(k for k, v in dialog._targets.items() if v == target.asset_id)

    assert dialog.preview.object.splitlines()[0] == "1 node moves to *Fraud overview*."
    assert "*other* still uses it" in dialog.preview.object
    assert not dialog.downstream.visible
    dialog.submit()

    assert dialog.done.target.asset_id == target.asset_id
    assert dialog.status.object == "Moved 1 node to Fraud overview."
    assert _stored_ids(store, target.asset_id) == ["double", "src"]


def test_dialog_offers_the_downstream_choice_only_when_needed(editor):
    dialog = editor._move_dialog
    editor.offer_move(["src"], "move", target="new:dashboard")

    assert dialog.downstream.visible
    assert dialog.downstream.value == "copy"
    assert "keep reading from a copy left here" in dialog.preview.object
    dialog.mode.value = "copy"
    assert not dialog.downstream.visible


def test_a_selected_node_the_source_report_leaves_out_still_gets_a_block():
    source = _source(report={"blocks": [{"node": "table"}]})
    target = _target(kind=REPORT_KIND, report={"blocks": []})

    move_nodes(source, ["chart"], target)

    assert target.report["blocks"] == [{"node": "chart"}]


def test_a_move_out_of_a_dashboard_changed_elsewhere_is_refused(editor, store):
    stored = store.get_asset(editor.dashboard.asset_id)
    stored.title = "Sales, renamed"
    store.save_asset(stored)

    with pytest.raises(ValueError, match="changed elsewhere"):
        editor.move_to(["double"], kind="dashboard", title="Doubles")

    assert [m.title for m in store.all_assets("dashboard")] == ["Sales, renamed"]


def test_moved_uids_survive_the_yaml_format():
    from panel_flowdash.agent import dashboard_from_yaml, dashboard_to_yaml
    from panel_flowdash.asset_store import default_node_uid

    source = _source()
    for item in source.items:
        item.uid = default_node_uid("src", item.instance_id)
    target = _target()

    move_nodes(source, ["chart"], target)

    parsed = dashboard_from_yaml(dashboard_to_yaml(target))
    restored = AssetModel.from_dict({**parsed, "asset_id": "dst", "user_id": "u"})
    assert restored.node("chart").uid == default_node_uid("src", "chart")
    assert restored.node("sql").copied_from == {
        "asset": "src",
        "uid": default_node_uid("src", "sql"),
    }
