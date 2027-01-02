"""Checking a dashboard in the YAML format against the components an editor offers."""

from __future__ import annotations

import difflib
import typing as t
from collections import defaultdict
from dataclasses import dataclass

import param

from panel_flowdash.asset_store import legacy_selection_edge
from panel_flowdash.component_aliases import component_aliases
from panel_flowdash.component_spec import ComponentSpec, InputPort, parameter_patch
from panel_flowdash.dataflow_engine import _is_list_port, connection_type
from panel_flowdash.input_literals import check_literal, explain
from panel_flowdash.namespaces import split_id
from panel_flowdash.port_types import conversion
from panel_flowdash.settings import DashboardSettings
from panel_flowdash.transforms import parse_transform
from panel_flowdash.value_text import error_text, redact_secrets

from .yaml_format import (
    FORMAT_VERSION,
    DashboardYAMLError,
    dashboard_from_dict,
    is_dashboard_yaml,
    parse_yaml,
    split_ref,
)

RESTRICTED = "flowdash:restricted"

# The Parameter an input of a node, by name, feeds on its running component, or None.
LiveInputs = t.Callable[[str, ComponentSpec, InputPort], "param.Parameter | None"]


@dataclass(frozen=True)
class Issue:
    """A problem found in a dashboard.

    Attributes
    ----------
    path
        Where it is, e.g. ``nodes.kpi.config.metric`` or ``edges[2].to``.
    message
        What is wrong and, where there is one, how to fix it.
    severity
        ``"error"`` for a problem that stops the dashboard from loading as
        written, ``"warning"`` for one it loads with, such as an input that is
        required but not connected yet.
    """

    path: str
    message: str
    severity: str = "error"

    def __str__(self) -> str:
        """Return the issue as ``<path>: <message>``."""
        return f"{self.path}: {self.message}"


def _in_other_namespaces(name: str, options: t.Iterable[str]) -> str:
    """Suggest the same component id in other namespaces, e.g. 'b:Views/map' for 'c:Views/map'."""
    local = split_id(name)[1]
    same = sorted({o for o in options if o != name and split_id(o)[1] == local})
    return f" Did you mean {' or '.join(repr(c) for c in same)}?" if same else ""


def _suggest(name: str, options: t.Iterable[str]) -> str:
    options = sorted(set(options))
    if same := _in_other_namespaces(name, options):
        return same
    close = difflib.get_close_matches(name, options, n=3, cutoff=0.5)
    if close:
        return f" Did you mean {' or '.join(repr(c) for c in close)}?"
    if options and len(options) <= 12:
        return f" Available: {', '.join(options)}."
    return ""


def _field_errors(owner, exc: param.ValidationError) -> list[Issue]:
    issues = []
    for error in exc.errors:
        name = error["loc"][0] if error["loc"] else None
        reason = redact_secrets(error["reason"])
        if name in owner.param and not owner.param[name].secret and error["code"] == "value_error":
            reason = explain(owner.param[name], ValueError(reason))
        issues.append(Issue(error["path"], reason))
    return issues


def _check_values(owner, values: dict) -> list[Issue]:
    """Check a patch without constructing a component or notifying watchers."""
    if not values:
        return []
    try:
        parameter_patch(owner, values)
    except param.ValidationError as exc:
        return _field_errors(owner, exc)
    return []


