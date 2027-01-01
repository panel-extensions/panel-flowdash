"""Tests for dashboard persistence, especially tile_layout round-tripping.

Every test here runs against every store backend, so the in-memory, JSON folder
and SQLAlchemy stores are held to exactly the same contract as the SQLite one.
"""

import dataclasses
import json
import logging
import os
import sqlite3
import threading
import warnings
from contextlib import closing
from datetime import UTC, datetime

import pytest

from panel_flowdash import asset_store
from panel_flowdash.asset_store import (
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
    MemoryAssetStore,
)
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.groups import DashboardGroup
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.object_store import ObjectAssetStore
from panel_flowdash.routing_store import RoutingAssetStore
from tests._helpers.schemas import _PRE_SETTINGS_SCHEMA


def _identity(user, *, groups=()):
    return Identity(user=user, oauth_user=user, groups=frozenset(groups))


@pytest.fixture(params=["sqlite", "memory", "json", "sql", "routing"])
def store(request, tmp_path):
    if request.param == "routing":
        return RoutingAssetStore(
            {"local": MemoryAssetStore(), "shared": JSONFolderAssetStore(tmp_path)},
            [{"default": "shared"}],
        )
    if request.param == "sqlite":
        return AssetStore(tmp_path / "test.db")
    if request.param == "sql":
        from panel_flowdash.sql_store import SQLAssetStore

        return SQLAssetStore(request.getfixturevalue("sql_database"))
    if request.param == "json":
        return JSONFolderAssetStore(tmp_path / "dashboards")
    if request.param == "object":
        return ObjectAssetStore(f"memory://{tmp_path.name}", last_writer_wins=True)
    return MemoryAssetStore()


@pytest.fixture
def sample_dashboard():
    return AssetModel(
        asset_id="d1",
        user_id="user1",
        title="Test Dashboard",
        items=[
            AssetItem(instance_id="n1", component_id="Comp/selector", x=100, y=200),
            AssetItem(instance_id="n2", component_id="Comp/chart", x=400, y=200),
        ],
        edges=[
            AssetEdge(source="n1", source_port="company", target="n2", target_port="company"),
        ],
        tile_layout=[
            {"i": "n1", "x": 0, "y": 0, "w": 4, "h": 3},
            {"i": "n2", "x": 4, "y": 0, "w": 8, "h": 3},
        ],
    )


class TestDashboardStoreBasic:
    async def test_create_and_load(self, store):
        dashboard = store.create_asset("user1", "My Dashboard")
        loaded = store.load_asset("user1", dashboard.asset_id)
        assert loaded is not None
        assert loaded.title == "My Dashboard"
        assert loaded.user_id == "user1"

    async def test_list_dashboards(self, store):
        store.create_asset("user1", "First")
        store.create_asset("user1", "Second")
        store.create_asset("user2", "Other User")

        user1_dashboards = store.list_assets("user1")
        assert len(user1_dashboards) == 2
        assert all(d.user_id == "user1" for d in user1_dashboards)

    async def test_all_dashboards_lists_every_owner(self, store):
        mine = store.create_asset("user1", "Mine")
        theirs = store.create_asset("user2", "Theirs")

        listed = store.all_assets()

        assert {m.asset_id for m in listed} == {mine.asset_id, theirs.asset_id}
        assert {m.user_id for m in listed} == {"user1", "user2"}

    async def test_all_dashboards_uses_a_subclass_listing_hook(self):
        class OnlyFirstStore(MemoryAssetStore):
            def _all_assets(self):
                return super()._all_assets()[:1]

        store = OnlyFirstStore()
        store.create_asset("user1", "First")
        store.create_asset("user1", "Second")

        assert [m.title for m in store.all_assets()] == ["Second"]

    async def test_delete_dashboard(self, store):
        dashboard = store.create_asset("user1", "To Delete")
        assert store.delete_asset("user1", dashboard.asset_id)
        assert store.load_asset("user1", dashboard.asset_id) is None

    async def test_rename_dashboard(self, store):
        dashboard = store.create_asset("user1", "Original")
        store.rename_asset("user1", dashboard.asset_id, "Renamed")
        loaded = store.load_asset("user1", dashboard.asset_id)
        assert loaded.title == "Renamed"

    async def test_load_nonexistent_returns_none(self, store):
        assert store.load_asset("user1", "does_not_exist") is None

    async def test_an_owner_differing_only_in_case_or_accents_is_someone_else(self, store):
        dashboard = store.create_asset("jose", "Sales")
        for other in ("Jose", "JOSE", "José"):
            assert store.load_asset(other, dashboard.asset_id) is None
            assert store.list_assets(other) == []
            assert not store.title_exists(other, "Sales")
            assert not store.delete_asset(other, dashboard.asset_id)
        assert not store.title_exists("jose", "SALES")
        assert store.load_asset("jose", dashboard.asset_id).title == "Sales"


def _remove_outside_store(store, asset_id):
    """Drop an asset's record the way a hand edit, git or a cut-short delete would."""
    if isinstance(store, JSONFolderAssetStore):
        (store.path / f"{asset_id}.json").unlink()
    elif isinstance(store, ObjectAssetStore):
        store.fs.rm_file(f"{store.root}/{asset_id}.json")
    elif isinstance(store, AssetStore):
        with closing(sqlite3.connect(store._db_path)) as conn, conn:
            conn.execute("DELETE FROM assets WHERE asset_id = ?", (asset_id,))
        store._invalidate_cache(asset_id)
    else:
        import sqlalchemy as sa

        store.db.run(
            lambda conn: conn.execute(
                sa.delete(store._assets).where(store._assets.c.asset_id == asset_id)
            )
        )


@pytest.fixture
def leftover(store):
    old = store.create_asset("alice", "Sales")
    store.append_history(old.asset_id, {"revision": 1, "note": "old"})
    store.update_comments(old.asset_id, lambda _: {"comments": [{"id": "c1"}]})
    if isinstance(store, JSONFolderAssetStore):
        store._restore_metadata(
            dataclasses.replace(old, created_at=datetime(2020, 1, 1, tzinfo=UTC))
        )
        assert store._created_path(old.asset_id).exists()
    assert store.load_history(old.asset_id)
    assert store.load_comments(old.asset_id)
    _remove_outside_store(store, old.asset_id)
    return old.asset_id


def _assert_fresh(store, asset_id, user_id="bob"):
    assert store.load_asset(user_id, asset_id).user_id == user_id
    assert store.load_history(asset_id) == []
    assert store.load_comments(asset_id) == {}
    if isinstance(store, JSONFolderAssetStore):
        assert store.load_asset(user_id, asset_id).created_at is None
        assert not store._created_path(asset_id).exists()


@pytest.mark.parametrize("store", ["sqlite", "json", "sql", "object"], indirect=True)
async def test_a_saved_asset_does_not_inherit_a_removed_ones_history(store, leftover):
    store.save_asset(AssetModel(asset_id=leftover, user_id="bob", title="New"))
    _assert_fresh(store, leftover)


@pytest.mark.parametrize("store", ["json"], indirect=True)
async def test_a_created_asset_reusing_a_slug_starts_empty(store, leftover):
    # Only the JSON folder store derives ids from titles.
    created = store.create_asset("bob", "Sales")
    assert created.asset_id == leftover
    _assert_fresh(store, leftover)


@pytest.mark.parametrize("store", ["sql"], indirect=True)
async def test_an_imported_asset_does_not_inherit_a_removed_ones_history(store, leftover):
    assert store.import_asset(AssetModel(asset_id=leftover, user_id="bob", title="Imported"))
    _assert_fresh(store, leftover)


