"""A detached read of a dashboard's nodes and wiring, as the YAML names them."""

from __future__ import annotations

import copy
import typing as t

from .yaml_format import (
    RESTRICTED_COMPONENT,
    dashboard_to_dict,
    dict_to_yaml,
    editor_restricted_edges,
    node_names,
)

if t.TYPE_CHECKING:
    from panel_flowdash.editor import FlowDash


def listed_nodes(editor: FlowDash, names: t.Mapping[str, str]) -> list[dict[str, t.Any]]:
    """Return ``name``, ``component`` and, when set, ``description`` and ``output_schema`` of each node.

    A node of a component the user may not use is listed as
    ``flowdash:restricted``, as the YAML writes it, with nothing else.
    """
    listed = []
    for item in editor._tile_items:
        name = names[item["instance_id"]]
        placeholder = item.get("placeholder")
        if placeholder is not None and placeholder.private:
            listed.append({"name": name, "component": RESTRICTED_COMPONENT})
            continue
        entry: dict[str, t.Any] = {"name": name, "component": item["component_id"]}
        if item.get("description"):
            entry["description"] = item["description"]
        if item.get("output_schema"):
            entry["output_schema"] = copy.deepcopy(item["output_schema"])
        listed.append(entry)
    return listed


class DashboardSnapshot:
    """The nodes and wiring of a dashboard at one moment, read once, as its YAML names them.

    Get one from :meth:`~panel_flowdash.agent.DashboardOps.snapshot`. It is
    detached from the editor: nothing it returns changes the dashboard, and an
    edit made after it was read does not show in it. Use it within one
    synchronous call, never across an edit or an ``await``, and read the
    dashboard again after either.

    Attributes
    ----------
    document
        The dashboard as plain data, as :func:`~panel_flowdash.agent.dashboard_to_yaml`
        writes it: restricted nodes are stand-ins without config or inputs,
        and their connections name only the restricted end.
    names
        Node names by instance id.
    ids
        Instance ids by node name.
    """

    def __init__(
        self,
        document: dict[str, t.Any],
        names: dict[str, str],
        listed: list[dict[str, t.Any]],
        resolved: dict[str, str],
        aliases: dict[str, str],
        ports: dict[str, dict[str, str]],
        export: dict[str, t.Any] | None = None,
    ):
        self.document = document
        self.names = names
        self.ids = {name: iid for iid, name in names.items()}
        self._listed = listed
        self._resolved = resolved
        self._aliases = aliases
        self._ports = ports
        self._export = export
        self._text: str | None = None
        self._incoming: dict[str, list[dict[str, t.Any]]] = {}
        self._outgoing: dict[str, list[dict[str, t.Any]]] = {}
        for edge in self._edges:
            source, target = edge["from"], edge["to"]
            self._outgoing.setdefault(source.split(".", 1)[0], []).append(edge)
            self._incoming.setdefault(target.split(".", 1)[0], []).append(edge)

    @classmethod
    def read(cls, editor: FlowDash) -> DashboardSnapshot:
        """Read *editor*'s canvas once, with its user's rights."""
        export = editor.export_dashboard()
        current = editor.dashboard
        document = dashboard_to_dict(
            export,
            editor_restricted_edges(editor),
            asset_id=current.asset_id if current is not None else None,
        )
        names = node_names(editor._tile_items)
        listed = listed_nodes(editor, names)
        aliases = editor._component_aliases()
        resolved = {}
        ports = {}
        for item in editor._tile_items:
            name = names[item["instance_id"]]
            placeholder = item.get("placeholder")
            if placeholder is not None and placeholder.private:
                continue
            cid = editor._resolve_component_id(item["component_id"], aliases)
            resolved[name] = cid
            spec = editor._component_specs.get(cid)
            if spec is not None and spec.port_aliases:
                live = {p.name for p in (*spec.outputs, *spec.inputs, *spec.config)}
                ports[name] = {k: v for k, v in spec.port_aliases.items() if k not in live}
        aliases = {
            former: current
            for former, current in aliases.items()
            if former not in editor._component_entries
        }
        return cls(document, names, listed, resolved, aliases, ports, export)

    # ------------------------------------------------------------------
    # Nodes
    # ------------------------------------------------------------------

    def nodes(self, component: str | None = None) -> list[dict[str, t.Any]]:
        """List the nodes in the order they were placed, as :meth:`DashboardOps.nodes` does.

        *component* may be a component's current or former id; a restricted
        node never matches it.
        """
        if component is None:
            return copy.deepcopy(self._listed)
        wanted = self._aliases.get(component, component)
        return [
            copy.deepcopy(entry)
            for entry in self._listed
            if self._resolved.get(entry["name"]) == wanted
        ]

    def component(self, name: str) -> str | None:
        """Return the component id node *name* is written with, None if there is no such node."""
        node = (self.document.get("nodes") or {}).get(name)
        return node["component"] if node is not None else None

    def resolved_component(self, name: str) -> str | None:
        """Return the current id of node *name*'s component, None for a restricted or missing node."""
        return self._resolved.get(name)

    def config(self, name: str) -> dict[str, t.Any]:
        """Return a copy of node *name*'s config as the YAML writes it, empty for a restricted node."""
        node = (self.document.get("nodes") or {}).get(name) or {}
        return copy.deepcopy(node.get("config") or {})

    def inputs(self, name: str) -> dict[str, t.Any]:
        """Return a copy of the literal values set on node *name*'s unconnected inputs."""
        node = (self.document.get("nodes") or {}).get(name) or {}
        return copy.deepcopy(node.get("inputs") or {})

    @property
    def restricted(self) -> set[str]:
        """The names of the nodes of components the user may not use."""
        return {
            name
            for name, node in (self.document.get("nodes") or {}).items()
            if node["component"] == RESTRICTED_COMPONENT
        }

    # ------------------------------------------------------------------
    # Edges
    # ------------------------------------------------------------------

    @property
    def _edges(self) -> list[dict[str, t.Any]]:
        return self.document.get("edges") or []

    def edges(self) -> list[dict[str, t.Any]]:
        """Return a copy of the edges, ``{"from": "node.port", "to": "node.port"}`` as in the YAML.

        An edge touching a restricted node names only that node on its end.
        """
        return copy.deepcopy(self._edges)

    def restricted_edges(self) -> list[dict[str, str]]:
        """Return the edges touching restricted nodes, as ``validate_dashboard`` takes them."""
        return [
            {"from": e["from"], "to": e["to"]}
            for e in self._edges
            if "." not in e["from"] or "." not in e["to"]
        ]

    def _port(self, name: str, port: str) -> str:
        return self._ports.get(name, {}).get(port, port)

    def _matches(self, ref: str, name: str, port: str | None) -> bool:
        node, dot, given = ref.partition(".")
        if node != name:
            return False
        if port is None or not dot:
            return True
        return self._port(name, given) == self._port(name, port)

    def incoming(self, name: str, port: str | None = None) -> list[dict[str, t.Any]]:
        """Return copies of the edges into node *name*, or into its input *port*, in connection order.

        A former port name matches the port's current one. A restricted
        node's edge, which names no port, counts for every port.
        """
        return [
            copy.deepcopy(edge)
            for edge in self._incoming.get(name, ())
            if self._matches(edge["to"], name, port)
        ]

    def outgoing(self, name: str, port: str | None = None) -> list[dict[str, t.Any]]:
        """Return copies of the edges out of node *name*, or out of its output *port*, in connection order."""
        return [
            copy.deepcopy(edge)
            for edge in self._outgoing.get(name, ())
            if self._matches(edge["from"], name, port)
        ]

    # ------------------------------------------------------------------
    # Text
    # ------------------------------------------------------------------

    @property
    def text(self) -> str:
        """The YAML text of :attr:`document`, as ``dashboard_to_yaml`` writes it, without a revision line."""
        if self._text is None:
            self._text = dict_to_yaml(self.document)
        return self._text


__all__ = ["DashboardSnapshot", "listed_nodes"]