class _Checker:
    def __init__(
        self,
        specs,
        settings_class,
        aliases,
        singletons,
        restricted_nodes,
        restricted_edges,
        live_inputs=None,
    ):
        self.live_inputs = live_inputs
        self.restricted_nodes = None if restricted_nodes is None else set(restricted_nodes)
        self.restricted_edges = None if restricted_edges is None else list(restricted_edges)
        self.specs = specs
        self.settings_class = settings_class
        self.aliases = component_aliases(specs) if aliases is None else aliases
        self.singletons = set(singletons)
        self.issues: list[Issue] = []

    def error(self, path: str, message: str):
        self.issues.append(Issue(path, message))

    def warn(self, path: str, message: str):
        self.issues.append(Issue(path, message, "warning"))

    def spec_for(self, component_id: str) -> ComponentSpec | None:
        return self.specs.get(self.aliases.get(component_id, component_id)) or self.specs.get(
            component_id
        )

    def check_settings(self, settings: dict):
        params = self.settings_class.param.objects("existing")
        known = {}
        for key, value in settings.items():
            p = params.get(key)
            if p is None or key == "name":
                self.warn(
                    f"settings.{key}",
                    "is not a setting of this app and is kept as is."
                    + _suggest(key, [n for n in params if n != "name"]),
                )
                continue
            known[key] = value
        for issue in _check_values(self.settings_class, known):
            self.error(f"settings.{issue.path}", issue.message)

    def check_nodes(self, doc_nodes: dict):
        singletons = defaultdict(list)
        for name, node in doc_nodes.items():
            path = f"nodes.{name}"
            component_id = node["component"]
            if component_id == RESTRICTED:
                for key in ("config", "inputs"):
                    if node.get(key):
                        self.error(
                            f"{path}.{key}",
                            f"A restricted node keeps its stored {key}; remove '{key}'.",
                        )
                continue
            spec = self.spec_for(component_id)
            if spec is None:
                titles = {s.title: cid for cid, s in self.specs.items()}
                hint = _suggest(component_id, self.specs)
                if not hint and component_id in titles:
                    hint = f" Did you mean '{titles[component_id]}'?"
                self.error(f"{path}.component", f"Unknown component '{component_id}'.{hint}")
                continue
            if spec.component_id in self.singletons:
                singletons[spec.component_id].append(name)
            self.check_config(path, spec, node.get("config") or {})
            self.check_inputs(path, spec, node.get("inputs") or {}, name)
        for component_id, names in singletons.items():
            if len(names) > 1:
                for name in names[1:]:
                    self.error(
                        f"nodes.{name}.component",
                        f"'{self.specs[component_id].title}' can only be placed once per "
                        f"dashboard; it is already placed as '{names[0]}'.",
                    )

    def check_config(self, path: str, spec: ComponentSpec, config: dict):
        fields = {f.name: f for f in spec.config}
        params = (
            spec.config_state_class.param.objects("existing") if spec.config_state_class else {}
        )
        known = {}
        for key, value in config.items():
            name = spec.resolve_name(key)
            if name not in fields:
                if fields:
                    message = f"'{spec.title}' has no config field '{key}'." + _suggest(
                        key, fields
                    )
                else:
                    message = f"'{spec.title}' takes no config; remove '{key}'."
                self.error(f"{path}.config.{key}", message)
                continue
            if name in params:
                known[name] = value
        for issue in _check_values(spec.config_state_class, known):
            self.error(f"{path}.config.{issue.path}", issue.message)

    def check_inputs(self, path: str, spec: ComponentSpec, inputs: dict, name: str | None = None):
        ports = {port.name: port for port in spec.inputs}
        for key, value in inputs.items():
            port = ports.get(spec.resolve_name(key))
            if port is None:
                message = f"'{spec.title}' has no input '{key}'." + (
                    _suggest(key, ports) if ports else " It has no inputs."
                )
                self.error(f"{path}.inputs.{key}", message)
                continue
            live = (
                self.live_inputs(name, spec, port)
                if self.live_inputs is not None and name is not None
                else None
            )
            if value is not None and (reason := check_literal(port, value, live)) is not None:
                self.error(f"{path}.inputs.{key}", reason)

    def check_parameters(self, doc: dict):
        """Check each parameter names a config field of its node's component."""
        nodes = doc.get("nodes") or {}
        for name, parameter in (doc.get("parameters") or {}).items():
            node = nodes[parameter["node"]]
            if node["component"] == RESTRICTED:
                self.error(
                    f"parameters.{name}.node",
                    "names a restricted node, whose config you may not change.",
                )
                continue
            spec = self.spec_for(node["component"])
            if spec is None:
                continue
            first = spec.resolve_name(str(parameter["field"]).split(".")[0])
            fields = [f.name for f in spec.config]
            if first not in fields:
                self.error(
                    f"parameters.{name}.field",
                    f"'{spec.title}' has no config field '{first}'." + _suggest(first, fields),
                )

    def check_restricted(self, doc: dict):
        """Check the document keeps the canvas's restricted nodes and their connections."""
        if self.restricted_nodes is None:
            return
        nodes = doc.get("nodes") or {}
        for name in sorted(self.restricted_nodes):
            node = nodes.get(name)
            if node is None:
                self.error(
                    f"nodes.{name}",
                    f"'{name}' is a restricted node and must stay in the YAML as "
                    f"{{component: {RESTRICTED}}}; use remove_node to remove it.",
                )
            elif node.get("component") != RESTRICTED:
                self.error(
                    f"nodes.{name}.component",
                    f"'{name}' is a restricted node, whose stored component and config you "
                    f"cannot see; it cannot be replaced. Keep 'component: {RESTRICTED}'.",
                )
        for name, node in nodes.items():
            if node.get("component") == RESTRICTED and name not in self.restricted_nodes:
                self.error(
                    f"nodes.{name}.component",
                    f"'{name}' names no restricted node of this dashboard, so it would be "
                    f"dropped; '{RESTRICTED}' only stands in for stored nodes.",
                )
        bare = [
            (e["from"], e["to"])
            for e in doc.get("edges") or []
            if isinstance(e, dict)
            and ("." not in str(e.get("from")) or "." not in str(e.get("to")))
        ]
        for edge in self.restricted_edges or ():
            if (edge["from"], edge["to"]) not in bare:
                self.error(
                    "edges",
                    f"keep {{from: {edge['from']}, to: {edge['to']}}}: connections of "
                    "restricted nodes cannot be removed or changed.",
                )
        stored = {(e["from"], e["to"]) for e in self.restricted_edges or ()}
        for pair in bare:
            if pair not in stored:
                self.error(
                    "edges",
                    f"{{from: {pair[0]}, to: {pair[1]}}} is not a stored connection of a "
                    "restricted node; those can be kept but not added or moved.",
                )

    def check_report(self, doc: dict):
        """Warn about text placeholders naming no node or output, and tables of nodes without outputs.

        Readers see such a placeholder or block empty, so it loads, but its author should know.
        """
        from panel_flowdash.report import placeholder_refs, text_problems

        nodes = doc.get("nodes") or {}
        for i, block in enumerate((doc.get("report") or {}).get("blocks") or []):
            path = f"report.blocks[{i}]"
            if "text" in block:
                for problem in text_problems(None, block["text"]):
                    self.warn(f"{path}.text", problem)
                for name, port in dict.fromkeys(placeholder_refs(block["text"])):
                    node = nodes.get(name)
                    if node is None:
                        self.warn(
                            f"{path}.text",
                            f"'{{{{ {name}.{port} }}}}' names no node, so it shows nothing."
                            + _suggest(name, nodes),
                        )
                        continue
                    if node["component"] == RESTRICTED:
                        continue
                    spec = self.spec_for(node["component"])
                    if spec is None:
                        continue
                    outputs = [p.name for p in spec.outputs]
                    if spec.resolve_name(port) not in outputs:
                        self.warn(
                            f"{path}.text",
                            f"'{{{{ {name}.{port} }}}}': '{name}' has no output '{port}', "
                            "so it shows nothing." + _suggest(port, outputs),
                        )
            elif block.get("show") == "table" and block.get("node") in nodes:
                node = nodes[block["node"]]
                spec = self.spec_for(node["component"])
                if spec is not None and not spec.outputs:
                    self.warn(
                        f"{path}.show",
                        f"'{block['node']}' has no output to show as a table, so it shows nothing.",
                    )

    def check_edges(self, doc: dict):
        nodes = doc.get("nodes") or {}
        components = {name: node["component"] for name, node in nodes.items()}
        incoming = defaultdict(list)
        # Inputs fed by a restricted node, through an edge whose source port is hidden.
        hidden: dict[tuple[str, str], str] = {}
        for edge in self.restricted_edges or ():
            target, _, port = edge["to"].partition(".")
            if port and target in components:
                hidden[(target, port)] = f"{{from: {edge['from']}, to: {edge['to']}}}"
        seen = set()
        graph = defaultdict(set)
        for i, edge in enumerate(doc.get("edges") or []):
            path = f"edges[{i}]"
            source, source_port = split_ref(edge["from"], f"{path}.from")
            target, target_port = split_ref(edge["to"], f"{path}.to")
            target_spec = self.spec_for(components[target])
            if legacy_selection_edge(target_spec, source_port, target_port):
                continue
            key = (source, source_port, target, target_port)
            if key in seen:
                self.error(path, f"Duplicate of an earlier edge {edge['from']} -> {edge['to']}.")
                continue
            seen.add(key)
            if source == target:
                self.error(path, "An edge cannot connect a node to itself.")
                continue
            restricted = [n for n in (source, target) if components.get(n) == RESTRICTED]
            if restricted and source_port is not None and target_port is not None:
                self.error(
                    path,
                    f"'{restricted[0]}' is restricted: its connections are kept as stored "
                    "and cannot be added or changed. Remove this edge.",
                )
                continue
            if restricted:
                # A stored connection with a hidden port: the input it feeds is taken.
                graph[source].add(target)
                if target_port is not None and self.restricted_edges is None:
                    port = target_spec.resolve_name(target_port) if target_spec else target_port
                    hidden[(target, port)] = path
                continue
            graph[source].add(target)
            source_spec = self.spec_for(components[source])
            output = input_ = None
            if source_spec is not None:
                output = next(
                    (
                        p
                        for p in source_spec.outputs
                        if p.name == source_spec.resolve_name(source_port)
                    ),
                    None,
                )
                if output is None:
                    hint = _suggest(source_port, [p.name for p in source_spec.outputs])
                    if any(p.name == source_port for p in source_spec.inputs):
                        hint = f" '{source_port}' is an input; 'from' names an output."
                    elif not source_spec.outputs:
                        hint = " It has no outputs."
                    self.error(
                        f"{path}.from",
                        f"'{source}' ({source_spec.title}) has no output '{source_port}'.{hint}",
                    )
            if target_spec is not None:
                input_ = next(
                    (
                        p
                        for p in target_spec.inputs
                        if p.name == target_spec.resolve_name(target_port)
                    ),
                    None,
                )
                if input_ is None:
                    hint = _suggest(target_port, [p.name for p in target_spec.inputs])
                    if any(p.name == target_port for p in target_spec.outputs):
                        hint = f" '{target_port}' is an output; 'to' names an input."
                    elif not target_spec.inputs:
                        hint = " It has no inputs."
                    self.error(
                        f"{path}.to",
                        f"'{target}' ({target_spec.title}) has no input '{target_port}'.{hint}",
                    )
            transform = edge.get("transform") or []
            try:
                parse_transform(transform)
            except ValueError as exc:
                self.error(f"{path}.transform", error_text(exc))
            if output is None or input_ is None:
                continue
            incoming[(target, input_.name)].append(path)
            expected = connection_type(input_)
            if not transform and conversion(output.type, expected) is None:
                self.error(
                    path,
                    f"Type mismatch: output '{source_port}' of '{source}' produces "
                    f"'{output.type}' but input '{target_port}' of '{target}' expects "
                    f"'{expected}'. Connect a matching output or add a transform.",
                )
        for (target, port), paths in incoming.items():
            target_spec = self.spec_for(components[target])
            input_ = next(p for p in target_spec.inputs if p.name == port)
            if _is_list_port(input_):
                continue
            if (target, port) in hidden:
                for extra in paths:
                    self.error(
                        extra,
                        f"Input '{port}' of '{target}' is already fed by a restricted node "
                        f"({hidden[target, port]}), which you cannot change; an input takes "
                        "one edge unless it accepts a list.",
                    )
            elif len(paths) > 1:
                for extra in paths[1:]:
                    self.error(
                        extra,
                        f"Input '{port}' of '{target}' already has a connection "
                        f"({paths[0]}); an input takes one edge unless it accepts a list.",
                    )
        self.check_cycles(graph)
        for name, component_id in components.items():
            spec = self.spec_for(component_id)
            if spec is None:
                continue
            literals = {spec.resolve_name(k) for k in (nodes[name].get("inputs") or {})}
            for port in spec.inputs:
                if (
                    port.required
                    and (name, port.name) not in incoming
                    and (name, port.name) not in hidden
                    and port.name not in literals
                ):
                    self.warn(
                        f"nodes.{name}",
                        f"Required input '{port.name}' is not connected, so '{name}' "
                        "waits for it and shows nothing.",
                    )

    def check_cycles(self, graph: dict[str, set[str]]):
        state: dict[str, int] = {}
        reported = set()
        for root in sorted(graph):
            if root in state:
                continue
            # Iterative depth-first search, so long chains cannot overflow the stack.
            path: list[str] = [root]
            branches = [iter(sorted(graph.get(root, ())))]
            state[root] = 1
            while branches:
                nxt = next(branches[-1], None)
                if nxt is None:
                    state[path.pop()] = 2
                    branches.pop()
                    continue
                if state.get(nxt) == 1:
                    cycle = [*path[path.index(nxt) :], nxt]
                    key = frozenset(cycle)
                    if key not in reported:
                        reported.add(key)
                        self.error(
                            "edges",
                            f"The edges form a cycle: {' -> '.join(cycle)}. Values must "
                            "flow one way; remove one of these edges.",
                        )
                elif nxt not in state:
                    state[nxt] = 1
                    path.append(nxt)
                    branches.append(iter(sorted(graph.get(nxt, ()))))

    def check_layout(self, doc: dict, controls: t.Collection[str]):
        layout = doc.get("layout") or {}
        nodes = doc.get("nodes") or {}
        bands = [("layout.tiles", layout.get("tiles") or [])]
        bands += [
            (f"layout.responsive.{band}", tiles)
            for band, tiles in (layout.get("responsive") or {}).items()
        ]
        breakpoints = {str(b) for b in layout.get("breakpoints") or []}
        for band in layout.get("responsive") or {}:
            if breakpoints and str(band) not in breakpoints:
                self.warn(
                    f"layout.responsive.{band}",
                    f"is not one of the breakpoints {sorted(breakpoints)} and is never used.",
                )
        for base, tiles in bands:
            first: dict[str, int] = {}
            for i, tile in enumerate(tiles):
                path = f"{base}[{i}]"
                name = tile["node"]
                if name in first:
                    self.error(
                        path,
                        f"'{name}' already has a tile at {base}[{first[name]}]; each node "
                        "has at most one tile.",
                    )
                    continue
                first[name] = i
                component_id = nodes[name]["component"]
                spec = self.spec_for(component_id)
                if spec is not None and spec.component_id in controls:
                    self.warn(
                        path,
                        f"'{name}' is a control, shown in the controls bar, so its tile "
                        "entry is ignored.",
                    )
                width = tile.get("width")
                if width is not None and not 0 < width <= 100:
                    self.error(
                        f"{path}.width",
                        f"is a percentage of the row, between 0 and 100, got {width}.",
                    )
                cap = tile.get("max_width")
                if cap is not None and cap <= 0:
                    self.error(f"{path}.max_width", f"must be a positive pixel width, got {cap}.")
                height = tile.get("height")
                if height is not None and height <= 0:
                    self.error(f"{path}.height", f"must be a positive pixel height, got {height}.")