class TestTileLayoutPersistence:
    async def test_tile_layout_round_trip(self, store, sample_dashboard):
        store.save_asset(sample_dashboard)
        loaded = store.load_asset("user1", "d1")
        assert loaded.tile_layout == sample_dashboard.tile_layout

    async def test_empty_tile_layout_preserved(self, store):
        dashboard = store.create_asset("user1", "Empty Layout")
        loaded = store.load_asset("user1", dashboard.asset_id)
        assert loaded.tile_layout == []

    async def test_tile_layout_update(self, store, sample_dashboard):
        store.save_asset(sample_dashboard)

        sample_dashboard.tile_layout = [
            {"i": "n1", "x": 0, "y": 0, "w": 6, "h": 4},
            {"i": "n2", "x": 6, "y": 0, "w": 6, "h": 4},
        ]
        store.save_asset(sample_dashboard)

        loaded = store.load_asset("user1", "d1")
        assert loaded.tile_layout == sample_dashboard.tile_layout

    async def test_tile_layout_not_clobbered_on_resave_without_change(
        self, store, sample_dashboard
    ):
        """Saving again with the same layout does not lose it."""
        store.save_asset(sample_dashboard)
        original_layout = list(sample_dashboard.tile_layout)

        loaded = store.load_asset("user1", "d1")
        store.save_asset(loaded)

        reloaded = store.load_asset("user1", "d1")
        assert reloaded.tile_layout == original_layout


class TestEdgePersistence:
    async def test_edges_round_trip(self, store, sample_dashboard):
        store.save_asset(sample_dashboard)
        loaded = store.load_asset("user1", "d1")
        assert len(loaded.edges) == 1
        edge = loaded.edges[0]
        assert edge.source == "n1"
        assert edge.source_port == "company"
        assert edge.target == "n2"
        assert edge.target_port == "company"

    async def test_multiple_edges(self, store):
        dashboard = AssetModel(
            asset_id="d2",
            user_id="user1",
            title="Multi-edge",
            items=[
                AssetItem(instance_id="a", component_id="X/a"),
                AssetItem(instance_id="b", component_id="X/b"),
                AssetItem(instance_id="c", component_id="X/c"),
            ],
            edges=[
                AssetEdge(source="a", source_port="out1", target="b", target_port="in1"),
                AssetEdge(source="a", source_port="out2", target="c", target_port="in1"),
                AssetEdge(source="b", source_port="out1", target="c", target_port="in2"),
            ],
        )
        store.save_asset(dashboard)
        loaded = store.load_asset("user1", "d2")
        assert len(loaded.edges) == 3

    async def test_no_edges(self, store):
        dashboard = AssetModel(
            asset_id="d3",
            user_id="user1",
            title="No edges",
            items=[AssetItem(instance_id="x", component_id="X/x")],
            edges=[],
        )
        store.save_asset(dashboard)
        loaded = store.load_asset("user1", "d3")
        assert loaded.edges == []

    async def test_edge_transform_round_trips(self, store):
        transform = [{"op": "column", "column": "mw"}, {"op": "aggregate", "how": "sum"}]
        dashboard = AssetModel(
            asset_id="d4",
            user_id="user1",
            title="Transformed",
            edges=[
                AssetEdge(
                    source="a",
                    source_port="out",
                    target="b",
                    target_port="in",
                    transform=transform,
                ),
                AssetEdge(source="a", source_port="out", target="c", target_port="in"),
            ],
        )
        store.save_asset(dashboard)
        loaded = store.load_asset("user1", "d4")
        assert loaded.edges[0].transform == transform
        assert loaded.edges[1].transform == []

    async def test_untransformed_edge_is_stored_without_a_transform_key(self):
        edge = AssetEdge(source="a", source_port="out", target="b", target_port="in")
        assert "transform" not in edge.to_dict()


class TestTitleUniqueness:
    async def test_title_exists_returns_true_for_duplicate(self, store):
        store.create_asset("user1", "My Dashboard")
        assert store.title_exists("user1", "My Dashboard") is True

    async def test_title_exists_returns_false_for_unique(self, store):
        store.create_asset("user1", "My Dashboard")
        assert store.title_exists("user1", "Other Name") is False

    async def test_title_exists_scoped_to_user(self, store):
        store.create_asset("user1", "Shared Name")
        assert store.title_exists("user2", "Shared Name") is False

    async def test_title_exists_exclude_id(self, store):
        dashboard = store.create_asset("user1", "Original")
        assert store.title_exists("user1", "Original", exclude_id=dashboard.asset_id) is False

    async def test_title_exists_exclude_id_still_catches_other(self, store):
        d1 = store.create_asset("user1", "First")
        store.create_asset("user1", "Second")
        assert store.title_exists("user1", "Second", exclude_id=d1.asset_id) is True


class TestFindByIdOrTitle:
    async def test_resolves_by_id(self, store):
        dashboard = store.create_asset("user1", "By Id")
        found = store.find_by_id_or_title(dashboard.asset_id)
        assert found is not None
        assert found.asset_id == dashboard.asset_id

    async def test_resolves_by_title(self, store):
        dashboard = store.create_asset("user1", "By Title")
        found = store.find_by_id_or_title("By Title")
        assert found is not None
        assert found.asset_id == dashboard.asset_id

    async def test_missing_returns_none(self, store):
        assert store.find_by_id_or_title("nope") is None

    async def test_id_takes_precedence_over_title(self, store):
        target = store.create_asset("user1", "First")
        # Give another dashboard a title equal to the target's id.
        other = store.create_asset("user2", target.asset_id)
        found = store.find_by_id_or_title(target.asset_id)
        assert found.asset_id == target.asset_id
        assert found.asset_id != other.asset_id


class TestResponsiveLayoutPersistence:
    async def test_breakpoints_round_trip(self, store):
        dashboard = AssetModel(
            asset_id="d5",
            user_id="user1",
            title="Responsive",
            items=[AssetItem(instance_id="n1", component_id="Comp/a")],
            breakpoints=[768, 1200],
            responsive_layouts={
                "xs": [{"width": 100, "height": 120, "visible": True}],
                "sm": [{"width": 50, "height": 150, "visible": True}],
            },
        )
        store.save_asset(dashboard)
        loaded = store.load_asset("user1", "d5")
        assert loaded.breakpoints == [768, 1200]
        assert loaded.responsive_layouts == {
            "xs": [{"width": 100, "height": 120, "visible": True}],
            "sm": [{"width": 50, "height": 150, "visible": True}],
        }

    async def test_empty_responsive_layouts_preserved(self, store):
        dashboard = store.create_asset("user1", "No Responsive")
        loaded = store.load_asset("user1", dashboard.asset_id)
        assert loaded.breakpoints == []
        assert loaded.responsive_layouts == {}

    async def test_responsive_layouts_update(self, store):
        dashboard = AssetModel(
            asset_id="d6",
            user_id="user1",
            title="Update Responsive",
            items=[AssetItem(instance_id="n1", component_id="Comp/a")],
            breakpoints=[768],
            responsive_layouts={
                "xs": [{"width": 100, "height": 100, "visible": True}],
            },
        )
        store.save_asset(dashboard)

        dashboard.breakpoints = [768, 1200]
        dashboard.responsive_layouts["sm"] = [{"width": 50, "height": 150, "visible": True}]
        store.save_asset(dashboard)

        loaded = store.load_asset("user1", "d6")
        assert loaded.breakpoints == [768, 1200]
        assert "sm" in loaded.responsive_layouts

    async def test_responsive_layouts_not_clobbered_on_resave(self, store):
        dashboard = AssetModel(
            asset_id="d7",
            user_id="user1",
            title="No Clobber",
            items=[],
            breakpoints=[768],
            responsive_layouts={"xs": [{"width": 100, "height": 200, "visible": True}]},
        )
        store.save_asset(dashboard)
        loaded = store.load_asset("user1", "d7")
        store.save_asset(loaded)
        reloaded = store.load_asset("user1", "d7")
        assert reloaded.breakpoints == [768]
        assert reloaded.responsive_layouts == {
            "xs": [{"width": 100, "height": 200, "visible": True}]
        }

    async def test_reference_width_round_trip(self, store):
        dashboard = AssetModel(
            asset_id="d8", user_id="user1", title="Reference", reference_width=1400
        )
        store.save_asset(dashboard)
        loaded = store.load_asset("user1", "d8")
        assert loaded.reference_width == 1400

        loaded.reference_width = None
        store.save_asset(loaded)
        assert store.load_asset("user1", "d8").reference_width is None

    async def test_reference_width_defaults_to_none(self, store):
        dashboard = store.create_asset("user1", "No Reference")
        assert store.load_asset("user1", dashboard.asset_id).reference_width is None

    async def test_reference_width_in_dict_round_trip(self):
        dashboard = AssetModel(asset_id="d9", user_id="u", title="T", reference_width=900)
        assert AssetModel.from_dict(dashboard.to_dict()).reference_width == 900
        legacy = dashboard.to_dict()
        del legacy["reference_width"]
        assert AssetModel.from_dict(legacy).reference_width is None


