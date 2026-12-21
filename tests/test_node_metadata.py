"""Tests for HND groundwork: history changed_nodes, AssetItem.description and output_schema."""

from __future__ import annotations

import asyncio
import sys
import time
import uuid

import pandas as pd
import param
import pytest
import yaml
from panel.viewable import Viewer

from panel_flowdash import FlowDash, register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.agent.diff import dashboard_changes
from panel_flowdash.agent.preview import preview_editor
from panel_flowdash.agent.schema import dashboard_schema
from panel_flowdash.agent.yaml_format import (
    DashboardYAMLError,
    dashboard_from_yaml,
    dashboard_to_yaml,
)
from panel_flowdash.asset_store import (
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
    MemoryAssetStore,
    extract_frame_schema,
)
from panel_flowdash.history import (
    FORMAT_VERSION,
    HEADER_KEY,
    SAVED_RECORD,
    diff_models,
    revision_of,
)
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.sql_store import SQLAssetStore
from panel_flowdash.util import Skipped
from tests._helpers.editors import COMPONENTS as BASE_COMPONENTS


@register(
    page=False,
    component=True,
    title="Dynamic Frame",
    config=["mode", "scale"],
    provides=[{"key": "data", "type": "DataFrame"}, {"key": "count", "type": "int"}],
)
class DynamicFrame(Viewer):
    """Publishes a DataFrame whose columns depend on config.mode."""

    mode = param.Selector(default="sales", objects=["sales", "profit", "fail"])
    scale = param.Integer(default=1)

    @param.output(param.DataFrame)
    @param.depends("mode", "scale")
    def data(self):
        if self.mode == "fail":
            raise RuntimeError("boom")
        if self.mode == "profit":
            return pd.DataFrame(
                {"region": ["EU"], "margin": [0.25 * self.scale], "units": [10 * self.scale]}
            )
        return pd.DataFrame(
            {"region": ["US", "EU"], "revenue": [100.5 * self.scale, 200.0 * self.scale]}
        )

    @param.output(param.Integer)
    @param.depends("mode")
    def count(self):
        return 2

    def __panel__(self):
        return "frame"


@register(
    page=False,
    component=True,
    title="Async Frame",
    provides=[{"key": "table", "type": "DataFrame"}],
)
class AsyncFrame(Viewer):
    """Publishes a DataFrame asynchronously."""

    @param.output(param.DataFrame)
    async def table(self):
        await asyncio.sleep(0)
        return pd.DataFrame({"city": ["NYC"], "temp": [21.5]})

    def __panel__(self):
        return "async"


@register(
    page=False,
    component=True,
    title="Secret Frame",
    provides=[{"key": "data", "type": "DataFrame"}],
)
class SecretFrame(Viewer):
    @param.output(param.DataFrame)
    def data(self):
        return pd.DataFrame({"ssn": ["000-00-0000"], "salary": [999]})

    def __panel__(self):
        return "secret"


COMPONENTS = {
    **BASE_COMPONENTS,
    "T/frame": DynamicFrame,
    "T/async_frame": AsyncFrame,
    "T/secret_frame": SecretFrame,
}


def _editor(store=None, **kwargs):
    return FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        user="alice",
        store=store,
        history_coalesce=0,
        **kwargs,
    )


def _all_stores(tmp_path):
    return [
        ("memory", MemoryAssetStore()),
        ("sqlite", AssetStore(tmp_path / "assets.db")),
        ("sql", SQLAssetStore(f"sqlite:///{tmp_path / 'sql_assets.db'}")),
        ("json", JSONFolderAssetStore(tmp_path / "json_store")),
    ]


# ------------------------------------------------------------------
# 1. History: changed_nodes + layout/report/settings flags
# ------------------------------------------------------------------