def validate_dashboard(
    data: str | bytes | dict,
    specs: t.Mapping[str, ComponentSpec],
    *,
    settings_class: type[DashboardSettings] = DashboardSettings,
    aliases: t.Mapping[str, str] | None = None,
    controls: t.Collection[str] = (),
    singletons: t.Collection[str] = (),
    restricted_nodes: t.Collection[str] | None = None,
    restricted_edges: t.Collection[dict] | None = None,
) -> list[Issue]:
    """Check a dashboard in the YAML format and return the problems found.

    Checks the document's structure, that every component exists, every config
    field and setting exists and takes its value, every edge joins an existing
    output to an existing input of a compatible type and carries a valid
    transform, that inputs have one edge unless they accept a list, that the
    edges form no cycle and that every node has at most one tile of a valid
    size. Each message says what is wrong and how to fix it.

    Parameters
    ----------
    data
        The YAML text, or the parsed document.
    specs
        The components the dashboard may place, keyed by id. A component
        missing from it is reported as unknown, so pass only the ones the user
        may use.
    settings_class
        The class of the dashboard settings.
    aliases
        Former component ids mapped to current ones. Defaults to the aliases
        declared by the supplied specs.
    controls
        The ids of the components shown in the controls bar rather than as tiles.
    singletons
        The ids of the components that can be placed once per dashboard.
    restricted_nodes, restricted_edges
        The restricted nodes of the dashboard the document will be loaded
        into, by name, and their connections, as the edges
        :func:`~panel_flowdash.agent.dashboard_to_yaml` writes for them
        (``{"from": "secret", "to": "table.data"}``). With them the document
        must keep both unchanged, and the inputs they feed count as taken
        whatever the document says. Without them, the document's own bare
        edges are trusted.

    Returns
    -------
    list of Issue
        Empty when the dashboard is valid. Only issues with severity
        ``"error"`` stop it from loading as written.
    """
    doc, issues = check_structure(data)
    if issues:
        return issues
    return check_semantics(
        doc,
        specs,
        settings_class=settings_class,
        aliases=aliases,
        controls=controls,
        singletons=singletons,
        restricted_nodes=restricted_nodes,
        restricted_edges=restricted_edges,
    )


