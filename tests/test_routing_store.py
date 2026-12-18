"""Placement must not grant access or depend on who edits an existing asset."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from panel_flowdash import (
    AssetModel,
    AssetStore,
    AssetStoreError,
    JSONFolderAssetStore,
    MemoryAssetStore,
    RoutingAssetStore,
)
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import recent_changes
from panel_flowdash.auth import AuthConfig, Identity, Permission
from panel_flowdash.command import main
from panel_flowdash.command.serve import _resolve_store
from panel_flowdash.database import database_config, stores
from panel_flowdash.lineage import lineage_index
from panel_flowdash.project import ProjectError, load_project, parse_project
from panel_flowdash.routing_store import project_store
from panel_flowdash.schedules import SCHEDULES_FILE, Schedule, ScheduleStore

RULES = [{"group": "admins", "store": "local"}, {"default": "team"}]
CONFIG = """\
stores:
  local: {type: json, path: ./local}
  team: {type: sqlite, path: data/team.db}
store_routing:
  - {group: admins, store: local}
  - {default: team}
"""


@pytest.fixture
def routed(tmp_path):
    path = tmp_path / "flowdash.yaml"
    path.write_text(CONFIG)
    store, _ = _resolve_store(None, tmp_path, None, project=load_project(path, lazy=True))
    yield store
    store.stores["team"].close()


def test_first_match_and_default():
    stores = {name: MemoryAssetStore() for name in ("local", "team", "other")}
    rules = [{"group": "ops", "store": "other"}, *RULES]
    groups = {"ana": ["admins", "ops"], "ben": ["admins"]}
    store = RoutingAssetStore(stores, rules, groups_for=lambda user: groups.get(user, ()))
    for user, target in [("ana", "other"), ("ben", "local"), ("cy", "team")]:
        model = store.create_asset(user, "Fleet")
        assert stores[target].get_asset(model.asset_id).owner == user
    store.save_asset(AssetModel(asset_id="seed", user_id="ana", title="Seed"))
    assert stores["other"].get_asset("seed").title == "Seed"


def test_session_routing_is_per_creator_not_editor(routed, tmp_path, monkeypatch):
    def session(user, groups=(), signed_in=True):
        identity = Identity(user, user if signed_in else None, groups=frozenset(groups))
        monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda config: identity)
        return FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=routed,
            auth_config=AuthConfig(admin_groups=frozenset({"ops"})),
        )

    monkeypatch.setenv("FLOWDASH_ADMINS", "dana@example.org")
    user = session("ana")
    admin = session("ben", ["ops"])
    named = session("dana@example.org")
    local = session("server", ["ops"], signed_in=False)
    model = user.store.create_asset("ana", "Fleet")
    asset_id = model.asset_id
    assert routed.store_name(admin.store.create_asset("ben", "Home").asset_id) == "local"
    assert routed.store_name(local.store.create_asset("server", "Home").asset_id) == "team"
    assert routed.store_name(asset_id) == "team"
    assert routed.store_name(named.store.create_asset("ana", "Copy").asset_id) == "local"
    assert recent_changes(user.store, 0) == recent_changes(admin.store, 0)
    assert lineage_index(user.store) is lineage_index(admin.store) is lineage_index(routed)
    assert admin.store.can_edit(admin._identity, asset_id, frozenset({"ops"}))
    model.title = "Sales"
    admin.store.save_asset(model)
    assert admin.store.rename_asset("ana", asset_id, "Forecast")
    assert admin.store.set_permission(asset_id, Permission(allow_users=frozenset({"cy"})))
    assert admin.store.set_owner(asset_id, "ben")
    admin.store.save_asset(admin.store.get_asset(asset_id))
    saved = routed.stores["team"].get_asset(asset_id)
    assert (saved.title, saved.owner, saved.permission.allow_users) == ("Forecast", "ben", {"cy"})
    assert routed.stores["local"].get_asset(asset_id) is None
    assert not admin.store.delete_asset("ana", asset_id)
    assert admin.store.delete_asset("ben", asset_id)
    assert routed.store_name(asset_id) is None


def test_index_merged_lookup_and_access(caplog):
    first, second = MemoryAssetStore(), MemoryAssetStore()
    old = second.create_asset("ana", "First")
    second.create_asset("cy", "Question", kind="chat")
    new = first.create_asset("ben", "Second")
    first.set_permission(new.asset_id, Permission(allow_users=frozenset({"ana"})))
    second.save_asset(AssetModel(asset_id=new.asset_id, user_id="ana", title="Shadow"))
    store = RoutingAssetStore({"local": first, "team": second}, RULES)
    assert new.asset_id in caplog.text and "duplicate" in caplog.text.lower()
    assert store.store_name(new.asset_id) == "local"
    assert len(store.all_assets()) == 3
    assert [m.title for m in store.all_assets("dashboard")] == ["Second", "First"]
    assert [m.title for m in store.list_assets("ana")] == ["First"]
    assert [m.title for m in store.list_accessible(Identity("ana"))] == ["First", "Second"]
    assert store.load_for_access(Identity("cy"), new.asset_id) is None
    assert store.find_by_id_or_title("First").asset_id == old.asset_id
    assert store.find_by_id_or_title(new.asset_id).owner == "ben"
    assert store.title_exists("ana", "First") and store.title_exists("ben", "Second")
    assert not store.title_exists("ana", "Shadow")
    assert not store.title_exists("ana", "First", exclude_id=old.asset_id)
    assert store.delete_asset("ben", new.asset_id)
    assert store.get_asset(new.asset_id).title == "Shadow"


def test_filtered_reads_use_store_queries(routed, monkeypatch):
    model = routed.create_asset("ana", "Sales")
    team = routed.stores["team"]
    exists = Mock(wraps=team.title_exists)
    monkeypatch.setattr(team, "title_exists", exists)
    monkeypatch.setattr(team, "_all_assets", lambda: pytest.fail("unfiltered scan"))
    assert routed.title_exists("ana", "Sales")
    exists.assert_called_once()
    assert routed.list_assets("ana") == [model]
    assert routed.list_accessible(Identity("ana")) == [model]
    assert routed.find_by_id_or_title("Sales") == model
    assert routed.load_asset("ana", model.asset_id) == model


def test_title_ambiguity_across_and_within_stores(routed):
    own = routed.create_asset("ana", "Home")
    routed.create_asset("ben", "Home")
    routed.stores["local"].create_asset("ben", "Home")
    assert routed.find_by_id_or_title("Home", Identity("ana")) == own
    assert routed.find_by_id_or_title("Home", Identity("cy")) is None


def test_save_does_not_block_reads_of_another_store(routed, monkeypatch):
    local = routed.stores["local"].create_asset("ben", "Local")
    team = routed.stores["team"]
    save = team.save_asset
    with ThreadPoolExecutor(max_workers=1) as pool:

        def save_while_reading(model):
            assert pool.submit(routed.get_asset, local.asset_id).result(timeout=3) == local
            save(model)

        monkeypatch.setattr(team, "save_asset", save_while_reading)
        routed.create_asset("ana", "Remote")


def test_cli_move_round_trip(routed, tmp_path):
    model = routed.create_asset("ana", "Plan", kind="report")
    aid = model.asset_id
    routed.append_history(aid, {"v": 1})
    routed.append_history(aid, {"v": 2})
    assert routed.rewrite_history(aid, lambda rows: rows[1:]) == [{"v": 2}]
    document = {"comments": [{"text": "Check"}]}
    routed.update_comments(aid, lambda _: document)
    assert not routed.delete_asset_unless_discussed("ana", aid, model.revision)
    schedule = routed.schedules.save(Schedule(aid, "ana", subscribers=["ana"]))
    routed.schedules.record({"schedule": schedule.id, "status": "sent", "asset": {"id": aid}})
    before = routed.schedules.get(schedule.id)
    with routed.stores["team"]._get_conn() as conn:
        conn.execute(
            "UPDATE assets SET created_at='2020-01-02 03:04:05', updated_at='2021-06-07 08:09:10'"
        )
    original = routed.get_asset(aid)
    for source, target in [("team", "local"), ("local", "team")]:
        main(["store", "move", aid, target, str(tmp_path)])
        old, new = routed.stores[source], routed.stores[target]
        assert old.get_asset(aid) is None
        assert not old.load_history(aid) and not old.load_comments(aid)
        moved = new.get_asset(aid)
        assert moved.to_dict() == model.to_dict()
        assert moved.created_at == original.created_at
        assert moved.updated_at == original.updated_at
        assert new.load_history(aid) == [{"v": 2}]
        assert new.load_comments(aid) == document
        assert routed.schedules.stores[source].get(schedule.id) is None
        assert routed.schedules.stores[target].get(schedule.id) == before
        assert routed.schedules.history(schedule.id)[0]["status"] == "sent"
        assert routed.get_asset(aid).owner == "ana"
    routed.delete_comments(aid)
    assert routed.delete_asset_unless_discussed("ana", aid, model.revision)
    assert routed.store_name(aid) is None


def test_move_preserves_revision_zero_from_legacy_files(routed):
    local = routed.stores["local"]
    (local.path / "plan.json").write_text('{"asset_id":"plan","title":"Plan","user_id":"ana"}')
    original = local.get_asset("plan")
    assert original.revision == 0
    for destination in ("team", "local"):
        routed.move("plan", destination)
        moved = routed.stores[destination].get_asset("plan")
        assert moved.revision == 0
        assert moved.updated_at == original.updated_at


def test_move_between_python_backends_preserves_recency(sql_database):
    from panel_flowdash.sql_store import SQLAssetStore

    local = MemoryAssetStore()
    model = local.create_asset("ana", "Sales")
    original = local.get_asset(model.asset_id)
    store = RoutingAssetStore({"local": local, "team": SQLAssetStore(sql_database)}, RULES)
    for destination in ("team", "local"):
        store.move(model.asset_id, destination)
        moved = store.get_asset(model.asset_id)
        assert moved.created_at == original.created_at
        assert moved.updated_at == original.updated_at


def test_move_refuses_a_store_that_loses_the_revision(routed, monkeypatch):
    model = routed.create_asset("ana", "Sales")
    routed.save_asset(model)
    target = routed.stores["local"]
    monkeypatch.setattr(target, "save_asset", target._write)
    with pytest.raises(AssetStoreError, match="Could not copy"):
        routed.move(model.asset_id, "local")
    assert routed.get_asset(model.asset_id).revision == model.revision
    assert target.get_asset(model.asset_id) is None


def test_python_store_with_a_schedule_file(tmp_path):
    assets = MemoryAssetStore()
    schedules = tmp_path / "schedules.json"
    router = RoutingAssetStore(
        {"custom": assets},
        [{"default": "custom"}],
        schedule_stores={"custom": ScheduleStore(schedules)},
    )
    model = router.create_asset("ana", "Sales")
    schedule = router.schedules.save(Schedule(model.asset_id, "ana", subscribers=["ana"]))
    assert ScheduleStore(schedules).get(schedule.id) == schedule


def test_save_discovers_an_external_move(routed):
    model = routed.create_asset("ana", "Fleet")
    other = RoutingAssetStore(routed.stores, RULES)
    other.move(model.asset_id, "local")
    assert routed.rename_asset("ana", model.asset_id, "Renamed")
    model = routed.get_asset(model.asset_id)
    model.title = "Forecast"
    routed.save_asset(model)
    assert routed.stores["team"].get_asset(model.asset_id) is None
    assert routed.stores["local"].get_asset(model.asset_id).title == "Forecast"


def test_move_from_a_python_project(tmp_path):
    (tmp_path / "__init__.py").write_text(
        "from panel_flowdash import JSONFolderAssetStore, RoutingAssetStore\n"
        "store = RoutingAssetStore({'a': JSONFolderAssetStore('a'), 'b': JSONFolderAssetStore('b')}, "
        "[{'default': 'a'}])\n"
    )
    source = JSONFolderAssetStore(tmp_path / "a")
    model = source.create_asset("ana", "Revenue")
    main(["store", "move", model.asset_id, "b", str(tmp_path)])
    assert source.get_asset(model.asset_id) is None
    assert JSONFolderAssetStore(tmp_path / "b").get_asset(model.asset_id).title == "Revenue"


@pytest.mark.parametrize("failure", ["history", "comments", "schedules", "delete", "after_delete"])
def test_failed_move_keeps_one_complete_copy(routed, monkeypatch, failure):
    model = routed.create_asset("ana", "Fleet")
    aid = model.asset_id
    routed.append_history(aid, {"v": 1})
    routed.update_comments(aid, lambda _: {"a": 1})
    schedule = routed.schedules.save(Schedule(aid, "ana", subscribers=["ana"]))
    old, new = routed.stores["team"], routed.stores["local"]
    delete = old.delete_asset

    def fail(*args):
        if failure == "after_delete":
            delete(*args)
        raise OSError("disk error")

    if failure in ("delete", "after_delete"):
        monkeypatch.setattr(old, "delete_asset", fail)
    elif failure == "schedules":
        monkeypatch.setattr(routed.schedules.stores["team"], "_write", fail)
    else:
        monkeypatch.setattr(
            new, "replace_history" if failure == "history" else "update_comments", fail
        )
    with pytest.raises(OSError, match="disk error"):
        routed.move(aid, "local")
    owner = "local" if failure == "after_delete" else "team"
    assert routed.store_name(aid) == owner
    assert sum(s.get_asset(aid) is not None for s in (old, new)) == 1
    assert routed.load_history(aid) == [{"v": 1}]
    assert routed.load_comments(aid) == {"a": 1}
    assert routed.schedules.stores[owner].get(schedule.id) == schedule


def test_move_refuses_collisions_and_unknown_names(routed):
    model = routed.create_asset("ana", "Fleet")
    with pytest.raises(AssetStoreError, match="unknown"):
        routed.move(model.asset_id, "unknown")
    routed.stores["local"].save_asset(model)
    with pytest.raises(AssetStoreError, match="more than one"):
        routed.move(model.asset_id, "team")


@pytest.mark.parametrize(
    ("config", "error"),
    [
        (CONFIG.replace("default: team", "default: missing"), "missing"),
        (CONFIG.replace("  - {default: team}", ""), "default"),
        (CONFIG.replace("path: ./local", "path: ''"), "path"),
        (CONFIG.replace("type: sqlite", "type: typo"), "type"),
        (CONFIG.replace("data/team.db", "local"), "same path"),
        (CONFIG.split("store_routing")[0], "store_routing"),
        ("store_routing: [{default: team}]", "stores"),
    ],
)
def test_invalid_routing(config, error, tmp_path):
    with pytest.raises(ProjectError, match=error):
        parse_project(config, tmp_path / "flowdash.yaml")


def test_bad_store_path(tmp_path):
    (tmp_path / "local").touch()
    with pytest.raises(ValueError, match="local"):
        project_store(parse_project(CONFIG, tmp_path / "flowdash.yaml"))


@pytest.mark.parametrize("source", ["yaml", "environment", "python"])
def test_routing_refuses_to_hide_database_assets(tmp_path, monkeypatch, source):
    pytest.importorskip("sqlalchemy")
    url = f"sqlite:///{tmp_path / 'main.db'}"
    database = database_config(url)
    main_store = stores(database)[0]
    model = main_store.create_asset("ana", "Existing")
    if source == "environment":
        monkeypatch.setenv("FLOWDASH_DATABASE_URL", url)
    config = CONFIG + (f"database: {url}\n" if source == "yaml" else "")
    project = parse_project(config, tmp_path / "flowdash.yaml")
    with pytest.raises(ValueError, match="database already contains assets"):
        if source == "python":
            FlowDashApp._without_session(registry={}, project=project, database_url=url)
        else:
            _resolve_store(None, tmp_path, None, database_config(None, project), project)
    assert main_store.get_asset(model.asset_id) == model


def test_project_schedules_follow_assets_when_enabling_routing(tmp_path):
    local = JSONFolderAssetStore(tmp_path / "local")
    model = local.create_asset("ana", "Report", kind="report")
    legacy = ScheduleStore(tmp_path / SCHEDULES_FILE)
    schedule = legacy.save(Schedule(model.asset_id, "ana", subscribers=["ana"]))
    legacy.record({"schedule": schedule.id, "status": "sent"})
    schedule = legacy.get(schedule.id)
    deliveries = legacy.history(schedule.id)
    current = ScheduleStore(local.path / SCHEDULES_FILE)
    other = current.save(Schedule(model.asset_id, "ben", subscribers=["ben"]))
    project = parse_project(CONFIG, tmp_path / "flowdash.yaml")
    router = project_store(project)
    assert router.schedules.get(schedule.id) == schedule
    assert current.get(schedule.id) == schedule
    assert current.get(other.id) == other
    assert current.history(schedule.id) == deliveries
    assert not legacy.path.exists()
    router.stores["team"].close()


def test_schedule_migration_failure_leaves_project_file_intact(tmp_path, monkeypatch):
    legacy = ScheduleStore(tmp_path / SCHEDULES_FILE)
    schedule = legacy.save(Schedule("plan", "ana", subscribers=["ana"]))
    project = parse_project(CONFIG, tmp_path / "flowdash.yaml")
    with monkeypatch.context() as patch:
        patch.setattr(ScheduleStore, "_write", Mock(side_effect=OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            project_store(project)
    assert legacy.get(schedule.id) == schedule
    router = project_store(project)
    assert router.schedules.get(schedule.id) == schedule
    router.stores["team"].close()


def test_python_router_warns_before_losing_schedules_to_memory(tmp_path, caplog):
    assets = MemoryAssetStore()
    model = assets.create_asset("ana", "Report", kind="report")
    legacy = ScheduleStore(tmp_path / SCHEDULES_FILE)
    schedule = legacy.save(Schedule(model.asset_id, "ana", subscribers=["ana"]))
    router = RoutingAssetStore({"custom": assets}, [{"default": "custom"}])
    FlowDashApp._without_session(registry={}, project_dir=tmp_path, store=router)
    assert str(legacy.path) in caplog.text
    assert legacy.get(schedule.id) == schedule


def test_main_database_still_holds_ledger_and_audit(tmp_path):
    pytest.importorskip("sqlalchemy")
    project = parse_project(CONFIG, tmp_path / "flowdash.yaml")
    app = FlowDashApp._without_session(
        registry={}, project=project, database_url=f"sqlite:///{tmp_path / 'main.db'}"
    )
    db_store, ledger, audit = app._database
    model = app.store.create_asset("ana", "Sales")
    assert db_store.get_asset(model.asset_id) is None
    assert app._usage_ledger() is ledger
    assert app._audit_trail() is audit
    app.store.stores["team"].close()


def test_python_project_and_single_store(tmp_path):
    project = parse_project(CONFIG, tmp_path / "flowdash.yaml")
    app = FlowDashApp._without_session(registry={}, project=project)
    second = FlowDashApp._without_session(
        registry={}, project=parse_project(CONFIG, tmp_path / "flowdash.yaml")
    )
    assert second.store is app.store
    assert second._schedule_store() is app._schedule_store()
    assert isinstance(app.store.stores["local"], JSONFolderAssetStore)
    assert app._schedule_store() is app.store.schedules
    assert app.store.stores["local"].path == tmp_path / "local"
    app.store.stores["team"].close()
    single, _ = _resolve_store(None, tmp_path, None, project=parse_project("{}"))
    assert isinstance(single, AssetStore)
    single.close()
