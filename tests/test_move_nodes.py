"""Tests for moving and copying nodes between assets, see graph_ops.move_nodes and copy_into."""

from __future__ import annotations

import asyncio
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


@register(
    page=False,
    component=True,
    title="Fragile",
    requires=[{"key": "value", "type": "int", "required": True}],
)
def _mv_fragile(config):
    return "fragile"


def _fail_rename(config, original, renamed):
    raise RuntimeError(f"secret {config}")


_mv_fragile.__flowdash_renamed__ = _fail_rename

_COMPONENTS = {"M/num": _mv_num, "M/doubler": _mv_doubler, "M/fragile": _mv_fragile}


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


def test_a_failed_rename_moves_nothing(editor, store, caplog):
    from panel_flowdash.graph_ops import RenameError

    editor.add_component("M/fragile", instance_id="fragile")
    editor.connect("src", "value", "fragile", "value")
    editor.save()
    source_id = editor.dashboard.asset_id
    target = store.create_asset("alice", "Existing")
    target.items = [AssetItem("src", "M/num", config={"amount": 5})]
    store.save_asset(target)
    before = (_stored_ids(store, source_id), _stored_ids(store, target.asset_id))

    with pytest.raises(RenameError, match="'fragile' could not be copied"):
        editor.move_to(["fragile"], target.asset_id)

    assert (_stored_ids(store, source_id), _stored_ids(store, target.asset_id)) == before
    assert "fragile" in {item.instance_id for item in editor.to_model().nodes()}
    assert "secret" not in caplog.text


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


class _Deps:
    def __init__(self, editor, refusal=None):
        from panel_flowdash.agent.ops import DashboardOps

        self.ops = DashboardOps(editor)
        self.refusal = refusal
        self.waited = []

    async def wait_to_edit(self, run_id=None):
        self.waited.append(run_id)
        return self.refusal

    def check_pin(self, run_id):
        return None


class _Ctx:
    def __init__(self, editor, approved=False, refusal=None):
        self.deps = _Deps(editor, refusal)
        self.tool_call_approved = approved
        self.run_id = "run"


@needs_pydantic_ai
def test_the_agent_only_proposes_until_the_person_confirms(editor, store):
    from pydantic_ai.exceptions import ApprovalRequired

    from panel_flowdash.agent.tools import move_nodes as move_tool

    with pytest.raises(ApprovalRequired):
        asyncio.run(move_tool(_Ctx(editor), ["double"], new="report", title="Doubles"))

    assert store.all_assets("report") == []
    assert _stored_ids(store, editor.dashboard.asset_id) == ["double", "other", "src"]

    ctx = _Ctx(editor, approved=True)
    message = asyncio.run(move_tool(ctx, ["double"], new="report", title="Doubles"))

    assert message == "Moved 1 node to Doubles."
    assert ctx.deps.waited == ["run"]
    assert [m.title for m in store.all_assets("report")] == ["Doubles"]


@needs_pydantic_ai
def test_a_proposal_naming_an_unknown_node_or_target_fails_before_asking(editor, store):
    from panel_flowdash.agent.ops import OperationError
    from panel_flowdash.agent.tools import copy_nodes as copy_tool

    with pytest.raises(OperationError):
        asyncio.run(copy_tool(_Ctx(editor), ["nope"], new="dashboard"))
    with pytest.raises(OperationError, match="No dashboard or report"):
        asyncio.run(copy_tool(_Ctx(editor), ["double"], target="Nowhere"))


@needs_pydantic_ai
def test_a_confirmed_move_waits_for_the_edit_lock(editor, store):
    from panel_flowdash.agent.tools import move_nodes as move_tool

    ctx = _Ctx(editor, approved=True, refusal="Another request is editing this dashboard.")
    message = asyncio.run(move_tool(ctx, ["double"], new="report", title="Doubles"))

    assert message == "Another request is editing this dashboard."
    assert store.all_assets("report") == []
    assert _stored_ids(store, editor.dashboard.asset_id) == ["double", "other", "src"]


