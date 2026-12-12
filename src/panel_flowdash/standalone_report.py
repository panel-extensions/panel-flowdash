"""Create a report from a dashboard, or a dashboard from a report, by copying the whole graph.

Both directions copy every node, edge, group, parameter, global filter and
provenance turn through :func:`~panel_flowdash.graph_ops.copy_nodes` so every
copied node carries ``copied_from`` provenance and fresh UUIDv4 ``uid``s while
keeping its ``instance_id`` (so ``{{ node.port }}`` placeholders, groups and
filters keep working without rewriting). The new asset's
:attr:`~panel_flowdash.AssetModel.source` points back at the asset it was made
from.

This module also provides :func:`related_assets` for sibling links between
assets connected by ``source`` or node ``copied_from`` provenance.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import typing as t
from collections.abc import Collection, Iterable, Mapping

from panel_flowdash import auto_layout
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND, AssetModel
from panel_flowdash.auth import Permission
from panel_flowdash.graph_ops import copy_nodes
from panel_flowdash.report import block_kind, map_report, placeholder_refs, report_turns
from panel_flowdash.ui.tile_bands import DEFAULT_REFERENCE_WIDTH

_SIBLING_KINDS = (DASHBOARD_KIND, REPORT_KIND)


def _node_names(model: AssetModel) -> dict[str, str]:
    from panel_flowdash.agent.yaml_format import node_names

    return node_names([item.to_dict() for item in model.items])


def used_nodes(model: AssetModel, blocks: Iterable[Mapping[str, t.Any]]) -> set[str]:
    """Return the instance ids of the nodes *blocks* show or read, in *model*.

    A node block shows its node, a group block its group's nodes and a turn
    block the nodes its turn made; a text block reads the nodes its
    placeholders name.
    """
    present = {item.instance_id for item in model.items}
    groups = {group.id: group.nodes for group in model.groups}
    ids_by_name = {name: iid for iid, name in _node_names(model).items()}
    used: set[str] = set()
    for block in blocks:
        kind = block_kind(block)
        if kind == "node":
            used.add(block["node"])
        elif kind == "group":
            used.update(groups.get(block["group"], ()))
        elif kind == "turn":
            used.update(item.instance_id for item in model.items if item.origin == block["turn"])
        elif kind == "text":
            used.update(
                ids_by_name[name]
                for name, _port in placeholder_refs(block["text"])
                if name in ids_by_name
            )
    return used & present


def with_upstream(model: AssetModel, nodes: Collection[str]) -> set[str]:
    """Return *nodes* and every node of *model* that feeds one of them, directly or not."""
    sources: dict[str, set[str]] = {}
    for edge in model.edges:
        sources.setdefault(edge.target, set()).add(edge.source)
    found = set(nodes)
    pending = list(found)
    while pending:
        for source in sources.get(pending.pop(), ()):
            if source not in found:
                found.add(source)
                pending.append(source)
    return found


def report_node_order(model: AssetModel) -> list[str]:
    """Return the unique node instance ids shown by *model*'s report blocks, in block order."""
    present = {item.instance_id for item in model.items}
    groups = {group.id: group.nodes for group in model.groups}
    ordered: list[str] = []
    seen: set[str] = set()

    def add(iid: str) -> None:
        if iid in present and iid not in seen:
            seen.add(iid)
            ordered.append(iid)

    for block in (model.report or {}).get("blocks") or []:
        kind = block_kind(block)
        if kind == "node":
            add(block["node"])
        elif kind == "group":
            for iid in groups.get(block["group"], ()):
                add(iid)
        elif kind == "turn":
            for item in model.items:
                if item.origin == block["turn"]:
                    add(item.instance_id)
    return ordered


@dataclasses.dataclass(frozen=True)
class _CopiedGraph:
    """Whole-graph components copied from a source asset via :func:`copy_nodes`."""

    items: list
    edges: list
    kept: set[str]
    groups: list
    turns: list
    parameters: dict
    filters: list