class TestPermissionPersistence:
    async def test_permission_round_trip(self, store):
        dashboard = store.create_asset("alice", "Shared")
        dashboard.permission = Permission.from_spec(allow_groups=["finance"])
        store.save_asset(dashboard)
        loaded = store.load_asset("alice", dashboard.asset_id)
        assert loaded.permission.allow_groups == frozenset({"finance"})

    async def test_default_permission_empty(self, store):
        dashboard = store.create_asset("alice", "Private")
        loaded = store.load_asset("alice", dashboard.asset_id)
        assert loaded.permission.is_empty

    async def test_set_permission(self, store):
        dashboard = store.create_asset("alice", "D")
        assert store.set_permission(dashboard.asset_id, Permission.from_spec(allow_users=["bob"]))
        loaded = store._load_any(dashboard.asset_id)
        assert loaded.permission.allow_users == frozenset({"bob"})


class TestSettingsPersistence:
    async def test_settings_round_trip(self, store, sample_dashboard):
        sample_dashboard.settings = {
            "refresh_period": 30,
            "palette": ["a", "b"],
            "nested": {"x": 1},
        }
        store.save_asset(sample_dashboard)
        loaded = store.load_asset("user1", "d1")
        assert loaded.settings == sample_dashboard.settings

    async def test_new_dashboard_has_empty_settings(self, store):
        dashboard = store.create_asset("user1", "Fresh")
        assert dashboard.settings == {}
        assert store.load_asset("user1", dashboard.asset_id).settings == {}

    async def test_settings_update_and_clear(self, store, sample_dashboard):
        sample_dashboard.settings = {"refresh_period": 30}
        store.save_asset(sample_dashboard)
        sample_dashboard.settings = {"refresh_period": 5}
        store.save_asset(sample_dashboard)
        assert store.load_asset("user1", "d1").settings == {"refresh_period": 5}
        sample_dashboard.settings = {}
        store.save_asset(sample_dashboard)
        assert store.load_asset("user1", "d1").settings == {}

    async def test_settings_survive_other_updates(self, store, sample_dashboard):
        """Renaming or sharing rewrites the dashboard without dropping its settings."""
        sample_dashboard.settings = {"refresh_period": 30}
        store.save_asset(sample_dashboard)
        store.rename_asset("user1", "d1", "Renamed")
        store.set_permission("d1", Permission.from_spec(allow_users=["bob"]))
        assert store.load_asset("user1", "d1").settings == {"refresh_period": 30}

    async def test_loaded_settings_are_detached_from_the_store(self, store, sample_dashboard):
        sample_dashboard.settings = {"tags": ["a"]}
        store.save_asset(sample_dashboard)
        store.load_asset("user1", "d1").settings["tags"].append("b")
        assert store.load_asset("user1", "d1").settings == {"tags": ["a"]}

    async def test_legacy_dict_without_settings_loads_empty(self, sample_dashboard):
        legacy = sample_dashboard.to_dict()
        del legacy["settings"]
        assert AssetModel.from_dict(legacy).settings == {}

    @pytest.mark.parametrize("value", ["oops", [["a", 1]], {1: "x"}])
    async def test_malformed_settings_in_a_dict_are_rejected(self, sample_dashboard, value):
        """Like the other fields, so the stores can drop them and an import can refuse them."""
        data = sample_dashboard.to_dict()
        data["settings"] = value
        with pytest.raises(TypeError, match="settings must be a mapping"):
            AssetModel.from_dict(data)


class TestSqliteSettingsMigration:
    @pytest.fixture
    def legacy_db(self, tmp_path):
        path = tmp_path / "legacy.db"
        items = [{"instance_id": "n1", "component_id": "Comp/a", "x": 1, "y": 2, "config": {}}]
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(_PRE_SETTINGS_SCHEMA)
            conn.execute(
                "INSERT INTO dashboards (dashboard_id, user_id, title, version, items_json) "
                "VALUES ('old', 'user1', 'Old', 3, ?)",
                (json.dumps(items),),
            )
        return path

    async def test_existing_dashboard_loads_unchanged_with_empty_settings(self, legacy_db):
        store = AssetStore(legacy_db)
        loaded = store.load_asset("user1", "old")
        assert loaded.title == "Old"
        assert [i.component_id for i in loaded.items] == ["Comp/a"]
        assert loaded.settings == {}

    async def test_migrated_database_saves_and_loads_settings(self, legacy_db):
        store = AssetStore(legacy_db)
        loaded = store.load_asset("user1", "old")
        loaded.settings = {"refresh_period": 12}
        store.save_asset(loaded)
        assert AssetStore(legacy_db).load_asset("user1", "old").settings == {"refresh_period": 12}

    async def test_reopening_a_migrated_database_is_harmless(self, legacy_db):
        AssetStore(legacy_db)
        loaded = AssetStore(legacy_db).load_asset("user1", "old")
        assert (loaded.title, [i.component_id for i in loaded.items], loaded.settings) == (
            "Old",
            ["Comp/a"],
            {},
        )

    @pytest.mark.parametrize("raw", ["{broken", '"oops"', "[1, 2]", "null"])
    async def test_malformed_settings_column_loads_without_settings(self, legacy_db, raw, caplog):
        store = AssetStore(legacy_db)
        with closing(sqlite3.connect(legacy_db)) as conn, conn:
            conn.execute("UPDATE assets SET settings_json = ?", (raw,))
        with caplog.at_level(logging.WARNING):
            loaded = store.load_asset("user1", "old")
            listed = store.list_assets("user1")
            store.list_assets("user1")
        assert loaded.settings == {}
        assert [(d.asset_id, d.settings) for d in listed] == [("old", {})]
        warnings = [r for r in caplog.records if "malformed settings" in r.getMessage()]
        assert len(warnings) == (raw != "null")


def _corrupt(kind, store, tmp_path, name, value):
    """Write *value* as the stored *name* section of dashboard d1, bypassing the store's checks."""
    if kind == "sqlite":
        with closing(sqlite3.connect(tmp_path / "test.db")) as conn, conn:
            conn.execute(f"UPDATE assets SET {name}_json = ?", (json.dumps(value),))
    elif kind == "json":
        path = tmp_path / "dashboards" / "d1.json"
        data = json.loads(path.read_text())
        data[name] = value
        path.write_text(json.dumps(data))
    elif kind == "object":
        path = f"{store.root}/d1.json"
        data = json.loads(store.fs.cat_file(path))
        data[name] = value
        store.fs.pipe_file(path, json.dumps(data).encode())
    else:
        import sqlalchemy as sa

        table = store._assets
        with store.db.begin() as conn:
            stored = json.loads(conn.execute(sa.select(table.c.model_json)).scalar_one())
            stored[name] = value
            conn.execute(table.update().values(model_json=json.dumps(stored)))


def _section_store(kind, tmp_path, request):
    if kind == "sqlite":
        return AssetStore(tmp_path / "test.db")
    if kind == "json":
        return JSONFolderAssetStore(tmp_path / "dashboards")
    if kind == "object":
        from panel_flowdash.object_store import ObjectAssetStore

        return ObjectAssetStore(f"memory://{tmp_path.name}", last_writer_wins=True)
    from panel_flowdash.sql_store import SQLAssetStore

    return SQLAssetStore(request.getfixturevalue("sql_database"))


#: Valid, nonempty sections seeded before one section is corrupted.
_SEEDED = {
    "settings": {"refresh_period": 30},
    "groups": [DashboardGroup("g1", "Group 1", ["n1"])],
    "filters": [{"column": "region", "widget": "select", "value": ["US"]}],
}