@needs_pydantic_ai
def test_a_confirmed_move_out_of_a_stale_dashboard_is_an_operation_error(editor, store):
    from panel_flowdash.agent.ops import DashboardOps, OperationError

    stored = store.get_asset(editor.dashboard.asset_id)
    stored.title = "Sales, renamed"
    store.save_asset(stored)

    with pytest.raises(OperationError, match="changed elsewhere"):
        DashboardOps(editor).move_nodes(["double"], "move", new="report", title="Doubles")
    assert store.all_assets("report") == []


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


def _chain(**kwargs):
    """``sql -> chart`` and nothing else, so ``sql`` moves along with ``chart``."""
    return AssetModel(
        asset_id="src",
        user_id="u",
        title="Source",
        items=[_item("sql", "sql", query="select 1"), _item("chart", y=100)],
        edges=[_edge("sql", "chart")],
        tile_layout=[{"instance_id": "chart", "index": 0}],
        **kwargs,
    )


def test_a_moved_upstream_node_reuses_an_equivalent_one_in_the_target():
    source = _chain()
    target = _target(items=[_item("orders", "sql", query="select 1")])

    result = move_nodes(source, ["chart"], target)

    assert set(result.plan.moved) == {"chart", "sql"}
    assert result.id_map["sql"] == "orders"
    assert sorted(_ids(target)) == ["chart", "orders"]
    assert _ids(source) == []


def test_copy_into_always_adds_the_selection_even_when_the_target_has_its_equal():
    source = _chain()
    target = _target(
        items=[_item("orders", "sql", query="select 1"), _item("chart", y=100)],
        edges=[_edge("orders", "chart")],
    )

    result = copy_into(source, ["chart"], target)

    assert result.id_map["sql"] == "orders"
    assert result.id_map["chart"] == "chart_2"
    assert [item.instance_id for item in result.items] == ["chart_2"]
    assert sorted(_ids(target)) == ["chart", "chart_2", "orders"]
    assert [entry["instance_id"] for entry in target.tile_layout] == ["chart_2"]


@pytest.mark.parametrize("transfer", ["copy", "move"])
def test_a_renamed_node_tells_the_copies_their_new_names(transfer):
    target = _target(items=[_item("sql", "other")])
    seen = []

    def renamed_config(item, original, renamed):
        seen.append((item.instance_id, original, {k: v.name for k, v in renamed.items()}))
        return {**item.config, "table": item.instance_id} if original == "sql" else None

    if transfer == "copy":
        result = copy_into(_source(), ["chart"], target, renamed_config=renamed_config)
    else:
        result = move_nodes(_source(), ["chart"], target, renamed_config=renamed_config)

    assert seen == [("sql_2", "sql", {"sql": "sql_2"}), ("chart", "chart", {"sql": "sql_2"})]
    assert {item.instance_id: item.config for item in result.items}["sql_2"] == {
        "query": "select 1",
        "table": "sql_2",
    }


def test_a_node_kept_by_a_copy_downstream_keeps_its_tile_block_and_group():
    source = AssetModel(
        asset_id="src",
        user_id="u",
        title="Source",
        items=[_item("slider", "slider"), _item("chart", y=100)],
        edges=[_edge("slider", "chart")],
        tile_layout=[
            {"instance_id": "slider", "index": 0, "area": "top", "width": 300},
            {"instance_id": "chart", "index": 1},
        ],
        responsive_layouts={"md": [{"instance_id": "slider", "index": 0}]},
        report={"blocks": [{"node": "slider"}, {"node": "chart"}]},
        groups=[DashboardGroup(id="controls", nodes=["slider"])],
    )
    target = _target()

    result = move_nodes(source, ["slider"], target, downstream="copy")

    assert result.plan.kept == ["slider"]
    assert _ids(source) == ["slider", "chart"]
    assert source.tile_layout[0] == {
        "instance_id": "slider",
        "index": 0,
        "area": "top",
        "width": 300,
    }
    assert source.responsive_layouts["md"] == [{"instance_id": "slider", "index": 0}]
    assert [b.get("node") for b in source.report["blocks"]] == ["slider", "chart"]
    assert [g.nodes for g in source.groups] == [["slider"]]


