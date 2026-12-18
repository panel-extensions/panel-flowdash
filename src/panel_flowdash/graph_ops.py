"""Graph operations shared by copy paths: canonical node hashing and node copying.

This module provides:

- :func:`node_hash`: a canonical SHA-256 content hash of a node (its component,
  config, literal inputs, and incoming edges with upstream node hashes).
- :func:`copy_nodes`: copies selected nodes and their needed upstream from one
  :class:`~panel_flowdash.asset_store.AssetModel` to another (or into a fresh
  set of items/edges), re-keying ``instance_id`` on collision, assigning fresh
  UUIDv4 ``uid``s, recording ``copied_from`` provenance, and optionally
  deduplicating against existing target nodes via :func:`node_hash`.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import math
import typing as t
from collections.abc import Callable, Collection, Mapping

from panel_flowdash.asset_store import (
    NODE_UID_NAMESPACE,
    REPORT_KIND,
    AssetEdge,
    AssetItem,
    AssetModel,
    default_node_uid,
    new_node_uid,
)

_UNSET: t.Any = object()

DOWNSTREAM_COPY = "copy"
DOWNSTREAM_INCLUDE = "include"
DOWNSTREAM_DISCONNECT = "disconnect"
DOWNSTREAM_CHOICES = (DOWNSTREAM_COPY, DOWNSTREAM_INCLUDE, DOWNSTREAM_DISCONNECT)

# What a move does with a node left behind that reads from a moved node: the
# source keeps a copy of the moved node, so both assets keep working.
DEFAULT_DOWNSTREAM = DOWNSTREAM_COPY

# Vertical gap between a target's canvas and the nodes placed below it.
_CANVAS_GAP = 160


def _port_positions(edges):
    """List-valued inputs consume edges in insertion order within their port."""
    counts = {}
    for edge in edges:
        key = edge.target, edge.target_port
        position = counts.get(key, 0)
        counts[key] = position + 1
        yield position, edge


class RenamedNode(t.NamedTuple):
    """A node of a copy whose instance id changed, as :func:`copy_nodes` tells *renamed_config*."""

    #: Its instance id in the target.
    name: str
    #: Its component id, resolved when :func:`copy_nodes` got *resolve_component*.
    component: str
    #: Its config in the source.
    config: dict[str, t.Any]
    #: The config of the target node it was deduplicated or reused onto, None for a new copy.
    target_config: dict[str, t.Any] | None


#: Called for each new copy as ``renamed_config(item, original, renamed)``: the
#: copied item, its source instance id, and the :class:`RenamedNode` by source
#: instance id of itself and the nodes upstream of it whose id changed. Returns
#: the item's new config, or None to keep it; raises :class:`RenameError` to
#: abort the copy before anything is changed.
RenamedConfig = Callable[[AssetItem, str, Mapping[str, RenamedNode]], "dict[str, t.Any] | None"]


class RenameError(ValueError):
    """A copy's config could not follow its renamed nodes, so nothing was copied."""


@dataclasses.dataclass
class CopyResult:
    """Result of :func:`copy_nodes`.

    Attributes
    ----------
    items
        Newly created items in topological order (upstream before downstream).
    edges
        Newly created edges targeting those items, with endpoints mapped to
        target instance ids.
    id_map
        Mapping from every source ``instance_id`` in the copied closure
        (including reused or deduplicated nodes) to its target ``instance_id``.
    uid_map
        Mapping from every source ``uid`` in the copied closure (including
        reused or deduplicated nodes) to its target ``uid``.
    """

    items: list[AssetItem]
    edges: list[AssetEdge]
    id_map: dict[str, str]
    uid_map: dict[str, str]


def _canonical_key(key: t.Any) -> str:
    if isinstance(key, str):
        return key
    return f"{type(key).__name__}:{key!r}"