@pytest.mark.parametrize("kind", ["sqlite", "json", "object", "sql"])
@pytest.mark.parametrize(
    ("name", "value", "empty"),
    [
        ("settings", [1, 2], {}),
        ("turns", "oops", []),
        ("parameters", {"p": {"node": 1}}, {}),
        ("groups", "oops", []),
        ("report", "oops", None),
        ("filters", [{"column": 1}], []),
        ("selections", "oops", []),
    ],
)
async def test_a_malformed_section_drops_only_that_section(
    kind, name, value, empty, sample_dashboard, tmp_path, request, caplog
):
    store = _section_store(kind, tmp_path, request)
    for section, seeded in _SEEDED.items():
        setattr(sample_dashboard, section, seeded)
    sample_dashboard.permission = Permission(allow_users=frozenset({"user1"}))
    store.save_asset(sample_dashboard)
    _corrupt(kind, store, tmp_path, name, value)
    with caplog.at_level(logging.WARNING):
        [listed] = store.list_assets("user1")
        loaded = store.load_asset("user1", "d1")
        authorized = store.load_for_access(_identity("user1"), "d1")
        assert store.load_for_access(_identity("mallory"), "d1") is None
    assert f"malformed {name}" in caplog.text
    for model in (listed, loaded, authorized):
        assert model.asset_id == "d1"
        assert getattr(model, name) == empty
        for section, seeded in _SEEDED.items():
            if section != name:
                assert getattr(model, section) == seeded
    assert [i.instance_id for i in loaded.items] == [i.instance_id for i in sample_dashboard.items]


@pytest.mark.parametrize("kind", ["sqlite", "json", "object", "sql"])
async def test_dropped_sections_are_logged_by_name_without_their_content(
    kind, sample_dashboard, tmp_path, request, caplog
):
    store = _section_store(kind, tmp_path, request)
    sample_dashboard.permission = Permission(allow_users=frozenset({"user1"}))
    store.save_asset(sample_dashboard)
    _corrupt(kind, store, tmp_path, "settings", ["sentinel-settings"])
    _corrupt(kind, store, tmp_path, "groups", {"sentinel-groups": "sentinel-value"})
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            [listed] = store.list_assets("user1")
        store.list_assets("user1")
    assert listed.settings == {} and listed.groups == []
    assert "sentinel" not in caplog.text
    for name in ("settings", "groups"):
        assert sum(f"malformed {name}" in m for m in caplog.messages) == 1


def test_decoding_a_model_leaves_the_stored_dict_alone():
    fields = AssetModel(asset_id="d1", user_id="u", title="T", settings={"a": 1}).to_dict()
    before = json.loads(json.dumps(fields))
    model = asset_store.decode_model(fields, lambda name, exc: None)
    assert fields == before and model.settings == {"a": 1}


class TestAccessControl:
    async def test_owner_sees_own_and_shared(self, store):
        d1 = store.create_asset("alice", "Alice One")
        d2 = store.create_asset("bob", "Bob Shared")
        store.set_permission(d2.asset_id, Permission.from_spec(allow_users=["alice"]))
        store.create_asset("bob", "Bob Private")

        accessible = store.list_accessible(_identity("alice"), default_allow=False)
        ids = {d.asset_id for d in accessible}
        assert d1.asset_id in ids
        assert d2.asset_id in ids
        assert len(accessible) == 2

    async def test_owned_sort_first(self, store):
        shared = store.create_asset("bob", "Shared")
        store.set_permission(shared.asset_id, Permission.from_spec(allow_groups=["eng"]))
        owned = store.create_asset("alice", "Owned")

        accessible = store.list_accessible(_identity("alice", groups=["eng"]))
        assert accessible[0].asset_id == owned.asset_id

    async def test_group_grant(self, store):
        d = store.create_asset("bob", "Finance Dash")
        store.set_permission(d.asset_id, Permission.from_spec(allow_groups=["finance"]))

        assert store.load_for_access(_identity("alice", groups=["finance"]), d.asset_id)
        assert store.load_for_access(_identity("alice", groups=["eng"]), d.asset_id) is None

    async def test_deny_wins(self, store):
        d = store.create_asset("bob", "Dash")
        store.set_permission(
            d.asset_id,
            Permission.from_spec(allow_groups=["finance"], deny_users=["alice"]),
        )
        assert store.load_for_access(_identity("alice", groups=["finance"]), d.asset_id) is None

    async def test_owner_always_accesses(self, store):
        d = store.create_asset("alice", "Dash")
        store.set_permission(d.asset_id, Permission.from_spec(allow_groups=["nobody"]))
        assert store.load_for_access(_identity("alice"), d.asset_id)

    async def test_default_deny_hides_unshared(self, store):
        d = store.create_asset("bob", "Private")
        assert store.load_for_access(_identity("alice"), d.asset_id, default_allow=False) is None

    async def test_default_allow_shows_unrestricted(self, store):
        d = store.create_asset("bob", "Open")
        assert store.load_for_access(_identity("alice"), d.asset_id, default_allow=True)

    async def test_can_administer_only_owner_without_admin_groups(self, store):
        d = store.create_asset("alice", "Dash")
        assert store.can_administer(_identity("alice"), d.asset_id)
        assert not store.can_administer(_identity("bob"), d.asset_id)

    async def test_can_administer_owner_with_admin_groups(self, store):
        d = store.create_asset("alice", "Dash")
        admins = frozenset({"admins"})
        assert store.can_administer(_identity("alice"), d.asset_id, admins)
        assert not store.can_administer(_identity("bob"), d.asset_id, admins)

    async def test_can_administer_admin_group(self, store):
        d = store.create_asset("alice", "Dash")
        admin = _identity("carol", groups=["admins"])
        assert store.can_administer(admin, d.asset_id, frozenset({"admins"}))

    async def test_can_administer_model_agrees_with_can_administer(self, store):
        d = store.create_asset("alice", "Dash")
        admins = frozenset({"admins"})
        for identity in (
            _identity("alice"),
            _identity("bob"),
            _identity("carol", groups=["admins"]),
        ):
            for groups in (frozenset(), admins):
                assert store.can_administer_model(identity, d, groups) == store.can_administer(
                    identity, d.asset_id, groups
                )


class TestItemPersistence:
    async def test_items_round_trip(self, store, sample_dashboard):
        store.save_asset(sample_dashboard)
        loaded = store.load_asset("user1", "d1")
        assert len(loaded.items) == 2
        item = loaded.items[0]
        assert item.instance_id == "n1"
        assert item.component_id == "Comp/selector"
        assert item.x == 100
        assert item.y == 200

    async def test_item_positions_preserved(self, store, sample_dashboard):
        store.save_asset(sample_dashboard)
        loaded = store.load_asset("user1", "d1")
        for original, loaded_item in zip(sample_dashboard.items, loaded.items, strict=True):
            assert original.x == loaded_item.x
            assert original.y == loaded_item.y

    async def test_item_config_preserved(self, store):
        dashboard = AssetModel(
            asset_id="d4",
            user_id="user1",
            title="With config",
            items=[
                AssetItem(
                    instance_id="n1",
                    component_id="X/comp",
                    config={"color": "blue", "threshold": 42},
                )
            ],
        )
        store.save_asset(dashboard)
        loaded = store.load_asset("user1", "d4")
        assert loaded.items[0].config == {"color": "blue", "threshold": 42}