_HOSTILE = "<img src=x onerror=alert(1)> $$x$$"


def test_the_preview_escapes_titles_node_names_and_filter_labels():
    source = _source(filters=[{"column": "region", "label": "<b>Region</b>"}])
    source.title = _HOSTILE
    step = move_mod.plan(source, ["chart"])
    lines = move_mod.describe(source, step, _HOSTILE)
    copied = move_mod.describe(source, move_mod.plan(source, ["chart"], "copy"), _HOSTILE)

    for text in ("\n".join(lines), "\n".join(copied)):
        assert "<img" not in text
        assert "<b>" not in text
        assert "$$" not in text
        assert "&lt;img" in text


def test_the_dialog_and_card_escape_what_they_show(editor, store):
    target = store.create_asset("alice", _HOSTILE)
    dialog = editor._move_dialog
    editor.offer_move(["double"], "copy", target=target.asset_id)

    assert "<img" not in dialog.preview.object
    dialog.submit()
    assert "<img" not in dialog.status.object
    assert "&lt;img" in dialog.status.object

    card, _ = _proposal(editor, "copy_nodes", nodes=["double"], target=target.asset_id)
    assert "<img" not in card.preview.object
    assert "&lt;img" in card.preview.object


def _deny(asset_id, *accesses):
    def authorize(model, access):
        return not (model.asset_id == asset_id and access in accesses)

    return authorize


def test_a_move_out_of_a_dashboard_no_longer_editable_changes_nothing(editor, store):
    source_id = editor.dashboard.asset_id
    target = store.create_asset("alice", "Existing")
    editor.authorize_dashboard = _deny(source_id, "edit")

    with pytest.raises(RuntimeError, match="no longer have edit access"):
        editor.move_to(["double"], target.asset_id)

    assert editor.read_only
    assert _stored_ids(store, target.asset_id) == []
    assert _stored_ids(store, source_id) == ["double", "other", "src"]


def test_a_copy_out_of_a_dashboard_no_longer_viewable_is_refused(editor, store):
    target = store.create_asset("alice", "Existing")
    editor.authorize_dashboard = _deny(editor.dashboard.asset_id, "view", "edit")

    with pytest.raises(PermissionError):
        editor.move_to(["double"], target.asset_id, mode="copy")

    assert _stored_ids(store, target.asset_id) == []


def test_nothing_moves_out_of_a_chat(editor, store):
    editor.dashboard.kind = "chat"

    with pytest.raises(ValueError, match="chat"):
        editor.move_to(["double"], kind="dashboard", title="Doubles")

    assert [m.title for m in store.all_assets("dashboard")] == ["Sales"]


def test_undo_leaves_a_target_no_longer_editable(editor, store):
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)
    editor.authorize_dashboard = _deny(target.asset_id, "edit")

    assert editor.undo()

    assert _stored_ids(store, target.asset_id) == ["double", "src"]
    assert _stored_ids(store, editor.dashboard.asset_id) == ["double", "other", "src"]


def test_undo_keeps_a_created_target_given_to_someone_else(editor, store):
    from panel_flowdash.asset_store import AssetStoreError

    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    try:
        store.set_owner(done.target.asset_id, "bob")
    except AssetStoreError:
        pytest.skip("This store cannot change owners.")
    editor.authorize_dashboard = lambda model, access: True

    assert editor.undo()

    assert _stored_ids(store, done.target.asset_id) == ["double", "src"]


def test_redo_into_a_target_changed_since_the_undo_keeps_the_nodes_here(editor, store):
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)
    assert editor.undo()
    edited = store.get_asset(target.asset_id)
    edited.title = "Existing, renamed"
    store.save_asset(edited)

    assert not editor.redo()

    assert "double" in {item.instance_id for item in editor.to_model().nodes()}
    assert _stored_ids(store, editor.dashboard.asset_id) == ["double", "other", "src"]
    assert _stored_ids(store, target.asset_id) == []