def _canonical_value(value: t.Any) -> t.Any:
    """Return *value* as deterministic JSON-serializable data.

    Dictionary keys are sorted recursively so key order does not affect the
    canonical form. Booleans, integers, floats, strings and None retain their
    distinct JSON types. Non-finite floats and non-JSON values receive explicit
    tagged representations.
    """
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        return {"$float": repr(value)}
    if isinstance(value, Mapping):
        return {
            _canonical_key(k): _canonical_value(v)
            for k, v in sorted(value.items(), key=lambda pair: _canonical_key(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_value(v) for v in value]
    return {
        "$type": f"{type(value).__module__}.{type(value).__qualname__}",
        "$repr": repr(value),
    }


def _canonical_json(value: t.Any) -> str:
    return json.dumps(_canonical_value(value), sort_keys=True, separators=(",", ":"))


def _compute_node_hash(
    item: AssetItem,
    incoming_edges: t.Sequence[AssetEdge],
    upstream_hash_for: Callable[[str], t.Any],
    resolve_component: Callable[[str], str] | None = None,
) -> str:
    """Compute the SHA-256 content hash of *item* given its incoming edges."""
    component = (
        resolve_component(item.component_id)
        if resolve_component is not None
        else item.component_id
    )
    edge_records = [
        _canonical_value(
            [
                position,
                upstream_hash_for(edge.source),
                edge.source_port,
                edge.target_port,
                edge.transform or [],
            ]
        )
        for position, edge in _port_positions(incoming_edges)
    ]
    edge_records.sort(key=lambda record: json.dumps(record, sort_keys=True, separators=(",", ":")))
    payload = {
        "component": component,
        "config": _canonical_value(item.config or {}),
        "inputs": _canonical_value(item.inputs or {}),
        "edges": edge_records,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _hash_nodes(
    model: AssetModel,
    instance_ids: t.Iterable[str],
    resolve_component: Callable[[str], str] | None = None,
) -> dict[str, str]:
    """Return ``{instance_id: node_hash}`` for *instance_ids* in *model*."""
    nodes = model.nodes()
    by_id = {item.instance_id: item for item in nodes}
    incoming: dict[str, list[AssetEdge]] = {item.instance_id: [] for item in nodes}
    for edge in model.all_edges():
        if edge.target in incoming:
            incoming[edge.target].append(edge)
    memo: dict[str, str] = {}

    def compute(instance_id: str, visiting: list[str]) -> tuple[t.Any, bool]:
        if instance_id in memo:
            return memo[instance_id], False
        if instance_id not in by_id:
            return {"$missing": instance_id}, False
        if instance_id in visiting:
            return {"$cycle": len(visiting) - visiting.index(instance_id)}, True
        next_visiting = [*visiting, instance_id]
        tainted = False

        def upstream(src: str) -> t.Any:
            nonlocal tainted
            val, cyclic = compute(src, next_visiting)
            if cyclic:
                tainted = True
            return val

        digest = _compute_node_hash(
            by_id[instance_id],
            incoming[instance_id],
            upstream,
            resolve_component=resolve_component,
        )
        if not tainted:
            memo[instance_id] = digest
        return digest, tainted

    results: dict[str, str] = {}
    for iid in instance_ids:
        if iid not in results:
            digest, _ = compute(iid, [])
            results[iid] = digest
    return results


def _model_hashes(
    model: AssetModel,
    resolve_component: Callable[[str], str] | None = None,
) -> dict[str, str]:
    """Return ``{instance_id: node_hash}`` for every item in *model*."""
    return _hash_nodes(
        model,
        (item.instance_id for item in model.nodes()),
        resolve_component=resolve_component,
    )


def node_hash(
    model: AssetModel,
    uid: str,
    *,
    resolve_component: Callable[[str], str] | None = None,
) -> str:
    """Return the canonical SHA-256 hash of the node with *uid* in *model*.

    The hash covers the node's component id (resolved via *resolve_component*
    if given), config, literal inputs, and incoming edges with the hashes of
    their upstream nodes. Presentation fields (instance_id, uid, position,
    origin, copied_from, preview_output, collapsed), dictionary order and
    the order of edges to different ports do not affect the hash.

    Raises
    ------
    KeyError
        If no item in *model* has ``item.uid == uid``.
    """
    target_item = model.node_by_uid(uid)
    if target_item is None:
        raise KeyError(f"Unknown node uid: {uid!r}")
    return _hash_nodes(
        model,
        (target_item.instance_id,),
        resolve_component=resolve_component,
    )[target_item.instance_id]


def _free_instance_id(name: str, taken: Collection[str]) -> str:
    if name not in taken:
        return name
    n = 2
    while f"{name}_{n}" in taken:
        n += 1
    return f"{name}_{n}"


def _topological_order(
    node_ids: Collection[str],
    edges: t.Sequence[AssetEdge],
    index_of: Mapping[str, int],
) -> list[str]:
    """Return *node_ids* in topological order (upstream first), breaking ties by *index_of*."""
    nodes = sorted(set(node_ids), key=lambda iid: index_of.get(iid, len(index_of)))
    node_set = set(nodes)
    deps: dict[str, set[str]] = {iid: set() for iid in nodes}
    for edge in edges:
        if edge.target in node_set and edge.source in node_set and edge.source != edge.target:
            deps[edge.target].add(edge.source)
    ordered: list[str] = []
    remaining = list(nodes)
    placed: set[str] = set()
    while remaining:
        ready = next((iid for iid in remaining if deps[iid] <= placed), None)
        if ready is None:
            # Break cycles deterministically by original item order.
            ready = remaining[0]
        remaining.remove(ready)
        ordered.append(ready)
        placed.add(ready)
    return ordered


def copy_nodes(
    source: AssetModel,
    node_ids: Collection[str],
    target: AssetModel | None = None,
    *,
    deduplicate: bool = False,
    reuse: Mapping[str, str] | None = None,
    resolve_component: Callable[[str], str] | None = None,
    taken_names: Collection[str] | None = None,
    preferred_names: Mapping[str, str] | None = None,
    exclude_target_ids: Collection[str] = (),
    source_asset_id: str | None = _UNSET,
    record_provenance: bool = True,
    include_upstream: bool = True,
    keep_uids: Collection[str] = (),
    no_deduplicate: Collection[str] = (),
    renamed_config: RenamedConfig | None = None,
) -> CopyResult:
    """Copy *node_ids* (and their needed upstream) from *source* into *target*.

    Each copied item gets a fresh UUIDv4 ``uid``, a non-colliding
    ``instance_id``, and ``copied_from = {"asset": source.asset_id, "uid": original_uid}``
    (unless *record_provenance* is False or the source asset id is empty/None).

    Parameters
    ----------
    source
        Asset model to copy nodes from.
    node_ids
        Instance ids of the nodes in *source* to copy.
    target
        Optional destination asset model. When given, copied items and edges
        are added to *target* via ``add_node`` and ``add_edge``, existing target
        ids are avoided on collision, and *deduplicate* matches against
        existing target nodes.
    deduplicate
        When True and *target* is given, skip copying any node whose
        :func:`node_hash` matches an existing non-excluded node in *target*
        and map it to that existing node instead.
    reuse
        Optional ``{source_instance_id: target_instance_id}`` mapping for
        source nodes that already live in *target* (such as live exploration
        mirrors). Reused nodes are not copied and upstream traversal stops at
        them.
    resolve_component
        Optional component alias resolver used by :func:`node_hash`.
    taken_names
        Extra instance ids or names to avoid when picking non-colliding ids.
    preferred_names
        Optional ``{source_instance_id: preferred_name}`` used as the base
        name when allocating a new instance id.
    exclude_target_ids
        Target instance ids (such as placeholders) excluded from deduplication.
    source_asset_id
        Override for the asset id stored in ``copied_from["asset"]``. Defaults
        to ``source.asset_id``.
    record_provenance
        When True (default), set ``copied_from`` on every copied item.
    include_upstream
        When True (default), include all upstream nodes of *node_ids* in
        *source* (stopping at *reuse*).
    keep_uids
        Source instance ids whose copies keep the original ``uid`` and record
        no ``copied_from``, for nodes that move rather than copy (see
        :func:`move_nodes`). They get a fresh uid only if *target* already
        has a node with theirs.
    no_deduplicate
        Source instance ids that are always added, never deduplicated onto an
        equivalent node *target* already has.
    renamed_config
        When some node of the copy ends up under another instance id, called
        for every new copy to adjust its config to the new names (see
        :data:`RenamedConfig`), e.g. a query that reads a renamed node's
        result by its name.
    """
    # Snapshot source upfront so `source is target` works safely.
    source_list = source.nodes()
    source_items = {item.instance_id: item for item in source_list}
    index_of = {item.instance_id: idx for idx, item in enumerate(source_list)}
    source_edges = source.all_edges()
    reuse_map = {k: v for k, v in (reuse or {}).items() if k in source_items}

    # Build reverse adjacency for upstream closure.
    upstream_of: dict[str, list[str]] = {iid: [] for iid in source_items}
    for edge in source_edges:
        if edge.target in upstream_of and edge.source in source_items:
            upstream_of[edge.target].append(edge.source)

    closure: list[str] = []
    seen_closure: set[str] = set()
    pending: list[str] = []
    for nid in node_ids:
        if nid in source_items and nid not in seen_closure:
            seen_closure.add(nid)
            closure.append(nid)
            if include_upstream and nid not in reuse_map:
                pending.append(nid)
    while pending:
        current = pending.pop(0)
        for src in upstream_of.get(current, ()):
            if src not in seen_closure:
                seen_closure.add(src)
                closure.append(src)
                if src not in reuse_map:
                    pending.append(src)

    to_copy_set = {iid for iid in closure if iid not in reuse_map}
    to_copy = _topological_order(to_copy_set, source_edges, index_of)

    incoming: dict[str, list[AssetEdge]] = {iid: [] for iid in to_copy}
    for edge in source_edges:
        if edge.target in incoming:
            incoming[edge.target].append(edge)

    target_items_by_id: dict[str, AssetItem] = {}
    target_hashes: dict[str, str] = {}
    target_by_hash: dict[str, list[str]] = {}
    target_incoming_keys: dict[str, set[tuple[int, str, str, str, str]]] = {}
    excluded = set(exclude_target_ids)
    taken: set[str] = set(taken_names or ())
    keep = set(keep_uids)
    always_add = set(no_deduplicate)

    if target is not None:
        target_nodes = target.nodes()
        target_items_by_id = {item.instance_id: item for item in target_nodes}
        taken.update(target_items_by_id)
        if deduplicate:
            target_hashes = _model_hashes(target, resolve_component=resolve_component)
            for item in target_nodes:
                if item.instance_id in excluded:
                    continue
                digest = target_hashes[item.instance_id]
                target_by_hash.setdefault(digest, []).append(item.instance_id)
            for position, edge in _port_positions(target.all_edges()):
                if edge.target in target_items_by_id:
                    target_incoming_keys.setdefault(edge.target, set()).add(
                        (
                            position,
                            edge.source,
                            edge.source_port,
                            edge.target_port,
                            _canonical_json(edge.transform or []),
                        )
                    )

    id_map: dict[str, str] = {}
    uid_map: dict[str, str] = {}
    resolved_hashes: dict[str, str] = {}
    source_hashes_cache: dict[str, str] | None = None

    for src_iid in closure:
        if src_iid not in reuse_map:
            continue
        dst_iid = reuse_map[src_iid]
        src_item = source_items[src_iid]
        id_map[src_iid] = dst_iid
        if dst_iid in target_items_by_id:
            uid_map[src_item.uid] = target_items_by_id[dst_iid].uid
            if dst_iid in target_hashes:
                resolved_hashes[src_iid] = target_hashes[dst_iid]
        else:
            uid_map[src_item.uid] = src_item.uid

    src_asset = source.asset_id if source_asset_id is _UNSET else source_asset_id
    new_items: list[AssetItem] = []
    created_src_ids: set[str] = set()

    def _source_hash(src_iid: str) -> t.Any:
        nonlocal source_hashes_cache
        if src_iid in resolved_hashes:
            return resolved_hashes[src_iid]
        if source_hashes_cache is None:
            source_hashes_cache = _model_hashes(source, resolve_component=resolve_component)
        return source_hashes_cache.get(src_iid, {"$missing": src_iid})

    for src_iid in to_copy:
        src_item = source_items[src_iid]
        if (
            deduplicate
            and src_iid not in always_add
            and not any(edge.source in created_src_ids for edge in incoming[src_iid])
        ):
            candidate_hash = _compute_node_hash(
                src_item,
                incoming[src_iid],
                _source_hash,
                resolve_component=resolve_component,
            )
            if candidate_hash in target_by_hash:
                candidates = target_by_hash[candidate_hash]
                pinned_edges = {
                    (
                        position,
                        id_map[edge.source],
                        edge.source_port,
                        edge.target_port,
                        _canonical_json(edge.transform or []),
                    )
                    for position, edge in _port_positions(incoming[src_iid])
                    if edge.source in id_map
                }
                existing_iid = next(
                    (
                        cand
                        for cand in candidates
                        if not pinned_edges
                        or pinned_edges <= target_incoming_keys.get(cand, set())
                    ),
                    None,
                )
                if existing_iid is not None:
                    id_map[src_iid] = existing_iid
                    uid_map[src_item.uid] = target_items_by_id[existing_iid].uid
                    resolved_hashes[src_iid] = candidate_hash
                    continue

        base_name = preferred_names.get(src_iid, src_iid) if preferred_names else src_iid
        new_iid = _free_instance_id(base_name, taken)
        taken.add(new_iid)
        if src_iid in keep and (target is None or target.node_by_uid(src_item.uid) is None):
            new_uid, provenance = src_item.uid, src_item.copied_from
        else:
            new_uid = new_node_uid()
            provenance = (
                {"asset": src_asset, "uid": src_item.uid}
                if record_provenance and isinstance(src_asset, str) and src_asset
                else None
            )
        new_item = dataclasses.replace(
            copy.deepcopy(src_item),
            instance_id=new_iid,
            uid=new_uid,
            copied_from=provenance,
        )
        new_items.append(new_item)
        created_src_ids.add(src_iid)
        id_map[src_iid] = new_iid
        uid_map[src_item.uid] = new_uid

    if renamed_config is not None and new_items:
        _rename_configs(
            new_items,
            [iid for iid in to_copy if iid in created_src_ids],
            source_items,
            id_map,
            target_items_by_id,
            upstream_of,
            renamed_config,
            resolve_component,
        )

    new_edges = [
        dataclasses.replace(
            copy.deepcopy(edge),
            source=id_map[edge.source],
            target=id_map[edge.target],
        )
        for edge in source_edges
        if edge.target in created_src_ids and edge.source in id_map
    ]

    if target is not None:
        for item in new_items:
            target.add_node(item)
        for edge in new_edges:
            target.add_edge(edge)

    return CopyResult(
        items=new_items,
        edges=new_edges,
        id_map=id_map,
        uid_map=uid_map,
    )


def _rename_configs(
    new_items: list[AssetItem],
    originals: list[str],
    source_items: Mapping[str, AssetItem],
    id_map: Mapping[str, str],
    target_items: Mapping[str, AssetItem],
    upstream_of: Mapping[str, list[str]],
    renamed_config: RenamedConfig,
    resolve_component: Callable[[str], str] | None,
):
    created = set(originals)
    renamed = {}
    for src_iid, dst_iid in id_map.items():
        if src_iid == dst_iid:
            continue
        item = source_items[src_iid]
        existing = None if src_iid in created else target_items.get(dst_iid)
        component = item.component_id
        renamed[src_iid] = RenamedNode(
            dst_iid,
            resolve_component(component) if resolve_component is not None else component,
            copy.deepcopy(item.config),
            copy.deepcopy(existing.config) if existing is not None else None,
        )
    if not renamed:
        return
    for item, original in zip(new_items, originals, strict=True):
        # A copy only sees the renames of itself and what it reads, so another
        # branch of the same copy cannot rename a table of the same name here.
        scope, pending = {original}, [original]
        while pending:
            for upstream in upstream_of.get(pending.pop(), ()):
                if upstream not in scope:
                    scope.add(upstream)
                    pending.append(upstream)
        own = {iid: node for iid, node in renamed.items() if iid in scope}
        if not own:
            continue
        config = renamed_config(item, original, own)
        if config is not None:
            item.config = config


# --------------------------------------------------------------------------
# Moving and copying nodes between assets
# --------------------------------------------------------------------------


@dataclasses.dataclass
class MovePlan:
    """What a move (or a copy) of nodes to another asset does, worked out before anything changes.

    All lists hold source instance ids in the source's node order.

    Attributes
    ----------
    selected
        The nodes asked for, plus the nodes left behind that read from them
        when *downstream* is ``"include"``.
    moved
        The nodes that leave the source and keep their ``uid``: the selection
        and the upstream nothing left behind uses. Empty for a copy.
    copied
        The nodes copied to the target with fresh uids while the source keeps
        them: upstream that something left behind still uses, or, for a copy,
        everything.
    kept
        Moved nodes the source keeps a copy of, because a node left behind
        reads from them and *downstream* is ``"copy"``.
    readers
        The nodes left behind that read from the selection, directly or not,
        before *downstream* was applied. The dialog only offers the choice when
        there are any.
    included
        The readers *downstream* ``"include"`` added to the move.
    disconnected
        The source edges a ``"disconnect"`` move removes.
    downstream
        One of :data:`DOWNSTREAM_CHOICES`.
    mode
        ``"move"`` or ``"copy"``.
    """

    selected: list[str]
    moved: list[str]
    copied: list[str]
    kept: list[str]
    readers: list[str]
    included: list[str]
    disconnected: list[AssetEdge]
    downstream: str
    mode: str = "move"

    @property
    def transferred(self) -> list[str]:
        """Every node that ends up in the target, moved or copied."""
        return [*self.moved, *self.copied]

    @property
    def shown(self) -> list[str]:
        """The nodes whose tiles and report blocks follow them: the selection and what moves."""
        return list(dict.fromkeys([*self.selected, *self.moved]))


@dataclasses.dataclass
class MoveResult:
    """Result of :func:`move_nodes` and :func:`copy_into`.

    Attributes
    ----------
    plan
        The :class:`MovePlan` that was carried out.
    items
        The items added to the target.
    id_map
        Source instance id to target instance id, for every transferred node,
        including those deduplicated onto a node the target already had.
    uid_map
        Source uid to target uid for the same nodes. A moved node maps to itself.
    groups
        Ids of the groups added to the target.
    parameters
        Names of the parameters added to the target.
    filters
        Labels of the global filters added to the target or reused there.
    """

    plan: MovePlan
    items: list[AssetItem]
    id_map: dict[str, str]
    uid_map: dict[str, str]
    groups: list[str] = dataclasses.field(default_factory=list)
    parameters: list[str] = dataclasses.field(default_factory=list)
    filters: list[str] = dataclasses.field(default_factory=list)


def _upstream_of(ids: Collection[str], edges: t.Iterable[AssetEdge]) -> set[str]:
    sources: dict[str, set[str]] = {}
    for edge in edges:
        sources.setdefault(edge.target, set()).add(edge.source)
    found = set(ids)
    pending = list(found)
    while pending:
        for src in sources.get(pending.pop(), ()):
            if src not in found:
                found.add(src)
                pending.append(src)
    return found


def _selection(source: AssetModel, node_ids: t.Iterable[str]) -> list[str]:
    present = {item.instance_id for item in source.nodes()}
    selected = [iid for iid in dict.fromkeys(node_ids) if iid in present]
    if not selected:
        raise ValueError("None of the nodes to move are in the source asset.")
    return selected


def plan_move(
    source: AssetModel,
    node_ids: t.Iterable[str],
    *,
    downstream: str = DEFAULT_DOWNSTREAM,
) -> MovePlan:
    """Work out what moving *node_ids* out of *source* does, without changing anything.

    The selection takes its upstream closure along. Upstream that a node left
    behind still uses stays and is copied instead. A node left behind that
    reads from the selection, directly or not, is handled by *downstream*:
    ``"copy"`` keeps a copy of the moved nodes it reads from in the source,
    ``"include"`` moves it too, and ``"disconnect"`` removes the edges it
    reads them by, so it shows its empty state.

    Raises
    ------
    ValueError
        If no node of *node_ids* is in *source*, or *downstream* is unknown.
    """
    if downstream not in DOWNSTREAM_CHOICES:
        raise ValueError(
            f"downstream must be one of {', '.join(DOWNSTREAM_CHOICES)}, not {downstream!r}."
        )
    order = [item.instance_id for item in source.nodes()]
    present = set(order)
    asked = _selection(source, node_ids)
    selected = set(asked)
    dependents = source.downstream(selected) & present
    left = present - source.upstream(selected)
    readers = [iid for iid in order if iid in left and iid in dependents]
    included: list[str] = []
    if downstream == DOWNSTREAM_INCLUDE and readers:
        included = readers
        selected |= dependents
    closure = source.upstream(selected) & present
    left = present - closure
    edges = source.all_edges()
    disconnected: list[AssetEdge] = []
    if downstream == DOWNSTREAM_DISCONNECT:
        disconnected = [
            edge
            for edge in edges
            if edge.source in closure and edge.source in dependents and edge.target in left
        ]
        cut = {id(edge) for edge in disconnected}
        edges = [edge for edge in edges if id(edge) not in cut]
    stays = _upstream_of(left, edges)
    moved = [iid for iid in order if iid in closure and (iid in selected or iid not in stays)]
    return MovePlan(
        selected=[iid for iid in order if iid in selected],
        moved=moved,
        copied=[iid for iid in order if iid in closure and iid in stays and iid not in selected],
        kept=[iid for iid in moved if iid in stays],
        readers=readers,
        included=included,
        disconnected=disconnected,
        downstream=downstream,
    )


def plan_copy(source: AssetModel, node_ids: t.Iterable[str]) -> MovePlan:
    """Work out what copying *node_ids* and their upstream out of *source* does.

    Raises
    ------
    ValueError
        If no node of *node_ids* is in *source*.
    """
    selected = set(_selection(source, node_ids))
    order = [item.instance_id for item in source.nodes()]
    closure = source.upstream(selected)
    return MovePlan(
        selected=[iid for iid in order if iid in selected],
        moved=[],
        copied=[iid for iid in order if iid in closure],
        kept=[],
        readers=[],
        included=[],
        disconnected=[],
        downstream=DEFAULT_DOWNSTREAM,
        mode="copy",
    )


def _layout_rank(entries: list[dict[str, t.Any]], order: list[str]) -> dict[str, tuple]:
    """Return a sort key per instance id that orders tiles as the grid shows them."""
    index = {e["instance_id"]: e.get("index") for e in entries if "instance_id" in e}
    position = {iid: n for n, iid in enumerate(order)}
    return {iid: (index.get(iid) is None, index.get(iid) or 0, position[iid]) for iid in order}


def _place_canvas(existing: list[AssetItem], items: list[AssetItem]) -> None:
    """Shift *items* below *existing* on the canvas, keeping their arrangement."""
    if not existing or not items:
        return
    bottom = max(item.y for item in existing) + _CANVAS_GAP
    left = min(item.x for item in existing)
    dx = left - min(item.x for item in items)
    dy = bottom - min(item.y for item in items)
    for item in items:
        item.x += dx
        item.y += dy


def _carry_tiles(source: AssetModel, target: AssetModel, plan: MovePlan, id_map, created) -> None:
    if target.kind == REPORT_KIND:
        return
    by_id = {e["instance_id"]: e for e in source.tile_layout if "instance_id" in e}
    order = [iid for iid in plan.transferred if id_map[iid] in created]
    rank = _layout_rank(source.tile_layout, [item.instance_id for item in source.nodes()])
    indices = [e["index"] for e in target.tile_layout if isinstance(e.get("index"), int)]
    start = max(indices, default=len(target.tile_layout) - 1) + 1
    tiled = sorted((iid for iid in order if iid in by_id), key=rank.__getitem__)
    for n, iid in enumerate(tiled):
        entry = copy.deepcopy(by_id[iid])
        entry["instance_id"] = id_map[iid]
        entry["index"] = start + n
        target.tile_layout.append(entry)


def _carry_blocks(source: AssetModel, target: AssetModel, plan: MovePlan, id_map, groups) -> None:
    from panel_flowdash.report import block_kind

    if target.kind != REPORT_KIND and target.report is None:
        return
    shown = set(plan.shown)
    if source.report is not None:
        blocks = [
            copy.deepcopy(block)
            for block in source.report.get("blocks") or []
            if (block_kind(block) == "node" and block["node"] in shown)
            or (block_kind(block) == "group" and block["group"] in groups)
        ]
        # A selected node the source's report does not show still gets a block of its own.
        covered = {b.get("node") for b in blocks} | {
            iid for group in source.groups if group.id in groups for iid in group.nodes
        }
        blocks.extend({"node": iid} for iid in plan.selected if iid not in covered)
    else:
        rank = _layout_rank(source.tile_layout, [item.instance_id for item in source.nodes()])
        blocks = [{"node": iid} for iid in sorted(plan.selected, key=rank.__getitem__)]
    report = copy.deepcopy(target.report) if target.report is not None else {"blocks": []}
    present = {block.get("node") for block in report.get("blocks") or []}
    for block in blocks:
        block.pop("origin", None)
        if block_kind(block) == "node":
            block["node"] = id_map[block["node"]]
            if block["node"] in present:
                continue
        else:
            block["group"] = groups[block["group"]]
        report.setdefault("blocks", []).append(block)
    target.report = report


def _carry_groups(source: AssetModel, target: AssetModel, plan: MovePlan, id_map) -> dict:
    """Add the groups all of whose members go along to *target*; return old id to new id."""
    going = set(plan.shown) if plan.mode == "move" else set(plan.transferred)
    taken = {group.id for group in target.groups} | {item.instance_id for item in target.nodes()}
    added: dict[str, str] = {}
    for group in source.groups:
        if not group.nodes or not set(group.nodes) <= going:
            continue
        members = list(dict.fromkeys(id_map[iid] for iid in group.nodes))
        grouped = {iid for other in target.groups for iid in other.nodes}
        if grouped & set(members):
            continue
        new_id = _free_instance_id(group.id, taken)
        taken.add(new_id)
        target.groups.append(dataclasses.replace(copy.deepcopy(group), id=new_id, nodes=members))
        added[group.id] = new_id
    return added


def _carry_parameters(source: AssetModel, target: AssetModel, id_map) -> list[str]:
    added = []
    for name, parameter in source.parameters.items():
        if parameter.node not in id_map:
            continue
        node = id_map[parameter.node]
        if any(p.node == node and p.field == parameter.field for p in target.parameters.values()):
            continue
        new_name = _free_instance_id(name, target.parameters)
        target.parameters[new_name] = dataclasses.replace(copy.deepcopy(parameter), node=node)
        added.append(new_name)
    return added


def _carry_filters(source: AssetModel, target: AssetModel, plan: MovePlan, id_map) -> list[str]:
    from panel_flowdash.global_filters import filter_label

    shown = [iid for iid in plan.shown if iid in id_map]
    carried = []
    for entry in source.filters:
        excluded = set(entry.get("exclude", ()))
        if not shown or all(iid in excluded for iid in shown):
            continue
        mapped = [id_map[iid] for iid in shown if iid in excluded]
        existing = next(
            (f for f in target.filters if f.get("column") == entry.get("column")), None
        )
        if existing is not None:
            if mapped:
                existing["exclude"] = list(dict.fromkeys([*existing.get("exclude", ()), *mapped]))
        else:
            new = {k: copy.deepcopy(v) for k, v in entry.items() if k != "exclude"}
            if mapped:
                new["exclude"] = mapped
            target.filters.append(new)
        carried.append(filter_label(entry))
    return carried


def _carry_turns(source: AssetModel, target: AssetModel, items: list[AssetItem]) -> None:
    have = {turn.id for turn in target.turns}
    origins = {item.origin for item in items if item.origin}
    for turn in source.turns:
        if turn.id in origins and turn.id not in have:
            target.turns.append(copy.deepcopy(turn))


def _transfer(
    source: AssetModel,
    target: AssetModel,
    plan: MovePlan,
    *,
    deduplicate: bool,
    resolve_component: Callable[[str], str] | None,
    renamed_config: RenamedConfig | None = None,
) -> MoveResult:
    if source is target or source.asset_id == target.asset_id:
        raise ValueError("Nodes can only be moved or copied to another asset.")
    existing = target.nodes()
    copied = copy_nodes(
        source,
        plan.transferred,
        target,
        deduplicate=deduplicate,
        resolve_component=resolve_component,
        include_upstream=False,
        keep_uids=plan.moved,
        no_deduplicate=plan.selected,
        renamed_config=renamed_config,
    )
    _place_canvas(existing, copied.items)
    created = {item.instance_id for item in copied.items}
    _carry_tiles(source, target, plan, copied.id_map, created)
    groups = _carry_groups(source, target, plan, copied.id_map)
    _carry_blocks(source, target, plan, copied.id_map, groups)
    parameters = _carry_parameters(source, target, copied.id_map)
    filters = _carry_filters(source, target, plan, copied.id_map)
    _carry_turns(source, target, copied.items)
    return MoveResult(
        plan=plan,
        items=copied.items,
        id_map=copied.id_map,
        uid_map=copied.uid_map,
        groups=list(groups.values()),
        parameters=parameters,
        filters=filters,
    )


def _remove_moved(source: AssetModel, target: AssetModel, plan: MovePlan) -> None:
    from panel_flowdash.global_filters import without_nodes as filters_without
    from panel_flowdash.report import without_nodes as report_without

    moved = set(plan.moved)
    kept = set(plan.kept)
    leaving = moved - kept
    for edge in plan.disconnected:
        source.remove_edge(edge.source, edge.source_port, edge.target, edge.target_port)
    for iid in leaving:
        source.remove_node(iid)
    for item in source.nodes():
        if item.instance_id in kept:
            item.copied_from = {"asset": target.asset_id, "uid": item.uid}
            item.uid = new_node_uid()
    source.tile_layout = [e for e in source.tile_layout if e.get("instance_id") not in leaving]
    source.responsive_layouts = {
        key: [e for e in entries if e.get("instance_id") not in leaving]
        for key, entries in source.responsive_layouts.items()
    }
    if source.report is not None:
        whole = {
            group.id for group in source.groups if group.nodes and set(group.nodes) <= leaving
        }
        report = report_without(source.report, leaving)
        source.report = {
            **report,
            "blocks": [b for b in report.get("blocks") or [] if b.get("group") not in whole],
        }
    groups = []
    for group in source.groups:
        members = [iid for iid in group.nodes if iid not in leaving]
        if members:
            groups.append(dataclasses.replace(group, nodes=members))
    source.groups = groups
    source.parameters = {
        name: parameter
        for name, parameter in source.parameters.items()
        if parameter.node not in leaving
    }
    source.filters = filters_without(source.filters, leaving)


def move_nodes(
    source: AssetModel,
    node_ids: t.Iterable[str],
    target: AssetModel,
    *,
    downstream: str = DEFAULT_DOWNSTREAM,
    deduplicate: bool = True,
    resolve_component: Callable[[str], str] | None = None,
    renamed_config: RenamedConfig | None = None,
) -> MoveResult:
    """Move *node_ids* and the upstream they need from *source* into *target*, changing both.

    What moves is worked out by :func:`plan_move`. Moved nodes keep their
    ``uid`` (and their ``instance_id`` unless *target* already uses it);
    upstream that something left behind still uses is copied instead, with a
    fresh uid and ``copied_from``. With *deduplicate*, a copied or moved
    upstream node equivalent to one *target* already has (see
    :func:`node_hash`) is reused rather than added again; the selection
    itself is always added.

    The presentation follows the nodes: tiles keep their size and settings
    and go after *target*'s existing tiles in their order, report blocks are
    appended in order, groups go along when all their members do (otherwise
    the moving members leave them), and parameters, global filters and the
    turns that made the nodes are copied or reused. *source* loses the moved
    nodes, their tiles, blocks and parameters, except for the copies
    *downstream* ``"copy"`` keeps, which get a fresh uid and a ``copied_from``
    pointing at the moved node.

    Comments and edit history live in the store, not the models; see
    :func:`panel_flowdash.move.transfer` for the whole operation.

    Raises
    ------
    ValueError
        If no node of *node_ids* is in *source*, *downstream* is unknown, or
        *source* and *target* are the same asset.
    """
    plan = plan_move(source, node_ids, downstream=downstream)
    result = _transfer(
        source,
        target,
        plan,
        deduplicate=deduplicate,
        resolve_component=resolve_component,
        renamed_config=renamed_config,
    )
    _remove_moved(source, target, plan)
    return result


def copy_into(
    source: AssetModel,
    node_ids: t.Iterable[str],
    target: AssetModel,
    *,
    deduplicate: bool = True,
    resolve_component: Callable[[str], str] | None = None,
    renamed_config: RenamedConfig | None = None,
) -> MoveResult:
    """Copy *node_ids* and their upstream from *source* into *target*, leaving *source* as it is.

    Uses :func:`copy_nodes`, so every copy gets a fresh ``uid`` and
    ``copied_from``, and carries the presentation along as :func:`move_nodes`
    does.

    Raises
    ------
    ValueError
        If no node of *node_ids* is in *source*, or *source* and *target* are the same asset.
    """
    plan = plan_copy(source, node_ids)
    return _transfer(
        source,
        target,
        plan,
        deduplicate=deduplicate,
        resolve_component=resolve_component,
        renamed_config=renamed_config,
    )


__all__ = [
    "DEFAULT_DOWNSTREAM",
    "DOWNSTREAM_CHOICES",
    "NODE_UID_NAMESPACE",
    "CopyResult",
    "MovePlan",
    "MoveResult",
    "RenameError",
    "RenamedConfig",
    "RenamedNode",
    "copy_into",
    "copy_nodes",
    "default_node_uid",
    "move_nodes",
    "new_node_uid",
    "node_hash",
    "plan_copy",
    "plan_move",
]