class TestFindByTitle:
    async def test_prefers_own_dashboard(self, store):
        company = store.create_asset("admin", "Company Home")
        store.set_permission(company.asset_id, Permission.from_spec(allow_users=["alice"]))
        mallory = store.create_asset("mallory", "Company Home")
        store.set_permission(mallory.asset_id, Permission.from_spec(allow_users=["mallory"]))

        assert store.find_by_id_or_title("Company Home", _identity("admin")).owner == "admin"
        assert store.find_by_id_or_title("Company Home", _identity("mallory")).owner == "mallory"

    async def test_title_shared_by_several_owners_is_ambiguous(self, store, caplog, monkeypatch):
        monkeypatch.setattr(asset_store, "_AMBIGUOUS_TITLES", set())
        company = store.create_asset("admin", "Company Home")
        store.set_permission(company.asset_id, Permission.from_spec(allow_users=["alice"]))
        # A newer same-titled dashboard with default (open) sharing must not
        # become everyone else's home page.
        store.create_asset("mallory", "Company Home")

        with caplog.at_level(logging.ERROR, logger="panel_flowdash.asset_store"):
            assert store.find_by_id_or_title("Company Home", _identity("alice")) is None
        assert store.find_by_id_or_title("Company Home", _identity("eve")) is None
        assert "configure it by id" in caplog.text
        assert store.find_by_id_or_title(company.asset_id).owner == "admin"

    async def test_single_owner_title_resolves_to_an_accessible_dashboard(self, store):
        older = store.create_asset("admin", "Home")
        newer = store.create_asset("admin", "Home")
        store.set_permission(newer.asset_id, Permission.from_spec(allow_users=["admin"]))

        found = store.find_by_id_or_title("Home", _identity("alice"))
        assert found.asset_id == older.asset_id

    async def test_without_identity_returns_a_match(self, store):
        d = store.create_asset("admin", "Home")
        assert store.find_by_id_or_title("Home").asset_id == d.asset_id
        assert store.find_by_id_or_title(d.asset_id).asset_id == d.asset_id


class TestModelValidation:
    @pytest.mark.parametrize("key", ["asset_id", "user_id", "title"])
    @pytest.mark.parametrize("value", [["u"], None, 3])
    def test_from_dict_rejects_non_string_identity_fields(self, key, value):
        data = {"asset_id": "d", "user_id": "u", "title": "T", key: value}
        with pytest.raises(TypeError, match=key):
            AssetModel.from_dict(data)


class TestSQLiteRobustness:
    @pytest.fixture
    def store(self, tmp_path):
        store = AssetStore(tmp_path / "test.db")
        yield store
        store.close()

    def _insert_raw(self, store, **columns):
        names = ", ".join(columns)
        marks = ", ".join("?" * len(columns))
        with store._get_conn() as conn:
            conn.execute(f"INSERT INTO assets ({names}) VALUES ({marks})", tuple(columns.values()))

    @pytest.mark.parametrize(
        "columns",
        [
            {"items_json": "[" * 100_000 + "]" * 100_000},
            {"items_json": "{not json"},
            {"items_json": '[{"component_id": "A/b"}]'},
            {"title": b"stored as a blob"},
        ],
        ids=["deeply-nested", "bad-json", "missing-key", "blob-title"],
    )
    def test_one_bad_row_is_skipped_with_one_warning(self, store, caplog, columns):
        store.save_asset(AssetModel(asset_id="ok", user_id="u", title="OK"))
        self._insert_raw(store, **{"asset_id": "bad", "user_id": "u", "title": "T", **columns})

        with caplog.at_level(logging.WARNING, logger="panel_flowdash.asset_store"):
            for _ in range(2):
                assert [m.asset_id for m in store.list_assets("u")] == ["ok"]
                assert [m.asset_id for m in store.list_accessible(_identity("u"))] == ["ok"]
                assert store.load_for_access(_identity("u"), "bad") is None
        assert len(caplog.records) == 1

    def test_reuses_one_connection_per_thread(self, store, monkeypatch):
        opened = []
        connect = sqlite3.connect
        monkeypatch.setattr(
            sqlite3, "connect", lambda *a, **k: opened.append(1) or connect(*a, **k)
        )
        store.close()

        for n in range(5):
            store.create_asset("u", f"D{n}")
        store.list_assets("u")
        assert len(opened) == 1

        thread = threading.Thread(target=store.list_assets, args=("u",))
        thread.start()
        thread.join()
        assert len(opened) == 2
        assert len(store.list_assets("u")) == 5

    @staticmethod
    def _is_open(conn):
        try:
            conn.total_changes  # noqa: B018
        except sqlite3.ProgrammingError:
            return False
        return True

    def test_closes_connections_of_exited_threads(self, store):
        opened = []

        def work():
            store.list_assets("u")
            opened.append(store._local.conn)

        for _ in range(2):
            thread = threading.Thread(target=work)
            thread.start()
            thread.join()
        first, second = opened
        assert not self._is_open(first)
        assert self._is_open(second)
        assert [e.conn for e in store._connections].count(first) == 0

    def test_forked_child_neither_reuses_nor_closes_the_parents_connection(
        self, store, monkeypatch
    ):
        store.create_asset("u", "D")
        parent_conn = store._local.conn
        real_pid = os.getpid()

        monkeypatch.setattr(os, "getpid", lambda: real_pid + 1)
        assert len(store.list_assets("u")) == 1
        child_conn = store._local.conn
        assert child_conn is not parent_conn
        store.close()

        assert not self._is_open(child_conn)
        assert self._is_open(parent_conn)

    @pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
    def test_real_fork_leaves_the_parents_connection_alone(self, store):
        store.create_asset("u", "D")
        parent_conn = store._local.conn
        read, write = os.pipe()
        with warnings.catch_warnings():
            # Python warns about forking a multi-threaded process.
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
        if pid == 0:
            status = 1
            try:
                ok = len(store.list_assets("u")) == 1 and store._local.conn is not parent_conn
                store.close()
                ok = ok and self._is_open(parent_conn)
                status = 0 if ok else 2
            finally:
                os.write(write, bytes([status]))
                os._exit(0)
        os.close(write)
        try:
            result = os.read(read, 1)
        finally:
            os.close(read)
            os.waitpid(pid, 0)
        assert result == bytes([0])
        assert self._is_open(parent_conn)
        assert len(store.list_assets("u")) == 1
        assert store._local.conn is parent_conn

    def test_failed_write_rolls_back_on_the_shared_connection(self, store):
        store.save_asset(AssetModel(asset_id="d1", user_id="u", title="T"))
        with pytest.raises(sqlite3.IntegrityError), store._get_conn() as conn:
            conn.execute("UPDATE assets SET title = 'changed' WHERE asset_id = 'd1'")
            conn.execute("INSERT INTO assets (asset_id, user_id, title) VALUES ('d1', 'u', 'T')")
        assert store.load_asset("u", "d1").title == "T"


def _rich_model(asset_id: str = "rich-1", user_id: str = "alice") -> AssetModel:
    from panel_flowdash.parameters import DashboardParameter
    from panel_flowdash.turns import AssetTurn

    return AssetModel(
        asset_id=asset_id,
        user_id=user_id,
        title="Rich Dashboard",
        items=[
            AssetItem(
                instance_id="chart",
                component_id="Comp/chart",
                x=10,
                y=20,
                config={"title": "Chart", "nested": {"k": "v", "cols": ["a", "b"]}},
                origin="t1",
                inputs={"port": ["x"]},
                preview_output="out",
                collapsed=False,
                uid="uid-chart",
                copied_from={"asset": "src-1", "uid": "src-uid"},
            )
        ],
        edges=[
            AssetEdge(
                source="src",
                source_port="out",
                target="chart",
                target_port="data",
                transform=[{"op": "sort", "column": "a"}],
            )
        ],
        tile_layout=[{"instance_id": "chart", "width": 50, "index": 0}],
        breakpoints=[768],
        responsive_layouts={"sm": [{"instance_id": "chart", "width": 100, "index": 0}]},
        reference_width=1200,
        permission=Permission.from_spec(allow_users=["bob"], allow_groups=["eng"]),
        settings={"theme": "light", "nested": {"tags": ["a"]}},
        turns=[
            AssetTurn(
                id="t1",
                actor="agent",
                at="2026-12-01T10:00:00Z",
                summary="Added chart.",
            )
        ],
        parameters={
            "p": DashboardParameter(
                node="chart",
                field="title",
                type="string",
                expects={"cols": ["a"]},
            )
        },
        groups=[DashboardGroup(id="g1", label="Group 1", nodes=["chart"])],
        report={"title": "Report", "blocks": [{"node": "chart"}]},
        filters=[{"column": "region", "widget": "select", "value": ["US"]}],
    )