def test_targets_trust_the_apps_authorization(editor, store):
    shared = store.create_asset("bob", "Shared with my group")
    editor.authorize_dashboard = lambda model, access: True

    assert shared.asset_id in [m.asset_id for m in move_mod.targets(editor)]


def test_a_kind_the_app_does_not_offer_is_no_target(editor, store):
    from panel_flowdash.agent.ops import DashboardOps, OperationError

    report = store.create_asset("alice", "A report", kind="report")
    editor.asset_kinds = ["dashboard"]

    assert report.asset_id not in [m.asset_id for m in move_mod.targets(editor)]
    with pytest.raises(ValueError):
        editor.move_to(["double"], kind="report", title="Doubles")
    with pytest.raises(ValueError):
        editor.move_to(["double"], report.asset_id)
    with pytest.raises(OperationError):
        DashboardOps(editor).plan_move(["double"], "move", new="report")
    assert [m.asset_id for m in store.all_assets("report")] == [report.asset_id]


def _comment(cid, node, body="hi", thread=None):
    comment = {
        "id": cid,
        "author": "alice",
        "body": body,
        "created": "2026-12-13T00:00:00Z",
    }
    if thread:
        comment["thread"] = thread
    else:
        comment["anchor"] = {"kind": "node", "id": node}
    return comment


def _add_comments(store, asset_id, *comments):
    store.update_comments(
        asset_id, lambda doc: {**doc, "comments": [*doc.get("comments", []), *comments]}
    )


def _comment_ids(store, asset_id):
    return sorted(c["id"] for c in store.load_comments(asset_id).get("comments", []))


def test_undo_with_a_source_no_longer_editable_changes_nothing(editor, store):
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)
    source_id = editor.dashboard.asset_id
    editor.authorize_dashboard = _deny(source_id, "edit")

    assert not editor.undo()

    assert _stored_ids(store, target.asset_id) == ["double", "src"]
    assert _stored_ids(store, source_id) == ["other", "src"]
    assert "double" not in {item.instance_id for item in editor.to_model().nodes()}
    assert editor.can_undo


def test_undo_with_a_source_changed_elsewhere_changes_nothing(editor, store):
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)
    source_id = editor.dashboard.asset_id
    newer = store.get_asset(source_id)
    newer.title = "Sales, elsewhere"
    store.save_asset(newer)

    assert not editor.undo()

    assert _stored_ids(store, target.asset_id) == ["double", "src"]


def test_redo_with_a_source_no_longer_editable_leaves_the_target_alone(editor, store):
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)
    assert editor.undo()
    source_id = editor.dashboard.asset_id
    _add_comments(store, source_id, _comment("c1", "double"))
    editor.authorize_dashboard = _deny(source_id, "edit")

    assert not editor.redo()

    assert _stored_ids(store, target.asset_id) == []
    assert _stored_ids(store, source_id) == ["double", "other", "src"]
    assert _comment_ids(store, source_id) == ["c1"]
    assert _comment_ids(store, target.asset_id) == []


def test_undo_keeps_a_target_it_cannot_edit_with_a_fresh_uid_in_the_source(editor, store):
    uid = editor.to_model().node("double").uid
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)
    editor.authorize_dashboard = _deny(target.asset_id, "edit")

    assert editor.undo()

    kept = store.get_asset(target.asset_id).node("double")
    restored = store.get_asset(editor.dashboard.asset_id).node("double")
    assert kept.uid == uid
    assert restored.uid != uid
    assert restored.copied_from == {"asset": target.asset_id, "uid": uid}


def test_undo_restores_the_original_uid_when_the_target_gives_the_nodes_back(editor, store):
    uid = editor.to_model().node("double").uid
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)

    assert editor.undo()

    assert store.get_asset(editor.dashboard.asset_id).node("double").uid == uid


