"""Place new assets by group and look up existing assets by id across named stores."""

from __future__ import annotations

import copy
import hashlib
import logging
import os
import sqlite3
import threading
import weakref
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from panel_flowdash.asset_store import (
    DASHBOARD_KIND,
    DEFAULT_DB_NAME,
    AssetModel,
    AssetStore,
    AssetStoreError,
    BaseAssetStore,
    changed,
    shared_store,
)
from panel_flowdash.auth import ANONYMOUS_USER
from panel_flowdash.database import DatabaseConfig, database_config, stores as database_stores
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.object_store import ObjectAssetStore, _file_path
from panel_flowdash.project import (
    Project,
    SectionError,
    expand_env,
    host_storage,
    refuse_host_storage,
    register_section,
    resolve_project,
)
from panel_flowdash.schedules import HISTORY_SIZE, SCHEDULES_FILE, ScheduleStore

logger = logging.getLogger(__name__)

_routers: dict[tuple, RoutingAssetStore] = {}
_routers_lock = threading.Lock()


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _validate_rules(rules, stores):
    if (
        not isinstance(rules, list)
        or not rules
        or not isinstance(rules[-1], dict)
        or "default" not in rules[-1]
    ):
        raise SectionError("`store_routing` needs a final `default` rule.")
    for i, rule in enumerate(rules):
        keys = {"default"} if i == len(rules) - 1 else {"group", "store"}
        if not isinstance(rule, dict) or set(rule) != keys or not all(map(_text, rule.values())):
            raise SectionError("Use `group` and `store`, then one final `default`.", (i,))
        name = rule.get("store", rule.get("default"))
        if name not in stores:
            raise SectionError(f"Unknown store {name!r} in `store_routing`.", (i,))


def _load_rules(section):
    stores = section.project.raw("stores")
    if not isinstance(stores, dict):
        raise SectionError("`store_routing` requires `stores`.")
    _validate_rules(section.value, stores)
    return section.value


def _load_stores(section):
    if "store_routing" not in section.project:
        raise SectionError("`stores` requires `store_routing`.")
    if not isinstance(section.value, dict) or not section.value:
        raise SectionError("`stores` must map names to store configurations.")
    paths = set()
    for name, spec in section.value.items():
        if not _text(name) or not isinstance(spec, dict):
            raise SectionError("Give each named store a name and configuration.", (name,))
        if spec.get("type") == "object":
            if not _text(spec.get("url")):
                raise SectionError("Give an object store a `url` instead of a `path`.", (name,))
            for key in spec.keys() - {"type", "url", "last_writer_wins"}:
                raise SectionError(f"Unknown object store option {key!r}.", (name, key))
            if not isinstance(spec.get("last_writer_wins", False), bool):
                raise SectionError("Use true or false for last_writer_wins.", (name,))
            continue
        if set(spec) != {"type", "path"}:
            raise SectionError("Give each named store a `type` and a `path`.", (name,))
        if spec["type"] not in ("json", "sqlite"):
            raise SectionError(
                "Store `type` must be `json`, `sqlite` or `object`.", (name, "type")
            )
        if not _text(spec["path"]):
            raise SectionError("Store `path` must be non-empty text.", (name, "path"))
        if Path(spec["path"]) in paths:
            raise SectionError("Two stores cannot use the same path.", (name, "path"))
        paths.add(Path(spec["path"]))
    return section.value


register_section(
    "stores",
    _load_stores,
    title="Asset stores",
    group="App",
    description="Named JSON folders, SQLite files and object stores for assets.",
    schema={
        "type": "object",
        "additionalProperties": {
            "type": "object",
            "required": ["type"],
            "oneOf": [
                {
                    "properties": {"type": {"enum": ["json", "sqlite"]}},
                    "required": ["path"],
                    "not": {"anyOf": [{"required": ["url"]}, {"required": ["last_writer_wins"]}]},
                },
                {
                    "properties": {"type": {"const": "object"}},
                    "required": ["url"],
                    "not": {"required": ["path"]},
                },
            ],
            "additionalProperties": False,
            "properties": {
                "type": {
                    "type": "string",
                    "enum": ["json", "sqlite", "object"],
                    "description": "Choose a JSON folder, SQLite database or object store.",
                },
                "url": {
                    "type": "string",
                    "description": "The bucket or container URL and optional prefix.",
                },
                "last_writer_wins": {
                    "type": "boolean",
                    "description": "Allow a single writer on a filesystem without conditional updates.",
                },
                "path": {
                    "type": "string",
                    "description": "The folder or database file, relative to the project file unless absolute.",
                },
            },
        },
    },
)
register_section(
    "store_routing",
    _load_rules,
    title="Asset routing",
    group="App",
    description="The first matching group selects the store of a new asset.",
    schema={
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "group": {
                    "type": "string",
                    "description": "Match creators in this group. Signed-in admins also match `admins`.",
                },
                "store": {
                    "type": "string",
                    "description": "The named store for new assets when this group matches.",
                },
                "default": {
                    "type": "string",
                    "description": "The final rule names the store for unmatched or anonymous creators.",
                },
            },
            "oneOf": [{"required": ["group", "store"]}, {"required": ["default"]}],
        },
    },
)