class TestSQLiteRowCache:
    def test_row_cache_hits_skip_redecode_and_preserve_equality(self, tmp_path, monkeypatch):
        store = AssetStore(tmp_path / "cache.db")
        try:
            model = _rich_model()
            store.save_asset(model)

            decode_calls = 0
            orig_row_to_model = store._row_to_model

            def spy(row):
                nonlocal decode_calls
                decode_calls += 1
                return orig_row_to_model(row)

            monkeypatch.setattr(store, "_row_to_model", spy)

            first = store.load_asset("alice", "rich-1")
            assert decode_calls == 1
            assert first == model

            listed = store.list_accessible(_identity("alice"))
            assert decode_calls == 1
            assert len(listed) == 1
            assert listed[0] == model

            all_models = store.all_assets()
            assert decode_calls == 1
            assert all_models[0] == model

            by_ref = store.find_by_id_or_title("Rich Dashboard", _identity("alice"))
            assert decode_calls == 1
            assert by_ref == model
        finally:
            store.close()

    def test_row_cache_is_bounded_and_evicts_lru(self, database_store):
        store = database_store
        store._models.size = 3
        try:
            for idx in range(5):
                store.save_asset(AssetModel(asset_id=f"d{idx}", user_id="alice", title=f"D{idx}"))

            listed = store.list_assets("alice")
            assert len(listed) == 5
            assert len(store._models._models) == 3

            for idx in range(5):
                loaded = store.load_asset("alice", f"d{idx}")
                assert loaded is not None
                assert loaded.title == f"D{idx}"
                assert len(store._models._models) <= 3
        finally:
            store.close()

    def test_row_cache_invalidates_across_multiple_stores_and_raw_updates(self, tmp_path):
        db_path = tmp_path / "shared.db"
        reader = AssetStore(db_path)
        writer = AssetStore(db_path)
        try:
            model = _rich_model()
            writer.save_asset(model)

            assert reader.load_asset("alice", "rich-1").title == "Rich Dashboard"
            assert [m.title for m in reader.list_accessible(_identity("alice"))] == [
                "Rich Dashboard"
            ]

            writer.rename_asset("alice", "rich-1", "Renamed Title")
            assert reader.load_asset("alice", "rich-1").title == "Renamed Title"
            assert [m.title for m in reader.list_accessible(_identity("alice"))] == [
                "Renamed Title"
            ]

            writer.set_permission("rich-1", Permission.from_spec(allow_users=["carol"]))
            assert reader.load_for_access(_identity("carol"), "rich-1") is not None
            assert reader.load_for_access(_identity("bob"), "rich-1", default_allow=False) is None

            saved = writer.load_asset("alice", "rich-1")
            saved.items[0].config["title"] = "Updated Chart"
            writer.save_asset(saved)
            assert reader.load_asset("alice", "rich-1").items[0].config["title"] == "Updated Chart"

            # A write outside the store is seen once it bumps the revision, as every save does.
            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.execute(
                    "UPDATE assets SET settings_json = ?, revision = revision + 1 "
                    "WHERE asset_id = ?",
                    (json.dumps({"theme": "dark"}), "rich-1"),
                )
            assert reader.load_asset("alice", "rich-1").settings == {"theme": "dark"}

            writer.set_owner("rich-1", "carol")
            assert reader.load_asset("alice", "rich-1") is None
            assert reader.load_asset("carol", "rich-1") is not None

            writer.delete_asset("carol", "rich-1")
            assert reader.load_asset("carol", "rich-1") is None
            assert reader.list_accessible(_identity("carol")) == []
        finally:
            reader.close()
            writer.close()

    def test_returned_models_are_isolated_from_cache_and_other_callers(self, database_store):
        store = database_store
        try:
            original = _rich_model()
            store.save_asset(original)

            # Mutate the model returned on cache miss AND cache hit via both load and list.
            for fetch in (
                lambda: store.load_asset("alice", "rich-1"),
                lambda: store.list_accessible(_identity("alice"))[0],
                lambda: store.load_asset("alice", "rich-1"),
                lambda: store.list_accessible(_identity("alice"))[0],
            ):
                m = fetch()
                m.title = "Mutated"
                m.items[0].config["title"] = "Mutated"
                m.items[0].config["nested"]["cols"].append("extra")
                m.items[0].inputs["port"].append("extra")
                m.items[0].copied_from["asset"] = "other"
                m.items.append(AssetItem(instance_id="extra", component_id="X/y"))
                m.edges[0].transform[0]["op"] = "mutated"
                m.edges.append(AssetEdge(source="a", source_port="o", target="b", target_port="i"))
                m.tile_layout[0]["width"] = 999
                m.breakpoints.append(999)
                m.responsive_layouts["sm"][0]["width"] = 999
                m.settings["nested"]["tags"].append("extra")
                m.turns[0].summary = "Mutated"
                m.parameters["p"].expects["cols"].append("extra")
                m.groups[0].nodes.append("extra")
                m.report["blocks"].append({"text": "extra"})
                m.filters[0]["value"].append("EU")

                fresh = store.load_asset("alice", "rich-1")
                assert fresh == original
                assert fresh.items[0].config["nested"]["cols"] == ["a", "b"]
                assert fresh.items[0].inputs == {"port": ["x"]}
                assert fresh.items[0].copied_from == {"asset": "src-1", "uid": "src-uid"}
                assert fresh.edges[0].transform == [{"op": "sort", "column": "a"}]
                assert fresh.tile_layout == [{"instance_id": "chart", "width": 50, "index": 0}]
                assert fresh.breakpoints == [768]
                assert fresh.responsive_layouts == {
                    "sm": [{"instance_id": "chart", "width": 100, "index": 0}]
                }
                assert fresh.settings == {"theme": "light", "nested": {"tags": ["a"]}}
                assert fresh.turns[0].summary == "Added chart."
                assert fresh.parameters["p"].expects == {"cols": ["a"]}
                assert fresh.groups[0].nodes == ["chart"]
                assert fresh.report == {"title": "Report", "blocks": [{"node": "chart"}]}
                assert fresh.filters == [{"column": "region", "widget": "select", "value": ["US"]}]
        finally:
            store.close()

    def test_clone_isolates_every_dataclass_field_recursively(self, tmp_path):
        """Walk all dataclass fields so future mutable fields cannot leak through clones."""
        immutable_leaves = (type(None), bool, int, float, str, bytes, datetime)

        def assert_isolated(a, b, path="model", seen=None):
            if seen is None:
                seen = set()
            if isinstance(a, immutable_leaves):
                return
            if isinstance(a, frozenset):
                for elem in a:
                    assert isinstance(elem, immutable_leaves), (
                        f"Non-immutable frozenset element {type(elem).__name__} at {path}"
                    )
                return
            if id(a) in seen:
                return
            seen.add(id(a))
            if isinstance(a, (dict, list, set)):
                assert a is not b, f"Shared {type(a).__name__} at {path}"
                if isinstance(a, dict):
                    assert isinstance(b, dict) and a.keys() == b.keys()
                    for k in a:
                        assert_isolated(a[k], b[k], f"{path}[{k!r}]", seen)
                elif isinstance(a, list):
                    assert isinstance(b, list) and len(a) == len(b)
                    for idx, (x, y) in enumerate(zip(a, b, strict=True)):
                        assert_isolated(x, y, f"{path}[{idx}]", seen)
                else:
                    assert isinstance(b, set) and a == b
                    for elem in a:
                        assert isinstance(elem, immutable_leaves), (
                            f"Non-immutable set element {type(elem).__name__} at {path}"
                        )
                return
            if isinstance(a, tuple):
                assert isinstance(b, tuple) and len(a) == len(b)
                for idx, (x, y) in enumerate(zip(a, b, strict=True)):
                    assert_isolated(x, y, f"{path}[{idx}]", seen)
                return
            if dataclasses.is_dataclass(a) and not isinstance(a, type):
                if not a.__dataclass_params__.frozen:
                    assert a is not b, f"Shared mutable dataclass {type(a).__name__} at {path}"
                for f in dataclasses.fields(a):
                    assert_isolated(
                        getattr(a, f.name), getattr(b, f.name), f"{path}.{f.name}", seen
                    )
                return
            raise AssertionError(
                f"Unrecognized type {type(a).__name__} at {path}; update _clone_asset_model"
            )

        store = AssetStore(tmp_path / "walk.db")
        try:
            model = _rich_model()
            model.source = "parent-asset"
            model.items[0].inputs = {"port": {"nested": ["x"]}}
            model.edges[0].transform = [{"op": "sort", "column": "a", "args": [1]}]
            model.tile_layout = [{"instance_id": "chart", "width": 50, "extra": {"k": [1]}}]
            model.responsive_layouts = {
                "sm": [{"instance_id": "chart", "width": 100, "extra": [1]}]
            }
            model.turns[0].run = "run-1"
            model.turns[0].question = "Add chart"
            model.parameters["p"].description = "Title parameter"
            model.parameters["p"].expects = {"cols": ["a"], "nested": {"k": [1]}}
            model.groups[0].collapsed = True
            store.save_asset(model)

            cache_miss = store.load_asset("alice", "rich-1")
            template = store._models._models["rich-1"][-1]
            cache_hit = store.load_asset("alice", "rich-1")

            assert_isolated(cache_miss, template)
            assert_isolated(cache_hit, template)
            assert_isolated(cache_miss, cache_hit)

            # Confirm the walker rejects both shared containers and unknown mutable types.
            shared_box = [1]
            with pytest.raises(AssertionError, match="Shared list"):
                assert_isolated({"k": shared_box}, {"k": shared_box})

            class CustomMutable:
                pass

            with pytest.raises(AssertionError, match="Unrecognized type CustomMutable"):
                assert_isolated({"k": CustomMutable()}, {"k": CustomMutable()})
        finally:
            store.close()

    def test_from_dict_preserves_defensive_copy_by_default(self):
        from panel_flowdash.parameters import decode_parameters

        raw_item = {
            "instance_id": "n1",
            "component_id": "Comp/a",
            "inputs": {"a": [1, 2]},
        }
        item = AssetItem.from_dict(raw_item)
        raw_item["inputs"]["a"].append(3)
        assert item.inputs == {"a": [1, 2]}

        raw_edge = {
            "source": "a",
            "source_port": "o",
            "target": "b",
            "target_port": "i",
            "transform": [{"op": "sort"}],
        }
        edge = AssetEdge.from_dict(raw_edge)
        raw_edge["transform"][0]["op"] = "mutated"
        assert edge.transform == [{"op": "sort"}]

        raw_settings = {"nested": [1]}
        settings = asset_store.decode_settings(raw_settings)
        raw_settings["nested"].append(2)
        assert settings == {"nested": [1]}

        raw_params = {"p": {"node": "a", "field": "x", "expects": {"cols": ["c1"]}}}
        params = decode_parameters(raw_params)
        raw_params["p"]["expects"]["cols"].append("c2")
        assert params["p"].expects == {"cols": ["c1"]}