def test_undo_leaves_the_target_discussions_of_a_reused_node_there(editor, store):
    source_id = editor.dashboard.asset_id
    target = store.create_asset("alice", "Existing")
    editor.move_to(["src"], target.asset_id, mode="copy")
    _add_comments(store, target.asset_id, _comment("t1", "src", "target only"))
    _add_comments(store, source_id, _comment("s1", "double", "in the source"))

    done = editor.move_to(["double", "other"], target.asset_id)
    assert done.comments == ["s1"]
    assert _comment_ids(store, target.asset_id) == ["s1", "t1"]

    assert editor.undo()

    assert _comment_ids(store, source_id) == ["s1"]
    assert _comment_ids(store, target.asset_id) == ["t1"]

    assert editor.redo()

    assert _comment_ids(store, source_id) == []
    assert _comment_ids(store, target.asset_id) == ["s1", "t1"]


def test_undo_keeps_a_created_target_with_new_discussions(editor, store):
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    _add_comments(store, done.target.asset_id, _comment("n1", "double", "started later"))

    assert editor.undo()

    assert _stored_ids(store, done.target.asset_id) == ["double", "src"]
    assert _comment_ids(store, done.target.asset_id) == ["n1"]
    assert "double" in {item.instance_id for item in editor.to_model().nodes()}


def test_undo_keeps_the_threads_when_the_store_refuses_to_delete_the_target(
    editor, store, monkeypatch
):
    source_id = editor.dashboard.asset_id
    _add_comments(store, source_id, _comment("c1", "double"))
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    monkeypatch.setattr(store, "delete_asset_unless_discussed", lambda *args: False)

    assert editor.undo()

    assert _comment_ids(store, done.target.asset_id) == ["c1"]
    assert _comment_ids(store, source_id) == []


def _conflicting_source_save(editor, store, monkeypatch):
    """Make the first save of the open dashboard after this call fail as if saved elsewhere."""
    from panel_flowdash.asset_store import AssetConflictError

    source_id = editor.dashboard.asset_id
    real = store.save_asset

    def save(model):
        if model.asset_id == source_id:
            monkeypatch.setattr(store, "save_asset", real)
            raise AssetConflictError(model.asset_id, model.revision, (model.revision or 0) + 1)
        return real(model)

    monkeypatch.setattr(store, "save_asset", save)


@pytest.mark.parametrize("existing", [False, True])
def test_a_source_that_cannot_save_leaves_the_move_undone_everywhere(
    editor, store, monkeypatch, existing
):
    from panel_flowdash.asset_store import AssetConflictError

    source_id = editor.dashboard.asset_id
    _add_comments(store, source_id, _comment("c1", "double"))
    target = store.create_asset("alice", "Existing") if existing else None
    before = {a.asset_id for a in store.all_assets()}
    undo_label = editor._history.undo_label
    _conflicting_source_save(editor, store, monkeypatch)

    with pytest.raises(AssetConflictError):
        if existing:
            editor.move_to(["double"], target.asset_id)
        else:
            editor.move_to(["double"], kind="dashboard", title="Doubles")

    assert _stored_ids(store, source_id) == ["double", "other", "src"]
    assert _comment_ids(store, source_id) == ["c1"]
    assert "double" in {item.instance_id for item in editor.to_model().nodes()}
    assert editor._moves == {}
    assert editor._history.undo_label == undo_label
    if existing:
        assert _stored_ids(store, target.asset_id) == []
        assert _comment_ids(store, target.asset_id) == []
    else:
        assert {a.asset_id for a in store.all_assets()} == before


def test_undo_with_a_refused_copy_back_keeps_the_target(editor, store, monkeypatch):
    source_id = editor.dashboard.asset_id
    _add_comments(store, source_id, _comment("c1", "double"))
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    real = store.update_comments
    monkeypatch.setattr(
        store,
        "update_comments",
        lambda aid, change: None if aid == source_id else real(aid, change),
    )

    assert editor.undo()

    assert _stored_ids(store, done.target.asset_id) == ["double", "src"]
    assert _comment_ids(store, done.target.asset_id) == ["c1"]