def project_store(
    project: Project | None,
    database: DatabaseConfig | None = None,
    *,
    project_dir: str | os.PathLike | None = None,
) -> RoutingAssetStore | None:
    """Share one router per process, resolved store configuration and routing order."""
    if project is None:
        return None
    specs = project.get("stores")
    rules = project.get("store_routing")
    if specs is None:
        return None
    project, base = resolve_project(project, project_dir)
    if host_storage(base) is not None:
        refuse_host_storage(project)
    directory = base or Path.cwd()
    database = database or database_config(project=project, project_dir=base)
    resolved = []
    paths = set()
    for name, spec in specs.items():
        try:
            if spec["type"] == "object":
                path = expand_env(spec["url"], directory=base).rstrip("/")
                location = path
                if path.startswith("file://"):
                    local = _file_path(path)
                    location = (directory / local).resolve()
                    if base is not None and not local.is_absolute():
                        path = location.as_uri()
            else:
                raw = expand_env(spec["path"], directory=base)
                if not raw.strip():
                    raise ValueError("empty path")
                path = location = (directory / Path(raw).expanduser()).resolve()
            if location in paths:
                raise ValueError("two stores use the same path or URL")
            paths.add(location)
            resolved.append((name, spec["type"], path, spec.get("last_writer_wins", False)))
        except (ValueError, OSError) as exc:
            raise ValueError(f"Cannot open store {name!r}: {exc}") from exc
    order = tuple((rule.get("group"), rule.get("store", rule.get("default"))) for rule in rules)
    key = (os.getpid(), directory, tuple(resolved), order, database)
    with _routers_lock:
        if key in _routers:
            return _routers[key]
        if database is not None and database_stores(database)[0].has_assets():
            raise ValueError(
                "The configured database already contains assets. Remove `stores` and "
                "`store_routing` to keep using them."
            )
        stores: dict[str, BaseAssetStore] = {}
        schedules = {}
        for name, kind, path, last_writer_wins in resolved:
            try:
                if kind == "object":
                    stores[name] = ObjectAssetStore(path, last_writer_wins=last_writer_wins)
                    # Schedules use local file locks. Key them by URL so a store rename
                    # keeps its schedules and a different bucket doesn't inherit them.
                    digest = hashlib.sha256(path.encode()).hexdigest()[:16]
                    schedules[name] = ScheduleStore(
                        directory / SCHEDULES_FILE.with_name(f"{digest}.schedules.json")
                    )
                elif kind == "json":
                    stores[name] = JSONFolderAssetStore(path)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    stores[name] = AssetStore(path)
            except (ImportError, ValueError, OSError, sqlite3.Error) as exc:
                raise ValueError(f"Cannot open store {name!r}: {exc}") from exc
        router = RoutingAssetStore(stores, rules, schedule_stores=schedules)
        if base is not None:
            router.schedules.migrate(directory)
        _routers[key] = router
        return router


def _schedule_path(store):
    if isinstance(store, JSONFolderAssetStore):
        return store.path / SCHEDULES_FILE
    if isinstance(store, AssetStore) and store._db_path != ":memory:":
        path = Path(store._db_path)
        if path.name == DEFAULT_DB_NAME:
            return path.parent / SCHEDULES_FILE
        return (path.parent / SCHEDULES_FILE).with_name(path.name + ".schedules.json")
    return None


