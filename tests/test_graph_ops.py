"""Tests for stable node uids, copy provenance, copy_nodes() and node_hash()."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

import param
import pytest
import sqlalchemy as sa
import yaml

from panel_flowdash import (
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
    FlowDash,
    JSONFolderAssetStore,
    MemoryAssetStore,
    register,
)
from panel_flowdash.agent import (
    DashboardYAMLError,
    dashboard_from_yaml,
    dashboard_schema,
    dashboard_to_yaml,
    validate_dashboard,
)
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    MODEL_VERSION,
    REPORT_KIND,
    default_node_uid,
    new_node_uid,
)
from panel_flowdash.editor import RESTRICTED_COMPONENT_ID, export_model, export_text
from panel_flowdash.graph_ops import (
    RenamedNode,
    RenameError,
    _model_hashes,
    copy_nodes,
    node_hash,
)
from panel_flowdash.project import PROJECT_FILE, Project
from panel_flowdash.project_archive import apply_import, export_project, plan_import
from panel_flowdash.standalone_report import standalone_report
from panel_flowdash.templates import Template
from panel_flowdash.ui.launcher import copy_dashboard


class _NumConfig(param.Parameterized):
    amount = param.Integer(default=1)


@register(
    page=False,
    component=True,
    title="Number",
    config_schema=_NumConfig,
    provides=[{"key": "value", "type": "int"}],
)
def _num(config):
    config.value = 1
    return "num"


@register(
    page=False,
    component=True,
    title="Doubler",
    requires=[{"key": "value", "type": "int", "required": True}],
    provides=[{"key": "doubled", "type": "int"}],
)
def _doubler(config):
    config.doubled = (config.value or 0) * 2
    return f"doubled={config.doubled}"


@register(
    page=False,
    component=True,
    title="Restricted",
    provides=[{"key": "out", "type": "int"}],
)
def _restricted(config):
    config.out = 42
    return "restricted"


class _NamedConfig(param.Parameterized):
    table = param.String(default="")
    sql = param.String(default="")


@register(
    page=False,
    component=True,
    title="Named result",
    config_schema=_NamedConfig,
    requires=[{"key": "value", "type": "int", "required": False}],
    provides=[{"key": "out", "type": "int"}],
)
def _named(config):
    return "named"


def _follow_renames(config, original, renamed):
    """Name the result after the node, and read the renamed results of the nodes it reads."""
    if "boom" in config.get("sql", ""):
        raise ValueError("cannot rename boom with secret settings")
    changed = dict(config)
    if original in renamed and config.get("table") == original:
        changed["table"] = renamed[original].name
    tables = {
        old: node.name
        for old, node in renamed.items()
        if node.component == "G/named" and node.config.get("table") == old
    }
    if config.get("sql"):
        changed["sql"] = " ".join(tables.get(word, word) for word in config["sql"].split())
    return changed if changed != config else None


_named.__flowdash_renamed__ = _follow_renames


def _refuse_dist_2(config, inputs):
    if "dist_2" in config.get("sql", ""):
        return "dist_2 is not allowed"


@register(
    page=False,
    component=True,
    title="Checked result",
    config_schema=_NamedConfig,
    requires=[{"key": "value", "type": "int", "required": False}],
    provides=[{"key": "out", "type": "int"}],
    check_config=_refuse_dist_2,
)
def _checked(config):
    return "checked"


_checked.__flowdash_renamed__ = _follow_renames

_COMPONENTS = {
    "G/checked": _checked,
    "G/num": _num,
    "G/doubler": _doubler,
    "G/restricted": _restricted,
    "G/named": _named,
}


@pytest.fixture(params=["sqlite", "memory", "json", "sql"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return AssetStore(tmp_path / "test.db")
    if request.param == "sql":
        from panel_flowdash.sql_store import SQLAssetStore

        return SQLAssetStore(request.getfixturevalue("sql_database"))
    if request.param == "json":
        return JSONFolderAssetStore(tmp_path / "dashboards")
    return MemoryAssetStore()


# --------------------------------------------------------------------------
# AssetItem.uid & AssetItem.copied_from persistence
# --------------------------------------------------------------------------


class TestNodeUidPersistence:
    def test_new_item_gets_uuid4_and_default_uid_is_deterministic_uuid5(self):
        a = AssetItem("n1", "G/num")
        b = AssetItem("n1", "G/num")
        assert uuid.UUID(a.uid).version == 4
        assert uuid.UUID(b.uid).version == 4
        assert a.uid != b.uid

        u1 = default_node_uid("sales", "n1")
        u2 = default_node_uid("sales", "n1")
        assert u1 == u2
        assert uuid.UUID(u1).version == 5
        # Separator avoids ambiguity between (asset_id, instance_id) splits.
        assert default_node_uid("a_b", "c") != default_node_uid("a", "b_c")
        assert default_node_uid("sales", "n1") != default_node_uid("other", "n1")

    def test_uid_and_copied_from_round_trip_in_every_store(self, store):
        created = store.create_asset("alice", "Sales")
        uid1 = new_node_uid()
        uid2 = new_node_uid()
        prov = {"asset": "origin-asset", "uid": new_node_uid()}
        created.items = [
            AssetItem("n1", "G/num", uid=uid1),
            AssetItem("n2", "G/doubler", uid=uid2, copied_from=prov),
        ]
        created.edges = [AssetEdge("n1", "value", "n2", "value")]
        store.save_asset(created)

        loaded = store.load_asset("alice", created.asset_id)
        assert loaded is not None
        by_id = {item.instance_id: item for item in loaded.items}
        assert by_id["n1"].uid == uid1
        assert by_id["n1"].copied_from is None
        assert by_id["n2"].uid == uid2
        assert by_id["n2"].copied_from == prov

    def test_legacy_items_without_uid_get_stable_deterministic_uid_sqlite(self, tmp_path):
        db_path = tmp_path / "legacy.db"
        store = AssetStore(db_path)
        asset = store.create_asset("alice", "Legacy")
        legacy_items = [
            {"instance_id": "src", "component_id": "G/num", "x": 0, "y": 0, "config": {}},
            {"instance_id": "dbl", "component_id": "G/doubler", "x": 10, "y": 0, "config": {}},
        ]
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute(
                "UPDATE assets SET items_json = ? WHERE asset_id = ?",
                (json.dumps(legacy_items), asset.asset_id),
            )
            conn.commit()

        first = store.load_asset("alice", asset.asset_id)
        second = store.load_asset("alice", asset.asset_id)
        assert first is not None and second is not None
        assert [i.uid for i in first.items] == [
            default_node_uid(asset.asset_id, "src"),
            default_node_uid(asset.asset_id, "dbl"),
        ]
        assert [i.uid for i in second.items] == [i.uid for i in first.items]

        # Saving persists the derived uid cleanly.
        store.save_asset(first)
        third = store.load_asset("alice", asset.asset_id)
        assert [i.uid for i in third.items] == [i.uid for i in first.items]

    def test_legacy_items_without_uid_get_stable_deterministic_uid_sql_store(self, sql_database):
        from panel_flowdash.sql_store import SQLAssetStore

        store = SQLAssetStore(sql_database)
        asset = store.create_asset("alice", "Legacy SQL")
        legacy_model = {
            "version": MODEL_VERSION,
            "asset_id": asset.asset_id,
            "user_id": "alice",
            "title": "Legacy SQL",
            "items": [
                {"instance_id": "src", "component_id": "G/num", "x": 0, "y": 0, "config": {}},
            ],
            "edges": [],
        }
        table = sql_database.tables["assets"]
        with sql_database.begin(write=True) as conn:
            conn.execute(
                sa.update(table)
                .where(table.c.asset_id == asset.asset_id)
                .values(model_json=json.dumps(legacy_model))
            )

        first = store.load_asset("alice", asset.asset_id)
        second = store.load_asset("alice", asset.asset_id)
        assert first is not None and second is not None
        assert first.items[0].uid == default_node_uid(asset.asset_id, "src")
        assert second.items[0].uid == first.items[0].uid

    def test_legacy_items_without_uid_get_stable_deterministic_uid_json_store(self, tmp_path):
        folder = tmp_path / "json_dash"
        folder.mkdir()
        legacy = {
            "version": MODEL_VERSION,
            "asset_id": "legacy-json",
            "user_id": "alice",
            "title": "Legacy JSON",
            "items": [
                {"instance_id": "src", "component_id": "G/num", "x": 0, "y": 0, "config": {}},
            ],
            "edges": [],
        }
        (folder / "legacy-json.json").write_text(json.dumps(legacy), encoding="utf-8")

        store = JSONFolderAssetStore(folder)
        first = store.load_asset("alice", "legacy-json")
        second = store.load_asset("alice", "legacy-json")
        assert first is not None and second is not None
        assert first.items[0].uid == default_node_uid("legacy-json", "src")
        assert second.items[0].uid == first.items[0].uid

    def test_legacy_items_without_uid_get_stable_deterministic_uid_memory_store(self):
        legacy = {
            "version": MODEL_VERSION,
            "asset_id": "legacy-mem",
            "user_id": "alice",
            "title": "Legacy Mem",
            "items": [
                {"instance_id": "src", "component_id": "G/num", "x": 0, "y": 0, "config": {}},
            ],
            "edges": [],
        }
        store = MemoryAssetStore()
        store.save_asset(AssetModel.from_dict(legacy))
        first = store.load_asset("alice", "legacy-mem")
        second = store.load_asset("alice", "legacy-mem")
        assert first is not None and second is not None
        assert first.items[0].uid == default_node_uid("legacy-mem", "src")
        assert second.items[0].uid == first.items[0].uid

        # Explicitly empty uid passed to MemoryAssetStore also gets deterministic fallback.
        model = AssetModel(
            asset_id="blank-uid",
            user_id="alice",
            title="Blank",
            items=[AssetItem("x", "G/num", uid="")],
        )
        store.save_asset(model)
        loaded = store.load_asset("alice", "blank-uid")
        assert loaded is not None
        assert loaded.items[0].uid == default_node_uid("blank-uid", "x")

    def test_v3_json_fixture_and_v3_sqlite_db_load_with_stable_uids(self, tmp_path):
        fixture = Path(__file__).parent / "data" / "wind-overview-model-3.json"
        raw = json.loads(fixture.read_text(encoding="utf-8"))
        assert raw["version"] == 3
        first = AssetModel.from_dict({**raw, "asset_id": "wind-overview", "user_id": "demo"})
        second = AssetModel.from_dict({**raw, "asset_id": "wind-overview", "user_id": "demo"})
        assert [i.uid for i in first.items] == [
            default_node_uid("wind-overview", i.instance_id) for i in first.items
        ]
        assert [i.uid for i in second.items] == [i.uid for i in first.items]

        # SQLite v3 schema (no turns/parameters/groups/report/filters/kind/source, no item uid).
        v3_db = tmp_path / "v3.db"
        with closing(sqlite3.connect(v3_db)) as conn:
            conn.executescript(
                """
                CREATE TABLE dashboards (
                    dashboard_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 3,
                    items_json TEXT NOT NULL,
                    edges_json TEXT NOT NULL DEFAULT '[]',
                    tile_layout_json TEXT NOT NULL DEFAULT '[]',
                    breakpoints_json TEXT NOT NULL DEFAULT '[]',
                    responsive_layouts_json TEXT NOT NULL DEFAULT '{}',
                    permission_json TEXT NOT NULL DEFAULT '{}',
                    reference_width_json TEXT NOT NULL DEFAULT 'null',
                    settings_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                """
            )
            conn.execute(
                "INSERT INTO dashboards (dashboard_id, user_id, title, items_json) VALUES (?, ?, ?, ?)",
                (
                    "old-v3",
                    "alice",
                    "Old V3",
                    json.dumps(
                        [
                            {
                                "instance_id": "n1",
                                "component_id": "G/num",
                                "x": 0,
                                "y": 0,
                                "config": {},
                            }
                        ]
                    ),
                ),
            )
            conn.commit()
        store = AssetStore(v3_db)
        loaded_a = store.load_asset("alice", "old-v3")
        loaded_b = store.load_asset("alice", "old-v3")
        assert loaded_a is not None and loaded_b is not None
        assert loaded_a.items[0].uid == default_node_uid("old-v3", "n1")
        assert loaded_b.items[0].uid == loaded_a.items[0].uid

    def test_editor_preserves_uid_and_copied_from_across_load_save_and_undo(self):
        store = MemoryAssetStore()
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.new_dashboard("Editor UIDs")
            nid = editor.add_component("G/num", instance_id="src")
            model = editor.to_model()
            uid = model.items[0].uid
            assert uuid.UUID(uid).version == 4
            editor.save()

            # Reload and confirm uid persists.
            editor.load(model.asset_id)
            assert editor.to_model().items[0].uid == uid

            # Edit config via DashboardOps, undo, redo: uid stays stable.
            from panel_flowdash.agent.ops import DashboardOps

            DashboardOps(editor).set_config(nid, {"amount": 7})
            assert editor.to_model().items[0].uid == uid
            assert editor.undo()
            assert editor.to_model().items[0].uid == uid
            assert editor.redo()
            assert editor.to_model().items[0].uid == uid
        finally:
            editor.dispose()


# --------------------------------------------------------------------------
# YAML serialization of uid and copied_from
# --------------------------------------------------------------------------


class TestYamlUidAndProvenance:
    def test_yaml_omits_default_uid_and_writes_non_default_uid(self):
        default_uid = default_node_uid("sales", "a")
        custom_uid = new_node_uid()
        prov = {"asset": "chat-1", "uid": new_node_uid()}
        model = AssetModel(
            asset_id="sales",
            user_id="alice",
            title="Sales",
            items=[
                AssetItem("a", "G/num", uid=default_uid),
                AssetItem("b", "G/doubler", uid=custom_uid, copied_from=prov),
            ],
            edges=[AssetEdge("a", "value", "b", "value")],
        )

        text = dashboard_to_yaml(model)
        doc = yaml.safe_load(text)
        assert "uid" not in doc["nodes"]["a"]
        assert "copied_from" not in doc["nodes"]["a"]
        assert doc["nodes"]["b"]["uid"] == custom_uid
        assert doc["nodes"]["b"]["copied_from"] == prov

        # Reloading YAML into an AssetModel with the same asset_id restores both uids.
        parsed = dashboard_from_yaml(text)
        restored = AssetModel.from_dict({**parsed, "asset_id": "sales", "user_id": "alice"})
        by_id = {item.instance_id: item for item in restored.items}
        assert by_id["a"].uid == default_uid
        assert by_id["b"].uid == custom_uid
        assert by_id["b"].copied_from == prov

    def test_yaml_validates_against_schema_and_validator(self):
        jsonschema = pytest.importorskip("jsonschema")
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            user="alice",
            notifications=False,
        )
        try:
            model = AssetModel(
                asset_id="d1",
                user_id="alice",
                title="Checked",
                items=[
                    AssetItem(
                        "a",
                        "G/num",
                        uid=new_node_uid(),
                        copied_from={"asset": "src-1", "uid": new_node_uid()},
                    )
                ],
            )
            editor.load_model(model)
            text = dashboard_to_yaml(editor)
            doc = yaml.safe_load(text)
            assert validate_dashboard(text, editor.component_specs) == []
            schema = dashboard_schema(editor.component_specs)
            assert list(jsonschema.Draft202012Validator(schema).iter_errors(doc)) == []
        finally:
            editor.dispose()

    def test_yaml_import_with_base_keeps_existing_uid_and_provenance(self):
        uid = new_node_uid()
        prov = {"asset": "other", "uid": new_node_uid()}
        base = AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Base",
            items=[AssetItem("a", "G/num", uid=uid, copied_from=prov)],
        )
        edited_yaml = (
            "flowdash: 1\nnodes:\n  a:\n    component: G/num\n    config:\n      amount: 5\n"
        )
        parsed = dashboard_from_yaml(edited_yaml, base=base)
        assert parsed["items"][0]["uid"] == uid
        assert parsed["items"][0]["copied_from"] == prov

    @pytest.mark.parametrize(
        ("snippet", "expected_path"),
        [
            ("uid: ''", "nodes.a.uid"),
            ("uid: 123", "nodes.a.uid"),
            ("copied_from: bad", "nodes.a.copied_from"),
            ("copied_from: {asset: d1}", "nodes.a.copied_from.uid"),
            ("copied_from: {asset: '', uid: u1}", "nodes.a.copied_from.asset"),
            ("copied_from: {asset: d1, uid: u1, extra: 1}", "nodes.a.copied_from"),
        ],
    )
    def test_invalid_uid_or_copied_from_in_yaml_raises(self, snippet, expected_path):
        text = f"flowdash: 1\nnodes:\n  a:\n    component: G/num\n    {snippet}\n"
        with pytest.raises(DashboardYAMLError) as info:
            dashboard_from_yaml(text)
        assert info.value.path == expected_path

    def test_export_yaml_paths_omit_default_uids(self):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.ops import DashboardOps
        from panel_flowdash.agent.tools import unsaved_changes
        from panel_flowdash.export import dashboard_yaml

        store = MemoryAssetStore()
        dash = store.create_asset("alice", "Default UIDs")
        default_uid = default_node_uid(dash.asset_id, "a")
        custom_uid = new_node_uid()
        dash.items = [
            AssetItem("a", "G/num", uid=default_uid),
            AssetItem("b", "G/doubler", uid=custom_uid),
        ]
        dash.edges = [AssetEdge("a", "value", "b", "value")]
        store.save_asset(dash)

        # export_text with asset_id omits default uid and keeps non-default uid.
        exported_doc = yaml.safe_load(
            export_text(export_model(dash), "yaml", asset_id=dash.asset_id)
        )
        assert "uid" not in exported_doc["nodes"]["a"]
        assert exported_doc["nodes"]["b"]["uid"] == custom_uid

        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            other = store.create_asset("alice", "Other")
            editor.load(other.asset_id)
            ops = DashboardOps(editor)

            # Reading another dashboard through ops.get_dashboard omits its default uids.
            other_doc = yaml.safe_load(ops.get_dashboard(dash.asset_id))
            assert "uid" not in other_doc["nodes"]["a"]
            assert other_doc["nodes"]["b"]["uid"] == custom_uid

            # Loading dash and downloading/exporting YAML omits default uids too.
            editor.load(dash.asset_id)
            assert unsaved_changes(ops) == []
            assert "uid" not in yaml.safe_load(dashboard_yaml(editor))["nodes"]["a"]
            editor._download_format = "yaml"
            dl_doc = yaml.safe_load(editor._download_callback().getvalue())
            assert "uid" not in dl_doc["nodes"]["a"]
            assert dl_doc["nodes"]["b"]["uid"] == custom_uid
        finally:
            editor.dispose()

    def test_restricted_stand_in_strips_uid_and_copied_from_while_model_keeps_them(self):
        store = MemoryAssetStore()
        dash = store.create_asset("alice", "Restricted")
        sec_uid = new_node_uid()
        sec_prov = {"asset": "secret-origin", "uid": new_node_uid()}
        pub_uid = new_node_uid()
        pub_prov = {"asset": "pub-origin", "uid": new_node_uid()}
        dash.items = [
            AssetItem("s1", "G/restricted", uid=sec_uid, copied_from=sec_prov),
            AssetItem("n1", "G/num", uid=pub_uid, copied_from=pub_prov),
        ]
        store.save_asset(dash)

        exported = export_model(dash, restricted={"s1"})
        by_id = {item["instance_id"]: item for item in exported["items"]}
        assert by_id["s1"]["component_id"] == RESTRICTED_COMPONENT_ID
        assert "uid" not in by_id["s1"]
        assert "copied_from" not in by_id["s1"]
        assert by_id["n1"]["uid"] == pub_uid
        assert by_id["n1"]["copied_from"] == pub_prov

        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
            authorize_component=lambda entry: entry.app_id != "G/restricted",
        )
        try:
            editor.load(dash.asset_id)
            doc = yaml.safe_load(dashboard_to_yaml(editor))
            assert "uid" not in doc["nodes"]["s1"]
            assert "copied_from" not in doc["nodes"]["s1"]
            assert doc["nodes"]["n1"]["uid"] == pub_uid
            assert doc["nodes"]["n1"]["copied_from"] == pub_prov

            live = {item.instance_id: item for item in editor.to_model().items}
            assert live["s1"].uid == sec_uid
            assert live["s1"].copied_from == sec_prov
        finally:
            editor.dispose()


# --------------------------------------------------------------------------
# node_hash(model, uid)
# --------------------------------------------------------------------------


class TestNodeHash:
    def _model(self, items, edges=()):
        return AssetModel(
            asset_id="m1", user_id="alice", title="M", items=list(items), edges=list(edges)
        )

    def test_ignores_presentation_fields_and_dict_key_order(self):
        a = AssetItem(
            "first",
            "G/num",
            x=10,
            y=20,
            config={"b": 2, "a": {"y": 1, "x": 0}},
            inputs={"k2": "v2", "k1": "v1"},
            origin="t1",
            copied_from={"asset": "x", "uid": "y"},
            preview_output="value",
            collapsed=True,
        )
        b = AssetItem(
            "second",
            "G/num",
            x=999,
            y=-50,
            config={"a": {"x": 0, "y": 1}, "b": 2},
            inputs={"k1": "v1", "k2": "v2"},
            origin=None,
            copied_from=None,
            preview_output=None,
            collapsed=False,
        )
        m = self._model([a, b])
        assert node_hash(m, a.uid) == node_hash(m, b.uid)

    def test_sensitive_to_component_config_types_inputs_and_edge_details(self):
        base = AssetItem("n0", "G/num", config={"amount": 1})
        diff_comp = AssetItem("n1", "G/other", config={"amount": 1})
        diff_val = AssetItem("n2", "G/num", config={"amount": 2})
        diff_type_bool = AssetItem("n3", "G/num", config={"amount": True})
        diff_type_float = AssetItem("n4", "G/num", config={"amount": 1.0})
        diff_inputs = AssetItem("n5", "G/num", config={"amount": 1}, inputs={"extra": 1})
        m = self._model([base, diff_comp, diff_val, diff_type_bool, diff_type_float, diff_inputs])

        hashes = [node_hash(m, item.uid) for item in m.items]
        assert len(set(hashes)) == len(hashes)

        # Component alias resolution makes aliased components hash identically.
        assert node_hash(
            m, base.uid, resolve_component=lambda cid: "G/num" if cid == "G/other" else cid
        ) == node_hash(
            m, diff_comp.uid, resolve_component=lambda cid: "G/num" if cid == "G/other" else cid
        )

    def test_upstream_changes_propagate_transitively_and_edge_order_is_ignored(self):
        s1 = AssetItem("s1", "G/num", config={"amount": 1})
        s2 = AssetItem("s2", "G/num", config={"amount": 2})
        d1 = AssetItem("d1", "G/doubler")
        d2 = AssetItem("d2", "G/doubler")
        c1 = AssetItem("c1", "G/doubler")
        c2 = AssetItem("c2", "G/doubler")
        m1 = self._model(
            [s1, s2, d1, d2, c1, c2],
            [
                AssetEdge("s1", "value", "d1", "value"),
                AssetEdge("d1", "doubled", "c1", "value"),
                AssetEdge("s2", "value", "d2", "value"),
                AssetEdge("d2", "doubled", "c2", "value"),
            ],
        )
        assert node_hash(m1, d1.uid) != node_hash(m1, d2.uid)
        assert node_hash(m1, c1.uid) != node_hash(m1, c2.uid)

        # Transform difference changes the downstream hash.
        t_plain = AssetItem("tp", "G/doubler")
        t_xform = AssetItem("tx", "G/doubler")
        m2 = self._model(
            [s1, t_plain, t_xform],
            [
                AssetEdge("s1", "value", "tp", "value"),
                AssetEdge("s1", "value", "tx", "value", transform=[{"op": "head", "n": 5}]),
            ],
        )
        assert node_hash(m2, t_plain.uid) != node_hash(m2, t_xform.uid)

        # Incoming edge order does not affect the hash.
        u1 = AssetItem("u1", "G/num", config={"amount": 1})
        u2 = AssetItem("u2", "G/num", config={"amount": 2})
        sink_a = AssetItem("sa", "G/doubler")
        sink_b = AssetItem("sb", "G/doubler")
        m3 = self._model(
            [u1, u2, sink_a, sink_b],
            [
                AssetEdge("u1", "value", "sa", "p1"),
                AssetEdge("u2", "value", "sa", "p2"),
                AssetEdge("u2", "value", "sb", "p2"),
                AssetEdge("u1", "value", "sb", "p1"),
            ],
        )
        assert node_hash(m3, sink_a.uid) == node_hash(m3, sink_b.uid)

    def test_copy_keeps_order_within_one_input_port(self):
        a, b = [AssetItem(k, "G/num", config={"amount": k}) for k in ("a", "b")]
        pick = AssetItem("pick", "Any of")
        edges = [AssetEdge(k, "value", "pick", "values") for k in ("a", "b")]
        source = self._model([a, b, pick], edges)
        target = self._model([a, b, pick], reversed(edges))
        copied = copy_nodes(source, ["pick"], target, deduplicate=True)
        assert copied.id_map["pick"] != "pick"
        assert [e.source for e in copied.edges] == ["a", "b"]
        assert node_hash(source, pick.uid) != node_hash(target, pick.uid)

    def test_unknown_uid_raises_and_cycle_terminates(self):
        a = AssetItem("a", "G/doubler")
        b = AssetItem("b", "G/doubler")
        m = self._model(
            [a, b],
            [AssetEdge("a", "doubled", "b", "value"), AssetEdge("b", "doubled", "a", "value")],
        )
        with pytest.raises(KeyError):
            node_hash(m, "missing-uid")
        h = node_hash(m, a.uid)
        assert isinstance(h, str) and len(h) == 64

    def test_model_hashes_matches_node_hash_for_every_node_in_cycle(self):
        u = AssetItem("u", "G/num", config={"amount": 1})
        a = AssetItem("a", "G/doubler")
        b = AssetItem("b", "G/doubler")
        c = AssetItem("c", "G/doubler")
        m = self._model(
            [u, a, b, c],
            [
                AssetEdge("u", "value", "a", "value"),
                AssetEdge("b", "doubled", "a", "value"),
                AssetEdge("a", "doubled", "b", "value"),
                AssetEdge("b", "doubled", "c", "value"),
            ],
        )
        all_hashes = _model_hashes(m)
        for item in m.items:
            assert all_hashes[item.instance_id] == node_hash(m, item.uid)


# --------------------------------------------------------------------------
# copy_nodes()
# --------------------------------------------------------------------------


class TestCopyNodes:
    def test_copies_upstream_rekeys_collisions_and_sets_provenance(self):
        src = AssetModel(
            asset_id="src-dash",
            user_id="alice",
            title="Source",
            items=[
                AssetItem("num", "G/num", config={"amount": 3}),
                AssetItem("dbl", "G/doubler"),
                AssetItem("unused", "G/num", config={"amount": 99}),
            ],
            edges=[AssetEdge("num", "value", "dbl", "value")],
        )
        dst = AssetModel(
            asset_id="dst-dash",
            user_id="alice",
            title="Dest",
            items=[AssetItem("num", "G/num", config={"amount": 10})],
        )

        res = copy_nodes(src, ["dbl"], dst)
        assert res.id_map == {"num": "num_2", "dbl": "dbl"}
        assert [i.instance_id for i in res.items] == ["num_2", "dbl"]
        assert [(e.source, e.target) for e in res.edges] == [("num_2", "dbl")]
        assert "unused" not in res.id_map

        orig_by_id = {i.instance_id: i for i in src.items}
        for src_id, dst_id in res.id_map.items():
            copied_item = next(i for i in dst.items if i.instance_id == dst_id)
            assert copied_item.uid != orig_by_id[src_id].uid
            assert uuid.UUID(copied_item.uid).version == 4
            assert copied_item.copied_from == {
                "asset": "src-dash",
                "uid": orig_by_id[src_id].uid,
            }
            assert res.uid_map[orig_by_id[src_id].uid] == copied_item.uid

    def test_renamed_config_adjusts_every_copy_to_the_renamed_nodes(self):
        src = AssetModel(
            asset_id="src-dash",
            user_id="alice",
            title="Source",
            items=[
                AssetItem("num", "G/num", config={"amount": 3}),
                AssetItem("same", "G/num", config={"amount": 1}),
                AssetItem("q", "G/named", config={"table": "q"}),
            ],
            edges=[
                AssetEdge("num", "value", "q", "value"),
                AssetEdge("same", "value", "num", "value"),
            ],
        )
        dst = AssetModel(
            asset_id="dst-dash",
            user_id="alice",
            title="Dest",
            items=[
                AssetItem("q", "G/num"),
                AssetItem("other", "G/num", config={"amount": 1}),
            ],
        )
        calls = []

        def renamed_config(item, original, renamed):
            calls.append((item.instance_id, original, dict(renamed)))
            return _follow_renames(item.config, original, renamed)

        res = copy_nodes(src, ["q"], dst, deduplicate=True, renamed_config=renamed_config)
        assert res.id_map == {"q": "q_2", "num": "num", "same": "other"}
        renamed = {
            "q": ("q_2", "G/named", {"table": "q"}, None),
            "same": ("other", "G/num", {"amount": 1}, {"amount": 1}),
        }
        # Each copy hears of the renames of itself and its upstream only.
        assert calls == [("num", "num", {"same": renamed["same"]}), ("q_2", "q", renamed)]
        assert {i.instance_id: i.config for i in res.items}["q_2"] == {"table": "q_2"}
        assert src.items[2].config == {"table": "q"}

    def test_renames_reach_only_the_copies_that_read_the_renamed_nodes(self):
        src = AssetModel(
            asset_id="src-dash",
            user_id="alice",
            title="Source",
            items=[
                AssetItem("a", "G/num", config={"amount": 1}),
                AssetItem("dist", "G/named", config={"table": "dist"}),
                AssetItem("b", "G/num", config={"amount": 2}),
                AssetItem("other", "G/named", config={"table": "other", "sql": "FROM dist"}),
            ],
            edges=[
                AssetEdge("a", "value", "dist", "value"),
                AssetEdge("b", "value", "other", "value"),
            ],
        )
        dst = AssetModel(
            asset_id="dst-dash",
            user_id="alice",
            title="Dest",
            items=[AssetItem("dist", "G/num", config={"amount": 9})],
        )
        res = copy_nodes(
            src,
            ["dist", "other"],
            dst,
            deduplicate=True,
            renamed_config=lambda item, original, renamed: _follow_renames(
                item.config, original, renamed
            ),
        )
        configs = {i.instance_id: i.config for i in res.items}
        assert configs["dist_2"] == {"table": "dist_2"}
        # The other branch reads a table of its own source called dist, not the copy.
        assert configs["other"] == {"table": "other", "sql": "FROM dist"}

    def test_a_failed_rename_copies_nothing(self):
        src = AssetModel(
            asset_id="src-dash",
            user_id="alice",
            title="Source",
            items=[AssetItem("q", "G/named", config={"table": "q"})],
        )
        dst = AssetModel(
            asset_id="dst-dash", user_id="alice", title="Dest", items=[AssetItem("q", "G/num")]
        )

        def fail(item, original, renamed):
            raise RenameError("no")

        with pytest.raises(RenameError):
            copy_nodes(src, ["q"], dst, renamed_config=fail)
        assert [i.instance_id for i in dst.items] == ["q"]

    def test_a_raising_hook_aborts_with_an_error_that_quotes_no_config(self, caplog):
        editor = FlowDash(components=_COMPONENTS, include_builtin_components=False)
        item = AssetItem("q_2", "G/named", config={"table": "q", "sql": "boom"})
        renamed = {"q": RenamedNode("q_2", "G/named", {"table": "q"}, None)}
        with pytest.raises(RenameError, match="'q' could not be copied") as info:
            editor._renamed_config(item, "q", renamed)
        assert info.value.__cause__ is None and info.value.__suppress_context__
        assert "ValueError" in caplog.text and "secret" not in caplog.text
        editor.dispose()

    def test_renamed_config_is_not_called_without_renames(self):
        src = AssetModel(
            asset_id="src-dash",
            user_id="alice",
            title="Source",
            items=[AssetItem("q", "G/named", config={"table": "q"})],
        )
        dst = AssetModel(asset_id="dst-dash", user_id="alice", title="Dest")
        res = copy_nodes(src, ["q"], dst, renamed_config=lambda *args: pytest.fail("called"))
        assert res.items[0].config == {"table": "q"}

    def test_deduplicates_matching_upstream_regardless_of_config_key_order(self):
        src = AssetModel(
            asset_id="chat-1",
            user_id="alice",
            title="Chat",
            items=[
                AssetItem("s", "G/num", config={"b": 2, "a": 1}),
                AssetItem("d", "G/doubler"),
            ],
            edges=[AssetEdge("s", "value", "d", "value")],
        )
        existing_s = AssetItem("existing_s", "G/num", config={"a": 1, "b": 2})
        dst = AssetModel(asset_id="dash-1", user_id="alice", title="Dash", items=[existing_s])

        res = copy_nodes(src, ["d"], dst, deduplicate=True)
        assert res.id_map == {"s": "existing_s", "d": "d"}
        assert [i.instance_id for i in res.items] == ["d"]
        assert [(e.source, e.target) for e in res.edges] == [("existing_s", "d")]
        assert res.items[0].copied_from == {"asset": "chat-1", "uid": src.items[1].uid}
        assert existing_s.copied_from is None

    def test_reuse_pins_live_upstream_even_with_identical_sibling_hashes(self):
        # Two identical sources s1, s2 on target; d1 is wired to s1.
        # Copying a0 wired to pinned reuse s2 must NOT deduplicate a0 to d1.
        s1 = AssetItem("s1", "G/num", config={"amount": 1})
        s2 = AssetItem("s2", "G/num", config={"amount": 1})
        d1 = AssetItem("d1", "G/doubler")
        dst = AssetModel(
            asset_id="dash",
            user_id="alice",
            title="Dash",
            items=[s1, s2, d1],
            edges=[AssetEdge("s1", "value", "d1", "value")],
        )
        src = AssetModel(
            asset_id="dash",
            user_id="alice",
            title="Explore",
            items=[
                AssetItem("s2", "G/num", config={"amount": 1}, uid=s2.uid),
                AssetItem("a0", "G/doubler"),
            ],
            edges=[AssetEdge("s2", "value", "a0", "value")],
        )

        res = copy_nodes(src, ["a0"], dst, deduplicate=True, reuse={"s2": "s2"})
        assert res.id_map == {"s2": "s2", "a0": "a0"}
        assert [i.instance_id for i in res.items] == ["a0"]
        assert [(e.source, e.target) for e in res.edges] == [("s2", "a0")]

    def test_multihop_dedup_downstream_of_pinned_reuse_or_excluded_node_does_not_orphan(self):
        # Two identical sources s1, s2 on target; s1 -> m1 -> c1.
        # Copying s2 -> m2 -> c2 with reuse={"s2": "s2"} must create both m2 and c2 wired s2 -> m2 -> c2.
        s1 = AssetItem("s1", "G/num", config={"amount": 1})
        s2 = AssetItem("s2", "G/num", config={"amount": 1})
        m1 = AssetItem("m1", "G/doubler")
        c1 = AssetItem("c1", "G/doubler")
        dst = AssetModel(
            asset_id="dash",
            user_id="alice",
            title="Dash",
            items=[s1, s2, m1, c1],
            edges=[
                AssetEdge("s1", "value", "m1", "value"),
                AssetEdge("m1", "doubled", "c1", "value"),
            ],
        )
        src = AssetModel(
            asset_id="explore",
            user_id="alice",
            title="Explore",
            items=[
                AssetItem("s2", "G/num", config={"amount": 1}, uid=s2.uid),
                AssetItem("m2", "G/doubler"),
                AssetItem("c2", "G/doubler"),
            ],
            edges=[
                AssetEdge("s2", "value", "m2", "value"),
                AssetEdge("m2", "doubled", "c2", "value"),
            ],
        )

        res = copy_nodes(src, ["c2"], dst, deduplicate=True, reuse={"s2": "s2"})
        assert res.id_map == {"s2": "s2", "m2": "m2", "c2": "c2"}
        assert [i.instance_id for i in res.items] == ["m2", "c2"]
        assert [(e.source, e.target) for e in res.edges] == [("s2", "m2"), ("m2", "c2")]

        # Same bug when an intermediate node on target is excluded (e.g. a placeholder).
        dst_excl = AssetModel(
            asset_id="dash-excl",
            user_id="alice",
            title="Dash",
            items=[
                AssetItem("s1", "G/num", config={"amount": 1}),
                AssetItem("m1", "G/doubler"),
                AssetItem("c1", "G/doubler"),
            ],
            edges=[
                AssetEdge("s1", "value", "m1", "value"),
                AssetEdge("m1", "doubled", "c1", "value"),
            ],
        )
        src_excl = AssetModel(
            asset_id="src-excl",
            user_id="alice",
            title="Src",
            items=[
                AssetItem("s1", "G/num", config={"amount": 1}),
                AssetItem("m2", "G/doubler"),
                AssetItem("c2", "G/doubler"),
            ],
            edges=[
                AssetEdge("s1", "value", "m2", "value"),
                AssetEdge("m2", "doubled", "c2", "value"),
            ],
        )
        res_excl = copy_nodes(
            src_excl, ["c2"], dst_excl, deduplicate=True, exclude_target_ids={"m1"}
        )
        assert res_excl.id_map == {"s1": "s1", "m2": "m2", "c2": "c2"}
        assert [i.instance_id for i in res_excl.items] == ["m2", "c2"]
        assert [(e.source, e.target) for e in res_excl.edges] == [("s1", "m2"), ("m2", "c2")]

        # When m2 itself deduplicates onto s2 -> m2 (while s1 -> m1 -> c1 also exists),
        # c2 must NOT deduplicate onto c1 on the wrong branch.
        dst_branch = AssetModel(
            asset_id="dash-branch",
            user_id="alice",
            title="Dash",
            items=[
                AssetItem("s1", "G/num", config={"amount": 1}),
                AssetItem("s2", "G/num", config={"amount": 1}),
                AssetItem("m1", "G/doubler"),
                AssetItem("m2", "G/doubler"),
                AssetItem("c1", "G/doubler"),
            ],
            edges=[
                AssetEdge("s1", "value", "m1", "value"),
                AssetEdge("m1", "doubled", "c1", "value"),
                AssetEdge("s2", "value", "m2", "value"),
            ],
        )
        res_branch = copy_nodes(src, ["c2"], dst_branch, deduplicate=True, reuse={"s2": "s2"})
        assert res_branch.id_map == {"s2": "s2", "m2": "m2", "c2": "c2"}
        assert [i.instance_id for i in res_branch.items] == ["c2"]
        assert [(e.source, e.target) for e in res_branch.edges] == [("m2", "c2")]

    def test_copy_nodes_skips_hashing_when_deduplicate_false(self, monkeypatch):
        from panel_flowdash import graph_ops

        src = AssetModel(
            asset_id="src",
            user_id="alice",
            title="Src",
            items=[AssetItem("n1", "G/num"), AssetItem("n2", "G/doubler")],
            edges=[AssetEdge("n1", "value", "n2", "value")],
        )
        dst = AssetModel(asset_id="dst", user_id="alice", title="Dst")

        def fail(*args, **kwargs):
            raise AssertionError("copy_nodes must not hash when deduplicate=False")

        monkeypatch.setattr(graph_ops, "_compute_node_hash", fail)
        res = copy_nodes(src, ["n2"], dst, deduplicate=False)
        assert [i.instance_id for i in res.items] == ["n1", "n2"]
        res_single = copy_nodes(src, ["n2"], dst, deduplicate=False, include_upstream=False)
        assert [i.instance_id for i in res_single.items] == ["n2_2"]


# --------------------------------------------------------------------------
# Copy provenance across every copy path
# --------------------------------------------------------------------------


class TestCopyPathsProvenance:
    def test_standalone_report_sets_fresh_uids_and_copied_from(self):
        src = AssetModel(
            asset_id="sales-dash",
            user_id="alice",
            title="Sales",
            items=[
                AssetItem("num", "G/num", config={"amount": 5}),
                AssetItem("dbl", "G/doubler"),
                AssetItem("extra", "G/num", config={"amount": 9}),
            ],
            edges=[AssetEdge("num", "value", "dbl", "value")],
        )
        rep = standalone_report(
            src,
            [{"node": "dbl"}],
            asset_id="sales-rep",
            user_id="alice",
            title="Sales report",
        )
        assert rep.kind == REPORT_KIND
        assert [i.instance_id for i in rep.items] == ["num", "dbl", "extra"]
        src_by_id = {i.instance_id: i for i in src.items}
        for item in rep.items:
            orig = src_by_id[item.instance_id]
            assert item.uid != orig.uid
            assert item.copied_from == {"asset": "sales-dash", "uid": orig.uid}

    def test_duplicate_dashboard_sets_fresh_uids_and_copied_from(self):
        store = MemoryAssetStore()
        src = store.create_asset("alice", "Original")
        src.items = [
            AssetItem("n1", "G/num", config={"amount": 4}),
            AssetItem("n2", "G/doubler"),
        ]
        src.edges = [AssetEdge("n1", "value", "n2", "value")]
        store.save_asset(src)

        dup = copy_dashboard(store, store.load_asset("alice", src.asset_id), "alice", "Copy")
        assert len(dup.items) == 2
        for copied_item, orig_item in zip(dup.items, src.items, strict=True):
            assert copied_item.uid != orig_item.uid
            assert copied_item.copied_from == {"asset": src.asset_id, "uid": orig_item.uid}

    def test_project_archive_keep_both_sets_provenance_while_add_and_overwrite_preserve_uids(
        self, tmp_path
    ):
        src_project = Project(str(tmp_path / "src" / PROJECT_FILE))
        src_store = MemoryAssetStore()
        asset = src_store.create_asset("alice", "Overview")
        orig_uid = new_node_uid()
        asset.items = [AssetItem("n1", "G/num", config={"amount": 1}, uid=orig_uid)]
        src_store.save_asset(asset)

        archive_bytes = export_project(src_project, src_store)

        # "add" into empty project preserves uid and sets no copied_from.
        add_project = Project(str(tmp_path / "add" / PROJECT_FILE))
        add_store = MemoryAssetStore()
        add_plan = plan_import(archive_bytes, add_project, add_store, include_sections=False)
        assert apply_import(add_plan, add_project, add_store).ok
        added = add_store.get_asset(asset.asset_id)
        assert added is not None
        assert added.items[0].uid == orig_uid
        assert added.items[0].copied_from is None

        # "keep_both" against a differing existing asset creates a copy with fresh uid + provenance.
        kb_project = Project(str(tmp_path / "kb" / PROJECT_FILE))
        kb_store = MemoryAssetStore()
        existing = AssetModel(
            asset_id=asset.asset_id,
            user_id="bob",
            title="Overview",
            items=[AssetItem("n1", "G/num", config={"amount": 99})],
        )
        kb_store.save_asset(existing)
        kb_plan = plan_import(
            archive_bytes, kb_project, kb_store, policy="keep_both", include_sections=False
        )
        kb_result = apply_import(kb_plan, kb_project, kb_store)
        assert kb_result.ok
        new_id = kb_result.new_ids[asset.asset_id]
        kept_copy = kb_store.get_asset(new_id)
        assert kept_copy is not None
        assert kept_copy.items[0].uid != orig_uid
        assert kept_copy.items[0].copied_from == {"asset": asset.asset_id, "uid": orig_uid}

    def test_template_instantiation_creates_fresh_uids_without_copied_from(self):
        store = MemoryAssetStore()
        tpl = Template(
            id="simple",
            name="Simple",
            description="A simple test template.",
            slots={},
            document={
                "flowdash": 1,
                "title": "From Template",
                "nodes": {
                    "n1": {"component": "G/num", "position": [0, 0]},
                },
            },
        )
        from panel_flowdash.component_library import normalize_components

        app = FlowDashApp(
            normalize_components(_COMPONENTS),
            include_builtin_components=False,
            store=store,
        )
        try:
            a = app._new_template_dashboard(tpl, {}, "One")
            b = app._new_template_dashboard(tpl, {}, "Two")
            assert a.items[0].uid != b.items[0].uid
            assert uuid.UUID(a.items[0].uid).version == 4
            assert a.items[0].copied_from is None
            assert b.items[0].copied_from is None
        finally:
            app._editor.dispose()

    def test_inspector_duplicate_component_sets_fresh_uid_and_copied_from(self):
        store = MemoryAssetStore()
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            dash = editor.new_dashboard("Inspect Dup")
            orig_id = editor.add_component("G/num", config={"amount": 4}, instance_id="src")
            orig_uid = editor.to_model().items[0].uid

            editor._inspector._duplicate_component(orig_id)
            model = editor.to_model()
            assert len(model.items) == 2
            dup_item = next(i for i in model.items if i.instance_id != orig_id)
            assert dup_item.uid != orig_uid
            assert dup_item.copied_from == {"asset": dash.asset_id, "uid": orig_uid}
        finally:
            editor.dispose()

    async def test_explore_add_to_dashboard_and_chat_to_dashboard_set_provenance(self):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps

        store = MemoryAssetStore()
        target_dash = store.create_asset("alice", "Target")
        target_dash.items = [AssetItem("base", "G/num", config={"amount": 2})]
        store.save_asset(target_dash)

        chat = store.create_asset("alice", "My Chat", kind=CHAT_KIND)
        chat_num_uid = new_node_uid()
        chat_dbl_uid = new_node_uid()
        chat.items = [
            AssetItem("base", "G/num", config={"amount": 2}, uid=chat_num_uid),
            AssetItem("dbl", "G/doubler", uid=chat_dbl_uid),
        ]
        chat.edges = [AssetEdge("base", "value", "dbl", "value")]
        store.save_asset(chat)

        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(chat.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            ops.exploration(chat.asset_id)
            # Copy answer from chat onto target_dash: "base" is deduplicated, "dbl" is copied.
            answer = ops._chat_answer(chat, "run-1", "dbl")
            saved, _ = await ops._copy_onto(chat, [answer], target_dash.asset_id, "Target")
            by_id = {i.instance_id: i for i in saved.items}
            assert set(by_id) == {"base", "dbl"}
            # Deduplicated base keeps target's original uid and no copied_from.
            assert by_id["base"].uid == target_dash.items[0].uid
            assert by_id["base"].copied_from is None
            # Newly added dbl has a fresh uid and copied_from pointing at chat's dbl node.
            assert by_id["dbl"].uid != chat_dbl_uid
            assert by_id["dbl"].copied_from == {"asset": chat.asset_id, "uid": chat_dbl_uid}
            ops.dispose()
        finally:
            editor.dispose()

    async def test_docked_explore_omits_dangling_provenance_for_scratch_nodes(self, monkeypatch):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps
        from panel_flowdash.turns import agent_edits

        store = MemoryAssetStore()
        dash = store.create_asset("alice", "Live Dash")
        base_uid = new_node_uid()
        dash.items = [AssetItem("base", "G/num", config={"amount": 3}, uid=base_uid)]
        store.save_asset(dash)

        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(dash.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            exploration = ops.exploration(dash.asset_id)
            monkeypatch.setattr("panel_agents.current_run_id", lambda: "run-1")
            with agent_edits("run-1", "Double base"):
                ops.add_node("G/doubler", name="twice")
                ops.connect("base.value", "twice.value")
            exploration.editor.end_agent_turns("run-1")
            explore_twice_uid = next(
                i.uid for i in exploration.editor.to_model().items if i.instance_id == "twice"
            )
            ops.record_answers(exploration, "run-1", "Double base")

            # Copying an earlier turn in docked Explore must not stamp a dangling self-reference.
            monkeypatch.setattr("panel_agents.current_run_id", lambda: "run-2")
            with agent_edits("run-2", "Edit earlier"):
                copied_name = ops._copy_earlier("twice")
            copied_earlier = next(
                i for i in exploration.editor.to_model().items if i.instance_id == copied_name
            )
            assert copied_earlier.uid != explore_twice_uid
            assert copied_earlier.copied_from is None
            exploration.editor.end_agent_turns("run-2")

            await ops.add_to_dashboard("run-1", "twice")
            after = editor.to_model()
            by_id = {i.instance_id: i for i in after.items}
            assert by_id["base"].uid == base_uid
            assert by_id["base"].copied_from is None
            assert by_id["twice"].uid != explore_twice_uid
            assert by_id["twice"].copied_from is None

            # Copying onto another dashboard records provenance for live mirrors from dash,
            # while ephemeral scratch nodes still keep copied_from=None.
            other_editor = FlowDash(
                components=_COMPONENTS,
                include_builtin_components=False,
                store=store,
                user="alice",
                notifications=False,
            )
            try:
                other_editor.new_dashboard("Other Dash")
                plan = ops._plan(exploration, "twice", target=DashboardOps(other_editor))
                assert plan.copied["base"].copied_from == {
                    "asset": dash.asset_id,
                    "uid": base_uid,
                }
                assert plan.copied["twice"].copied_from is None
            finally:
                other_editor.dispose()

            ops.dispose()
        finally:
            editor.dispose()

    def test_chat_copy_earlier_records_provenance_to_chat(self, monkeypatch):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps
        from panel_flowdash.turns import AssetTurn, agent_edits

        store = MemoryAssetStore()
        chat = store.create_asset("alice", "Chat", kind=CHAT_KIND)
        earlier_uid = new_node_uid()
        chat.turns = [
            AssetTurn(
                id="t1",
                actor="agent",
                at="2026-01-01T00:00:00Z",
                summary="Added n1",
                run="run-1",
            )
        ]
        chat.items = [AssetItem("n1", "G/num", config={"amount": 2}, origin="t1", uid=earlier_uid)]
        store.save_asset(chat)

        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(chat.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            exploration = ops.exploration(chat.asset_id)
            monkeypatch.setattr("panel_agents.current_run_id", lambda: "run-2")
            with agent_edits("run-2", "Copy earlier"):
                copied_name = ops._copy_earlier("n1")
            copied_item = next(
                i for i in exploration.editor.to_model().items if i.instance_id == copied_name
            )
            assert copied_item.uid != earlier_uid
            assert copied_item.copied_from == {"asset": chat.asset_id, "uid": earlier_uid}
            ops.dispose()
        finally:
            editor.dispose()

    def test_chat_copy_earlier_reuses_the_earlier_source_and_renames_by_the_component(
        self, monkeypatch
    ):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps
        from panel_flowdash.turns import AssetTurn, agent_edits

        store = MemoryAssetStore()
        chat = store.create_asset("alice", "Chat", kind=CHAT_KIND)
        chat.turns = [
            AssetTurn(id="t1", actor="agent", at="2026-01-01T00:00:00Z", summary="", run="run-1")
        ]
        chat.items = [
            AssetItem("data", "G/num", config={"amount": 2}, origin="t1"),
            AssetItem("dist", "G/named", config={"table": "dist"}, origin="t1"),
            AssetItem("peak", "G/named", config={"table": "peak"}, origin="t1"),
        ]
        chat.edges = [
            AssetEdge("data", "value", "dist", "value"),
            AssetEdge("dist", "out", "peak", "value"),
        ]
        store.save_asset(chat)

        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(chat.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            exploration = ops.exploration(chat.asset_id)
            monkeypatch.setattr("panel_agents.current_run_id", lambda: "run-2")
            with agent_edits("run-2", "Copy earlier"):
                assert ops._copy_earlier("peak") == "peak_2"
            model = exploration.editor.to_model()
            configs = {i.instance_id: i.config for i in model.items}
            assert set(configs) == {"data", "dist", "peak", "dist_2", "peak_2"}
            assert configs["dist_2"] == {"table": "dist_2"}
            assert configs["peak_2"] == {"table": "peak_2"}
            assert configs["dist"] == {"table": "dist"} and configs["peak"] == {"table": "peak"}
            edges = {(e.source, e.target) for e in model.all_edges()}
            assert {("data", "dist_2"), ("dist_2", "peak_2")} <= edges
            # The source itself is copied when it is the node changed, and the copies this
            # request made before read its copy, until the edit is taken back.
            ops.begin_call()
            with agent_edits("run-2", "Copy earlier"):
                assert ops._copy_earlier("data") == "data_2"
            edges = {(e.source, e.target) for e in exploration.editor.to_model().all_edges()}
            assert ("data_2", "dist_2") in edges and ("data", "dist_2") not in edges
            assert ("data", "dist") in edges
            ops.abort_call()
            model = exploration.editor.to_model()
            edges = {(e.source, e.target) for e in model.all_edges()}
            assert ("data", "dist_2") in edges and "data_2" not in {
                i.instance_id for i in model.items
            }
            ops.dispose()
        finally:
            editor.dispose()

    def _earlier_chat(self, store, items, edges):
        from panel_flowdash.turns import AssetTurn

        chat = store.create_asset("alice", "Chat", kind=CHAT_KIND)
        chat.turns = [
            AssetTurn(id="t1", actor="agent", at="2026-01-01T00:00:00Z", summary="", run="run-1")
        ]
        chat.items = [dataclasses.replace(item, origin="t1") for item in items]
        chat.edges = edges
        store.save_asset(chat)
        return chat

    @pytest.mark.parametrize("abort", [False, True], ids=["kept", "taken-back"])
    def test_this_requests_reader_of_an_earlier_node_reads_its_copy_by_name(
        self, monkeypatch, abort
    ):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps
        from panel_flowdash.turns import agent_edits

        store = MemoryAssetStore()
        chat = self._earlier_chat(
            store,
            [
                AssetItem("data", "G/num", config={"amount": 2}),
                AssetItem("dist", "G/named", config={"table": "dist"}),
            ],
            [AssetEdge("data", "value", "dist", "value")],
        )
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(chat.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            exploration = ops.exploration(chat.asset_id)
            monkeypatch.setattr("panel_agents.current_run_id", lambda: "run-2")
            with agent_edits("run-2", "Peak"):
                ops.add_node("G/named", {"table": "peak", "sql": "FROM dist"}, name="peak")
                ops.connect("dist.out", "peak.value")
                ops.begin_call()
                assert ops._copy_earlier("dist") == "dist_2"
            model = exploration.editor.to_model()
            configs = {i.instance_id: i.config for i in model.items}
            edges = {(e.source, e.target) for e in model.all_edges()}
            assert configs["peak"]["sql"] == "FROM dist_2"
            assert ("dist_2", "peak") in edges and ("dist", "peak") not in edges
            if abort:
                ops.abort_call()
                model = exploration.editor.to_model()
                configs = {i.instance_id: i.config for i in model.items}
                edges = {(e.source, e.target) for e in model.all_edges()}
                assert configs["peak"]["sql"] == "FROM dist" and "dist_2" not in configs
                assert ("dist", "peak") in edges
            ops.dispose()
        finally:
            editor.dispose()

    @pytest.mark.parametrize("abort", [False, True], ids=["kept", "taken-back"])
    def test_readers_of_readers_follow_the_renamed_copy(self, monkeypatch, abort):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps
        from panel_flowdash.turns import agent_edits

        store = MemoryAssetStore()
        chat = self._earlier_chat(
            store,
            [
                AssetItem("data", "G/num", config={"amount": 2}),
                AssetItem("dist", "G/named", config={"table": "dist"}),
            ],
            [AssetEdge("data", "value", "dist", "value")],
        )
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(chat.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            exploration = ops.exploration(chat.asset_id)
            monkeypatch.setattr("panel_agents.current_run_id", lambda: "run-2")
            with agent_edits("run-2", "Chain"):
                ops.add_node("G/named", {"table": "mid", "sql": "FROM dist"}, name="mid")
                ops.connect("dist.out", "mid.value")
                ops.add_node("G/named", {"table": "end", "sql": "FROM mid JOIN dist"}, name="end")
                ops.connect("mid.out", "end.value")
                ops.begin_call()
                assert ops._copy_earlier("dist") == "dist_2"
            model = exploration.editor.to_model()
            configs = {i.instance_id: i.config for i in model.items}
            edges = {(e.source, e.target) for e in model.all_edges()}
            assert configs["mid"]["sql"] == "FROM dist_2"
            assert configs["end"]["sql"] == "FROM mid JOIN dist_2"
            assert ("dist_2", "mid") in edges and ("mid", "end") in edges
            if abort:
                ops.abort_call()
                configs = {i.instance_id: i.config for i in exploration.editor.to_model().items}
                assert configs["mid"]["sql"] == "FROM dist"
                assert configs["end"]["sql"] == "FROM mid JOIN dist"
            ops.dispose()
        finally:
            editor.dispose()

    def test_a_reader_whose_rename_fails_leaves_the_copy_unmade_and_is_retryable(
        self, monkeypatch
    ):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps, OperationError
        from panel_flowdash.turns import agent_edits

        store = MemoryAssetStore()
        chat = self._earlier_chat(
            store,
            [
                AssetItem("data", "G/num", config={"amount": 2}),
                AssetItem("dist", "G/named", config={"table": "dist"}),
            ],
            [AssetEdge("data", "value", "dist", "value")],
        )
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(chat.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            exploration = ops.exploration(chat.asset_id)
            monkeypatch.setattr("panel_agents.current_run_id", lambda: "run-2")
            with agent_edits("run-2", "Peak"):
                ops.add_node("G/named", {"table": "peak", "sql": "FROM dist boom"}, name="peak")
                ops.connect("dist.out", "peak.value")
                ops.begin_call()
                with pytest.raises(OperationError, match="could not be copied"):
                    ops._copy_earlier("dist")
            model = exploration.editor.to_model()
            assert {i.instance_id for i in model.items} == {"data", "dist", "peak"}
            assert {(e.source, e.target) for e in model.all_edges()} >= {("dist", "peak")}
            ops.dispose()
        finally:
            editor.dispose()

    async def test_adding_an_answer_under_a_taken_name_saves_the_renamed_config(self):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps

        store = MemoryAssetStore()
        target = store.create_asset("alice", "Target")
        target.items = [AssetItem("dist", "G/named", config={"table": "dist", "sql": "x"})]
        store.save_asset(target)
        chat = self._earlier_chat(
            store,
            [
                AssetItem("data", "G/num", config={"amount": 2}),
                AssetItem("dist", "G/named", config={"table": "dist"}),
                AssetItem("peak", "G/named", config={"table": "peak", "sql": "FROM dist"}),
            ],
            [
                AssetEdge("data", "value", "dist", "value"),
                AssetEdge("dist", "out", "peak", "value"),
            ],
        )
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(chat.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            ops.exploration(chat.asset_id)
            answer = ops._chat_answer(chat, "run-1", "peak")
            saved, _ = await ops._copy_onto(chat, [answer], target.asset_id, "Target")
            stored = store.get_asset(saved.asset_id)
            configs = {i.instance_id: i.config for i in stored.items}
            assert configs["dist"] == {"table": "dist", "sql": "x"}
            assert configs["dist_2"]["table"] == "dist_2"
            assert configs["peak"]["sql"] == "FROM dist_2"
            edges = {(e.source, e.target) for e in stored.all_edges()}
            assert ("dist_2", "peak") in edges
            ops.dispose()
        finally:
            editor.dispose()

    async def test_adding_an_answer_checks_the_config_it_writes_under_the_renamed_names(self):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent import OperationError
        from panel_flowdash.agent.exploration import ExplorationOps
        from panel_flowdash.agent.ops import DashboardOps

        store = MemoryAssetStore()
        target = store.create_asset("alice", "Target")
        target.items = [AssetItem("dist", "G/named", config={"table": "dist", "sql": "x"})]
        store.save_asset(target)
        chat = self._earlier_chat(
            store,
            [
                AssetItem("data", "G/num", config={"amount": 2}),
                AssetItem("dist", "G/named", config={"table": "dist"}),
                AssetItem("peak", "G/checked", config={"table": "peak", "sql": "FROM dist"}),
            ],
            [
                AssetEdge("data", "value", "dist", "value"),
                AssetEdge("dist", "out", "peak", "value"),
            ],
        )
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor.load(chat.asset_id)
            ops = ExplorationOps(DashboardOps(editor))
            ops.exploration(chat.asset_id)
            answer = ops._chat_answer(chat, "run-1", "peak")
            with pytest.raises(OperationError, match="dist_2 is not allowed"):
                await ops._copy_onto(chat, [answer], target.asset_id, "Target")
            stored = store.get_asset(target.asset_id)
            assert [(i.instance_id, i.config) for i in stored.items] == [
                ("dist", {"table": "dist", "sql": "x"})
            ]
            ops.dispose()
        finally:
            editor.dispose()

    def test_save_as_sets_fresh_uids_and_copied_from(self):
        store = MemoryAssetStore()
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            orig = editor.new_dashboard("Original")
            editor.add_component("G/num", instance_id="src")
            editor.save()
            orig_uid = editor.to_model().items[0].uid

            saved_copy = editor.save_as("Saved Copy")
            assert saved_copy.asset_id != orig.asset_id
            assert saved_copy.items[0].uid != orig_uid
            assert saved_copy.items[0].copied_from == {"asset": orig.asset_id, "uid": orig_uid}
            # Switching to the new dashboard updates the editor's live item identity too.
            assert editor.to_model().items[0].uid == saved_copy.items[0].uid
            assert editor.to_model().items[0].copied_from == saved_copy.items[0].copied_from
        finally:
            editor.dispose()

    def test_save_as_failure_leaves_live_identities_unchanged(self, monkeypatch):
        store = MemoryAssetStore()
        editor = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            orig = editor.new_dashboard("Original")
            editor.add_component("G/num", instance_id="src")
            editor.save()
            orig_uid = editor.to_model().items[0].uid

            def fail_save(model):
                raise OSError("disk full")

            monkeypatch.setattr(store, "save_asset", fail_save)
            with pytest.raises(OSError, match="disk full"):
                editor.save_as("Failed Copy")

            assert editor.dashboard is not None
            assert editor.dashboard.asset_id == orig.asset_id
            assert editor.to_model().items[0].uid == orig_uid
            assert editor.to_model().items[0].copied_from is None
        finally:
            editor.dispose()

    def test_importing_external_dashboard_file_allocates_fresh_uids(self):
        store = MemoryAssetStore()
        editor_a = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        editor_b = FlowDash(
            components=_COMPONENTS,
            include_builtin_components=False,
            store=store,
            user="alice",
            notifications=False,
        )
        try:
            editor_a.new_dashboard("A")
            editor_a.add_component(
                "G/num",
                instance_id="n1",
                copied_from={"asset": "origin", "uid": new_node_uid()},
            )
            uid_a = editor_a.to_model().items[0].uid
            exported_json = json.dumps(editor_a.export_dashboard())
            exported_yaml = dashboard_to_yaml(editor_a)

            # Re-importing A's own export onto A preserves uid_a.
            editor_a.import_dashboard(exported_json)
            assert editor_a.to_model().items[0].uid == uid_a

            # Importing A's JSON or YAML export onto another dashboard B allocates fresh uids.
            editor_b.new_dashboard("B")
            editor_b.import_dashboard(exported_json)
            item_from_json = editor_b.to_model().items[0]
            assert item_from_json.uid != uid_a
            assert uuid.UUID(item_from_json.uid).version == 4
            assert item_from_json.copied_from is None

            editor_b.import_dashboard(exported_yaml)
            item_from_yaml = editor_b.to_model().items[0]
            assert item_from_yaml.uid != uid_a
            assert item_from_yaml.uid != item_from_json.uid
            assert item_from_yaml.copied_from is None

            # Dropping A's file onto B's canvas also allocates a fresh uid.
            editor_b._on_files_dropped([{"name": "a.json", "content": exported_json}])
            assert editor_b._pending_import is not None
            assert editor_b._pending_import.items[0].uid != uid_a
            assert editor_b._pending_import.items[0].copied_from is None
        finally:
            editor_a.dispose()
            editor_b.dispose()