def test_a_thread_started_before_the_delete_keeps_the_created_target(editor, store, monkeypatch):
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    target_id = done.target.asset_id
    real = store.delete_asset_unless_discussed

    def late(user_id, asset_id, *rest):
        _add_comments(store, asset_id, _comment("late", "double"))
        return real(user_id, asset_id, *rest)

    monkeypatch.setattr(store, "delete_asset_unless_discussed", late)

    assert editor.undo()

    assert store.get_asset(target_id) is not None
    assert _comment_ids(store, target_id) == ["late"]


def test_redo_recreating_a_target_checks_access_and_records_history(editor, store):
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    target_id = done.target.asset_id
    assert editor.undo()
    assert store.get_asset(target_id) is None

    assert editor.redo()

    assert _stored_ids(store, target_id) == ["double", "src"]
    labels = [r.get("metadata", {}).get("label") for r in store.load_history(target_id)]
    assert "Moved 1 node from Sales" in labels


def test_redo_does_not_recreate_a_target_the_person_may_no_longer_use(editor, store):
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    target_id = done.target.asset_id
    assert editor.undo()
    editor.authorize_dashboard = _deny(target_id, "view", "edit")

    assert not editor.redo()

    assert store.get_asset(target_id) is None
    assert "double" in {item.instance_id for item in editor.to_model().nodes()}
    assert _stored_ids(store, editor.dashboard.asset_id) == ["double", "other", "src"]


def test_undo_keeps_a_target_whose_removed_nodes_have_new_discussions(editor, store):
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)
    _add_comments(store, target.asset_id, _comment("n1", "double", "started later"))

    assert editor.undo()

    assert _stored_ids(store, target.asset_id) == ["double", "src"]
    assert _comment_ids(store, target.asset_id) == ["n1"]


def test_redo_is_refused_when_the_leaving_nodes_have_new_discussions(editor, store):
    source_id = editor.dashboard.asset_id
    target = store.create_asset("alice", "Existing")
    editor.move_to(["double"], target.asset_id)
    assert editor.undo()
    _add_comments(store, source_id, _comment("n1", "double", "after the undo"))

    assert not editor.redo()

    assert _stored_ids(store, target.asset_id) == []
    assert _comment_ids(store, source_id) == ["n1"]
    assert "double" in {item.instance_id for item in editor.to_model().nodes()}


def _uids(editor):
    return {item.instance_id: item.uid for item in editor.to_model().nodes()}


def test_source_only_undo_keeps_distinct_uids_across_history_and_sessions(editor, store):
    # Give undo a version containing double before the one the move took it from,
    # even when the initial edits were quick enough to make a single version.
    editor.add_component("M/num", instance_id="extra")
    editor.save()
    target = store.create_asset("alice", "Existing")
    original = _uids(editor)["double"]
    editor.move_to(["double"], target.asset_id)
    editor.authorize_dashboard = _deny(target.asset_id, "edit")
    versions = len(editor._history.versions)

    assert editor.undo()

    separate = _uids(editor)["double"]
    assert separate != original
    assert editor.to_model().node("double").copied_from == {
        "asset": target.asset_id,
        "uid": original,
    }
    assert store.get_asset(target.asset_id).node("double").uid == original
    # The identity change is no step of its own: undo added no version.
    assert len(editor._history.versions) == versions

    # Going further back, and forward again, never brings the target's uid back.
    while editor.can_undo and editor.undo():
        assert _uids(editor).get("double") != original
    while editor.can_redo and editor.redo():
        assert _uids(editor).get("double") != original

    reopened = FlowDash(
        components=_COMPONENTS,
        include_builtin_components=False,
        store=store,
        user="alice",
        notifications=False,
        authorize_dashboard=_deny(target.asset_id, "edit"),
    )
    try:
        reopened.load_model(store.get_asset(editor.dashboard.asset_id))
        while reopened.can_undo and reopened.undo():
            assert _uids(reopened).get("double") != original
    finally:
        reopened.dispose()