def check_structure(data: str | bytes | dict) -> tuple[dict, list[Issue]]:
    """Parse a dashboard and check its shape: the format line, every key and the type of every value.

    Returns the document and an empty list, or the first problem found. The
    other checks read the document as mappings, so they run only on a
    document that passes this one.
    """
    try:
        doc = parse_yaml(data) if isinstance(data, (str, bytes)) else data
        if not is_dashboard_yaml(doc):
            raise DashboardYAMLError(
                "document", f"must be a mapping that starts with 'flowdash: {FORMAT_VERSION}'."
            )
        dashboard_from_dict(doc)
    except DashboardYAMLError as exc:
        return {}, [Issue(exc.path, exc.reason)]
    return doc, []


def check_semantics(
    doc: dict,
    specs: t.Mapping[str, ComponentSpec],
    *,
    settings_class: type[DashboardSettings] = DashboardSettings,
    aliases: t.Mapping[str, str] | None = None,
    controls: t.Collection[str] = (),
    singletons: t.Collection[str] = (),
    restricted_nodes: t.Collection[str] | None = None,
    restricted_edges: t.Collection[dict] | None = None,
    live_inputs: LiveInputs | None = None,
) -> list[Issue]:
    """Check a document that passed :func:`check_structure` against the components, see :func:`validate_dashboard`.

    *live_inputs* returns the Parameter a node's input feeds on the running
    component, by node name, or None; a node's literals are checked against
    it, see :func:`~panel_flowdash.input_literals.check_literal`, so a
    Selector takes the options its component set at runtime.
    """
    checker = _Checker(
        specs,
        settings_class,
        aliases,
        singletons,
        restricted_nodes,
        restricted_edges,
        live_inputs,
    )
    checker.check_settings(doc.get("settings") or {})
    checker.check_nodes(doc.get("nodes") or {})
    checker.check_parameters(doc)
    checker.check_restricted(doc)
    checker.check_edges(doc)
    checker.check_layout(doc, set(controls))
    checker.check_report(doc)
    return checker.issues


__all__ = ["Issue", "check_semantics", "check_structure", "validate_dashboard"]
