"""Lineage across assets: what each dashboard, report and chat reads, and what uses each thing.

Nothing new is stored. The index is derived from the stored asset models
when it is first asked for and kept per store. When the store saves,
deletes, renames or re-owns an asset only that asset is read again; every
asset is, after :data:`MAX_AGE` seconds (for saves made by another process
sharing the store) or a change naming no asset. What an asset reads:

- **Sources and tables**: each node names the data it reads. FlowDash knows
  no data model of its own, so by default a node reads the ``source`` and
  ``table`` strings of its config; a host app with its own (Lumen's SQL
  nodes name their tables in a query, say) gives
  ``FlowDashApp.lineage_reads``, a :data:`ReadsHook`, instead. A node that
  reads a table, and every node downstream of it along the edges, uses it.
- **Components**: the component of each node, under its current id when it
  was saved under a former one (see :func:`lineage_index`).
- **Assets**: the asset it was made from (a standalone report's dashboard)
  and the chats whose answers were added to it.

:class:`LineageIndex` answers both directions, and :meth:`LineageIndex.dependents`
gives the :class:`Dependents` a "what breaks" dialog lists before a source,
table, component or asset is removed or renamed. Chats are private, so
:meth:`Dependents.visible_to` names only those of the person asking and
counts the others.
"""

from __future__ import annotations

import logging
import threading
import time
import typing as t
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    REPORT_KIND,
    AssetModel,
    BaseAssetStore,
    changed,
    recent_changes,
)

if t.TYPE_CHECKING:
    from panel_flowdash.auth import Identity

__all__ = [
    "AssetReads",
    "AssetUse",
    "DataRead",
    "Dependents",
    "LineageIndex",
    "ReadsHook",
    "config_reads",
    "invalidate",
    "lineage_index",
]

logger = logging.getLogger(__name__)

#: Seconds an index is kept even without a save in this process, for stores
#: another process writes to as well.
MAX_AGE = 60.0

#: The chat setting recording which dashboard each added answer went to, see
#: ``panel_flowdash.agent.exploration``.
_ADDED_SETTING = "added_answers"

_NOUNS = {DASHBOARD_KIND: "dashboard", REPORT_KIND: "report", CHAT_KIND: "chat"}


@dataclass(frozen=True)
class DataRead:
    """A table, or a whole source when *table* is None, that node *node* of an asset reads."""

    source: str
    table: str | None = None
    node: str | None = None


#: Called with a stored asset, returns what its nodes read: `DataRead` objects,
#: ``(source, table)`` or ``(source, table, node)`` tuples, or source names.
ReadsHook = Callable[[AssetModel], Iterable[t.Any]]


def config_reads(model: AssetModel) -> list[DataRead]:
    """Return what the nodes of *model* read by the ``source`` and ``table`` strings of their config."""
    reads = []
    for item in model.items:
        source = item.config.get("source")
        if isinstance(source, str) and source:
            table = item.config.get("table")
            reads.append(
                DataRead(
                    source, table if isinstance(table, str) and table else None, item.instance_id
                )
            )
    return reads


def _as_read(value: t.Any) -> DataRead | None:
    if isinstance(value, DataRead):
        return value
    if isinstance(value, str):
        return DataRead(value) if value else None
    if isinstance(value, tuple | list) and 1 <= len(value) <= 3 and isinstance(value[0], str):
        source, table, node = (*value, None, None)[:3]
        return DataRead(
            source,
            table if isinstance(table, str) and table else None,
            node if isinstance(node, str) else None,
        )
    return None


@dataclass(frozen=True)
class AssetUse:
    """An asset that uses something, with the names of its nodes that do (empty for the whole asset)."""

    asset_id: str
    title: str
    kind: str = DASHBOARD_KIND
    owner: str = ""
    nodes: tuple[str, ...] = ()

    @property
    def noun(self) -> str:
        return _NOUNS.get(self.kind, self.kind)


@dataclass(frozen=True)
class AssetReads:
    """What one asset reads: its sources, tables (by source), components and the assets it came from."""

    asset_id: str
    title: str
    kind: str
    owner: str
    #: Every source it reads, whole or through a table, sorted.
    sources: tuple[str, ...] = ()
    #: ``(source, table)`` pairs, sorted.
    tables: tuple[tuple[str, str], ...] = ()
    components: tuple[str, ...] = ()
    #: The asset it was made from, e.g. the dashboard of a standalone report.
    made_from: str | None = None
    #: The chats whose answers were added to it.
    fed_by: tuple[str, ...] = ()
    #: Node names using each source, table and component, keyed
    #: ``("source", name)``, ``("table", (source, table))`` and ``("component", id)``.
    nodes: Mapping[tuple[str, t.Any], tuple[str, ...]] = field(default_factory=dict)

    def use(self, key: tuple[str, t.Any] | None = None) -> AssetUse:
        nodes = self.nodes.get(key, ()) if key is not None else ()
        return AssetUse(self.asset_id, self.title, self.kind, self.owner, nodes)