def _copy_graph_parts(source: AssetModel, *, extra_turn_ids: Collection[str] = ()) -> _CopiedGraph:
    """Copy every node, edge, group, turn, parameter and filter from *source*."""
    copied = copy_nodes(source, [item.instance_id for item in source.items])
    items = copied.items
    edges = copied.edges
    kept = set(copied.id_map)
    groups = [
        dataclasses.replace(group, nodes=[iid for iid in group.nodes if iid in kept])
        for group in source.groups
    ]
    groups = [group for group in groups if group.nodes]
    turn_ids = {item.origin for item in items if item.origin} | set(extra_turn_ids)
    turns = [copy.deepcopy(turn) for turn in source.turns if turn.id in turn_ids]
    parameters = {
        name: copy.deepcopy(parameter)
        for name, parameter in source.parameters.items()
        if parameter.node in kept
    }
    filters = []
    for entry in source.filters:
        entry = copy.deepcopy(entry)
        if "exclude" in entry:
            entry["exclude"] = [iid for iid in entry["exclude"] if iid in kept]
            if not entry["exclude"]:
                del entry["exclude"]
        filters.append(entry)
    return _CopiedGraph(
        items=items,
        edges=edges,
        kept=kept,
        groups=groups,
        turns=turns,
        parameters=parameters,
        filters=filters,
    )


def standalone_report(
    source: AssetModel,
    blocks: Iterable[Mapping[str, t.Any]],
    *,
    asset_id: str,
    user_id: str,
    title: str,
    permission: Permission | None = None,
) -> AssetModel:
    """Return a report asset made from *source*, whose blocks are *blocks*.

    Copies the entire graph of *source* (every node, edge, group, parameter,
    global filter and provenance turn) through :func:`copy_nodes` so every node
    gets a fresh ``uid`` and ``copied_from`` provenance pointing back at
    *source*. The new report has no tile layout, is owned by *user_id*, is
    shared as *permission* says (not shared when None), and sets ``source`` to
    ``source.asset_id``.
    """
    blocks = [dict(block) for block in blocks]
    parts = _copy_graph_parts(source, extra_turn_ids=report_turns({"blocks": blocks}))
    document = map_report(
        {"blocks": blocks},
        {iid: iid for iid in parts.kept},
        {group.id for group in parts.groups},
        {turn.id for turn in parts.turns},
    )
    return AssetModel(
        asset_id=asset_id,
        user_id=user_id,
        title=title,
        items=parts.items,
        edges=parts.edges,
        permission=copy.deepcopy(permission) if permission is not None else Permission(),
        settings=copy.deepcopy(source.settings),
        turns=parts.turns,
        parameters=parts.parameters,
        groups=parts.groups,
        report=document,
        filters=parts.filters,
        kind=REPORT_KIND,
        source=source.asset_id,
    )


def dashboard_from_report(
    source: AssetModel,
    *,
    asset_id: str,
    user_id: str,
    title: str,
    tile_boxes: Mapping[str, auto_layout.TileBox] | None = None,
    empty: bool = False,
    reference_width: int | None = None,
) -> AssetModel:
    """Return a dashboard asset made from a report *source* by copying its whole graph.

    When *empty* is False, nodes shown by the report's blocks (and control
    nodes from *tile_boxes*) are laid out as visible tiles with
    :func:`~panel_flowdash.auto_layout.arrange_tiles`, and all other nodes start
    hidden on the layout while staying on the dataflow canvas. When *empty* is
    True, every copied node starts hidden so the dashboard opens with an empty
    tile grid over the copied dataflow.
    """
    parts = _copy_graph_parts(source)
    items = parts.items

    if empty:
        tile_layout = [
            {"instance_id": item.instance_id, "visible": False, "index": idx}
            for idx, item in enumerate(items)
        ]
    else:
        block_nodes = report_node_order(source)
        visible_ids: list[str] = list(block_nodes)
        visible_set = set(visible_ids)
        if tile_boxes is not None:
            for item in items:
                box = tile_boxes.get(item.instance_id)
                if (
                    box is not None
                    and box.kind == "control"
                    and item.instance_id not in visible_set
                ):
                    visible_ids.append(item.instance_id)
                    visible_set.add(item.instance_id)
        if not visible_ids:
            for item in items:
                box = tile_boxes.get(item.instance_id) if tile_boxes is not None else None
                if box is None or box.kind not in auto_layout.HIDDEN_KINDS:
                    visible_ids.append(item.instance_id)
                    visible_set.add(item.instance_id)
        boxes = [
            tile_boxes[iid]
            if tile_boxes is not None and iid in tile_boxes
            else auto_layout.TileBox(id=iid, kind="chart")
            for iid in visible_ids
        ]
        width = float(reference_width or DEFAULT_REFERENCE_WIDTH)
        laid_out = auto_layout.arrange_tiles(boxes, width) if boxes else []
        hidden = [
            {"instance_id": item.instance_id, "visible": False, "index": len(laid_out) + idx}
            for idx, item in enumerate(
                item for item in items if item.instance_id not in visible_set
            )
        ]
        tile_layout = laid_out + hidden

    return AssetModel(
        asset_id=asset_id,
        user_id=user_id,
        title=title,
        items=items,
        edges=parts.edges,
        tile_layout=tile_layout,
        reference_width=reference_width,
        permission=Permission(),
        settings=copy.deepcopy(source.settings),
        turns=parts.turns,
        parameters=parts.parameters,
        groups=parts.groups,
        report=None,
        filters=parts.filters,
        kind=DASHBOARD_KIND,
        source=source.asset_id,
    )