class TestDiffModels:
    def test_before_none_is_empty(self):
        """Missing before/after model returns {} so callers omit diff keys instead of recording a no-op."""
        model = AssetModel("a", "alice", "T", items=[AssetItem("n1", "T/number")])
        assert diff_models(None, model) == {}
        assert diff_models(model, None) == {}

    def test_add_remove_change_edges_and_sections(self):
        before = AssetModel(
            "a",
            "alice",
            "Dash",
            items=[
                AssetItem("src", "T/number", x=0, y=0, config={"value": 1}),
                AssetItem("dst", "T/doubler", x=200, y=0),
                AssetItem("old", "T/label", x=400, y=0),
            ],
            edges=[AssetEdge("src", "value", "dst", "value")],
            tile_layout=[{"instance_id": "dst", "index": 0, "width": 50, "height": 200}],
            report={"blocks": [{"text": "Intro"}]},
            settings={"description": "v1"},
        )

        # Add + remove + config change
        after_nodes = AssetModel(
            "a",
            "alice",
            "Dash",
            items=[
                AssetItem("src", "T/number", x=0, y=0, config={"value": 2}),
                AssetItem("dst", "T/doubler", x=200, y=0),
                AssetItem("fresh", "T/label", x=400, y=0),
            ],
            edges=[AssetEdge("src", "value", "dst", "value")],
            tile_layout=[{"instance_id": "dst", "index": 0, "width": 50, "height": 200}],
            report={"blocks": [{"text": "Intro"}]},
            settings={"description": "v1"},
        )
        assert diff_models(before, after_nodes) == {
            "changed_nodes": {"added": ["fresh"], "removed": ["old"], "changed": ["src"]},
            "layout_changed": False,
            "report_changed": False,
            "settings_changed": False,
        }

        # Incoming edge transform change marks target node
        after_edge = AssetModel(
            "a",
            "alice",
            "Dash",
            items=list(before.items),
            edges=[AssetEdge("src", "value", "dst", "value", transform=[{"op": "head", "n": 5}])],
            tile_layout=list(before.tile_layout),
            report=before.report,
            settings=dict(before.settings),
        )
        assert diff_models(before, after_edge)["changed_nodes"] == {
            "added": [],
            "removed": [],
            "changed": ["dst"],
        }

        # Layout-only edit (canvas move + tile resize)
        after_layout = AssetModel(
            "a",
            "alice",
            "Dash",
            items=[
                AssetItem("src", "T/number", x=50, y=75, config={"value": 1}),
                AssetItem("dst", "T/doubler", x=200, y=0),
                AssetItem("old", "T/label", x=400, y=0),
            ],
            edges=list(before.edges),
            tile_layout=[{"instance_id": "dst", "index": 0, "width": 100, "height": 300}],
            report=before.report,
            settings=dict(before.settings),
        )
        assert diff_models(before, after_layout) == {
            "changed_nodes": {"added": [], "removed": [], "changed": []},
            "layout_changed": True,
            "report_changed": False,
            "settings_changed": False,
        }

        # Report-only edit
        after_report = AssetModel(
            "a",
            "alice",
            "Dash",
            items=list(before.items),
            edges=list(before.edges),
            tile_layout=list(before.tile_layout),
            report={"blocks": [{"text": "Updated"}]},
            settings=dict(before.settings),
        )
        assert diff_models(before, after_report) == {
            "changed_nodes": {"added": [], "removed": [], "changed": []},
            "layout_changed": False,
            "report_changed": True,
            "settings_changed": False,
        }

        # Settings-only edit
        after_settings = AssetModel(
            "a",
            "alice",
            "Dash",
            items=list(before.items),
            edges=list(before.edges),
            tile_layout=list(before.tile_layout),
            report=before.report,
            settings={"description": "v2"},
        )
        assert diff_models(before, after_settings) == {
            "changed_nodes": {"added": [], "removed": [], "changed": []},
            "layout_changed": False,
            "report_changed": False,
            "settings_changed": True,
        }

        # preview_output change counts as layout_changed, not a node edit
        after_preview = AssetModel(
            "a",
            "alice",
            "Dash",
            items=[
                AssetItem(
                    "src", "T/number", x=0, y=0, config={"value": 1}, preview_output="value"
                ),
                AssetItem("dst", "T/doubler", x=200, y=0),
                AssetItem("old", "T/label", x=400, y=0),
            ],
            edges=list(before.edges),
            tile_layout=list(before.tile_layout),
            report=before.report,
            settings=dict(before.settings),
        )
        assert diff_models(before, after_preview) == {
            "changed_nodes": {"added": [], "removed": [], "changed": []},
            "layout_changed": True,
            "report_changed": False,
            "settings_changed": False,
        }

        # output_schema change alone does not count as a node edit
        after_schema = AssetModel(
            "a",
            "alice",
            "Dash",
            items=[
                AssetItem(
                    "src",
                    "T/number",
                    x=0,
                    y=0,
                    config={"value": 1},
                    output_schema={"data": [{"name": "a", "type": "Int64"}]},
                ),
                AssetItem("dst", "T/doubler", x=200, y=0),
                AssetItem("old", "T/label", x=400, y=0),
            ],
            edges=list(before.edges),
            tile_layout=list(before.tile_layout),
            report=before.report,
            settings=dict(before.settings),
        )
        assert diff_models(before, after_schema) == {
            "changed_nodes": {"added": [], "removed": [], "changed": []},
            "layout_changed": False,
            "report_changed": False,
            "settings_changed": False,
        }


