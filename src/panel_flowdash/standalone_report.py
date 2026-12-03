"""Make a standalone report from a dashboard's report.

A dashboard can carry a report, a view of the dashboard sharing its graph.
"Make a standalone report" turns it into an asset of its own, of kind
``"report"``: its graph is a copy of only the nodes the report uses, and
everything upstream of them, and its document is the dashboard's report with
its references kept to what was copied. From then on it is independent of the
dashboard, which its :attr:`~panel_flowdash.AssetModel.source` names.

The copied nodes keep their instance ids. Ids only need to be unique within
an asset, and keeping them keeps the node names that text blocks use in
``{{ node.port }}`` placeholders, so the document needs no rewriting beyond
dropping what was not copied.
"""

from __future__ import annotations

import copy
import dataclasses
import typing as t
from collections.abc import Collection, Iterable, Mapping

from panel_flowdash.asset_store import REPORT_KIND, AssetModel
from panel_flowdash.auth import Permission
from panel_flowdash.report import block_kind, map_report, placeholder_refs, report_turns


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


def standalone_report(
    source: AssetModel,
    blocks: Iterable[Mapping[str, t.Any]],
    *,
    asset_id: str,
    user_id: str,
    title: str,
) -> AssetModel:
    """Return a report asset made from *source*'s report, whose blocks are *blocks*.

    *blocks* are the report's blocks as the dashboard reads them, authored or
    derived from its tiles (see :func:`~panel_flowdash.report.report_blocks`).
    The new report holds copies of only the nodes they use and the nodes
    upstream of those, with the edges between them, the groups, turns,
    parameters and global filters that still apply, and no tile layout.
    It is owned by *user_id*, not shared, and links back to *source*.
    """
    blocks = [dict(block) for block in blocks]
    kept = with_upstream(source, used_nodes(source, blocks))
    items = [copy.deepcopy(item) for item in source.items if item.instance_id in kept]
    edges = [
        copy.deepcopy(edge) for edge in source.edges if edge.source in kept and edge.target in kept
    ]
    groups = []
    for group in source.groups:
        members = [iid for iid in group.nodes if iid in kept]
        if members:
            groups.append(dataclasses.replace(group, nodes=members))
    turn_ids = {item.origin for item in items if item.origin} | report_turns({"blocks": blocks})
    turns = [copy.deepcopy(turn) for turn in source.turns if turn.id in turn_ids]
    document = map_report(
        {"blocks": blocks},
        {iid: iid for iid in kept},
        {group.id for group in groups},
        {turn.id for turn in turns},
    )
    filters = []
    for entry in source.filters:
        entry = copy.deepcopy(entry)
        if "exclude" in entry:
            entry["exclude"] = [iid for iid in entry["exclude"] if iid in kept]
            if not entry["exclude"]:
                del entry["exclude"]
        filters.append(entry)
    return AssetModel(
        asset_id=asset_id,
        user_id=user_id,
        title=title,
        items=items,
        edges=edges,
        permission=Permission(),
        settings=copy.deepcopy(source.settings),
        turns=turns,
        parameters={
            name: copy.deepcopy(parameter)
            for name, parameter in source.parameters.items()
            if parameter.node in kept
        },
        groups=groups,
        report=document,
        filters=filters,
        kind=REPORT_KIND,
        source=source.asset_id,
    )


__all__ = ["standalone_report", "used_nodes", "with_upstream"]
