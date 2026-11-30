"""Tests for dashboard persistence, especially tile_layout round-tripping.

Every test here runs against every store backend, so the in-memory and JSON folder
stores are held to exactly the same contract as the SQLite one.
"""

import json
import logging
import os
import sqlite3
import threading
import warnings
from contextlib import closing

import pytest

from panel_flowdash import dashboard_store
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.dashboard_store import (
    DashboardEdge,
    DashboardItem,
    DashboardModel,
    DashboardStore,
    MemoryDashboardStore,
)
from panel_flowdash.json_store import JSONFolderDashboardStore


def _identity(user, *, groups=()):
    return Identity(user=user, oauth_user=user, groups=frozenset(groups))


@pytest.fixture(params=["sqlite", "memory", "json"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return DashboardStore(tmp_path / "test.db")
    if request.param == "json":
        return JSONFolderDashboardStore(tmp_path / "dashboards")
    return MemoryDashboardStore()


@pytest.fixture
def sample_dashboard():
    return DashboardModel(
        dashboard_id="d1",
        user_id="user1",
        title="Test Dashboard",
        items=[
            DashboardItem(instance_id="n1", component_id="Comp/selector", x=100, y=200),
            DashboardItem(instance_id="n2", component_id="Comp/chart", x=400, y=200),
        ],
        edges=[
            DashboardEdge(source="n1", source_port="company", target="n2", target_port="company"),
        ],
        tile_layout=[
            {"i": "n1", "x": 0, "y": 0, "w": 4, "h": 3},
            {"i": "n2", "x": 4, "y": 0, "w": 8, "h": 3},
        ],
    )


class TestDashboardStoreBasic:
    async def test_create_and_load(self, store):
        dashboard = store.create_dashboard("user1", "My Dashboard")
        loaded = store.load_dashboard("user1", dashboard.dashboard_id)
        assert loaded is not None
        assert loaded.title == "My Dashboard"
        assert loaded.user_id == "user1"

    async def test_list_dashboards(self, store):
        store.create_dashboard("user1", "First")
        store.create_dashboard("user1", "Second")
        store.create_dashboard("user2", "Other User")

        user1_dashboards = store.list_dashboards("user1")
        assert len(user1_dashboards) == 2
        assert all(d.user_id == "user1" for d in user1_dashboards)

    async def test_all_dashboards_lists_every_owner(self, store):
        mine = store.create_dashboard("user1", "Mine")
        theirs = store.create_dashboard("user2", "Theirs")

        listed = store.all_dashboards()

        assert {m.dashboard_id for m in listed} == {mine.dashboard_id, theirs.dashboard_id}
        assert {m.user_id for m in listed} == {"user1", "user2"}

    async def test_all_dashboards_uses_a_subclass_listing_hook(self):
        class OnlyFirstStore(MemoryDashboardStore):
            def _all_dashboards(self):
                return super()._all_dashboards()[:1]

        store = OnlyFirstStore()
        store.create_dashboard("user1", "First")
        store.create_dashboard("user1", "Second")

        assert [m.title for m in store.all_dashboards()] == ["Second"]

    async def test_delete_dashboard(self, store):
        dashboard = store.create_dashboard("user1", "To Delete")
        assert store.delete_dashboard("user1", dashboard.dashboard_id)
        assert store.load_dashboard("user1", dashboard.dashboard_id) is None

    async def test_rename_dashboard(self, store):
        dashboard = store.create_dashboard("user1", "Original")
        store.rename_dashboard("user1", dashboard.dashboard_id, "Renamed")
        loaded = store.load_dashboard("user1", dashboard.dashboard_id)
        assert loaded.title == "Renamed"

    async def test_load_nonexistent_returns_none(self, store):
        assert store.load_dashboard("user1", "does_not_exist") is None


class TestTileLayoutPersistence:
    async def test_tile_layout_round_trip(self, store, sample_dashboard):
        store.save_dashboard(sample_dashboard)
        loaded = store.load_dashboard("user1", "d1")
        assert loaded.tile_layout == sample_dashboard.tile_layout

    async def test_empty_tile_layout_preserved(self, store):
        dashboard = store.create_dashboard("user1", "Empty Layout")
        loaded = store.load_dashboard("user1", dashboard.dashboard_id)
        assert loaded.tile_layout == []

    async def test_tile_layout_update(self, store, sample_dashboard):
        store.save_dashboard(sample_dashboard)

        sample_dashboard.tile_layout = [
            {"i": "n1", "x": 0, "y": 0, "w": 6, "h": 4},
            {"i": "n2", "x": 6, "y": 0, "w": 6, "h": 4},
        ]
        store.save_dashboard(sample_dashboard)

        loaded = store.load_dashboard("user1", "d1")
        assert loaded.tile_layout == sample_dashboard.tile_layout

    async def test_tile_layout_not_clobbered_on_resave_without_change(
        self, store, sample_dashboard
    ):
        """Saving again with the same layout does not lose it."""
        store.save_dashboard(sample_dashboard)
        original_layout = list(sample_dashboard.tile_layout)

        loaded = store.load_dashboard("user1", "d1")
        store.save_dashboard(loaded)

        reloaded = store.load_dashboard("user1", "d1")
        assert reloaded.tile_layout == original_layout


class TestEdgePersistence:
    async def test_edges_round_trip(self, store, sample_dashboard):
        store.save_dashboard(sample_dashboard)
        loaded = store.load_dashboard("user1", "d1")
        assert len(loaded.edges) == 1
        edge = loaded.edges[0]
        assert edge.source == "n1"
        assert edge.source_port == "company"
        assert edge.target == "n2"
        assert edge.target_port == "company"

    async def test_multiple_edges(self, store):
        dashboard = DashboardModel(
            dashboard_id="d2",
            user_id="user1",
            title="Multi-edge",
            items=[
                DashboardItem(instance_id="a", component_id="X/a"),
                DashboardItem(instance_id="b", component_id="X/b"),
                DashboardItem(instance_id="c", component_id="X/c"),
            ],
            edges=[
                DashboardEdge(source="a", source_port="out1", target="b", target_port="in1"),
                DashboardEdge(source="a", source_port="out2", target="c", target_port="in1"),
                DashboardEdge(source="b", source_port="out1", target="c", target_port="in2"),
            ],
        )
        store.save_dashboard(dashboard)
        loaded = store.load_dashboard("user1", "d2")
        assert len(loaded.edges) == 3

    async def test_no_edges(self, store):
        dashboard = DashboardModel(
            dashboard_id="d3",
            user_id="user1",
            title="No edges",
            items=[DashboardItem(instance_id="x", component_id="X/x")],
            edges=[],
        )
        store.save_dashboard(dashboard)
        loaded = store.load_dashboard("user1", "d3")
        assert loaded.edges == []

    async def test_edge_transform_round_trips(self, store):
        transform = [{"op": "column", "column": "mw"}, {"op": "aggregate", "how": "sum"}]
        dashboard = DashboardModel(
            dashboard_id="d4",
            user_id="user1",
            title="Transformed",
            edges=[
                DashboardEdge(
                    source="a",
                    source_port="out",
                    target="b",
                    target_port="in",
                    transform=transform,
                ),
                DashboardEdge(source="a", source_port="out", target="c", target_port="in"),
            ],
        )
        store.save_dashboard(dashboard)
        loaded = store.load_dashboard("user1", "d4")
        assert loaded.edges[0].transform == transform
        assert loaded.edges[1].transform == []

    async def test_untransformed_edge_is_stored_without_a_transform_key(self):
        edge = DashboardEdge(source="a", source_port="out", target="b", target_port="in")
        assert "transform" not in edge.to_dict()


class TestTitleUniqueness:
    async def test_title_exists_returns_true_for_duplicate(self, store):
        store.create_dashboard("user1", "My Dashboard")
        assert store.title_exists("user1", "My Dashboard") is True

    async def test_title_exists_returns_false_for_unique(self, store):
        store.create_dashboard("user1", "My Dashboard")
        assert store.title_exists("user1", "Other Name") is False

    async def test_title_exists_scoped_to_user(self, store):
        store.create_dashboard("user1", "Shared Name")
        assert store.title_exists("user2", "Shared Name") is False

    async def test_title_exists_exclude_id(self, store):
        dashboard = store.create_dashboard("user1", "Original")
        assert store.title_exists("user1", "Original", exclude_id=dashboard.dashboard_id) is False

    async def test_title_exists_exclude_id_still_catches_other(self, store):
        d1 = store.create_dashboard("user1", "First")
        store.create_dashboard("user1", "Second")
        assert store.title_exists("user1", "Second", exclude_id=d1.dashboard_id) is True


class TestFindByIdOrTitle:
    async def test_resolves_by_id(self, store):
        dashboard = store.create_dashboard("user1", "By Id")
        found = store.find_by_id_or_title(dashboard.dashboard_id)
        assert found is not None
        assert found.dashboard_id == dashboard.dashboard_id

    async def test_resolves_by_title(self, store):
        dashboard = store.create_dashboard("user1", "By Title")
        found = store.find_by_id_or_title("By Title")
        assert found is not None
        assert found.dashboard_id == dashboard.dashboard_id

    async def test_missing_returns_none(self, store):
        assert store.find_by_id_or_title("nope") is None

    async def test_id_takes_precedence_over_title(self, store):
        target = store.create_dashboard("user1", "First")
        # Give another dashboard a title equal to the target's id.
        other = store.create_dashboard("user2", target.dashboard_id)
        found = store.find_by_id_or_title(target.dashboard_id)
        assert found.dashboard_id == target.dashboard_id
        assert found.dashboard_id != other.dashboard_id


class TestResponsiveLayoutPersistence:
    async def test_breakpoints_round_trip(self, store):
        dashboard = DashboardModel(
            dashboard_id="d5",
            user_id="user1",
            title="Responsive",
            items=[DashboardItem(instance_id="n1", component_id="Comp/a")],
            breakpoints=[768, 1200],
            responsive_layouts={
                "xs": [{"width": 100, "height": 120, "visible": True}],
                "sm": [{"width": 50, "height": 150, "visible": True}],
            },
        )
        store.save_dashboard(dashboard)
        loaded = store.load_dashboard("user1", "d5")
        assert loaded.breakpoints == [768, 1200]
        assert loaded.responsive_layouts == {
            "xs": [{"width": 100, "height": 120, "visible": True}],
            "sm": [{"width": 50, "height": 150, "visible": True}],
        }

    async def test_empty_responsive_layouts_preserved(self, store):
        dashboard = store.create_dashboard("user1", "No Responsive")
        loaded = store.load_dashboard("user1", dashboard.dashboard_id)
        assert loaded.breakpoints == []
        assert loaded.responsive_layouts == {}

    async def test_responsive_layouts_update(self, store):
        dashboard = DashboardModel(
            dashboard_id="d6",
            user_id="user1",
            title="Update Responsive",
            items=[DashboardItem(instance_id="n1", component_id="Comp/a")],
            breakpoints=[768],
            responsive_layouts={
                "xs": [{"width": 100, "height": 100, "visible": True}],
            },
        )
        store.save_dashboard(dashboard)

        dashboard.breakpoints = [768, 1200]
        dashboard.responsive_layouts["sm"] = [{"width": 50, "height": 150, "visible": True}]
        store.save_dashboard(dashboard)

        loaded = store.load_dashboard("user1", "d6")
        assert loaded.breakpoints == [768, 1200]
        assert "sm" in loaded.responsive_layouts

    async def test_responsive_layouts_not_clobbered_on_resave(self, store):
        dashboard = DashboardModel(
            dashboard_id="d7",
            user_id="user1",
            title="No Clobber",
            items=[],
            breakpoints=[768],
            responsive_layouts={"xs": [{"width": 100, "height": 200, "visible": True}]},
        )
        store.save_dashboard(dashboard)
        loaded = store.load_dashboard("user1", "d7")
        store.save_dashboard(loaded)
        reloaded = store.load_dashboard("user1", "d7")
        assert reloaded.breakpoints == [768]
        assert reloaded.responsive_layouts == {
            "xs": [{"width": 100, "height": 200, "visible": True}]
        }

    async def test_reference_width_round_trip(self, store):
        dashboard = DashboardModel(
            dashboard_id="d8", user_id="user1", title="Reference", reference_width=1400
        )
        store.save_dashboard(dashboard)
        loaded = store.load_dashboard("user1", "d8")
        assert loaded.reference_width == 1400

        loaded.reference_width = None
        store.save_dashboard(loaded)
        assert store.load_dashboard("user1", "d8").reference_width is None

    async def test_reference_width_defaults_to_none(self, store):
        dashboard = store.create_dashboard("user1", "No Reference")
        assert store.load_dashboard("user1", dashboard.dashboard_id).reference_width is None

    async def test_reference_width_in_dict_round_trip(self):
        dashboard = DashboardModel(dashboard_id="d9", user_id="u", title="T", reference_width=900)
        assert DashboardModel.from_dict(dashboard.to_dict()).reference_width == 900
        legacy = dashboard.to_dict()
        del legacy["reference_width"]
        assert DashboardModel.from_dict(legacy).reference_width is None


class TestPermissionPersistence:
    async def test_permission_round_trip(self, store):
        dashboard = store.create_dashboard("alice", "Shared")
        dashboard.permission = Permission.from_spec(allow_groups=["finance"])
        store.save_dashboard(dashboard)
        loaded = store.load_dashboard("alice", dashboard.dashboard_id)
        assert loaded.permission.allow_groups == frozenset({"finance"})

    async def test_default_permission_empty(self, store):
        dashboard = store.create_dashboard("alice", "Private")
        loaded = store.load_dashboard("alice", dashboard.dashboard_id)
        assert loaded.permission.is_empty

    async def test_set_permission(self, store):
        dashboard = store.create_dashboard("alice", "D")
        assert store.set_permission(
            dashboard.dashboard_id, Permission.from_spec(allow_users=["bob"])
        )
        loaded = store._load_any(dashboard.dashboard_id)
        assert loaded.permission.allow_users == frozenset({"bob"})


class TestSettingsPersistence:
    async def test_settings_round_trip(self, store, sample_dashboard):
        sample_dashboard.settings = {
            "refresh_period": 30,
            "palette": ["a", "b"],
            "nested": {"x": 1},
        }
        store.save_dashboard(sample_dashboard)
        loaded = store.load_dashboard("user1", "d1")
        assert loaded.settings == sample_dashboard.settings

    async def test_new_dashboard_has_empty_settings(self, store):
        dashboard = store.create_dashboard("user1", "Fresh")
        assert dashboard.settings == {}
        assert store.load_dashboard("user1", dashboard.dashboard_id).settings == {}

    async def test_settings_update_and_clear(self, store, sample_dashboard):
        sample_dashboard.settings = {"refresh_period": 30}
        store.save_dashboard(sample_dashboard)
        sample_dashboard.settings = {"refresh_period": 5}
        store.save_dashboard(sample_dashboard)
        assert store.load_dashboard("user1", "d1").settings == {"refresh_period": 5}
        sample_dashboard.settings = {}
        store.save_dashboard(sample_dashboard)
        assert store.load_dashboard("user1", "d1").settings == {}

    async def test_settings_survive_other_updates(self, store, sample_dashboard):
        """Renaming or sharing rewrites the dashboard without dropping its settings."""
        sample_dashboard.settings = {"refresh_period": 30}
        store.save_dashboard(sample_dashboard)
        store.rename_dashboard("user1", "d1", "Renamed")
        store.set_permission("d1", Permission.from_spec(allow_users=["bob"]))
        assert store.load_dashboard("user1", "d1").settings == {"refresh_period": 30}

    async def test_loaded_settings_are_detached_from_the_store(self, store, sample_dashboard):
        sample_dashboard.settings = {"tags": ["a"]}
        store.save_dashboard(sample_dashboard)
        store.load_dashboard("user1", "d1").settings["tags"].append("b")
        assert store.load_dashboard("user1", "d1").settings == {"tags": ["a"]}

    async def test_legacy_dict_without_settings_loads_empty(self, sample_dashboard):
        legacy = sample_dashboard.to_dict()
        del legacy["settings"]
        assert DashboardModel.from_dict(legacy).settings == {}

    @pytest.mark.parametrize("value", ["oops", [["a", 1]], {1: "x"}])
    async def test_malformed_settings_in_a_dict_are_rejected(self, sample_dashboard, value):
        """Like the other fields, so the stores can drop them and an import can refuse them."""
        data = sample_dashboard.to_dict()
        data["settings"] = value
        with pytest.raises(TypeError, match="settings must be a mapping"):
            DashboardModel.from_dict(data)


_PRE_SETTINGS_SCHEMA = """
    CREATE TABLE dashboards (
        dashboard_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        title TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        items_json TEXT NOT NULL DEFAULT '[]',
        edges_json TEXT NOT NULL DEFAULT '[]',
        tile_layout_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        breakpoints_json TEXT NOT NULL DEFAULT '[]',
        responsive_layouts_json TEXT NOT NULL DEFAULT '{}',
        permission_json TEXT NOT NULL DEFAULT '{}',
        reference_width_json TEXT NOT NULL DEFAULT 'null'
    )
"""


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
        store = DashboardStore(legacy_db)
        loaded = store.load_dashboard("user1", "old")
        assert loaded.title == "Old"
        assert [i.component_id for i in loaded.items] == ["Comp/a"]
        assert loaded.settings == {}

    async def test_migrated_database_saves_and_loads_settings(self, legacy_db):
        store = DashboardStore(legacy_db)
        loaded = store.load_dashboard("user1", "old")
        loaded.settings = {"refresh_period": 12}
        store.save_dashboard(loaded)
        assert DashboardStore(legacy_db).load_dashboard("user1", "old").settings == {
            "refresh_period": 12
        }

    async def test_reopening_a_migrated_database_is_harmless(self, legacy_db):
        DashboardStore(legacy_db)
        assert DashboardStore(legacy_db).load_dashboard("user1", "old") is not None

    @pytest.mark.parametrize("raw", ["{broken", '"oops"', "[1, 2]", "null"])
    async def test_malformed_settings_column_loads_without_settings(self, legacy_db, raw, caplog):
        store = DashboardStore(legacy_db)
        with closing(sqlite3.connect(legacy_db)) as conn, conn:
            conn.execute("UPDATE dashboards SET settings_json = ?", (raw,))
        with caplog.at_level(logging.WARNING):
            loaded = store.load_dashboard("user1", "old")
            listed = store.list_dashboards("user1")
            store.list_dashboards("user1")
        assert loaded.settings == {}
        assert [(d.dashboard_id, d.settings) for d in listed] == [("old", {})]
        warnings = [r for r in caplog.records if "malformed settings" in r.getMessage()]
        assert len(warnings) == (raw != "null")


class TestAccessControl:
    async def test_owner_sees_own_and_shared(self, store):
        d1 = store.create_dashboard("alice", "Alice One")
        d2 = store.create_dashboard("bob", "Bob Shared")
        store.set_permission(d2.dashboard_id, Permission.from_spec(allow_users=["alice"]))
        store.create_dashboard("bob", "Bob Private")

        accessible = store.list_accessible(_identity("alice"), default_allow=False)
        ids = {d.dashboard_id for d in accessible}
        assert d1.dashboard_id in ids
        assert d2.dashboard_id in ids
        assert len(accessible) == 2

    async def test_owned_sort_first(self, store):
        shared = store.create_dashboard("bob", "Shared")
        store.set_permission(shared.dashboard_id, Permission.from_spec(allow_groups=["eng"]))
        owned = store.create_dashboard("alice", "Owned")

        accessible = store.list_accessible(_identity("alice", groups=["eng"]))
        assert accessible[0].dashboard_id == owned.dashboard_id

    async def test_group_grant(self, store):
        d = store.create_dashboard("bob", "Finance Dash")
        store.set_permission(d.dashboard_id, Permission.from_spec(allow_groups=["finance"]))

        assert store.load_for_access(_identity("alice", groups=["finance"]), d.dashboard_id)
        assert store.load_for_access(_identity("alice", groups=["eng"]), d.dashboard_id) is None

    async def test_deny_wins(self, store):
        d = store.create_dashboard("bob", "Dash")
        store.set_permission(
            d.dashboard_id,
            Permission.from_spec(allow_groups=["finance"], deny_users=["alice"]),
        )
        assert (
            store.load_for_access(_identity("alice", groups=["finance"]), d.dashboard_id) is None
        )

    async def test_owner_always_accesses(self, store):
        d = store.create_dashboard("alice", "Dash")
        store.set_permission(d.dashboard_id, Permission.from_spec(allow_groups=["nobody"]))
        assert store.load_for_access(_identity("alice"), d.dashboard_id)

    async def test_default_deny_hides_unshared(self, store):
        d = store.create_dashboard("bob", "Private")
        assert (
            store.load_for_access(_identity("alice"), d.dashboard_id, default_allow=False) is None
        )

    async def test_default_allow_shows_unrestricted(self, store):
        d = store.create_dashboard("bob", "Open")
        assert store.load_for_access(_identity("alice"), d.dashboard_id, default_allow=True)

    async def test_can_administer_only_owner_without_admin_groups(self, store):
        d = store.create_dashboard("alice", "Dash")
        assert store.can_administer(_identity("alice"), d.dashboard_id)
        assert not store.can_administer(_identity("bob"), d.dashboard_id)

    async def test_can_administer_owner_with_admin_groups(self, store):
        d = store.create_dashboard("alice", "Dash")
        admins = frozenset({"admins"})
        assert store.can_administer(_identity("alice"), d.dashboard_id, admins)
        assert not store.can_administer(_identity("bob"), d.dashboard_id, admins)

    async def test_can_administer_admin_group(self, store):
        d = store.create_dashboard("alice", "Dash")
        admin = _identity("carol", groups=["admins"])
        assert store.can_administer(admin, d.dashboard_id, frozenset({"admins"}))

    async def test_can_administer_model_agrees_with_can_administer(self, store):
        d = store.create_dashboard("alice", "Dash")
        admins = frozenset({"admins"})
        for identity in (
            _identity("alice"),
            _identity("bob"),
            _identity("carol", groups=["admins"]),
        ):
            for groups in (frozenset(), admins):
                assert store.can_administer_model(identity, d, groups) == store.can_administer(
                    identity, d.dashboard_id, groups
                )


class TestItemPersistence:
    async def test_items_round_trip(self, store, sample_dashboard):
        store.save_dashboard(sample_dashboard)
        loaded = store.load_dashboard("user1", "d1")
        assert len(loaded.items) == 2
        item = loaded.items[0]
        assert item.instance_id == "n1"
        assert item.component_id == "Comp/selector"
        assert item.x == 100
        assert item.y == 200

    async def test_item_positions_preserved(self, store, sample_dashboard):
        store.save_dashboard(sample_dashboard)
        loaded = store.load_dashboard("user1", "d1")
        for original, loaded_item in zip(sample_dashboard.items, loaded.items, strict=True):
            assert original.x == loaded_item.x
            assert original.y == loaded_item.y

    async def test_item_config_preserved(self, store):
        dashboard = DashboardModel(
            dashboard_id="d4",
            user_id="user1",
            title="With config",
            items=[
                DashboardItem(
                    instance_id="n1",
                    component_id="X/comp",
                    config={"color": "blue", "threshold": 42},
                )
            ],
        )
        store.save_dashboard(dashboard)
        loaded = store.load_dashboard("user1", "d4")
        assert loaded.items[0].config == {"color": "blue", "threshold": 42}


class TestFindByTitle:
    async def test_prefers_own_dashboard(self, store):
        company = store.create_dashboard("admin", "Company Home")
        store.set_permission(company.dashboard_id, Permission.from_spec(allow_users=["alice"]))
        mallory = store.create_dashboard("mallory", "Company Home")
        store.set_permission(mallory.dashboard_id, Permission.from_spec(allow_users=["mallory"]))

        assert store.find_by_id_or_title("Company Home", _identity("admin")).owner == "admin"
        assert store.find_by_id_or_title("Company Home", _identity("mallory")).owner == "mallory"

    async def test_title_shared_by_several_owners_is_ambiguous(self, store, caplog, monkeypatch):
        monkeypatch.setattr(dashboard_store, "_AMBIGUOUS_TITLES", set())
        company = store.create_dashboard("admin", "Company Home")
        store.set_permission(company.dashboard_id, Permission.from_spec(allow_users=["alice"]))
        # A newer same-titled dashboard with default (open) sharing must not
        # become everyone else's home page.
        store.create_dashboard("mallory", "Company Home")

        with caplog.at_level(logging.ERROR, logger="panel_flowdash.dashboard_store"):
            assert store.find_by_id_or_title("Company Home", _identity("alice")) is None
        assert store.find_by_id_or_title("Company Home", _identity("eve")) is None
        assert "configure it by id" in caplog.text
        assert store.find_by_id_or_title(company.dashboard_id).owner == "admin"

    async def test_single_owner_title_resolves_to_an_accessible_dashboard(self, store):
        older = store.create_dashboard("admin", "Home")
        newer = store.create_dashboard("admin", "Home")
        store.set_permission(newer.dashboard_id, Permission.from_spec(allow_users=["admin"]))

        found = store.find_by_id_or_title("Home", _identity("alice"))
        assert found.dashboard_id == older.dashboard_id

    async def test_without_identity_returns_a_match(self, store):
        d = store.create_dashboard("admin", "Home")
        assert store.find_by_id_or_title("Home").dashboard_id == d.dashboard_id
        assert store.find_by_id_or_title(d.dashboard_id).dashboard_id == d.dashboard_id


class TestModelValidation:
    @pytest.mark.parametrize("key", ["dashboard_id", "user_id", "title"])
    @pytest.mark.parametrize("value", [["u"], None, 3])
    def test_from_dict_rejects_non_string_identity_fields(self, key, value):
        data = {"dashboard_id": "d", "user_id": "u", "title": "T", key: value}
        with pytest.raises(TypeError, match=key):
            DashboardModel.from_dict(data)


class TestSQLiteRobustness:
    @pytest.fixture
    def store(self, tmp_path):
        store = DashboardStore(tmp_path / "test.db")
        yield store
        store.close()

    def _insert_raw(self, store, **columns):
        names = ", ".join(columns)
        marks = ", ".join("?" * len(columns))
        with store._get_conn() as conn:
            conn.execute(
                f"INSERT INTO dashboards ({names}) VALUES ({marks})", tuple(columns.values())
            )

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
        store.save_dashboard(DashboardModel(dashboard_id="ok", user_id="u", title="OK"))
        self._insert_raw(store, **{"dashboard_id": "bad", "user_id": "u", "title": "T", **columns})

        with caplog.at_level(logging.WARNING, logger="panel_flowdash.dashboard_store"):
            for _ in range(2):
                assert [m.dashboard_id for m in store.list_dashboards("u")] == ["ok"]
                assert [m.dashboard_id for m in store.list_accessible(_identity("u"))] == ["ok"]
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
            store.create_dashboard("u", f"D{n}")
        store.list_dashboards("u")
        assert len(opened) == 1

        thread = threading.Thread(target=store.list_dashboards, args=("u",))
        thread.start()
        thread.join()
        assert len(opened) == 2
        assert len(store.list_dashboards("u")) == 5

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
            store.list_dashboards("u")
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
        store.create_dashboard("u", "D")
        parent_conn = store._local.conn
        real_pid = os.getpid()

        monkeypatch.setattr(os, "getpid", lambda: real_pid + 1)
        assert len(store.list_dashboards("u")) == 1
        child_conn = store._local.conn
        assert child_conn is not parent_conn
        store.close()

        assert not self._is_open(child_conn)
        assert self._is_open(parent_conn)

    @pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
    def test_real_fork_leaves_the_parents_connection_alone(self, store):
        store.create_dashboard("u", "D")
        parent_conn = store._local.conn
        read, write = os.pipe()
        with warnings.catch_warnings():
            # Python warns about forking a multi-threaded process.
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
        if pid == 0:
            status = 1
            try:
                ok = len(store.list_dashboards("u")) == 1 and store._local.conn is not parent_conn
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
        assert len(store.list_dashboards("u")) == 1
        assert store._local.conn is parent_conn

    def test_failed_write_rolls_back_on_the_shared_connection(self, store):
        store.save_dashboard(DashboardModel(dashboard_id="d1", user_id="u", title="T"))
        with pytest.raises(sqlite3.IntegrityError), store._get_conn() as conn:
            conn.execute("UPDATE dashboards SET title = 'changed' WHERE dashboard_id = 'd1'")
            conn.execute(
                "INSERT INTO dashboards (dashboard_id, user_id, title) VALUES ('d1', 'u', 'T')"
            )
        assert store.load_dashboard("u", "d1").title == "T"