class TestFindById:
    def test_an_id_the_identity_may_not_open_resolves_to_nothing(self, store):
        private = store.create_asset("admin", "Board")
        store.set_permission(private.asset_id, Permission.from_spec(allow_users=["admin"]))

        assert store.find_by_id_or_title(private.asset_id, _identity("mallory")) is None
        assert store.find_by_id_or_title(private.asset_id, _identity("admin")).owner == "admin"
        assert store.find_by_id_or_title(private.asset_id).owner == "admin"

    def test_an_id_without_permissions_follows_the_default(self, store):
        board = store.create_asset("admin", "Board")

        assert store.find_by_id_or_title(board.asset_id, _identity("mallory")) is not None
        assert (
            store.find_by_id_or_title(board.asset_id, _identity("mallory"), default_allow=False)
            is None
        )
        found = store.find_by_id_or_title(board.asset_id, _identity("admin"), default_allow=False)
        assert found is not None and found.asset_id == board.asset_id

    def test_a_private_chats_id_resolves_only_for_its_owner(self, store):
        chat = store.create_asset("alice", "Chat", kind=asset_store.CHAT_KIND)

        assert store.find_by_id_or_title(chat.asset_id, _identity("bob")) is None
        assert store.find_by_id_or_title(chat.asset_id, _identity("alice")).owner == "alice"


class TestMemoryAssetStoreLocking:
    @pytest.mark.parametrize("op", ["load_any", "all_assets", "rename", "set_permission"])
    def test_operations_wait_for_lock(self, op):
        store = MemoryAssetStore()
        store.save_asset(AssetModel("a0", "u", "t0"))
        calls = {
            "load_any": lambda: store._load_any("a0"),
            "all_assets": store._all_assets,
            "rename": lambda: store.rename_asset("u", "a0", "t1"),
            "set_permission": lambda: store.set_permission("a0", Permission()),
        }
        entered = threading.Event()
        finished = threading.Event()

        def run():
            entered.set()
            calls[op]()
            finished.set()

        with store._lock:
            thread = threading.Thread(target=run)
            thread.start()
            assert entered.wait(timeout=2)
            assert not finished.wait(timeout=0.05)
        assert finished.wait(timeout=2)
        thread.join(timeout=2)

    def test_all_assets_is_consistent_during_concurrent_save(self, monkeypatch):
        import copy

        store = MemoryAssetStore()
        for aid in ("a0", "a1", "a2"):
            store.save_asset(AssetModel(aid, "u", f"t-{aid}"))
        real_deepcopy = copy.deepcopy
        main_thread = threading.current_thread()
        triggered = False
        writer_started = threading.Event()
        writer_done = threading.Event()
        writer_thread: list[threading.Thread] = []
        finished_during_copy = False

        def save_a0():
            writer_started.set()
            store.save_asset(AssetModel("a0", "u", "t-a0-updated"))
            writer_done.set()

        def hooked_deepcopy(obj, memo=None):
            nonlocal triggered, finished_during_copy
            if (
                not triggered
                and threading.current_thread() is main_thread
                and isinstance(obj, AssetModel)
                and obj.asset_id == "a2"
            ):
                triggered = True
                thread = threading.Thread(target=save_a0)
                writer_thread.append(thread)
                thread.start()
                assert writer_started.wait(timeout=2)
                finished_during_copy = writer_done.wait(timeout=0.05)
            return real_deepcopy(obj) if memo is None else real_deepcopy(obj, memo)

        monkeypatch.setattr(asset_store.copy, "deepcopy", hooked_deepcopy)
        models = store.all_assets()
        for thread in writer_thread:
            thread.join(timeout=2)
        assert triggered
        assert not finished_during_copy
        assert [m.asset_id for m in models] == ["a2", "a1", "a0"]
        assert writer_done.is_set()


def _database_store(request, tmp_path, path="shared.db"):
    if request.param == "sqlite":
        return AssetStore(tmp_path / path)
    from panel_flowdash.sql_store import SQLAssetStore

    return SQLAssetStore(request.getfixturevalue("sql_database"))


@pytest.fixture(params=["sqlite", "sql"])
def database_store(request, tmp_path):
    store = _database_store(request, tmp_path)
    yield store
    store.close()


@pytest.fixture(params=["sqlite", "sql"])
def two_database_stores(request, tmp_path):
    """Two instances of a database store over one database, as two processes have."""
    if request.param == "sqlite":
        stores = [AssetStore(tmp_path / "shared.db"), AssetStore(tmp_path / "shared.db")]
    else:
        from panel_flowdash.sql_store import SQLAssetStore

        db = request.getfixturevalue("sql_database")
        stores = [SQLAssetStore(db), SQLAssetStore(db)]
    yield stores
    for store in stores:
        store.close()


def test_a_listing_decodes_only_the_assets_that_changed(two_database_stores, monkeypatch):
    reader, writer = two_database_stores
    for idx in range(4):
        writer.save_asset(AssetModel(asset_id=f"d{idx}", user_id="alice", title=f"D{idx}"))
    decoded, fetched = [], []
    put = asset_store._ModelCache.put
    monkeypatch.setattr(
        asset_store._ModelCache,
        "put",
        lambda self, row, model: decoded.append(model.asset_id) or put(self, row, model),
    )
    decode = reader._decode
    monkeypatch.setattr(
        reader,
        "_decode",
        lambda row: fetched.append(asset_store._ModelCache._id(row)) or decode(row),
    )
    alice = _identity("alice")
    assert len(reader.list_accessible(alice)) == 4
    assert sorted(decoded) == sorted(fetched) == ["d0", "d1", "d2", "d3"]

    decoded.clear()
    fetched.clear()
    assert len(reader.list_accessible(alice)) == 4
    assert decoded == fetched == []

    changed = writer.load_asset("alice", "d2")
    changed.settings = {"description": "Changed"}
    writer.save_asset(changed)
    decoded.clear()
    fetched.clear()
    listed = {m.asset_id: m for m in reader.list_accessible(alice)}
    assert decoded == fetched == ["d2"]
    assert listed["d2"].settings == {"description": "Changed"}