class TestHistoryChangedNodes:
    def test_records_changed_nodes_on_add_config_layout_report_settings_remove(self, tmp_path):
        store = AssetStore(tmp_path / "history.db")
        editor = _editor(store=store)
        editor.new_dashboard("Metrics")
        editor.save()
        asset_id = editor.dashboard.asset_id

        # 1. Add node (with generated instance_id to ensure instance_id is recorded, not YAML slug)
        iid = editor.add_component("T/number", {"value": 1})
        v_add = editor.edit_history.versions[-1]
        assert v_add.metadata["changed_nodes"] == {
            "added": [iid],
            "removed": [],
            "changed": [],
        }

        # 2. Config change
        editor._apply_config_patch(iid, {"value": 7})
        v_cfg = editor.edit_history.versions[-1]
        assert v_cfg.metadata["changed_nodes"] == {
            "added": [],
            "removed": [],
            "changed": [iid],
        }
        assert v_cfg.metadata["layout_changed"] is False
        assert v_cfg.metadata["report_changed"] is False
        assert v_cfg.metadata["settings_changed"] is False

        # 3. Description change
        editor.set_node_description(iid, "Primary counter")
        v_desc = editor.edit_history.versions[-1]
        assert v_desc.metadata["changed_nodes"] == {
            "added": [],
            "removed": [],
            "changed": [iid],
        }

        # 4. Layout-only edit (canvas move)
        editor._flow.nodes = [
            {**n, "position": {"x": 320, "y": 140}} if n["id"] == iid else n
            for n in editor._flow.nodes
        ]
        editor._record_edit("Moved node", op="move", args={"name": iid})
        v_layout = editor.edit_history.versions[-1]
        assert v_layout.metadata["changed_nodes"] == {
            "added": [],
            "removed": [],
            "changed": [],
        }
        assert v_layout.metadata["layout_changed"] is True
        assert v_layout.metadata["report_changed"] is False
        assert v_layout.metadata["settings_changed"] is False

        # 5. Report-only edit
        editor.set_report({"blocks": [{"text": "Summary"}]})
        v_report = editor.edit_history.versions[-1]
        assert v_report.metadata["changed_nodes"] == {
            "added": [],
            "removed": [],
            "changed": [],
        }
        assert v_report.metadata["report_changed"] is True

        # 6. Settings-only edit
        ops = DashboardOps(editor)
        ops.set_settings({"description": "Executive summary"})
        v_settings = editor.edit_history.versions[-1]
        assert v_settings.metadata["changed_nodes"] == {
            "added": [],
            "removed": [],
            "changed": [],
        }
        assert v_settings.metadata["settings_changed"] is True

        # 7. Remove node
        editor.remove_component(iid)
        v_remove = editor.edit_history.versions[-1]
        assert v_remove.metadata["changed_nodes"] == {
            "added": [],
            "removed": [iid],
            "changed": [],
        }

        # Persisted in HistoryRecorder storage too
        stored_published = [
            r for r in store.load_history(asset_id) if r.get("type") == "ARTIFACT_PUBLISHED"
        ]
        assert any(
            r["metadata"].get("changed_nodes", {}).get("added") == [iid] for r in stored_published
        )
        assert any(
            r["metadata"].get("changed_nodes", {}).get("removed") == [iid]
            for r in stored_published
        )
        assert any(
            r["metadata"].get("layout_changed") is True
            and r["metadata"].get("changed_nodes") == {"added": [], "removed": [], "changed": []}
            for r in stored_published
        )
        editor.dispose()

    def test_old_history_records_without_changed_nodes_keep_loading(self, tmp_path):
        store = AssetStore(tmp_path / "legacy_history.db")
        model_v1 = AssetModel(
            "dash1",
            "alice",
            "Legacy",
            items=[AssetItem("n1", "T/number", x=0, y=0, config={"value": 1})],
        )
        model_v2 = AssetModel(
            "dash1",
            "alice",
            "Legacy",
            items=[AssetItem("n1", "T/number", x=0, y=0, config={"value": 5})],
        )
        store.save_asset(model_v2)
        saved_rev = store.load_asset("alice", "dash1").revision

        y1 = dashboard_to_yaml(model_v1)
        r1 = revision_of(y1)
        y2 = dashboard_to_yaml(model_v2)
        r2 = revision_of(y2)
        v1_id = uuid.uuid4().hex
        v2_id = uuid.uuid4().hex
        # Legacy records without changed_nodes / layout_changed / report_changed / settings_changed
        store.append_history("dash1", {HEADER_KEY: FORMAT_VERSION})
        store.append_history(
            "dash1",
            {
                "type": "ARTIFACT_PUBLISHED",
                "artifact_id": "dashboard:dash1",
                "value": f"# revision: {r1}\n{y1}",
                "kind": "flowdash-dashboard",
                "title": "Legacy",
                "actor": "user",
                "user": "alice",
                "applied": True,
                "timestamp": time.time(),
                "metadata": {
                    "op": "open",
                    "args": {},
                    "label": "Opened the dashboard",
                    "turn": None,
                    "base": None,
                    "revision": r1,
                    "version_id": v1_id,
                },
            },
        )
        store.append_history(
            "dash1",
            {
                "type": "ARTIFACT_PUBLISHED",
                "artifact_id": "dashboard:dash1",
                "value": f"# revision: {r2}\n{y2}",
                "kind": "flowdash-dashboard",
                "title": "Legacy",
                "actor": "user",
                "user": "alice",
                "applied": True,
                "timestamp": time.time(),
                "metadata": {
                    "op": "set_config",
                    "args": {"name": "n1"},
                    "label": "Configured n1",
                    "turn": None,
                    "base": r1,
                    "revision": r2,
                    "version_id": v2_id,
                },
            },
        )
        store.append_history(
            "dash1",
            {
                "type": SAVED_RECORD,
                "version_id": v2_id,
                "revision": saved_rev,
                "timestamp": time.time(),
            },
        )

        editor = _editor(store=store)
        editor.load_model(store.load_asset("alice", "dash1"))
        versions = editor.edit_history.versions
        assert len(versions) == 2
        assert "changed_nodes" not in versions[0].metadata
        assert "changed_nodes" not in versions[1].metadata

        # Undo works on old records
        assert editor.undo() is True
        assert editor.to_model().items[0].config["value"] == 1

        # New edit on top of loaded history records changed_nodes accurately
        editor._apply_config_patch("n1", {"value": 9})
        latest = editor.edit_history.versions[-1]
        assert latest.metadata["changed_nodes"] == {
            "added": [],
            "removed": [],
            "changed": ["n1"],
        }
        editor.dispose()

    def test_agent_request_records_net_changed_nodes(self, tmp_path):
        from panel_flowdash.turns import agent_edits

        store = AssetStore(tmp_path / "req_history.db")
        editor = _editor(store=store)
        editor.new_dashboard("AgentReq")
        editor.save()
        ops = DashboardOps(editor)
        existing = editor.add_component("T/frame", {"scale": 1}, instance_id="existing")

        with agent_edits("run-1", "Add and update"):
            ops.add_node("T/doubler", name="doubled")
            ops.set_config("existing", {"scale": 3})
            ops.connect("existing.count", "doubled.value")
        editor.edit_history.end_requests("run-1")

        latest = editor.edit_history.versions[-1]
        assert latest.actor == "agent"
        assert latest.metadata["changed_nodes"] == {
            "added": ["doubled"],
            "removed": [],
            "changed": [existing],
        }
        editor.dispose()

    def test_unknown_before_state_omits_diff_keys(self, tmp_path, monkeypatch):
        """Unknown before state (baseline open or missing base model) omits diff keys instead of failing open."""
        store = AssetStore(tmp_path / "unknown_before.db")
        editor = _editor(store=store)
        editor.new_dashboard("Baseline")
        editor.save()
        iid = editor.add_component("T/number", {"value": 1})

        # Initial baseline 'open' version has base=None so diff keys are omitted
        v_open = editor.edit_history.versions[0]
        assert v_open.metadata["op"] == "open"
        for key in ("changed_nodes", "layout_changed", "report_changed", "settings_changed"):
            assert key not in v_open.metadata

        # When _before_model cannot recover the previous model, diff keys are omitted
        monkeypatch.setattr(editor.edit_history, "_before_model", lambda *a, **kw: None)
        editor._apply_config_patch(iid, {"value": 2})
        v_unknown = editor.edit_history.versions[-1]
        for key in ("changed_nodes", "layout_changed", "report_changed", "settings_changed"):
            assert key not in v_unknown.metadata
        editor.dispose()