def _copy_asset(source, target, model):
    aid = model.asset_id
    history = source.load_history(aid)
    comments = source.load_comments(aid)
    # Built-in stores increment the revision even on an insert.
    incoming = copy.deepcopy(model)
    if incoming.revision:
        incoming.revision -= 1
    target.save_asset(incoming)
    target._restore_metadata(model)
    target.replace_history(aid, history)
    if comments:
        target.update_comments(aid, lambda _: comments)
    saved = target.get_asset(aid)
    if (
        saved is None
        or saved.to_dict() != model.to_dict()
        or target.load_history(aid) != history
        or target.load_comments(aid) != comments
    ):
        raise AssetStoreError(f"Could not copy all of asset {aid!r}.")


class RoutingAssetStore(BaseAssetStore):
    """One asset namespace, with ordered ``store_routing`` rules for new assets only.

    Pass named ``stores`` and a list of ``{group, store}`` mappings ending
    in ``{default: name}``. Outside FlowDashApp, supply ``groups_for`` to
    look up a creator's groups by user id, or all creates use the default.
    The inherited ``create_asset`` gives even JSON assets random ids.
    Supply ``schedule_stores`` for backends without a local path to keep
    their schedules across restarts.
    """

    def __init__(
        self,
        stores: Mapping[str, BaseAssetStore],
        store_routing: list[dict[str, str]],
        *,
        groups_for: Callable[[str], Iterable[str]] | None = None,
        schedule_stores: Mapping[str, ScheduleStore] | None = None,
    ):
        if (
            not isinstance(stores, Mapping)
            or not stores
            or any(not _text(k) or not isinstance(v, BaseAssetStore) for k, v in stores.items())
        ):
            raise ValueError("`stores` must map names to BaseAssetStore instances.")
        if len(set(map(id, stores.values()))) != len(stores):
            raise ValueError("Give each store just one name.")
        _validate_rules(store_routing, stores)
        self.stores = dict(stores)
        self._rules = [(r["group"], r["store"]) for r in store_routing[:-1]]
        self._default = store_routing[-1]["default"]
        self._groups_for = groups_for
        self._lock = threading.Lock()
        self._asset_locks = weakref.WeakValueDictionary()
        self._index: dict[str, str] = {}
        self._shadowed: set[str] = set()
        for name, store in self.stores.items():
            for model in store.all_assets():
                aid = model.asset_id
                owner = self._index.setdefault(aid, name)
                if owner != name:
                    self._shadowed.add(name)
                    logger.warning(
                        "Duplicate asset id %r in %s and %s; using %s", aid, owner, name, owner
                    )
        self.schedules = _RoutingSchedules(self, schedule_stores or {})

    def for_session(self, groups_for):
        """Bind only the creator lookup to this session, sharing stores, index and locks."""
        session = copy.copy(self)
        session._groups_for = groups_for
        session._shared_store = shared_store(self)
        return session

    def _destination(self, user_id):
        if self._groups_for and user_id and user_id != ANONYMOUS_USER:
            groups = set(self._groups_for(user_id))
            for group, name in self._rules:
                if group in groups:
                    return name
        return self._default

    def _merge(self, query):
        models = []
        for name, store in self.stores.items():
            for model in query(store):
                aid = model.asset_id
                if self._index.get(aid) != name:
                    # A shadowed id, or a create or move in another process.
                    self._load_any(aid)
                    if self._index.get(aid) != name:
                        continue
                models.append(model)

        def recency(model):
            edited = model.updated_at or datetime.min
            return edited if edited.tzinfo else edited.replace(tzinfo=UTC)

        return sorted(models, key=recency, reverse=True)

    def _all_assets(self):
        return self.all_assets()

    def all_assets(self, kind=None):
        return self._merge(lambda store: store.all_assets(kind))

    def list_assets(self, user_id, kind=DASHBOARD_KIND):
        return self._merge(lambda store: store.list_assets(user_id, kind))

    def title_exists(self, user_id, title, exclude_id=None, kind=DASHBOARD_KIND):
        for name, store in self.stores.items():
            if not store.title_exists(user_id, title, exclude_id, kind):
                continue
            if name not in self._shadowed or any(
                m.title == title
                and m.asset_id != exclude_id
                and self.store_name(m.asset_id) == name
                for m in store.list_assets(user_id, kind)
            ):
                return True
        return False

    def _titled(self, title):
        return self._merge(lambda store: store._titled(title))

    def _asset_lock(self, asset_id):
        # Serialize placement of the same id without blocking unrelated store I/O.
        with self._lock:
            return self._asset_locks.setdefault(asset_id, threading.RLock())

    def _locate(self, asset_id):
        # An id may be new to this process, or another process may have moved it.
        cached = self._index.get(asset_id)
        if cached is not None:
            model = self.stores[cached].get_asset(asset_id)
            if model is not None:
                return model
            del self._index[asset_id]
        for name, store in self.stores.items():
            if name != cached and (model := store.get_asset(asset_id)) is not None:
                self._index[asset_id] = name
                return model
        return None

    def store_name(self, asset_id: str) -> str | None:
        """Return the owning store, discovering assets another process created."""
        with self._asset_lock(asset_id):
            self._locate(asset_id)
            return self._index.get(asset_id)

    def _store(self, asset_id):
        return self.stores.get(self.store_name(asset_id))

    def _load_any(self, asset_id):
        with self._asset_lock(asset_id):
            return self._locate(asset_id)

    def save_asset(self, dashboard: AssetModel) -> None:
        aid = dashboard.asset_id
        with self._asset_lock(aid):
            self._locate(aid)
            name = self._index.get(aid) or self._destination(dashboard.user_id)
            self.stores[name].save_asset(dashboard)
            self._index[aid] = name

    def _delete(self, asset_id, delete):
        with self._asset_lock(asset_id):
            store = self._store(asset_id)
            if store is None or not delete(store):
                return False
            self._index.pop(asset_id, None)
            return True

    def delete_asset(self, user_id, asset_id):
        return self._delete(asset_id, lambda store: store.delete_asset(user_id, asset_id))

    def delete_asset_unless_discussed(self, user_id, asset_id, expected_revision=None):
        deleted = self._delete(
            asset_id,
            lambda store: store.delete_asset_unless_discussed(
                user_id, asset_id, expected_revision
            ),
        )
        if deleted:
            changed(self, asset_id)
        return deleted

    def rename_asset(self, user_id, asset_id, new_title):
        with self._asset_lock(asset_id):
            store = self._store(asset_id)
            return store is not None and store.rename_asset(user_id, asset_id, new_title)

    def set_permission(self, asset_id, permission):
        with self._asset_lock(asset_id):
            store = self._store(asset_id)
            return store is not None and store.set_permission(asset_id, permission)

    def set_owner(self, asset_id, owner):
        with self._asset_lock(asset_id):
            store = self._store(asset_id)
            return store is not None and store.set_owner(asset_id, owner)

    def guessable_id(self, asset_id):
        store = self._store(asset_id)
        return store is None or store.guessable_id(asset_id)

    def can_administer_model(self, identity, dashboard, admin_groups=frozenset()):
        store = self._store(dashboard.asset_id)
        return store is not None and store.can_administer_model(identity, dashboard, admin_groups)

    def can_edit_model(self, identity, dashboard, admin_groups=frozenset()):
        store = self._store(dashboard.asset_id)
        return store is not None and store.can_edit_model(identity, dashboard, admin_groups)

    def load_history(self, asset_id):
        store = self._store(asset_id)
        return store.load_history(asset_id) if store else []

    def append_history(self, asset_id, record):
        with self._asset_lock(asset_id):
            if store := self._store(asset_id):
                store.append_history(asset_id, record)

    def replace_history(self, asset_id, records):
        with self._asset_lock(asset_id):
            if store := self._store(asset_id):
                store.replace_history(asset_id, records)

    def rewrite_history(self, asset_id, rewrite):
        with self._asset_lock(asset_id):
            store = self._store(asset_id)
            return store.rewrite_history(asset_id, rewrite) if store else []

    def delete_history(self, asset_id):
        with self._asset_lock(asset_id):
            if store := self._store(asset_id):
                store.delete_history(asset_id)

    def load_comments(self, asset_id):
        store = self._store(asset_id)
        return store.load_comments(asset_id) if store else {}

    def update_comments(self, asset_id, change):
        with self._asset_lock(asset_id):
            if store := self._store(asset_id):
                return store.update_comments(asset_id, change)
            return None

    def delete_comments(self, asset_id):
        with self._asset_lock(asset_id):
            if store := self._store(asset_id):
                store.delete_comments(asset_id)

    def move(self, asset_id: str, destination: str) -> None:
        """Copy and verify an asset before deleting the original. Stop other writers first."""
        if destination not in self.stores:
            raise AssetStoreError(f"Unknown store {destination!r}.")
        with self.schedules._lock(), self._asset_lock(asset_id):
            owners = {
                name: m
                for name, store in self.stores.items()
                if (m := store.get_asset(asset_id)) is not None
            }
            if not owners:
                raise AssetStoreError(f"No asset with id {asset_id!r}.")
            if len(owners) > 1:
                raise AssetStoreError(f"Asset {asset_id!r} exists in more than one store.")
            origin, model = owners.popitem()
            if origin == destination:
                return
            source, target = self.stores[origin], self.stores[destination]
            schedules = self.schedules._read()
            try:
                _copy_asset(source, target, model)
                self._index[asset_id] = destination
                self.schedules._write(schedules)
                if not source.delete_asset(model.user_id, asset_id):
                    raise AssetStoreError(f"Could not remove asset {asset_id!r} from {origin!r}.")
            except BaseException as exc:
                # JSON deletion can fail removing a sidecar after unlinking the model.
                if source.get_asset(asset_id) is not None:
                    self._index[asset_id] = origin
                    if target.get_asset(asset_id) is not None and not target.delete_asset(
                        model.user_id, asset_id
                    ):
                        raise AssetStoreError(
                            f"Could not roll back asset {asset_id!r} in {destination!r}."
                        ) from exc
                    self.schedules._write(schedules)
                raise
            finally:
                changed(self, asset_id)