@dataclasses.dataclass(frozen=True)
class RelatedAsset:
    """A dashboard or report connected to the open asset via ``source`` or ``copied_from``."""

    asset_id: str
    title: str
    kind: str
    #: ``"source"`` (open asset's ``source``), ``"derived"`` (its ``source`` is the open asset),
    #: ``"copied_from"`` or ``"copied_to"`` (node-level ``copied_from`` link).
    relation: str
    updated_at: dt.datetime | None = None
    created_at: dt.datetime | None = None

    @property
    def prefix(self) -> str:
        return "Report" if self.kind == REPORT_KIND else "Dashboard"

    @property
    def label(self) -> str:
        return f"{self.prefix}: {self.title}"

    @property
    def icon(self) -> str:
        return "description" if self.kind == REPORT_KIND else "dashboard"

    def subtitle(self, current_kind: str) -> str:
        """Short description of the link for menus and breadcrumbs."""
        current_noun = "report" if current_kind == REPORT_KIND else "dashboard"
        date_str = format_short_date(self.created_at)
        if self.relation == "source":
            return f"{self.prefix} · this {current_noun} was made from it"
        if self.relation == "derived":
            suffix = f" · {date_str}" if date_str else ""
            return f"{self.prefix} · made from this {current_noun}{suffix}"
        if self.relation == "copied_from":
            return f"{self.prefix} · copied nodes from it"
        suffix = f" · {date_str}" if date_str else ""
        return f"{self.prefix} · copied nodes from this {current_noun}{suffix}"


def format_short_date(value: dt.datetime | None) -> str:
    """Return a short date such as ``Dec 12`` for *value*, or ``""`` if None."""
    if value is None:
        return ""
    return f"{value.strftime('%b')} {value.day}"


def _copied_from_assets(model: AssetModel) -> set[str]:
    assets: set[str] = set()
    for item in model.items:
        origin = item.copied_from
        if isinstance(origin, Mapping):
            asset = origin.get("asset")
            if isinstance(asset, str) and asset and asset != model.asset_id:
                assets.add(asset)
    return assets


def related_assets(
    current: AssetModel,
    candidates: Iterable[AssetModel],
    *,
    allowed_kinds: Collection[str] = _SIBLING_KINDS,
) -> list[RelatedAsset]:
    """Return dashboards and reports connected to *current* via ``source`` or ``copied_from``.

    Direct ``source`` links come first (parent, then derived children newest
    first), followed by assets connected only through node ``copied_from``
    provenance (parents, then children newest first).
    """
    current_id = current.asset_id
    current_copied = _copied_from_assets(current)
    allowed = set(allowed_kinds) & set(_SIBLING_KINDS)

    # Priority order: 0 = direct parent, 1 = direct child, 2 = copied_from, 3 = copied_to.
    best: dict[str, tuple[int, RelatedAsset]] = {}

    def record(priority: int, other: AssetModel, relation: str) -> None:
        existing = best.get(other.asset_id)
        if existing is not None and existing[0] <= priority:
            return
        best[other.asset_id] = (
            priority,
            RelatedAsset(
                asset_id=other.asset_id,
                title=other.title,
                kind=other.kind,
                relation=relation,
                updated_at=other.updated_at,
                created_at=other.created_at,
            ),
        )

    for other in candidates:
        if other.asset_id == current_id or other.kind not in allowed:
            continue
        if current.source == other.asset_id:
            record(0, other, "source")
        elif other.source == current_id:
            record(1, other, "derived")
        elif other.asset_id in current_copied:
            record(2, other, "copied_from")
        elif current_id in _copied_from_assets(other):
            record(3, other, "copied_to")

    def sort_key(entry: tuple[int, RelatedAsset]) -> tuple[int, float, str]:
        priority, related = entry
        ts = -(related.updated_at.timestamp()) if related.updated_at is not None else float("inf")
        return (priority, ts, related.title.lower())

    return [related for _, related in sorted(best.values(), key=sort_key)]


__all__ = [
    "RelatedAsset",
    "dashboard_from_report",
    "format_short_date",
    "related_assets",
    "report_node_order",
    "standalone_report",
    "used_nodes",
    "with_upstream",
]
