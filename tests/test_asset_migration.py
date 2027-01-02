"""Stores written before dashboards became assets open, migrate in place and lose nothing.

The fixtures in ``data/asset_migration`` are genuine: ``v3*`` were written by
panel-flowdash 0.1.0rc2 (stored model version 3), ``v4*`` by the development
model version 4 just before the rename, with history, a chat, a report,
parameters, groups, filters and permissions. ``rc2.db`` is a project database
rc2 wrote through its own UI.
"""

import json
import shutil
import sqlite3
import warnings
from contextlib import closing
from pathlib import Path

import pytest

from panel_flowdash._deprecated import reset_warnings
from panel_flowdash.ai import UsageLedger
from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    DEFAULT_DB_NAME,
    LEGACY_DB_NAME,
    MODEL_VERSION,
    AssetModel,
    AssetStore,
    AssetStoreError,
)
from panel_flowdash.auth import Permission
from panel_flowdash.command.serve import _resolve_store
from panel_flowdash.json_store import JSONFolderAssetStore

DATA = Path(__file__).parent / "data" / "asset_migration"
WIND = json.loads((Path(__file__).parent / "data" / "wind-overview-model-3.json").read_text())


@pytest.fixture
def old_copy(tmp_path):
    def old_copy(name):
        source, target = DATA / name, tmp_path / name
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy(source, target)
        return target

    return old_copy