@dataclass(frozen=True)
class Dependents:
    """What uses one thing, as a "what breaks" dialog lists it."""

    #: ``"source"``, ``"table"``, ``"component"`` or ``"asset"``.
    kind: str
    #: The source name, ``(source, table)``, component id or asset id.
    key: t.Any
    uses: tuple[AssetUse, ...] = ()

    def __bool__(self) -> bool:
        """Whether anything uses it."""
        return bool(self.uses)

    def __len__(self) -> int:
        """How many assets use it."""
        return len(self.uses)

    def of_kind(self, kind: str) -> list[AssetUse]:
        return [use for use in self.uses if use.kind == kind]

    def visible_to(
        self,
        identity: Identity | None,
        *,
        default_allow: bool = True,
        store: BaseAssetStore | None = None,
    ) -> tuple[list[AssetUse], int]:
        """Return the uses *identity* may see by name, and how many others there are.

        Chats are named only to their owner. With *store*, dashboards and
        reports are named only when *identity* may view them; without it
        (an admin's view) all of them are.
        """
        shown, hidden = [], 0
        user = getattr(identity, "user", None)
        for use in self.uses:
            if use.kind == CHAT_KIND:
                visible = user is not None and use.owner == user
            elif store is None or identity is None:
                visible = True
            else:
                visible = (
                    store.load_for_access(identity, use.asset_id, default_allow=default_allow)
                    is not None
                )
            if visible:
                shown.append(use)
            else:
                hidden += 1
        return shown, hidden


def _downstream(model: AssetModel, start: Iterable[str]) -> list[str]:
    """Return the instance ids of *start* and every node fed by them along the edges, in item order."""
    targets: dict[str, list[str]] = {}
    for edge in model.edges:
        targets.setdefault(edge.source, []).append(edge.target)
    seen = set()
    stack = list(start)
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        stack.extend(targets.get(node, ()))
    return [item.instance_id for item in model.items if item.instance_id in seen]


def asset_reads(
    model: AssetModel,
    reads: ReadsHook | None = None,
    aliases: Mapping[str, str] | None = None,
) -> AssetReads:
    """Work out what *model* reads; see the module docstring."""
    from panel_flowdash.agent.yaml_format import node_names

    names = node_names({"instance_id": item.instance_id} for item in model.items)
    aliases = aliases or {}
    try:
        found = [r for r in map(_as_read, (reads or config_reads)(model)) if r is not None]
    except Exception:
        logger.exception("Could not read what the asset %r reads", model.asset_id)
        found = []
    readers: dict[tuple[str, t.Any], set[str]] = {}
    whole: set[tuple[str, t.Any]] = set()
    for read in found:
        keys = [("source", read.source)]
        if read.table is not None:
            keys.append(("table", (read.source, read.table)))
        for key in keys:
            readers.setdefault(key, set())
            if read.node is None:
                whole.add(key)
            else:
                readers[key].add(read.node)
    nodes: dict[tuple[str, t.Any], tuple[str, ...]] = {}
    for key, start in readers.items():
        affected = [] if key in whole and not start else _downstream(model, start)
        nodes[key] = tuple(names.get(iid, iid) for iid in affected)
    components: dict[str, list[str]] = {}
    for item in model.items:
        cid = aliases.get(item.component_id, item.component_id)
        components.setdefault(cid, []).append(names.get(item.instance_id, item.instance_id))
    for cid, ids in components.items():
        nodes[("component", cid)] = tuple(ids)
    return AssetReads(
        asset_id=model.asset_id,
        title=model.title,
        kind=model.kind,
        owner=model.user_id,
        sources=tuple(sorted(name for kind, name in readers if kind == "source")),
        tables=tuple(sorted(key for kind, key in readers if kind == "table")),
        components=tuple(sorted(components)),
        made_from=model.source,
        nodes=nodes,
    )


def _added_to(model: AssetModel) -> set[str]:
    """Return the ids of the assets a chat's answers were added to."""
    added = model.settings.get(_ADDED_SETTING) if model.kind == CHAT_KIND else None
    if not isinstance(added, Mapping):
        return set()
    return {
        asset_id
        for nodes in added.values()
        if isinstance(nodes, Mapping)
        for asset_id in nodes.values()
        if isinstance(asset_id, str)
    }


