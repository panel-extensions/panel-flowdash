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
    AssetEdge,
    AssetItem,
    AssetModel,
    default_node_uid,
    new_node_uid,
)

_UNSET: t.Any = object()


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
                upstream_hash_for(edge.source),
                edge.source_port,
                edge.target_port,
                edge.transform or [],
            ]
        )
        for edge in incoming_edges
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


def _model_hashes(
    model: AssetModel,
    resolve_component: Callable[[str], str] | None = None,
) -> dict[str, str]:
    """Return ``{instance_id: node_hash}`` for every item in *model*."""
    by_id = {item.instance_id: item for item in model.items}
    incoming: dict[str, list[AssetEdge]] = {item.instance_id: [] for item in model.items}
    for edge in model.edges:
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

    for item in model.items:
        if item.instance_id not in memo:
            digest, _ = compute(item.instance_id, [])
            memo[item.instance_id] = digest
    return memo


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
    origin, copied_from, preview_output, collapsed) and dictionary/edge order
    do not affect the hash.

    Raises
    ------
    KeyError
        If no item in *model* has ``item.uid == uid``.
    """
    target_item = next((item for item in model.items if item.uid == uid), None)
    if target_item is None:
        raise KeyError(f"Unknown node uid: {uid!r}")
    by_id = {item.instance_id: item for item in model.items}
    incoming: dict[str, list[AssetEdge]] = {item.instance_id: [] for item in model.items}
    for edge in model.edges:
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

    digest, _ = compute(target_item.instance_id, [])
    return digest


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
        are appended to ``target.items`` and ``target.edges``, existing target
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
    """
    # Snapshot source upfront so `source is target` works safely.
    source_list = list(source.items)
    source_items = {item.instance_id: item for item in source_list}
    index_of = {item.instance_id: idx for idx, item in enumerate(source_list)}
    source_edges = list(source.edges)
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
    target_incoming_keys: dict[str, set[tuple[str, str, str, str]]] = {}
    excluded = set(exclude_target_ids)
    taken: set[str] = set(taken_names or ())

    if target is not None:
        target_items_by_id = {item.instance_id: item for item in target.items}
        taken.update(target_items_by_id)
        if deduplicate or reuse_map:
            target_hashes = _model_hashes(target, resolve_component=resolve_component)
        if deduplicate:
            for item in target.items:
                if item.instance_id in excluded:
                    continue
                digest = target_hashes[item.instance_id]
                target_by_hash.setdefault(digest, []).append(item.instance_id)
            if reuse_map:
                for edge in target.edges:
                    if edge.target in target_items_by_id:
                        target_incoming_keys.setdefault(edge.target, set()).add(
                            (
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
        candidate_hash = _compute_node_hash(
            src_item,
            incoming[src_iid],
            _source_hash,
            resolve_component=resolve_component,
        )
        if deduplicate and candidate_hash in target_by_hash:
            candidates = target_by_hash[candidate_hash]
            pinned_edges = {
                (
                    id_map[edge.source],
                    edge.source_port,
                    edge.target_port,
                    _canonical_json(edge.transform or []),
                )
                for edge in incoming[src_iid]
                if edge.source in reuse_map
            }
            existing_iid = next(
                (
                    cand
                    for cand in candidates
                    if not pinned_edges or pinned_edges <= target_incoming_keys.get(cand, set())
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
        resolved_hashes[src_iid] = candidate_hash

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
        target.items.extend(new_items)
        target.edges.extend(new_edges)

    return CopyResult(
        items=new_items,
        edges=new_edges,
        id_map=id_map,
        uid_map=uid_map,
    )


__all__ = [
    "NODE_UID_NAMESPACE",
    "CopyResult",
    "copy_nodes",
    "default_node_uid",
    "new_node_uid",
    "node_hash",
]