def _tables(path):
    with closing(sqlite3.connect(path)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        columns = {t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")} for t in tables}
    return columns


def _check_v3_fleet(model):
    assert model.title == "Fleet Overview" and model.user_id == "alice"
    assert model.version == MODEL_VERSION and model.kind == DASHBOARD_KIND
    assert [i.instance_id for i in model.items] == [i["instance_id"] for i in WIND["items"]]
    assert [(e.source, e.target) for e in model.edges] == [
        (e["source"], e["target"]) for e in WIND["edges"]
    ]
    assert model.tile_layout == WIND["tile_layout"]
    assert model.permission == Permission(allow_users=frozenset({"bob"}))


def _check_v4(store):
    fleet = store.load_asset("alice", "fleet")
    assert [i.origin for i in fleet.items] == ["t1"] * len(WIND["items"])
    assert [t.question for t in fleet.turns] == ["Show the fleet"]
    assert fleet.settings == {"refresh_period": 5}
    assert fleet.parameters["p"].node == "filter"
    assert [(g.id, g.nodes) for g in fleet.groups] == [("g", ["turbines", "years"])]
    assert fleet.filters == [{"column": "state", "value": ["TX"], "exclude": ["filter"]}]
    assert fleet.report["blocks"] == [{"text": "Hello"}, {"node": "filter"}]
    assert fleet.permission == Permission(allow_users=frozenset({"bob"}))
    assert [r["op"] for r in store.load_history("fleet")] == ["open", "add_node"]
    chat = store.load_asset("alice", "chat1")
    assert chat.kind == CHAT_KIND and [t.id for t in chat.turns] == ["t1"]
    assert chat.settings == {"made_dashboards": ["fleet"]}
    assert [m.asset_id for m in store.list_assets("alice", CHAT_KIND)] == ["chat1"]
    assert [m.asset_id for m in store.list_assets("alice")] == ["fleet"]


class TestSqlite:
    def test_a_v3_database_is_renamed_in_place(self, old_copy):
        path = old_copy("v3.db")
        store = AssetStore(path)
        tables = _tables(path)
        assert "dashboards" not in tables and "dashboard_history" not in tables
        assert {"asset_id", "permission_json", "kind", "turns_json"} <= tables["assets"]
        assert "dashboard_id" not in tables["assets"]
        assert "asset_id" in tables["asset_history"]
        _check_v3_fleet(store.load_asset("alice", "fleet"))
        private = store.load_asset("bob", "private")
        assert private.permission == Permission(allow_groups=frozenset({"ops"}))

    def test_a_v4_database_keeps_history_chats_and_reports(self, old_copy):
        path = old_copy("v4.db")
        _check_v4(AssetStore(path))
        assert "dashboards" not in _tables(path)

    @pytest.mark.parametrize("name", ["v3.db", "v4.db"])
    def test_a_migrated_database_reopens_and_saves(self, old_copy, name):
        path = old_copy(name)
        store = AssetStore(path)
        model = store.load_asset("alice", "fleet")
        revision = model.revision
        model.title = "Renamed"
        store.save_asset(model)
        store.append_history("fleet", {"op": "rename"})
        store.close()
        again = AssetStore(path)
        reloaded = again.load_asset("alice", "fleet")
        assert reloaded.title == "Renamed" and reloaded.revision == revision + 1
        assert again.load_history("fleet")[-1] == {"op": "rename"}
        with closing(sqlite3.connect(path)) as conn:
            indexes = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
            }
        assert {"idx_assets_user", "idx_asset_history"} <= indexes
        assert not {"idx_dashboards_user", "idx_dashboard_history"} & indexes

    def test_two_stores_opening_one_old_database_both_work(self, old_copy):
        path = old_copy("v4.db")
        first, second = AssetStore(path), AssetStore(path)
        _check_v4(first)
        _check_v4(second)

    def test_a_failed_migration_leaves_the_database_as_it_was(self, old_copy):
        path = old_copy("v4.db")
        with closing(sqlite3.connect(path)) as conn, conn:
            # A table named like the target makes the history rename fail midway.
            conn.execute("CREATE VIEW asset_history AS SELECT 1")
        with pytest.raises(sqlite3.Error):
            AssetStore(path)
        tables = _tables(path)
        assert "dashboards" in tables and "assets" not in tables
        assert "dashboard_id" in tables["dashboards"]

    def test_a_database_with_both_old_and_new_tables_is_refused(self, old_copy):
        path = old_copy("v4.db")
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE assets (id TEXT)")
        with pytest.raises(AssetStoreError, match="'dashboards' and an 'assets' table"):
            AssetStore(path)
        tables = _tables(path)
        assert "dashboard_id" in tables["dashboards"]
        assert "dashboard_history" in tables

    def test_starting_rc2_again_after_an_upgrade_does_not_block_the_next_one(self, old_copy):
        path = old_copy("rc2.db")
        with closing(sqlite3.connect(path)) as conn:
            rc2_schema = [
                r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
            ]
            before = conn.execute("SELECT dashboard_id, title FROM dashboards").fetchall()
        AssetStore(path).close()
        # A rollback: rc2 opens the upgraded database and creates its schema again.
        with closing(sqlite3.connect(path)) as conn, conn:
            for sql in rc2_schema:
                conn.execute(sql)
        assert "dashboards" in _tables(path)
        store = AssetStore(path)
        assert "dashboards" not in _tables(path)
        assets = store.all_assets()
        assert sorted((m.asset_id, m.title) for m in assets) == sorted(before)

    def test_serve_keeps_a_projects_old_database(self, tmp_path):
        reset_warnings()
        shutil.copy(DATA / "v4.db", tmp_path / LEGACY_DB_NAME)
        with pytest.warns(FutureWarning, match=r"dashboards\.db.*0\.2\.0"):
            store, description = _resolve_store(None, tmp_path, None)
        assert LEGACY_DB_NAME in description
        _check_v4(store)
        assert not (tmp_path / "assets.db").exists()

    def test_serve_warns_about_an_old_database_once_per_process(self, tmp_path):
        reset_warnings()
        (tmp_path / LEGACY_DB_NAME).write_bytes(b"")
        with pytest.warns(FutureWarning, match=r"dashboards\.db"):
            _resolve_store(None, tmp_path, None)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            _resolve_store(None, tmp_path, None)

    def test_a_db_path_naming_dashboards_db_does_not_warn(self, tmp_path):
        reset_warnings()
        legacy = tmp_path / LEGACY_DB_NAME
        legacy.write_bytes(b"")
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            _, description = _resolve_store(None, tmp_path, str(legacy))
        assert str(legacy) in description

    def test_a_project_with_assets_db_does_not_warn(self, tmp_path):
        reset_warnings()
        (tmp_path / LEGACY_DB_NAME).write_bytes(b"")
        AssetStore(str(tmp_path / DEFAULT_DB_NAME)).close()
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            _, description = _resolve_store(None, tmp_path, None)
        assert DEFAULT_DB_NAME in description


class TestJSONFolder:
    def test_v3_files_load_without_being_rewritten(self, old_copy):
        folder = old_copy("v3_folder")
        before = {p.name: p.read_text() for p in folder.glob("*.json")}
        store = JSONFolderAssetStore(folder)
        _check_v3_fleet(store.load_asset("alice", "fleet"))
        assert {m.asset_id for m in store.all_assets()} == {"fleet", "private"}
        assert {p.name: p.read_text() for p in folder.glob("*.json")} == before

    def test_v4_files_keep_history_chats_and_reports(self, old_copy):
        _check_v4(JSONFolderAssetStore(old_copy("v4_folder")))

    def test_a_read_only_store_reads_old_files(self, old_copy):
        _check_v4(JSONFolderAssetStore(old_copy("v4_folder"), read_only=True))

    @pytest.mark.parametrize("name", ["v3_folder", "v4_folder"])
    def test_a_file_takes_the_new_keys_on_its_first_write(self, old_copy, name):
        folder = old_copy(name)
        store = JSONFolderAssetStore(folder)
        model = store.load_asset("alice", "fleet")
        model.title = "Renamed"
        store.save_asset(model)
        written = json.loads((folder / "fleet.json").read_text())
        assert written["asset_id"] == "fleet" and "dashboard_id" not in written
        again = JSONFolderAssetStore(folder)
        assert again.load_asset("alice", "fleet").title == "Renamed"
        if name == "v4_folder":
            _check_v4_after_rename(again)

    def test_renaming_and_sharing_an_old_file_writes_the_new_keys(self, old_copy):
        folder = old_copy("v3_folder")
        store = JSONFolderAssetStore(folder)
        assert store.rename_asset("bob", "private", "Mine")
        assert store.set_permission("private", Permission())
        written = json.loads((folder / "private.json").read_text())
        assert written["asset_id"] == "private" and written["title"] == "Mine"
        assert "dashboard_id" not in written


def _check_v4_after_rename(store):
    fleet = store.load_asset("alice", "fleet")
    assert fleet.report["blocks"] == [{"text": "Hello"}, {"node": "filter"}]
    assert [r["op"] for r in store.load_history("fleet")] == ["open", "add_node"]
    assert store.load_asset("alice", "chat1").kind == CHAT_KIND


class TestModel:
    @pytest.mark.parametrize("version", [3, 4])
    def test_an_old_dict_reads_its_dashboard_id(self, version):
        data = {**WIND, "version": version, "dashboard_id": "fleet", "user_id": "alice"}
        model = AssetModel.from_dict(data)
        assert model.asset_id == "fleet"
        assert model.version == MODEL_VERSION
        assert "dashboard_id" not in model.to_dict()

    def test_the_new_key_wins_over_the_old(self):
        data = {"asset_id": "new", "dashboard_id": "old", "user_id": "u", "title": "T"}
        assert AssetModel.from_dict(data).asset_id == "new"


def test_a_usage_file_from_before_the_rename_keeps_its_opens_and_log(tmp_path):
    path = tmp_path / "usage.json"
    path.write_text(
        json.dumps(
            {
                "dashboards": {"fleet": {"last_opened": "2026-11-20T10:00:00+00:00"}},
                "admin_log": [{"user": "admin", "action": "delete", "dashboards": [{"id": "x"}]}],
            }
        )
    )
    ledger = UsageLedger(path)
    assert ledger.dashboards() == {"fleet": {"last_opened": "2026-11-20T10:00:00+00:00"}}
    assert ledger.admin_log()[0]["assets"] == [{"id": "x"}]
    ledger.forget_dashboards(["fleet"])
    written = json.loads(path.read_text())
    assert written["assets"] == {} and "dashboards" not in written