class _RoutingSchedules(ScheduleStore):
    """Run ScheduleStore's check-and-update operations under the constituent file locks."""

    def __init__(self, assets, schedule_stores):
        super().__init__()
        self.assets = assets
        if unknown := schedule_stores.keys() - assets.stores.keys():
            raise ValueError(f"Unknown stores for schedules: {sorted(unknown)}")
        self.stores = {
            name: schedule_stores.get(name) or ScheduleStore(_schedule_path(store))
            for name, store in assets.stores.items()
        }
        paths = [store.path.resolve() for store in self.stores.values() if store.path]
        if len(set(paths)) != len(paths):
            raise ValueError(
                "Two stores would use the same path for schedules. Use separate folders."
            )

    def migrate(self, directory: Path) -> None:
        """Split the single-store project file once, keeping newer routed schedules."""
        path = directory / SCHEDULES_FILE
        if not path.is_file() or any(
            s.path and s.path.resolve() == path.resolve() for s in self.stores.values()
        ):
            return
        if any(s.path is None for s in self.stores.values()):
            logger.warning(
                "Not loading schedules from %s. Configure persistent schedule_stores for all named stores.",
                path,
            )
            return
        legacy = ScheduleStore(path)
        with self._lock(legacy):
            old = legacy._read()
            if not old:
                return
            data = self._read()
            data["schedules"] = {**old.get("schedules", {}), **data["schedules"]}
            deliveries = data["deliveries"]
            deliveries.extend(d for d in old.get("deliveries", []) if d not in deliveries)
            deliveries.sort(key=lambda d: d.get("at") or "")
            self._write(data)
            path.unlink()

    @contextmanager
    def _lock(self, *extra):
        with ExitStack() as stack:
            for store in sorted((*self.stores.values(), *extra), key=lambda s: str(s.path)):
                stack.enter_context(store._lock())
            yield

    def _read(self):
        schedules, deliveries = {}, []
        for store in self.stores.values():
            data = store._read()
            schedules.update(data.get("schedules", {}))
            deliveries.extend(data.get("deliveries", []))
        deliveries.sort(key=lambda d: d.get("at") or "")
        return {"schedules": schedules, "deliveries": deliveries}

    def _write(self, data):
        parts = {name: {"schedules": {}, "deliveries": []} for name in self.stores}
        owners = {}
        for sid, schedule in data.get("schedules", {}).items():
            name = self.assets.store_name(schedule["asset_id"]) or self.assets._default
            parts[name]["schedules"][sid] = schedule
            owners[sid] = name
        for delivery in data.get("deliveries", []):
            name = owners.get(delivery.get("schedule"))
            if name is None:
                name = self.assets.store_name((delivery.get("asset") or {}).get("id", ""))
            parts[name or self.assets._default]["deliveries"].append(delivery)
        with ExitStack() as rollback:
            for name, store in self.stores.items():
                original = store._read()
                part = parts[name]
                part["deliveries"] = part["deliveries"][-HISTORY_SIZE:]
                if (
                    original.get("schedules", {}) != part["schedules"]
                    or original.get("deliveries", []) != part["deliveries"]
                ):
                    store._write(part)
                    rollback.callback(store._write, original)
            rollback.pop_all()