def test_a_second_session_undoing_the_move_gets_a_distinct_uid(editor, store):
    target = store.create_asset("alice", "Existing")
    original = _uids(editor)["double"]
    editor.move_to(["double"], target.asset_id)
    fresh = FlowDash(
        components=_COMPONENTS,
        include_builtin_components=False,
        store=store,
        user="alice",
        notifications=False,
        authorize_dashboard=_deny(target.asset_id, "edit"),
    )
    try:
        fresh.load_model(store.get_asset(editor.dashboard.asset_id))
        assert fresh.undo()
        assert "double" in _uids(fresh)
        assert _uids(fresh)["double"] != original
    finally:
        fresh.dispose()


def test_deduplicated_upstream_provenance_uses_the_target_uid(editor, store):
    target = store.create_asset("alice", "Existing")
    editor.move_to(["src"], target.asset_id, mode="copy")
    held = {item.instance_id: item.uid for item in store.get_asset(target.asset_id).nodes()}
    assert len(held) == 1
    ((_, held_uid),) = held.items()
    editor.move_to(["double", "other"], target.asset_id)
    editor.authorize_dashboard = _deny(target.asset_id, "edit")

    assert editor.undo()

    in_target = {i.instance_id: i.uid for i in store.get_asset(target.asset_id).nodes()}
    for item in editor.to_model().nodes():
        if item.copied_from and item.copied_from["asset"] == target.asset_id:
            assert item.copied_from["uid"] in in_target.values()
            assert item.uid not in in_target.values()
    assert held_uid in in_target.values()


def test_the_move_dialog_does_not_report_success_for_a_refused_undo(editor, store):
    from panel_flowdash.ui.move_dialog import MoveDialog

    target = store.create_asset("alice", "Existing")
    done = editor.move_to(["double"], target.asset_id)
    dialog = editor._move_dialog
    dialog._done = done
    dialog.undo_button.visible = True
    editor.authorize_dashboard = _deny(editor.dashboard.asset_id, "edit")

    dialog.undo()

    assert dialog.status.object != "Moved back."
    assert dialog.undo_button.visible
    assert _stored_ids(store, target.asset_id) == ["double", "src"]
    assert isinstance(dialog, MoveDialog)


def test_a_successful_take_back_does_not_rename_a_reused_upstream_later(editor, store):
    target = store.create_asset("alice", "Existing")
    before = {i.instance_id: (i.uid, i.copied_from) for i in editor.to_model().nodes()}
    editor.move_to(["src"], target.asset_id, mode="copy")
    editor.move_to(["double", "other"], target.asset_id)
    assert editor.undo()
    editor.add_component("M/num", instance_id="extra")
    assert editor.undo()
    editor.save()

    model = store.get_asset(editor.dashboard.asset_id)
    after = {i.instance_id: (i.uid, i.copied_from) for i in model.nodes()}
    assert after["src"] == before["src"]
    assert after["src"][1] is None


def test_deleting_a_created_target_keeps_one_saved_since(editor, store):
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    current = store.get_asset(done.target.asset_id)

    assert not store.delete_asset_unless_discussed(
        current.user_id, current.asset_id, current.revision + 1
    )
    assert store.get_asset(current.asset_id) is not None


def test_deleting_a_discussed_target_is_refused_whichever_store(editor, store):
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")
    current = store.get_asset(done.target.asset_id)
    _add_comments(store, current.asset_id, _comment("late", "double"))

    assert not store.delete_asset_unless_discussed(
        current.user_id, current.asset_id, current.revision
    )
    assert store.get_asset(current.asset_id) is not None


def test_a_failing_settle_still_registers_the_move_for_undo(editor, store, monkeypatch):
    from panel_flowdash import move

    def boom(*args, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(move, "settle", boom)
    done = editor.move_to(["double"], kind="dashboard", title="Doubles")

    assert editor.undo()
    assert store.get_asset(done.target.asset_id) is None


def test_json_store_delete_is_atomic_against_a_second_store(tmp_path):
    first = JSONFolderAssetStore(tmp_path / "a")
    second = JSONFolderAssetStore(tmp_path / "a")
    asset = first.create_asset("alice", "T")
    _add_comments(second, asset.asset_id, _comment("early", "n"))
    assert not first.delete_asset_unless_discussed("alice", asset.asset_id, asset.revision)
    assert first.get_asset(asset.asset_id) is not None