class LineageIndex:
    """What every asset of one store reads and what uses each source, table, component and asset.

    Get the shared one with :func:`lineage_index`. Methods are thread-safe;
    the index is built on first use and again after the store changes.
    """

    def __init__(
        self,
        store: BaseAssetStore,
        reads: ReadsHook | None = None,
        aliases: Mapping[str, str] | None = None,
    ):
        self._store = weakref.ref(store)
        self._hook: Callable[[], ReadsHook | None] = lambda: reads
        self.aliases = dict(aliases or {})
        self._lock = threading.RLock()
        self._built: tuple[int, float] | None = None
        self._models: dict[str, AssetModel] = {}
        self._assets: dict[str, AssetReads] = {}
        self._memo: dict[str, tuple[t.Any, AssetReads]] = {}
        self._used: dict[tuple[str, t.Any], list[AssetUse]] = {}

    @property
    def store(self) -> BaseAssetStore | None:
        return self._store()

    @property
    def reads_hook(self) -> ReadsHook | None:
        """The hook saying what each asset reads, or None for :func:`config_reads`."""
        return self._hook()

    def invalidate(self) -> None:
        """Forget the index, so the next question builds it again from the store."""
        with self._lock:
            self._built = None

    def _fresh(self) -> None:
        store = self.store
        if store is None:
            return
        with self._lock:
            built = self._built
            if built is not None and time.monotonic() - built[1] < MAX_AGE:
                generation, ids = recent_changes(store, built[0])
                if generation == built[0]:
                    return
                if ids is not None and self._reload(store, ids):
                    self._built = (generation, built[1])
                    return
            generation = recent_changes(store, 0)[0]
            try:
                models = store.all_assets()
            except Exception:
                logger.exception("Could not list the assets for their lineage")
                models = []
            self._models = {model.asset_id: model for model in models}
            self._build(models)
            self._built = (generation, time.monotonic())

    def _reload(self, store: BaseAssetStore, asset_ids: set[str]) -> bool:
        """Read just the assets *asset_ids* again and rebuild from them; False when that fails."""
        try:
            loaded = {asset_id: store._load_any(asset_id) for asset_id in asset_ids}
        except Exception:
            logger.exception("Could not read the changed assets for their lineage")
            return False
        for asset_id, model in loaded.items():
            if model is None:
                self._models.pop(asset_id, None)
            else:
                self._models[asset_id] = model
        models = sorted(self._models.values(), key=_updated, reverse=True)
        self._models = {model.asset_id: model for model in models}
        self._build(models)
        return True

    def _build(self, models: list[AssetModel]) -> None:
        assets: dict[str, AssetReads] = {}
        memo: dict[str, tuple[t.Any, AssetReads]] = {}
        for model in models:
            # Renaming and re-owning keep the revision, so the title and owner are in the key too.
            key = (model.revision, model.updated_at, model.title, model.user_id, len(model.items))
            cached = self._memo.get(model.asset_id)
            reads = (
                cached[1]
                if cached is not None and cached[0] == key and key[0] is not None
                else asset_reads(model, self.reads_hook, self.aliases)
            )
            memo[model.asset_id] = (key, reads)
            assets[model.asset_id] = reads
        fed_by: dict[str, list[str]] = {}
        for model in models:
            for target in _added_to(model):
                fed_by.setdefault(target, []).append(model.asset_id)
        used: dict[tuple[str, t.Any], list[AssetUse]] = {}
        for reads in assets.values():
            if reads.asset_id in fed_by:
                reads = assets[reads.asset_id] = _with_fed_by(reads, fed_by[reads.asset_id])
            for name in reads.sources:
                used.setdefault(("source", name), []).append(reads.use(("source", name)))
            for table in reads.tables:
                used.setdefault(("table", table), []).append(reads.use(("table", table)))
            for cid in reads.components:
                used.setdefault(("component", cid), []).append(reads.use(("component", cid)))
            if reads.made_from is not None:
                used.setdefault(("asset", reads.made_from), []).append(reads.use())
        for target, chats in fed_by.items():
            for chat in chats:
                if chat in assets:
                    used.setdefault(("asset", target), []).append(assets[chat].use())
        for uses in used.values():
            uses.sort(key=_order)
        self._assets, self._memo, self._used = assets, memo, used

    def reads(self, asset_id: str) -> AssetReads | None:
        """Return what asset *asset_id* reads, or None when the store has no such asset."""
        self._fresh()
        return self._assets.get(asset_id)

    def assets(self) -> list[AssetReads]:
        """Return what every stored asset reads, most recently updated first."""
        self._fresh()
        return list(self._assets.values())

    def dependents(self, kind: str, key: t.Any) -> Dependents:
        """Return what uses the ``"source"``, ``"table"`` (``(source, table)``), ``"component"`` or ``"asset"`` *key*."""
        if kind not in ("source", "table", "component", "asset"):
            raise ValueError(f"Unknown kind of dependency {kind!r}")
        if kind == "table":
            key = tuple(key)
        elif kind == "component":
            key = self.aliases.get(key, key)
        self._fresh()
        return Dependents(kind, key, tuple(self._used.get((kind, key), ())))

    def used_by_source(self, name: str) -> Dependents:
        return self.dependents("source", name)

    def used_by_table(self, source: str, table: str) -> Dependents:
        return self.dependents("table", (source, table))

    def used_by_component(self, component_id: str) -> Dependents:
        return self.dependents("component", component_id)

    def used_by_asset(self, asset_id: str) -> Dependents:
        return self.dependents("asset", asset_id)

    def table_usage(self) -> dict[tuple[str, str], list[AssetUse]]:
        """Return the uses of every table read, by ``(source, table)``, for a catalog's Used by column."""
        self._fresh()
        return {key: list(uses) for (kind, key), uses in self._used.items() if kind == "table"}

    def source_usage(self) -> dict[str, list[AssetUse]]:
        """Return the uses of every source read, by name."""
        self._fresh()
        return {key: list(uses) for (kind, key), uses in self._used.items() if kind == "source"}

    def component_usage(self) -> dict[str, list[AssetUse]]:
        """Return the uses of every component placed, by id."""
        self._fresh()
        return {key: list(uses) for (kind, key), uses in self._used.items() if kind == "component"}