# ------------------------------------------------------------------
# 2. AssetItem.description
# ------------------------------------------------------------------


class TestNodeDescription:
    def test_asset_item_description_omitted_when_empty_and_normalized(self):
        empty = AssetItem("n1", "T/number")
        assert "description" not in empty.to_dict()
        assert AssetItem.from_dict(empty.to_dict()).description == ""

        item = AssetItem("n1", "T/number", description="Monthly sales")
        d = item.to_dict()
        assert d["description"] == "Monthly sales"
        assert AssetItem.from_dict(d).description == "Monthly sales"

        multiline = AssetItem.from_dict(
            {
                "instance_id": "n1",
                "component_id": "T/number",
                "description": "  Line one\nLine two  ",
            }
        )
        assert multiline.description == "Line one Line two"

    def test_v3_fixture_loads_without_description_or_output_schema(self):
        v3_data = {
            "version": 3,
            "asset_id": "v3_dash",
            "user_id": "alice",
            "title": "RC2 Dashboard",
            "items": [
                {"instance_id": "n1", "component_id": "T/number", "x": 10, "y": 20, "config": {}}
            ],
            "edges": [],
            "tile_layout": [],
        }
        model = AssetModel.from_dict(v3_data)
        assert model.title == "RC2 Dashboard"
        assert model.items[0].description == ""
        assert model.items[0].output_schema == {}

    def test_description_and_output_schema_round_trip_every_store(self, tmp_path):
        schema = {
            "data": [{"name": "region", "type": "String"}, {"name": "revenue", "type": "Float64"}]
        }
        model = AssetModel(
            "meta1",
            "alice",
            "Metadata",
            items=[
                AssetItem(
                    "sales",
                    "T/frame",
                    description="Revenue by region",
                    output_schema=schema,
                ),
                AssetItem("plain", "T/number"),
            ],
        )
        for label, store in _all_stores(tmp_path):
            store.save_asset(model)
            loaded = store.load_asset("alice", "meta1")
            assert loaded is not None, label
            by_id = {item.instance_id: item for item in loaded.items}
            assert by_id["sales"].description == "Revenue by region", label
            assert by_id["sales"].output_schema == schema, label
            assert by_id["plain"].description == "", label
            assert by_id["plain"].output_schema == {}, label

    def test_yaml_round_trip_omits_empty_and_validates_schema(self):
        model = AssetModel(
            "y1",
            "alice",
            "YAML Test",
            items=[
                AssetItem("sales", "T/frame", description="Revenue by region"),
                AssetItem("plain", "T/number"),
            ],
        )
        text = dashboard_to_yaml(model)
        doc = yaml.safe_load(text)
        assert doc["nodes"]["sales"]["description"] == "Revenue by region"
        assert "description" not in doc["nodes"]["plain"]
        assert "output_schema" not in doc["nodes"]["sales"]

        parsed = dashboard_from_yaml(text)
        by_id = {item["instance_id"]: item for item in parsed["items"]}
        assert by_id["sales"]["description"] == "Revenue by region"
        assert "description" not in by_id["plain"]

        # Reject non-string description in YAML
        with pytest.raises(DashboardYAMLError, match=r"nodes\.a\.description"):
            dashboard_from_yaml(
                "flowdash: 1\nnodes:\n  a: {component: T/number, description: 123}\n"
            )

        # JSON Schema includes description on node variants
        editor = _editor()
        schema = dashboard_schema(editor.component_specs)
        variants = schema["$defs"]["node"]["oneOf"]
        assert any("description" in v["properties"] for v in variants)
        editor.dispose()

    def test_diff_detects_description_change(self):
        before = "flowdash: 1\nnodes:\n  a:\n    component: T/number\n    description: Old\n"
        after = "flowdash: 1\nnodes:\n  a:\n    component: T/number\n    description: New\n"
        changes = dashboard_changes(before, after)
        assert any(c.path == ("nodes", "a", "description") for c in changes)

    def test_editor_description_undo_redo_and_inspector_widget(self):
        editor = _editor()
        editor.new_dashboard("Inspect")
        iid = editor.add_component("T/number", instance_id="metric", description="Initial note")
        assert editor.node_description(iid) == "Initial note"

        from panel_flowdash.ui.status_bar import select_on_canvas

        select_on_canvas(editor._flow, node_id=iid)
        desc_widgets = [
            w
            for w in editor._inspector._body.select(lambda o: hasattr(o, "css_classes"))
            if "fd-inspector-description" in (w.css_classes or [])
        ]
        assert len(desc_widgets) == 1
        desc_input = desc_widgets[0]
        assert desc_input.value == "Initial note"

        desc_input.value = "Updated via inspector"
        assert editor.node_description(iid) == "Updated via inspector"
        assert editor.to_model().items[0].description == "Updated via inspector"

        # Undo restores previous description and syncs inspector widget
        assert editor.undo() is True
        assert editor.node_description(iid) == "Initial note"
        assert desc_input.value == "Initial note"
        editor.dispose()

    async def test_agent_add_node_tool_sets_description(self):
        pytest.importorskip("pydantic_ai")
        from panel_agents import RunState
        from panel_agents.adapters.pydantic_ai import AgentRunner
        from pydantic_ai import Agent

        from panel_flowdash.agent.tools import FlowDashDeps, add_node, dashboard_toolset
        from tests._helpers.agent import scripted

        assert "description" in (add_node.__doc__ or "")
        editor = _editor()
        editor.new_dashboard("AgentDesc")
        ops = DashboardOps(editor)
        toolset = dashboard_toolset(tools=["add_node", "get_dashboard"])
        agent = Agent(
            scripted(
                (
                    "add_node",
                    {
                        "component": "T/frame",
                        "name": "sales",
                        "description": "Quarterly sales by region",
                    },
                ),
                ("get_dashboard", {}),
            ),
            deps_type=FlowDashDeps,
            toolsets=[toolset],
        )
        runner = AgentRunner(agent, RunState(flush_interval=0), deps=FlowDashDeps(ops))
        await runner.run("Add sales")
        assert runner.error is None
        assert editor.node_description("sales") == "Quarterly sales by region"
        assert ops.nodes()[0]["description"] == "Quarterly sales by region"
        assert "description: Quarterly sales by region" in ops.get_dashboard()
        editor.dispose()