def test_a_listing_sees_another_instances_metadata_changes(two_database_stores):
    reader, writer = two_database_stores
    writer.save_asset(AssetModel(asset_id="d1", user_id="alice", title="Sales"))
    alice, carol = _identity("alice"), _identity("carol")
    assert [m.title for m in reader.list_accessible(alice)] == ["Sales"]

    writer.rename_asset("alice", "d1", "Revenue")
    assert [m.title for m in reader.list_accessible(alice)] == ["Revenue"]

    assert reader.list_accessible(carol, default_allow=False) == []
    writer.set_permission("d1", Permission.from_spec(allow_users=["carol"]))
    assert [m.asset_id for m in reader.list_accessible(carol, default_allow=False)] == ["d1"]

    writer.set_owner("d1", "carol")
    assert [m.owner for m in reader.list_accessible(carol)] == ["carol"]
    assert reader.list_assets("alice") == []

    writer.delete_asset("carol", "d1")
    assert reader.list_accessible(carol) == []


def test_a_write_that_bypasses_the_store_is_decoded_again_on_load(database_store):
    store = database_store
    store.save_asset(AssetModel(asset_id="d1", user_id="alice", title="T"))
    assert store.load_asset("alice", "d1").settings == {}
    # Neither write bumps the revision, so the stamp alone cannot tell.
    if isinstance(store, AssetStore):
        with closing(sqlite3.connect(store._db_path)) as conn, conn:
            conn.execute("""UPDATE assets SET settings_json = '{"theme": "dark"}'""")
    else:
        import sqlalchemy as sa

        with store.db.begin(write=True) as conn:
            data = json.loads(conn.execute(sa.select(store._assets.c.model_json)).scalar_one())
            data["settings"] = {"theme": "dark"}
            conn.execute(sa.update(store._assets).values(model_json=json.dumps(data)))
    assert store.load_asset("alice", "d1").settings == {"theme": "dark"}


def test_a_reimported_asset_with_the_same_stamp_is_not_served_from_cache(sql_database):
    from panel_flowdash.sql_store import SQLAssetStore

    store = SQLAssetStore(sql_database)
    when = datetime(2026, 1, 1, tzinfo=UTC)
    first = AssetModel(asset_id="a1", user_id="alice", title="Sales", revision=1)
    first.created_at = first.updated_at = when
    store.import_asset(first)
    assert store.load_asset("alice", "a1").settings == {}

    assert store.delete_asset("alice", "a1")
    second = AssetModel(
        asset_id="a1", user_id="alice", title="Sales", revision=1, settings={"theme": "dark"}
    )
    second.created_at = second.updated_at = when
    store.import_asset(second)
    assert store.load_asset("alice", "a1").settings == {"theme": "dark"}


def test_model_cache_listing_fetches_in_batches_and_skips_vanished_rows(monkeypatch):
    monkeypatch.setattr(asset_store, "_FETCH_BATCH", 2)
    cache = asset_store._ModelCache()

    def row(asset_id, revision=1):
        return dict.fromkeys(asset_store.STAMP_COLUMNS, None) | {
            "asset_id": asset_id,
            "revision": revision,
        }

    stamps = [row(f"d{idx}") for idx in range(5)]
    batches = []

    def fetch(asset_ids):
        batches.append(asset_ids)
        # d1 was deleted between the stamp and the full select.
        current = {r["asset_id"]: r for r in stamps if r["asset_id"] != "d1"}
        return [current[asset_id] for asset_id in asset_ids if asset_id in current]

    def decode(full):
        if full["asset_id"] == "d3":
            return None
        return cache.put(full, AssetModel(asset_id=full["asset_id"], user_id="alice", title="T"))

    listed = cache.listing(stamps, fetch, decode)
    assert [m.asset_id for m in listed] == ["d0", "d2", "d4"]
    assert batches == [["d0", "d1"], ["d2", "d3"], ["d4"]]

    batches.clear()
    stamps[2] = row("d2", revision=2)
    listed = cache.listing(stamps, fetch, decode)
    assert [m.asset_id for m in listed] == ["d0", "d2", "d4"]
    assert batches == [["d1", "d2"], ["d3"]]


def test_a_model_saved_by_a_newer_release_is_not_written_back(store, sample_dashboard):
    sample_dashboard.version = asset_store.MODEL_VERSION + 2
    with pytest.raises(asset_store.AssetStoreError, match="newer FlowDash"):
        store.save_asset(sample_dashboard)
    assert store.load_asset("user1", "d1") is None


@pytest.mark.parametrize(
    "change",
    [
        lambda store: store.save_asset(store.load_asset("ana", "d1")),
        lambda store: store.rename_asset("ana", "d1", "Renamed"),
        lambda store: store.set_permission("d1", Permission(allow_users=frozenset({"ben"}))),
        lambda store: store.set_owner("d1", "ben"),
    ],
    ids=["save", "rename", "share", "owner"],
)
def test_a_json_file_from_a_newer_release_keeps_the_fields_this_release_does_not_know(
    tmp_path, change
):
    store = JSONFolderAssetStore(tmp_path)
    store.save_asset(AssetModel(asset_id="d1", user_id="ana", title="Sales"))
    path = tmp_path / "d1.json"
    fields = json.loads(path.read_text())
    fields.update(version=asset_store.MODEL_VERSION + 2, added_later={"kept": True})
    path.write_text(json.dumps(fields))
    with pytest.raises(asset_store.AssetStoreError, match="newer FlowDash"):
        change(store)
    assert json.loads(path.read_text()) == fields


def _mark_newer(store, asset_id, version):
    """Store *version* as the asset's model version, as a newer release would."""
    if isinstance(store, RoutingAssetStore):
        store = store.stores["shared"]
    if isinstance(store, MemoryAssetStore):
        store._dashboards[asset_id].version = version
    elif isinstance(store, AssetStore):
        with store._get_conn() as conn:
            conn.execute("UPDATE assets SET version = ? WHERE asset_id = ?", (version, asset_id))
        store._invalidate_cache(asset_id)
    elif isinstance(store, JSONFolderAssetStore):
        path = store.path / f"{asset_id}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "version": version}))
    else:
        import sqlalchemy as sa

        c = store._assets.c
        with store.db.begin() as conn:
            fields = json.loads(conn.scalar(sa.select(c.model_json).where(c.asset_id == asset_id)))
            conn.execute(
                sa.update(store._assets)
                .where(c.asset_id == asset_id)
                .values(model_json=json.dumps({**fields, "version": version}))
            )
        store._models.discard(asset_id)


def test_a_current_model_does_not_replace_one_a_newer_release_stored(store):
    stored = store.create_asset("ana", "Sales")
    _mark_newer(store, stored.asset_id, asset_store.MODEL_VERSION + 2)
    incoming = AssetModel(
        asset_id=stored.asset_id, user_id="ana", title="Replaced", revision=stored.revision
    )
    with pytest.raises(asset_store.AssetStoreError, match="newer FlowDash") as exc:
        store.save_asset(incoming)
    assert stored.asset_id in str(exc.value)
    assert "Replaced" not in str(exc.value)
    kept = store.load_asset("ana", stored.asset_id)
    assert (kept.title, kept.version) == ("Sales", asset_store.MODEL_VERSION + 2)


def test_a_model_version_this_release_upgrades_is_still_saved(store):
    stored = store.create_asset("ana", "Sales")
    _mark_newer(store, stored.asset_id, 5)
    model = store.load_asset("ana", stored.asset_id)
    model.title = "Renamed"
    store.save_asset(model)
    assert store.load_asset("ana", stored.asset_id).title == "Renamed"