def _order(use: AssetUse) -> tuple[int, str, str]:
    kinds = (DASHBOARD_KIND, REPORT_KIND, CHAT_KIND)
    rank = kinds.index(use.kind) if use.kind in kinds else len(kinds)
    return rank, use.title.casefold(), use.asset_id


def _updated(model: AssetModel) -> float:
    updated = model.updated_at
    return updated.timestamp() if hasattr(updated, "timestamp") else 0.0


def _with_fed_by(reads: AssetReads, chats: list[str]) -> AssetReads:
    return replace(reads, fed_by=tuple(sorted(chats)))


_indexes: weakref.WeakKeyDictionary[BaseAssetStore, dict[t.Any, LineageIndex]] = (
    weakref.WeakKeyDictionary()
)
_lock = threading.Lock()

#: How many indexes are kept per store, for different hooks or aliases, before the oldest goes.
_PER_STORE = 8


def _weak_hook(reads: ReadsHook | None) -> Callable[[], ReadsHook | None]:
    """Return a callable giving *reads* back while it lives, holding it weakly when it can be."""
    if reads is None:
        return lambda: None
    if hasattr(reads, "__self__") and hasattr(reads, "__func__"):
        return weakref.WeakMethod(reads)
    try:
        return weakref.ref(reads)
    except TypeError:
        return lambda: reads


def _hook_owner(reads: ReadsHook) -> t.Any:
    """Return the object whose life the index for *reads* follows: the hook, or a bound method's instance."""
    return getattr(reads, "__self__", reads) if hasattr(reads, "__func__") else reads


def _hook_key(reads: ReadsHook | None) -> t.Any:
    if reads is None:
        return None
    if hasattr(reads, "__func__") and hasattr(reads, "__self__"):
        return (id(reads.__self__), id(reads.__func__))
    return id(reads)


def invalidate(store: BaseAssetStore) -> None:
    """Drop the lineage of *store*'s assets; the store does on every save, delete, rename and new owner."""
    changed(store)


def _forget(store_ref: weakref.ref, key: t.Any) -> None:
    store = store_ref()
    if store is None:
        return
    with _lock:
        per_store = _indexes.get(store)
        if per_store is not None:
            per_store.pop(key, None)


def lineage_index(
    store: BaseAssetStore,
    reads: ReadsHook | None = None,
    aliases: Mapping[str, str] | None = None,
) -> LineageIndex:
    """Return the shared lineage index of *store* for the *reads* hook and component *aliases*.

    *aliases* maps former component ids to current ones, so a node saved
    under a renamed component counts for it. Every session asking with the
    same hook and aliases shares one index, rebuilt after the store changes.
    The index holds *reads* weakly and goes when it does, so a hook made per
    session (a closure over the app, or one of its methods) is fine, but
    one function for every session shares one index between them.
    """
    key = (_hook_key(reads), tuple(sorted((aliases or {}).items())))
    with _lock:
        per_store = _indexes.setdefault(store, {})
        index = per_store.get(key)
        if index is not None and index.reads_hook is not reads and index.reads_hook != reads:
            index = None
        if index is None:
            index = per_store[key] = LineageIndex(store, reads, aliases)
            index._hook = _weak_hook(reads)
            if reads is not None:
                try:
                    weakref.finalize(_hook_owner(reads), _forget, weakref.ref(store), key)
                except TypeError:
                    pass
            while len(per_store) > _PER_STORE:
                del per_store[next(iter(per_store))]
    return index