# ------------------------------------------------------------------
# 3. AssetItem.output_schema
# ------------------------------------------------------------------


class TestOutputSchema:
    def test_extract_frame_schema_narwhals_and_pandas_fallback(self, monkeypatch):
        df = pd.DataFrame({"region": ["US"], "revenue": [42.5], "count": [3]})
        via_nw = extract_frame_schema(df)
        assert via_nw is not None
        assert [c["name"] for c in via_nw] == ["region", "revenue", "count"]
        assert all(isinstance(c["type"], str) and c["type"] for c in via_nw)

        # Fallback to pandas dtypes when narwhals is unavailable
        monkeypatch.setitem(sys.modules, "narwhals", None)
        via_pd = extract_frame_schema(df)
        assert via_pd == [
            {"name": "region", "type": str(df["region"].dtype)},
            {"name": "revenue", "type": str(df["revenue"].dtype)},
            {"name": "count", "type": str(df["count"].dtype)},
        ]

        # Non-dataframes and empty-column frames return None
        for other in (
            None,
            42,
            "text",
            {"a": 1},
            [1, 2],
            pd.Series([1, 2]),
            Skipped("gated"),
            pd.DataFrame(),
        ):
            assert extract_frame_schema(other) is None

    def test_output_schema_capture_updates_only_on_change_without_dirty_or_history(self, tmp_path):
        store = AssetStore(tmp_path / "schema.db")
        # Save a dashboard with a frame node and NO cached output_schema yet
        store.save_asset(
            AssetModel(
                "s1",
                "alice",
                "Sales",
                items=[AssetItem("sales", "T/frame", config={"mode": "sales"})],
            )
        )

        editor = _editor(store=store)
        editor.load_model(store.load_asset("alice", "s1"))

        # Captured immediately on load after successful run, WITHOUT marking dirty or writing history
        schema = editor.node_output_schema("sales")
        assert "data" in schema
        assert [c["name"] for c in schema["data"]] == ["region", "revenue"]
        assert "count" not in schema  # int output is not a dataframe
        assert editor.dirty is False
        assert editor.edit_history.versions == []

        # No churn when the same schema is produced again on a re-run
        item = next(i for i in editor._tile_items if i["instance_id"] == "sales")
        first_dict = item["output_schema"]
        instance = editor._component_instances["sales"]
        instance.scale = 2
        assert item["output_schema"] is first_dict
        assert editor.dirty is False
        assert editor.edit_history.versions == []

        # Failed run does NOT overwrite the cached schema
        instance.mode = "fail"
        assert [c["name"] for c in editor.node_output_schema("sales")["data"]] == [
            "region",
            "revenue",
        ]
        assert editor.dirty is False
        assert editor.edit_history.versions == []

        # Different columns on a later successful run update output_schema without dirty/history
        instance.mode = "profit"
        assert [c["name"] for c in editor.node_output_schema("sales")["data"]] == [
            "region",
            "margin",
            "units",
        ]
        assert editor.dirty is False
        assert editor.edit_history.versions == []

        # Persisted on next save
        editor.save()
        reloaded = store.load_asset("alice", "s1")
        assert [c["name"] for c in reloaded.items[0].output_schema["data"]] == [
            "region",
            "margin",
            "units",
        ]
        editor.dispose()

    async def test_async_output_captures_schema_without_dirtying(self):
        editor = _editor()
        editor.new_dashboard("Async")
        editor.add_component("T/async_frame", instance_id="weather")
        editor.dirty = False
        assert await DashboardOps(editor).settled()
        schema = editor.node_output_schema("weather")
        assert "table" in schema
        assert [c["name"] for c in schema["table"]] == ["city", "temp"]
        assert editor.dirty is False
        editor.dispose()

    async def test_agent_sees_output_schema_in_nodes_get_dashboard_and_preview(self, tmp_path):
        pytest.importorskip("pydantic_ai")
        from panel_agents import RunState
        from panel_agents.adapters.pydantic_ai import AgentRunner
        from pydantic_ai import Agent

        from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
        from tests._helpers.agent import scripted

        store = AssetStore(tmp_path / "agent_schema.db")
        editor = _editor(store=store)
        editor.new_dashboard("Reuse")
        ops = DashboardOps(editor)
        ops.add_node("T/frame", name="sales", description="Regional sales")
        editor.save()
        saved_id = editor.dashboard.asset_id

        # 1. ops.nodes() and ops.dashboard_with_schemas() expose description and output_schema
        listed = ops.nodes()
        assert len(listed) == 1
        assert listed[0]["name"] == "sales"
        assert listed[0]["description"] == "Regional sales"
        assert [c["name"] for c in listed[0]["output_schema"]["data"]] == ["region", "revenue"]

        open_yaml, open_schemas = ops.dashboard_with_schemas()
        assert open_yaml.startswith("# revision:")
        assert [c["name"] for c in open_schemas["sales"]["data"]] == ["region", "revenue"]
        reader = _editor(store=store)
        try:
            stored_yaml, stored_schemas = DashboardOps(reader).dashboard_with_schemas(saved_id)
        finally:
            reader.dispose()
        assert not stored_yaml.startswith("# revision:")
        assert [c["name"] for c in stored_schemas["sales"]["data"]] == ["region", "revenue"]

        # 2. get_dashboard tool appends cached output schemas as valid YAML comments (open + stored)
        seen_results = []
        toolset = dashboard_toolset(tools=["get_dashboard"])
        agent = Agent(
            scripted(("get_dashboard", {}), ("get_dashboard", {"dashboard_id": saved_id})),
            deps_type=FlowDashDeps,
            toolsets=[toolset],
        )
        runner = AgentRunner(agent, RunState(flush_interval=0), deps=FlowDashDeps(ops))
        await runner.run("Inspect")
        assert runner.error is None
        for ev in runner.state.events:
            if (
                getattr(ev, "type", None) == "TOOL_CALL_RESULT"
                or ev.__class__.__name__ == "ToolCallResult"
            ):
                seen_results.append(ev.content)
        assert len(seen_results) == 2
        for result in seen_results:
            assert "sales.data:" in result
            assert "region" in result
            assert "revenue" in result
            # Still valid YAML
            parsed = yaml.safe_load(result)
            assert parsed["nodes"]["sales"]["description"] == "Regional sales"

        # 3. get_dashboard output with schema comments can be passed straight to replace_yaml
        issues = ops.replace_yaml(seen_results[0])
        assert not [i for i in issues if i.severity == "error"]

        # 4. preview_editor includes description, preserves output_schema on trim, and hides when samples=False
        preview = preview_editor(editor, ops._names())
        assert preview["nodes"]["sales"]["description"] == "Regional sales"

        no_samples = preview_editor(editor, ops._names(), samples=False)
        assert "output_schema" not in no_samples["nodes"]["sales"]

        # Trigger budget trimming: add a second node kept at the end so sales gets trimmed
        ops.add_node("T/number", name="latest_node")
        import json

        import panel_flowdash.agent.preview as preview_mod

        untrimmed = preview_editor(editor, ops._names())
        old_limit = preview_mod._MAX_REPORT
        # Just below the untrimmed size so sales's outputs are trimmed while compact output_schema fits
        preview_mod._MAX_REPORT = len(json.dumps(untrimmed["nodes"], default=str)) - 5
        try:
            trimmed = preview_editor(editor, ops._names())
        finally:
            preview_mod._MAX_REPORT = old_limit
        assert isinstance(trimmed["nodes"]["sales"]["outputs"], str)
        assert [c["name"] for c in trimmed["nodes"]["sales"]["output_schema"]["data"]] == [
            "region",
            "revenue",
        ]
        editor.dispose()

    def test_restricted_node_hides_description_and_output_schema(self, tmp_path):
        store = AssetStore(tmp_path / "restricted.db")
        model = AssetModel(
            "r1",
            "alice",
            "Restricted",
            items=[
                AssetItem(
                    "payroll",
                    "T/secret_frame",
                    description="Private salaries",
                    output_schema={"data": [{"name": "ssn", "type": "String"}]},
                ),
                AssetItem("pub", "T/number", description="Public count"),
            ],
        )
        store.save_asset(model)

        # Record a history version from an authorized editor updating the restricted node's description
        authorized = _editor(store=store)
        authorized.load_model(store.load_asset("alice", "r1"))
        authorized.set_node_description("payroll", "Top secret salaries")
        authorized.edit_history.flush()
        authorized.save()
        authorized.dispose()

        editor = _editor(
            store=store,
            authorize_component=lambda entry: entry.app_id != "T/secret_frame",
        )
        editor.load_model(store.load_asset("alice", "r1"))
        ops = DashboardOps(editor)

        listed = ops.nodes()
        assert listed == [
            {"name": "payroll", "component": "flowdash:restricted"},
            {"name": "pub", "component": "T/number", "description": "Public count"},
        ]
        assert not hasattr(ops, "node_output_schemas")
        yaml_text, schemas = ops.dashboard_with_schemas()
        assert schemas == {}
        assert "Top secret salaries" not in yaml_text
        assert "ssn" not in yaml_text
        stored_reader = _editor(
            store=store,
            authorize_component=lambda entry: entry.app_id != "T/secret_frame",
        )
        try:
            stored_yaml, stored_schemas = DashboardOps(stored_reader).dashboard_with_schemas("r1")
        finally:
            stored_reader.dispose()
        assert stored_schemas == {}
        assert "Top secret salaries" not in stored_yaml
        assert "ssn" not in stored_yaml

        # (a) Public FlowDash accessors fail closed on restricted nodes and read_only
        assert editor.node_description("payroll") == ""
        assert editor.node_output_schema("payroll") == {}
        assert editor.node_description("pub") == "Public count"
        with pytest.raises(PermissionError):
            editor.set_node_description("payroll", "Overwritten")
        # Saving after an edit on pub preserves the hidden restricted description intact
        editor.set_node_description("pub", "Updated public count")
        editor.save()
        reloaded = store.load_asset("alice", "r1")
        by_id = {item.instance_id: item for item in reloaded.items}
        assert by_id["payroll"].description == "Top secret salaries"
        assert by_id["pub"].description == "Updated public count"

        editor.read_only = True
        with pytest.raises(PermissionError):
            editor.set_node_description("pub", "Blocked by read_only")
        assert editor.node_description("pub") == "Updated public count"
        editor.read_only = False

        # (b) EditHistory._redact strips restricted node's description from stored history
        versions = editor.edit_history.versions
        assert versions
        for version in versions:
            assert "Top secret salaries" not in (version.value or "")
            assert "Private salaries" not in (version.value or "")
            assert "Top secret salaries" not in str(version.metadata)

        # (c) preview_editor hides restricted node's description and output schema
        preview = preview_editor(editor, ops._names())
        assert preview["nodes"]["payroll"]["status"] == "restricted"
        assert "description" not in preview["nodes"]["payroll"]
        assert "output_schema" not in preview["nodes"]["payroll"]
        assert "Top secret salaries" not in str(preview["nodes"]["payroll"])
        assert "ssn" not in str(preview["nodes"]["payroll"])
        assert preview["nodes"]["pub"]["description"] == "Updated public count"
        editor.dispose()

    def test_history_models_cache_bounded_and_noop_skips_deepcopy(self, monkeypatch):
        import copy as copy_mod

        editor = _editor(history_limit=5)
        editor.new_dashboard("Bounded")
        editor.add_component("T/number", instance_id="n1")
        editor.edit_history.flush()

        # No-op record() must not deep-copy the model or call to_model() a second time
        deepcopies = 0
        original_deepcopy = copy_mod.deepcopy

        def counting_deepcopy(obj, *args, **kwargs):
            nonlocal deepcopies
            if isinstance(obj, AssetModel):
                deepcopies += 1
            return original_deepcopy(obj, *args, **kwargs)

        monkeypatch.setattr(copy_mod, "deepcopy", counting_deepcopy)
        editor.edit_history.record("edit", {}, "No-op", None)
        assert deepcopies == 0
        monkeypatch.setattr(copy_mod, "deepcopy", original_deepcopy)

        # Many flushed edits past history_limit prune _models to live versions + pinned
        for i in range(25):
            editor.set_node_description("n1", f"Version {i}")
        assert len(editor.edit_history._models) <= 10

        # Coalesced burst intermediate ticks are pruned on flush
        editor.history_coalesce = 10.0
        for i in range(25, 45):
            editor.set_node_description("n1", f"Burst {i}")
        editor.edit_history.flush()
        assert len(editor.edit_history._models) <= 10

        # Even with history_limit=None, _models stays capped by the LRU floor (64 + pinned)
        editor.history_coalesce = 0
        editor.history_limit = None
        for i in range(80):
            editor.set_node_description("n1", f"Unlimited {i}")
        assert len(editor.edit_history._models) <= 68
        editor.dispose()

    async def test_explore_promotion_and_copy_preserve_description(self, monkeypatch):
        pytest.importorskip("pydantic_ai")
        from tests._helpers.exploration import _agent, _follow_up, _open

        store = MemoryAssetStore()
        app, _ = _open(
            store,
            monkeypatch,
            explore_agent=_agent(
                (
                    "add_node",
                    {
                        "component": "T/scaled",
                        "name": "sc",
                        "description": "Initial scale step",
                    },
                ),
                ("connect", {"source": "base.value", "target": "sc.value"}),
                (
                    "add_node",
                    {
                        "component": "T/scaled",
                        "name": "s2",
                        "description": "Final scaled answer",
                    },
                ),
                ("connect", {"source": "sc.out", "target": "s2.value"}),
            ),
        )
        session = app._agent_session
        editor = app._editor
        runner = session.explore_runner
        await runner.run("Scale with descriptions")

        # 1. Copy-on-edit (_copy_earlier) preserves descriptions on copied nodes
        second = await _follow_up(runner, ("set_config", {"name": "s2", "config": {"factor": 3}}))
        exploration = session.explorations.exploration()
        assert exploration.editor.node_description("sc_2") == "Initial scale step"
        assert exploration.editor.node_description("s2_2") == "Final scaled answer"

        # 2. Promoting the answer to the dashboard (_write) preserves descriptions
        feed = editor.explore_feed
        feed.shown = True
        feed.sync()
        card = next(a for a in feed.state.artifacts if a.artifact_id == f"explore:{second}:s2_2")
        await feed.actions.invoke("add_to_dashboard", feed._placement(card))
        assert editor.node_description("sc_2") == "Initial scale step"
        assert editor.node_description("s2_2") == "Final scaled answer"
        editor.dispose()

    def test_inspector_description_handles_stale_removal_and_read_only_sync(self):
        editor = _editor()
        editor.new_dashboard("InspectorGuard")
        editor.add_component("T/number", instance_id="n1", description="Initial")
        field = editor._inspector._description_field("n1")
        assert field.disabled is False
        assert field.visible is True

        # Syncing read_only updates field.disabled and field.visible
        editor.read_only = True
        editor.param.trigger("edited")
        assert field.disabled is True
        assert field.visible is True

        editor.read_only = False
        editor.param.trigger("edited")
        assert field.disabled is False

        # Stale browser commit after node removal does not raise KeyError
        editor.remove_component("n1")
        field.value = "Late stale edit"
        editor.dispose()

    async def test_get_dashboard_tool_loads_stored_dashboard_once(self, tmp_path, monkeypatch):
        pytest.importorskip("pydantic_ai")
        from panel_agents import RunState
        from panel_agents.adapters.pydantic_ai import AgentRunner
        from pydantic_ai import Agent

        from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
        from tests._helpers.agent import scripted

        store = AssetStore(tmp_path / "single_load.db")
        editor = _editor(store=store)
        editor.new_dashboard("Stored")
        ops = DashboardOps(editor)
        ops.add_node("T/frame", name="sales", description="Regional sales")
        editor.save()
        saved_id = editor.dashboard.asset_id

        # Open a different dashboard so get_dashboard(saved_id) hits the stored path
        editor.new_dashboard("Other")
        loads = 0
        orig_load_any = store._load_any

        def counting_load(asset_id):
            nonlocal loads
            loads += 1
            return orig_load_any(asset_id)

        monkeypatch.setattr(store, "_load_any", counting_load)

        toolset = dashboard_toolset(tools=["get_dashboard"])
        agent = Agent(
            scripted(("get_dashboard", {"dashboard_id": saved_id})),
            deps_type=FlowDashDeps,
            toolsets=[toolset],
        )
        runner = AgentRunner(agent, RunState(flush_interval=0), deps=FlowDashDeps(ops))
        await runner.run("Read stored")
        assert runner.error is None
        assert loads == 1
        editor.dispose()

    def test_copy_nodes_preserves_description_with_uid_and_provenance(self):
        from panel_flowdash.asset_store import AssetModel, default_node_uid
        from panel_flowdash.graph_ops import copy_nodes

        src = AssetModel(
            asset_id="src-asset",
            user_id="alice",
            title="Source",
            items=[
                AssetItem(
                    instance_id="sales",
                    component_id="T/frame",
                    description="Regional sales",
                    uid=default_node_uid("src-asset", "sales"),
                )
            ],
        )
        dst = AssetModel(asset_id="dst-asset", user_id="alice", title="Dest")
        result = copy_nodes(src, ["sales"], dst)
        assert len(result.items) == 1
        copied = result.items[0]
        assert copied.description == "Regional sales"
        assert copied.uid != src.items[0].uid
        assert copied.copied_from == {"asset": "src-asset", "uid": src.items[0].uid}

    def test_stored_get_dashboard_omits_default_uid_and_keeps_description(self, tmp_path):
        from panel_flowdash.asset_store import default_node_uid

        store = AssetStore(tmp_path / "stored_uid.db")
        model = store.create_asset("alice", "Stored")
        model.items = [
            AssetItem(
                instance_id="sales",
                component_id="T/frame",
                description="Regional sales",
                uid=default_node_uid(model.asset_id, "sales"),
            )
        ]
        store.save_asset(model)

        editor = _editor(store=store)
        editor.new_dashboard("Other")
        ops = DashboardOps(editor)
        yaml_text = ops.get_dashboard(model.asset_id)
        assert "description: Regional sales" in yaml_text
        assert "uid:" not in yaml_text
        editor.dispose()
