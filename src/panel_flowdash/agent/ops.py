"""Operations on dashboards, as the person using an editor may perform them.

:class:`DashboardOps` is the surface an AI agent edits dashboards through. It
works on a :class:`~panel_flowdash.editor.FlowDash` editor, so every change
goes through the same calls, component permissions and import checks as the
editor's own UI, and nothing it does can exceed what the editor's user may do.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
import typing as t
import unicodedata
from dataclasses import dataclass, field
from functools import partial

import panel as pn
import param
import yaml

from panel_flowdash import auto_layout, web_tables
from panel_flowdash.asset_store import DASHBOARD_KIND, AssetModel, AssetStoreError
from panel_flowdash.component_spec import ComponentSpec, InputPort, parameter_patch
from panel_flowdash.config_check import (
    CHECK_TIMEOUT,
    CheckResult,
    DetachedDashboard,
    check_node,
    check_node_sync,
    effective_config,
    node_config,
    planned_inputs,
    recheck_node,
    run_check,
    run_check_sync,
)
from panel_flowdash.dataflow_engine import _is_list_port, connection_type
from panel_flowdash.editor import (
    _SESSION_EDITORS,
    FILL_HEIGHT,
    FlowDash,
    _fills_tile,
    _ReadOnlyEditorError,
    copy_context,
    export_model,
)
from panel_flowdash.global_filters import (
    FilterError,
    accepts_filters,
    check_filters,
    check_value,
    filter_label,
)
from panel_flowdash.input_literals import check_literal, port_literal
from panel_flowdash.namespaces import ComponentView
from panel_flowdash.parameters import ContractError, ParameterError
from panel_flowdash.port_types import ANY, normalize_port_type, port_types_compatible
from panel_flowdash.report import (
    PlaceholderHint,
    ReportError,
    bare_braces,
    block_kind,
    call_placeholder_hint,
    insert_block,
    move_block,
    remove_block,
    report_blocks,
    set_title,
    update_block,
    value_problems,
)
from panel_flowdash.turns import _agent_source
from panel_flowdash.ui import tile_layout
from panel_flowdash.ui.roles import component_role

from .extensions import placement_refusal, running_tool
from .preview import node_health, output_failures, preview_editor
from .schema import component_schema
from .snapshot import (
    DashboardSnapshot,
    listed_nodes,
    read_canvas,
    restricted_ids,
    text_revision,
    web_document,
)
from .validation import (
    Issue,
    LiveInputs,
    _check_values,
    _field_errors,
    _suggest,
    check_semantics,
    check_structure,
)
from .yaml_format import (
    RESTRICTED_COMPONENT,
    DashboardYAMLError,
    _Dumper,
    _report as _report_doc,
    dashboard_from_dict,
    dashboard_to_dict,
    dashboard_to_yaml,
    dict_to_yaml,
    load_yaml,
    node_names,
    parse_yaml,
    split_port,
)

logger = logging.getLogger(__name__)


class OperationError(ValueError):
    """An operation was refused because of what it asked for, e.g. a port that does not exist.

    The message says what to change, so an agent can retry with a fix.
    """


def _tile_text(names: dict[str, str], entry: dict, shown: float | None = None) -> str:
    """Describe a tile's layout entry as its node's name, width and height, e.g. ``kpi 25% 130px``.

    A tile without a height of its own is ``auto``, with the height the
    dashboard gives it: *shown* pixels, e.g. ``auto (360px)`` for a view
    that fills its tile, else ``auto (content)``.
    """
    text = f"{names.get(entry['instance_id'], entry['instance_id'])} "
    text += f"{min(100.0, entry.get('width') or 100.0):g}%"
    height = entry.get("height")
    if height is not None:
        text += f" {height:g}px"
    else:
        text += f" auto ({shown:g}px)" if shown is not None else " auto (content)"
    if entry.get("under"):
        text += f" (under {names.get(entry['under'], entry['under'])})"
    return text


def _kept_from_agent(p: param.Parameter) -> bool:
    """Whether the config field *p* is the app's to write, e.g. a stored result or an approval."""
    return (p.metadata or {}).get("flowdash", {}).get("agent") is False


def _refuse_config(what: str, problems: list[str]):
    """Raise an :class:`OperationError` listing the problems a config check found."""
    if len(problems) == 1:
        raise OperationError(f"{what}: {problems[0]}")
    if problems:
        raise OperationError(f"{what}:\n" + "\n".join(f"- {p}" for p in problems))


def _check_issues(path: str, result: CheckResult) -> list[Issue]:
    """Return a config check's problems as errors at *path*, and its warnings as warnings."""
    return [Issue(path, problem) for problem in result] + [
        Issue(path, warning, "warning") for warning in result.warnings
    ]


def _no_input(name: str, spec: t.Any, key: str) -> str:
    """Say that node *name* has no input *key*, which may be one of its outputs, and list its ports."""
    inputs = [p.name for p in spec.inputs]
    outputs = [p.name for p in spec.outputs]
    message = f"'{name}' ({spec.title}) has no input '{key}'."
    if spec.resolve_name(key) in outputs:
        message += (
            f" '{key}' is an output of '{name}': its value is computed, so it cannot be set; "
            "connect it to another node's input to use it."
        )
    elif (close := _suggest(key, inputs)).startswith(" Did you mean"):
        message += close
    listed = (
        f" Its inputs: {', '.join(inputs) or 'none'}; its outputs: {', '.join(outputs) or 'none'}."
    )
    if not inputs:
        listed += " Change its config instead."
    return message + listed


def _short(text: t.Any, limit: int = 40) -> str:
    """Quote *text* for a message, cut to *limit* characters, as it may be long or made up."""
    text = str(text)
    return repr(text if len(text) <= limit else text[:limit] + "…")


def _check_column(column: t.Any):
    """Refuse a column name no table could have: empty, too long or with control characters."""
    if not isinstance(column, str) or not column.strip():
        raise OperationError("Name the column to filter by, e.g. 'state'.")
    if len(column) > MAX_COLUMN_LENGTH:
        raise OperationError(
            f"A column name has at most {MAX_COLUMN_LENGTH} characters; {_short(column)} has "
            f"{len(column)}. Use the name the views' data gives the column."
        )
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in column):
        raise OperationError(
            f"The column name {_short(column)} holds control characters; use the name the "
            "views' data gives the column."
        )


def _incoming(edges: t.Any) -> dict[str, tuple[list[str], set[str]]]:
    """Group the edges of a dashboard document by the node they feed.

    Each node gets its incoming edges in a comparable form and the input
    ports they connect.
    """
    groups: dict[str, tuple[list[str], set[str]]] = {}
    for edge in edges if isinstance(edges, list) else ():
        if not isinstance(edge, dict):
            continue
        target, dot, port = str(edge.get("to", "")).partition(".")
        found, ports = groups.setdefault(target, ([], set()))
        found.append(json.dumps(edge, sort_keys=True, default=str))
        if dot:
            ports.add(port)
    for found, _ in groups.values():
        found.sort()
    return groups


def _unwired_inputs(
    spec,
    literals: dict[str, t.Any],
    wired: set[str],
    live: t.Callable[[InputPort], param.Parameter | None] | None = None,
) -> dict[str, t.Any]:
    """Return the values of a new node's inputs that no edge connects, by port.

    That is the literal a dashboard document gives an input, or else the
    value a newly placed node starts with: the port's default, or an empty
    list for a list input. *live* returns the Parameter an input feeds on the
    node's running component, if it has one, see `check_literal`.
    """
    wired = {spec.resolve_name(port) for port in wired}
    ports = {p.name: p for p in spec.inputs}
    inputs = {}
    for port in spec.inputs:
        if port.name in wired:
            continue
        if port.default is not None:
            inputs[port.name] = copy.deepcopy(port.default)
        elif _is_list_port(port):
            inputs[port.name] = []
    for key, value in literals.items():
        port = ports.get(spec.resolve_name(key))
        if port is None or port.name in wired or value is None:
            continue
        parameter = live(port) if live is not None else None
        if check_literal(port, value, parameter) is None:
            inputs[port.name] = port_literal(port, copy.deepcopy(value))
    return inputs


@dataclass(frozen=True)
class TilePlacement:
    """Where a node's tile is on the dashboard, as `DashboardOps.tile` reads it.

    ``area`` is ``"grid"``, ``"top"`` (the controls row above the grid) or
    ``"sidebar"``. ``width`` is in percent of a grid row and ``height`` in
    pixels, each None when the tile has none of its own; ``shown_height`` is
    the height it is shown at, its own or the one it fills, None when its
    content sizes it.
    """

    area: str
    visible: bool
    width: float | None = None
    height: float | None = None
    shown_height: float | None = None


class NothingChanged(Exception):
    """A request that changes nothing, by design rather than by mistake; its message says why."""


class OutputUnavailable(Exception):
    """A node has no output value to read yet, or it failed, as a preview reports it.

    ``status`` is ``"waiting"``, ``"pending"`` or ``"failed"``. It is not an
    :class:`OperationError`, since asking again does not help until the
    dashboard changes; a pending node's value arrives once it has settled,
    see :meth:`DashboardOps.settled`.
    """

    def __init__(self, name: str, status: str, message: str):
        state = {
            "failed": "has failed",
            "pending": "is still updating, wait for the dashboard to settle",
        }.get(status, "is waiting")
        super().__init__(f"'{name}' {state}: {message}")
        self.name = name
        self.status = status
        self.message = message


class NotApplied(OperationError):
    """A request that asking again cannot fix, e.g. a chart moved to the top bar.

    Tools report it as their result rather than asking the agent to retry.
    """


class NotFound(OperationError, KeyError):
    """The dashboard asked for does not exist, or the user may not open it."""

    @classmethod
    def dashboard(cls, dashboard_id: str) -> NotFound:
        return cls(f"No dashboard '{dashboard_id}'. Call list_dashboards to see yours.")

    def __str__(self) -> str:
        """Return the message, without the quotes ``KeyError`` adds."""
        return str(self.args[0]) if self.args else ""


# The longest dashboard title set_title accepts.
MAX_TITLE_LENGTH = 200

# The longest column name add_filter accepts.
MAX_COLUMN_LENGTH = 128

# Refusal when an operation runs before any dashboard is open.
_HIDDEN_SOURCE = "Only people who can edit this dashboard may read its definition."

_NO_OPEN_DASHBOARD = (
    "No dashboard is open. Call new_dashboard to start a blank dashboard, "
    "open_dashboard to open an existing one (call list_dashboards to see them), "
    "or new_dashboard_from_template only when a template clearly fits."
)


def _clean_title(title: t.Any, *, default: str | None = None) -> str:
    """Validate and normalise a dashboard title; return *default* when empty and one is given."""
    if default is not None and (title is None or (isinstance(title, str) and not title.strip())):
        return default
    if not isinstance(title, str) or not title.strip():
        raise OperationError("Give the dashboard a title, e.g. 'Wind fleet overview'.")
    if any(unicodedata.category(c) in ("Cc", "Cf") and not c.isspace() for c in title):
        raise OperationError(
            "A title holds no control or formatting characters; write it as plain text."
        )
    cleaned = " ".join(title.split())
    if len(cleaned) > MAX_TITLE_LENGTH:
        raise OperationError(f"A title has at most {MAX_TITLE_LENGTH} characters.")
    return cleaned


# How long a preview or a bulk replace may take to import and start its components.
DEFAULT_TIMEOUT = 30

# The frame choices of a tile and the layout value each stores; None drops the tile's own.
_FRAMES = {"default": None, "framed": True, "unframed": False}

_REVISION = re.compile(r"# revision: (?P<token>[0-9a-f]+)\s*")


def without_provenance(doc: t.Any, turns: t.Sequence[dict] | None = None) -> t.Any:
    """Return a copy of a YAML document without its turns, node origins and report block origins.

    Only the editor records who made which change, so they are dropped from
    YAML an agent or another caller of :class:`DashboardOps` writes. Pass the
    YAML turns of the dashboard the document is meant for as *turns*: when
    its report has turn blocks, they are checked against those instead.
    """
    if not isinstance(doc, dict):
        return doc
    doc = {key: value for key, value in doc.items() if key != "turns"}
    report = doc.get("report")
    if isinstance(report, dict) and isinstance(report.get("blocks"), list):
        blocks = [
            {key: value for key, value in block.items() if key != "origin"}
            if isinstance(block, dict)
            else block
            for block in report["blocks"]
        ]
        doc["report"] = {**report, "blocks": blocks}
        if turns and any(isinstance(b, dict) and "turn" in b for b in blocks):
            doc["turns"] = copy.deepcopy(list(turns))
    nodes = doc.get("nodes")
    if isinstance(nodes, dict):
        doc["nodes"] = {
            name: (
                {key: value for key, value in node.items() if key != "origin"}
                if isinstance(node, dict)
                else node
            )
            for name, node in nodes.items()
        }
    return doc


def read_revision(text: str) -> str | None:
    """Return the revision a YAML text from :meth:`DashboardOps.get_dashboard` was read at.

    Only a ``# revision: <token>`` comment on the first line counts.
    """
    first = text.split("\n", 1)[0]
    match = _REVISION.fullmatch(first)
    return match["token"] if match else None


def _yaml(value: t.Any) -> str:
    return yaml.dump(value, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=88)


_REPORT_OPS = ("insert", "update", "move", "remove", "title")


def _report_operation(report: dict, operation: t.Any) -> tuple[dict, str]:
    """Apply one operation of :meth:`DashboardOps.edit_report` to *report*, nodes by name.

    Returns the changed report and a label for the turn's summary.
    """
    if not isinstance(operation, dict):
        raise ReportError("op", f"each operation must be a mapping, got {operation!r}.")
    op = operation.get("op")
    if op not in _REPORT_OPS:
        raise ReportError("op", f"must be one of {', '.join(_REPORT_OPS)}, got {op!r}.")
    allowed = {
        "insert": ("block", "index"),
        "update": ("index", "block"),
        "move": ("index", "to"),
        "remove": ("index",),
        "title": ("title",),
    }[op]
    unknown = [key for key in operation if key not in ("op", *allowed)]
    if unknown:
        raise ReportError(
            unknown[0], f"is not a key of a {op} operation; it takes {', '.join(allowed)}."
        )
    blocks = report.get("blocks") or []
    index = operation.get("index")
    if op == "title":
        return set_title(report, operation.get("title")), "Renamed the report"
    if op == "insert":
        block = operation.get("block")
        report = insert_block(report, index, block)
        return report, _block_label("Added", block)
    if op == "update" and isinstance(operation.get("block"), dict):
        report = update_block(report, index, **operation["block"])
        return report, _block_label("Changed", report["blocks"][index])
    if op == "update":
        raise ReportError("block", "give the keys to change as a mapping.")
    if op == "move":
        return move_block(report, index, operation.get("to")), "Reordered the report"
    removed = blocks[index] if isinstance(index, int) and 0 <= index < len(blocks) else None
    report = remove_block(report, index)
    return report, _block_label("Removed", removed)


def _block_label(verb: str, block: t.Any) -> str:
    """Describe a change of a report block for a turn's summary, naming nodes but no prose."""
    kind = block_kind(block) if isinstance(block, dict) and block else None
    where = "from" if verb == "Removed" else "in" if verb == "Changed" else "to"
    if kind == "node":
        if verb == "Changed":
            return f"Changed how the report shows {block['node']}"
        return f"{verb} {block['node']} {where} the report"
    if kind == "text":
        return {
            "Added": "Wrote a paragraph in the report",
            "Changed": "Rewrote a paragraph in the report",
        }.get(verb, "Removed a paragraph from the report")
    noun = {"heading": "a heading", "group": "a group", "turn": "a question"}.get(kind, "a block")
    return f"{verb} {noun} {where} the report"


@dataclass
class ReportInsertion:
    """Insertion cursor for an inline Ask request in the Report view.

    While active on :attr:`DashboardOps.report_insert`, nodes added by the
    agent and ``edit_report`` inserts without an explicit index land at
    :attr:`cursor` in order instead of at the end of the report.
    """

    index: int
    inserted: int = 0
    explicit_blocks: bool = False
    auto_nodes: list[str] = field(default_factory=list)

    @property
    def cursor(self) -> int:
        return self.index + self.inserted


class DashboardOps:
    """Read and edit dashboards through an editor, with its user's rights.

    Nodes and ports are named as in the dashboard YAML (see
    :func:`~panel_flowdash.agent.dashboard_to_yaml`): a node by its name, a
    port as ``"<node>.<port>"``. Every change applies to the editor's canvas
    and marks it dirty; nothing is stored until :meth:`save`.

    Rights follow the editor: components its ``authorize_component`` refuses
    can neither be listed nor placed, nodes of such components cannot be
    changed, dashboards its ``authorize_dashboard`` does not let the user view
    are reported as missing, and while it is ``read_only`` (the user may not
    edit the dashboard) every change is refused.

    Parameters
    ----------
    editor
        The editor to work through: the one on screen, or one without a page
        built for the purpose, e.g. ``FlowDash(components, store=store,
        authorize_component=..., authorize_dashboard=...)``.
    """

    # Seconds a component's config check may take, see ``register(check_config=)``.
    check_timeout: float = CHECK_TIMEOUT

    #: Seconds the agent's tools wait for running async outputs to finish
    #: before reporting a node's status and values, see :meth:`settled`.
    settle_timeout: float = CHECK_TIMEOUT

    #: The :class:`~panel_flowdash.agent.camera.DashboardCamera` on the user's page,
    #: which lets the agent see the dashboard; None without a page.
    camera: t.Any = None

    #: Whether the edit tools publish the dashboard as a version after each edit.
    versioned: bool = True

    #: Whether the latest add_node appended a standalone report block for the new node.
    last_report_block: bool = False

    #: Called with a node's component id and instance for the
    #: :class:`~panel_flowdash.report.PlaceholderHint` of a component that
    #: declares none itself, see ``FlowDashApp.agent_placeholder_hint``.
    placeholder_hint: t.Callable[[str, t.Any], PlaceholderHint | None] | None = None

    #: Called with these operations for text :meth:`report_context_text` gives
    #: the agent after the report, e.g. what data its placeholders can read;
    #: see ``FlowDashApp.agent_report_context``.
    report_context: t.Callable[[DashboardOps], str | None] | None = None

    def __init__(self, editor: FlowDash):
        self.editor = editor
        # What the config check found on the latest add_node, set_config,
        # connect or disconnect, warnings included.
        self.last_check: CheckResult = CheckResult()
        # Block index of the latest auto-inserted report block, when inserting inline.
        self.last_report_block_index: int | None = None
        # Active insertion context during an inline Ask request in the Report view.
        self.report_insert: ReportInsertion | None = None
        # The tile sizes place_tile set in the current request, by instance id,
        # which arrange_tiles keeps.
        self.sized_tiles: dict[str, dict[str, float]] = {}
        # What the latest place_tile did not apply as asked, for the agent.
        self.layout_notes: list[str] = []

    # ------------------------------------------------------------------
    # Rights
    # ------------------------------------------------------------------

    def _stored(self, dashboard_id: str) -> AssetModel:
        model = self._stored_if_present(dashboard_id)
        if model is None:
            raise NotFound.dashboard(dashboard_id)
        return model

    def _stored_if_present(self, dashboard_id: str) -> AssetModel | None:
        editor = self.editor
        model = editor.store._load_any(dashboard_id) if editor.store is not None else None
        if model is None:
            return None
        if not editor._dashboard_authorized(model, "view"):
            raise NotFound.dashboard(dashboard_id)
        if model.kind not in editor.asset_kinds:
            raise OperationError(f"{model.kind.capitalize()}s are turned off in this app.")
        return model

    def _can_read_source(self, model: AssetModel, current: bool = False) -> bool:
        """Whether the user may see the dashboard's components and config, as Download shows them.

        With *current*, *model* is the dashboard in the editor, whose
        ``read_only`` state also applies.
        """
        editable = not (current and self.editor.read_only)
        if editable and self.editor._dashboard_authorized(model, "edit"):
            return True
        return not self.editor.inspect_outputs or bool(
            model.settings.get("viewers_can_inspect", False)
        )

    def _can_sample(self) -> bool:
        """Whether the user may see output values, as the tiles' Inspect action shows them."""
        editor = self.editor
        return not editor.read_only or (
            editor.inspect_outputs and editor.settings.viewers_can_inspect
        )

    def _source_visible(self, model: AssetModel | None = None) -> bool:
        """Whether the user may see the open dashboard's definition; *model* is a fresh ``editor.to_model()``."""
        if not self.has_open_dashboard:
            return True
        current = self.editor.dashboard
        return current is None or self._can_read_source(
            model if model is not None else self.editor.to_model(), current=True
        )

    @property
    def has_open_dashboard(self) -> bool:
        """Whether a dashboard is open for editing.

        A standalone :class:`~panel_flowdash.editor.FlowDash` canvas is always
        open; :class:`~panel_flowdash.agent.live.LiveDashboardOps` overrides
        this to require an open dashboard in the app.
        """
        return True

    def _require_open_dashboard(self):
        """Refuse an open-dashboard operation when no dashboard is open."""
        if not self.has_open_dashboard:
            raise OperationError(_NO_OPEN_DASHBOARD)

    def _require_edit(self):
        """Refuse an edit the user may not make; called right before an operation changes the dashboard."""
        self._check_edit()

    def _check_edit(self):
        """Refuse an edit the user may not make, without preparing the editor for it."""
        editor = self.editor
        self._require_open_dashboard()
        if editor.read_only:
            raise PermissionError("You may only view this dashboard, so it cannot be changed.")
        current = editor.dashboard
        if current is not None and editor.store is not None:
            stored = editor.store._load_any(current.asset_id)
            if stored is not None and not editor._dashboard_authorized(stored, "edit"):
                editor.read_only = True
                raise PermissionError("You no longer have edit access to this dashboard.")

    # ------------------------------------------------------------------
    # Names
    # ------------------------------------------------------------------

    def _names(self) -> dict[str, str]:
        return node_names(self.editor._tile_items)

    def _instance(self, name: str) -> str:
        ids = {n: iid for iid, n in self._names().items()}
        if name not in ids:
            raise OperationError(f"No node '{name}'." + _suggest(name, ids))
        return ids[name]

    def _item(self, instance_id: str) -> dict:
        return next(i for i in self.editor._tile_items if i["instance_id"] == instance_id)

    def instance_id(self, name: str) -> str:
        """Return the instance id of the node called *name*, raising `OperationError` if there is none.

        The error suggests the nearest node name, as the tools' errors do.
        """
        return self._instance(name)

    def tile_item(self, instance_id: str) -> dict:
        """Return the editor's tile item of the node *instance_id*; `tile` gives where it is placed."""
        return self._item(instance_id)

    def tile(self, name: str) -> TilePlacement | None:
        """Return where the tile of the node called *name* is, None if it is placed nowhere yet.

        A hidden tile, e.g. a data source's, keeps its area with ``visible`` False.
        """
        instance_id = self._instance(name)
        item = next((i for i in self.editor._tile_items if i["instance_id"] == instance_id), None)
        area = None if item is None else tile_layout.area_of(self.editor, item)
        if area is None:
            return None
        entry = tile_layout.tile_entry(self.editor, instance_id)
        height = entry.get("height")
        if self.editor._follows_content(instance_id):
            shown = None
        elif height is not None:
            shown = height
        else:
            shown = self._shown_height(instance_id)
        return TilePlacement(
            area=area,
            visible=entry.get("visible") is not False,
            width=entry.get("width"),
            height=height,
            shown_height=shown,
        )

    def area_nodes(self, area: str) -> list[str]:
        """Return the names of the nodes shown in *area* (``"grid"``, ``"top"`` or ``"sidebar"``) in their order.

        Hidden tiles are included; `tile` says whether each is visible.
        """
        if area not in tile_layout.AREAS:
            raise OperationError(f"No area '{area}': it is one of {', '.join(tile_layout.AREAS)}.")
        names = self._names()
        return [
            names.get(item["instance_id"], item["instance_id"])
            for item in tile_layout.area_items(self.editor, area)
        ]

    def _changeable(self, name: str) -> tuple[str, dict]:
        """Return the instance id and item of a node whose component the user may use."""
        instance_id = self._instance(name)
        item = self._item(instance_id)
        placeholder = item.get("placeholder")
        if placeholder is not None:
            if placeholder.private:
                raise PermissionError(f"'{name}' is restricted and cannot be changed.")
            raise OperationError(f"'{name}' could not be loaded ({placeholder.message}).")
        return instance_id, item

    def _port(self, ref: str, direction: str) -> tuple[str, str]:
        try:
            name, port = split_port(ref, direction)
        except ValueError as exc:
            raise OperationError(str(exc)) from exc
        instance_id, item = self._changeable(name)
        spec = self.editor.component_specs[item["component_id"]]
        ports = spec.outputs if direction == "source" else spec.inputs
        resolved = spec.resolve_name(port)
        if not any(p.name == resolved for p in ports):
            kind = "output" if direction == "source" else "input"
            raise OperationError(
                f"'{name}' ({spec.title}) has no {kind} '{port}'."
                + (_suggest(port, [p.name for p in ports]) if ports else f" It has no {kind}s.")
            )
        return instance_id, resolved

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def _authorized_specs(self) -> dict:
        editor = self.editor
        return {
            cid: spec
            for cid, spec in editor.component_specs.items()
            if editor._component_authorized(cid)
        }

    def _placeable_specs(
        self, query: str = "", components: t.Collection[str] | None = None
    ) -> list[ComponentSpec]:
        editor = self.editor
        placed = editor._placed_singletons()
        words = query.lower().split()
        matches = []
        if components:
            components = {editor._resolve_component_id(cid) for cid in components}
        for cid, spec in editor.component_specs.items():
            if components and cid not in components:
                continue
            if cid in placed or not editor._component_offered(cid):
                continue
            if words:
                namespace = getattr(editor._component_entries.get(cid), "namespace", None)
                text = " ".join(
                    [
                        cid,
                        spec.title,
                        spec.description or "",
                        spec.summary or "",
                        namespace or "",
                        *spec.tags,
                    ]
                ).lower()
                if not all(word in text for word in words):
                    continue
            matches.append(spec)
        return matches

    def _component_schema(self, spec: ComponentSpec) -> dict[str, t.Any]:
        entry = self.editor._component_entries[spec.component_id]
        schema = component_schema(spec, control=entry.metadata.sidebar)
        if note := self._namespace_note(spec.component_id):
            schema["note"] = note
        return schema

    def _namespace_note(self, component_id: str) -> str | None:
        """Say whose a component offered under a qualified id is, and whose its plain id is."""
        view = self.editor._component_entries
        if not isinstance(view, ComponentView) or not view.is_shadowed(component_id):
            return None
        entry = view[component_id]
        winner = view.get(entry.app_id)
        if winner is None:
            return None
        return f"{entry.namespace}'s; {entry.app_id} is {winner.namespace}'s"

    def list_components(self, query: str = "") -> list[dict[str, t.Any]]:
        """List the components the user may place, with their ports and config fields.

        Parameters
        ----------
        query
            Only list components whose id, title, description or tags contain
            each of its words, ignoring case.

        Returns
        -------
        list of dict
            One :func:`~panel_flowdash.agent.component_schema` per component.
        """
        return [self._component_schema(spec) for spec in self._placeable_specs(query)]

    def list_dashboards(self) -> list[dict[str, t.Any]]:
        """List the stored dashboards the user may open, most recently changed first.

        Returns
        -------
        list of dict
            ``id``, ``title``, ``description`` and ``can_edit`` of each dashboard.
        """
        editor = self.editor
        if editor.store is None or DASHBOARD_KIND not in editor.asset_kinds:
            return []
        return [
            {
                "id": model.asset_id,
                "title": model.title,
                "description": model.settings.get("description", ""),
                "can_edit": editor._dashboard_authorized(model, "edit"),
            }
            for model in editor.store.all_assets(DASHBOARD_KIND)
            if editor._dashboard_authorized(model, "view")
        ]

    def nodes(self, component: str | None = None) -> list[dict[str, t.Any]]:
        """List the nodes of the editor's dashboard in the order they were placed.

        Parameters
        ----------
        component
            Only list nodes of this component id, or of a former id of it.

        Returns
        -------
        list of dict
            ``name`` and ``component`` of each node, plus ``description`` and
            cached ``output_schema`` when present. A node of a component
            the user may not use is listed as ``flowdash:restricted``, as
            :meth:`get_dashboard` writes it, and never matches *component*.

        Raises
        ------
        PermissionError
            If the dashboard hides its definition from the user, as Download does.
        """
        self._require_source()
        editor = self.editor
        listed = listed_nodes(editor, self._names(), restricted_ids(editor))
        if component is None:
            return listed
        aliases = editor._component_aliases()
        wanted = editor._resolve_component_id(component, aliases)
        return [
            entry
            for entry in listed
            if entry["component"] != RESTRICTED_COMPONENT
            and editor._resolve_component_id(entry["component"], aliases) == wanted
        ]

    def snapshot(self) -> DashboardSnapshot:
        """Read the editor's dashboard once: its nodes, their literal inputs and its edges, by YAML name.

        The :class:`~panel_flowdash.agent.DashboardSnapshot` is detached
        and valid only within one synchronous call: read it again after an
        edit or an ``await``. Restricted nodes and their connections are
        written as :meth:`get_dashboard` writes them, and so are nodes whose
        component the user may no longer use since the dashboard was opened.

        Raises
        ------
        PermissionError
            If the dashboard hides its definition from the user, as Download does.
        """
        return self._read(check=True)

    def _read(self, *, check: bool = False) -> DashboardSnapshot:
        """Read the canvas from one model; with *check*, refuse it as :meth:`_require_source` does."""
        model = self.editor.to_model()
        if check and not self._source_visible(model):
            raise PermissionError(_HIDDEN_SOURCE)
        canvas = read_canvas(self.editor, model)
        canvas._model = model
        return canvas

    def node_config(self, name: str) -> dict[str, t.Any]:
        """Return a copy of a node's config.

        Raises
        ------
        OperationError
            If there is no such node, or it could not be loaded.
        PermissionError
            If the dashboard hides its definition from the user, or the node
            is of a component the user may not use.
        """
        self._require_source()
        _, item = self._readable(name)
        return copy.deepcopy(item.get("config") or {})

    def node_output(self, ref: str, port: str | None = None) -> t.Any:
        """Return the current value of an output, as the nodes it feeds receive it.

        The value is the live object, not a copy: a DataFrame or another
        mutable value must not be changed.

        Parameters
        ----------
        ref
            The output as ``"<node>.<port>"``, or the node's name with *port*.
        port
            The output port, when *ref* is only the node's name.

        Raises
        ------
        OutputUnavailable
            If the node has no value to give, as :meth:`preview` reports it:
            ``status`` is ``"waiting"`` while a required input is missing,
            ``"pending"`` while its async outputs, or those upstream of it,
            are computing, so the value would be stale (await
            :meth:`settled` first), and ``"failed"`` when an input failed
            upstream or the output itself failed. Retrying the same call does not help until the dashboard
            changes, so it is not an :class:`OperationError`.
        OperationError
            If there is no such node or output, or the node could not be loaded.
        PermissionError
            If the dashboard hides its definition or its outputs from the
            user, or the node is of a component the user may not use.
        """
        self._require_source()
        if not self._can_sample():
            raise PermissionError(
                "Only people who can inspect this dashboard may read its outputs."
            )
        if port is None:
            name, dot, port = ref.partition(".")
            if not dot:
                raise OperationError(f"Name the output as '{ref}.<port>'.")
        elif "." in ref:
            raise OperationError(
                f"Pass the output as '{ref}' or as a node name and a port, not both."
            )
        else:
            name = ref
        instance_id, item = self._readable(name)
        spec = self.editor.component_specs[item["component_id"]]
        resolved = spec.resolve_name(port)
        if not any(p.name == resolved for p in spec.outputs):
            raise OperationError(
                f"'{name}' ({spec.title}) has no output '{port}'."
                + (
                    _suggest(port, [p.name for p in spec.outputs])
                    if spec.outputs
                    else " It has no outputs."
                )
            )
        status, message = node_health(self.editor, instance_id)
        if status != "ok":
            raise OutputUnavailable(name, status, message)
        if (failed := output_failures(self.editor, instance_id).get(resolved)) is not None:
            raise OutputUnavailable(name, "failed", failed)
        state = self.editor.graph.get_state(instance_id)
        value = getattr(state, resolved, None) if state is not None else None
        try:
            return spec.read_output(port, value, self.editor._component_instances.get(instance_id))
        except ValueError as exc:
            raise OutputUnavailable(name, "failed", str(exc)) from exc

    async def settled(
        self,
        timeout: float | None = None,
        names: t.Iterable[str] | None = None,
        downstream: bool = False,
    ) -> bool:
        """Wait until no async output of the dashboard is computing.

        Call it on the editor's event loop, e.g. from an agent tool or a
        test, before reading values an edit is still computing.

        Parameters
        ----------
        timeout
            Seconds to wait at most, :attr:`settle_timeout` by default.
        names
            Wait only for these nodes and the nodes upstream of them,
            rather than the whole dashboard.
        downstream
            Wait for the nodes downstream of *names* too, i.e. for
            everything an edit of *names* re-runs.

        Returns
        -------
        bool
            True once settled, False if *timeout* passed first; then
            :meth:`pending` says which nodes are still computing.
        """
        ids = self._settle_scope(names, downstream)
        return await self.editor._pending.settled(
            self.settle_timeout if timeout is None else timeout, ids
        )

    def _settle_scope(self, names: t.Iterable[str] | None, downstream: bool) -> list[str] | None:
        if names is None:
            return None
        ids = [self._instance(name) for name in names]
        return sorted(self.editor._pending.downstream(ids)) if downstream else ids

    def pending(
        self, names: t.Iterable[str] | None = None, downstream: bool = False
    ) -> dict[str, str]:
        """Return why each pending node is pending, by name.

        A node is pending while its async outputs, or those upstream of it,
        are computing. *names* and *downstream* limit it to those nodes, as
        in :meth:`settled`.
        """
        names_by_id = self._names()
        scope = self._settle_scope(names, downstream)
        found = {}
        for item in self.editor._tile_items:
            instance_id = item["instance_id"]
            if scope is not None and instance_id not in scope:
                continue
            message = self.editor._pending.message(instance_id)
            if message is not None:
                found[names_by_id.get(instance_id, instance_id)] = message
        return found

    def _readable(self, name: str) -> tuple[str, dict]:
        """Return the instance id and item of a node whose definition the user may read."""
        instance_id = self._instance(name)
        item = self._item(instance_id)
        placeholder = item.get("placeholder")
        if placeholder is not None:
            if placeholder.private:
                raise PermissionError(f"'{name}' is restricted.")
            raise OperationError(f"'{name}' could not be loaded ({placeholder.message}).")
        return instance_id, item

    def _require_source(self):
        if not self._source_visible():
            raise PermissionError(_HIDDEN_SOURCE)

    def _is_open_dashboard(self, dashboard_id: str | None) -> bool:
        return dashboard_id is None or (
            self.has_open_dashboard
            and self.editor.dashboard is not None
            and dashboard_id == self.editor.dashboard.asset_id
        )

    def _stored_exported(
        self, model: AssetModel
    ) -> tuple[dict[str, t.Any], list[dict[str, t.Any]], set[str]]:
        if not self._can_read_source(model):
            raise PermissionError(
                "Only people who can edit this dashboard may read its definition."
            )
        restricted = self.editor._restricted_ids(model)
        hidden = [e.to_dict() for e in model.all_edges() if {e.source, e.target} & restricted]
        return export_model(model, restricted=restricted), hidden, restricted

    @staticmethod
    def _schemas_from_items(
        items: list[dict[str, t.Any]], restricted: set[str]
    ) -> dict[str, dict[str, list[dict[str, str]]]]:
        names = node_names(items)
        return {
            names[item["instance_id"]]: copy.deepcopy(item["output_schema"])
            for item in items
            if item["instance_id"] not in restricted and item.get("output_schema")
        }

    def dashboard_with_schemas(
        self, dashboard_id: str | None = None
    ) -> tuple[str, dict[str, dict[str, list[dict[str, str]]]]]:
        """Return a dashboard's YAML together with cached node output schemas.

        The YAML matches :meth:`get_dashboard` (including the ``# revision:``
        header for the open dashboard). Schemas are returned for visible nodes
        only as ``{node_name: {port: [{"name", "type"}]}}``.

        Parameters
        ----------
        dashboard_id
            A stored dashboard. Defaults to the dashboard in the editor, with
            its unsaved changes.

        Returns
        -------
        tuple[str, dict[str, dict[str, list[dict[str, str]]]]]
            ``(yaml_text, output_schemas)`` for the dashboard.

        Raises
        ------
        NotFound
            If there is no such dashboard or the user may not open it.
        PermissionError
            If the user may view it but it hides its components from viewers,
            as Download does.
        """
        if dashboard_id is None:
            self._require_open_dashboard()
        if self._is_open_dashboard(dashboard_id):
            canvas = self._read(check=True)
            doc = web_document(canvas.document)
            summary = canvas.text if doc is canvas.document else dict_to_yaml(doc)
            return f"# revision: {canvas.revision}\n{summary}", canvas.output_schemas()
        model = self._stored(dashboard_id)
        exported, hidden, restricted = self._stored_exported(model)
        doc = dashboard_to_dict(exported, hidden, asset_id=model.asset_id)
        return dict_to_yaml(web_document(doc)), self._schemas_from_items(
            exported["items"], restricted
        )

    def get_dashboard(self, dashboard_id: str | None = None) -> str:
        """Return a dashboard as YAML.

        The YAML of the editor's dashboard starts with a ``# revision: <token>``
        comment identifying the canvas it was read from; :meth:`replace_yaml`
        refuses text read from a canvas that has changed since.

        Parameters
        ----------
        dashboard_id
            A stored dashboard. Defaults to the dashboard in the editor, with
            its unsaved changes.

        Raises
        ------
        NotFound
            If there is no such dashboard or the user may not open it.
        PermissionError
            If the user may view it but it hides its components from viewers,
            as Download does.
        """
        if dashboard_id is None:
            self._require_open_dashboard()
        if self._is_open_dashboard(dashboard_id):
            return self._read(check=True).versioned_text
        model = self._stored(dashboard_id)
        exported, hidden, _ = self._stored_exported(model)
        return dashboard_to_yaml(exported, hidden, asset_id=model.asset_id)

    def revision(self) -> str:
        """Return a token identifying the editor's canvas as it is now."""
        return self._read().revision

    # ------------------------------------------------------------------
    # Templates
    # ------------------------------------------------------------------

    def templates(self) -> list:
        """Return the dashboard templates the user may start from, see :mod:`panel_flowdash.templates`."""
        if DASHBOARD_KIND not in self.editor.asset_kinds:
            return []
        from panel_flowdash.templates import offered_templates, package_templates

        return offered_templates(self.editor, package_templates())

    def _template(self, template_id: str):
        templates = {template.id: template for template in self.templates()}
        template = templates.get(template_id)
        if template is None:
            raise OperationError(
                f"No template {template_id!r}; the templates are "
                f"{', '.join(templates) or 'none'}. Call list_templates."
            )
        return template

    async def list_templates_async(self) -> list[dict[str, t.Any]]:
        """Describe the templates, with what each data and view slot may be bound to."""
        from panel_flowdash.templates import slot_choices

        templates = self.templates()
        if not templates:
            return []
        await self.editor.ensure_components_loaded_async()
        listed = []
        for template in templates:
            entry = template.describe()
            for slot in template.slots.values():
                if slot.kind in ("data", "view"):
                    entry["slots"][slot.name]["choices"] = {
                        choice.key: choice.label for choice in slot_choices(self.editor, slot)
                    }
            listed.append(entry)
        return listed

    async def template_document_async(
        self, template_id: str, bindings: dict[str, t.Any], *, timeout: float = DEFAULT_TIMEOUT
    ):
        """Return the template and its document filled in with *bindings*, checked.

        Data and view slots are bound by the keys list_templates offers, so
        only components the user may place; column slots by columns the bound
        data has, read by running it beside the canvas.
        """
        from panel_flowdash.templates import (
            TemplateError,
            check_bindings,
            data_columns,
            fill_template,
            slot_choices,
        )

        template = self._template(template_id)
        if not isinstance(bindings, dict):
            raise OperationError("bindings must map slot names to choices, columns or text.")
        editor = self.editor
        await self._within(editor.ensure_components_loaded_async(), timeout)
        choices = {}
        columns: dict[str, t.Any] = {}
        try:
            for slot in template.slots.values():
                if slot.kind == "data":
                    choices[slot.name] = slot_choices(editor, slot)
            data = check_bindings(
                template,
                {k: v for k, v in bindings.items() if k in choices},
                choices,
                {},
            )
            for slot in template.slots.values():
                if slot.kind == "view":
                    choices[slot.name] = slot_choices(editor, slot, data.get(slot.of))
            for name, binding in data.items():
                columns[name] = await data_columns(editor, binding, timeout)
            for slot in template.slots.values():
                if (
                    slot.kind == "column"
                    and bindings.get(slot.name)
                    and slot.of in data
                    and columns.get(slot.of) is None
                ):
                    raise TemplateError(
                        f"bindings.{slot.name}",
                        f"the columns of {data[slot.of].label or data[slot.of].component} "
                        "could not be read, so no column can be bound; leave it unbound.",
                    )
            resolved = check_bindings(template, bindings, choices, columns)
            doc = fill_template(template, resolved)
        except TemplateError as exc:
            raise OperationError(str(exc)) from exc
        await self._check_views(template, doc, timeout)
        return template, doc

    async def _check_views(self, template, doc: dict, timeout: float = DEFAULT_TIMEOUT):
        """Refuse bound views that cannot show the data the template gives them."""
        from panel_flowdash.templates import PLACEHOLDER_COMPONENT

        views = {
            slot.node: slot
            for slot in template.slots.values()
            if slot.kind == "view"
            and doc["nodes"].get(slot.node, {}).get("component") != PLACEHOLDER_COMPONENT
        }
        if not views:
            return
        problems = await self.view_problems_async(doc, views, timeout=timeout)
        if problems:
            raise OperationError(
                "These views cannot show the data the template gives them; bind another view "
                "or leave the slot unbound:\n"
                + "\n".join(
                    f"- {views[name].label} ({doc['nodes'][name]['component']}): {message}"
                    for name, message in problems.items()
                )
            )

    def new_dashboard(self, title: str | None = None) -> str:
        """Create a new blank dashboard, open it in the editor and return a confirmation."""
        if self.editor.read_only:
            raise PermissionError("You may only view dashboards here, so you cannot create one.")
        if self.editor.dirty:
            raise OperationError(
                "The open dashboard has unsaved changes. Ask the user to save or discard "
                "them before starting a new dashboard."
            )
        name = _clean_title(title, default="Untitled")
        if self.editor.store is not None:
            from panel_flowdash.ui.launcher import unique_title

            name = unique_title(self.editor.store, self.editor.user, name)
        model = self.editor.new_dashboard(name)
        return f"Created blank dashboard '{model.title}' and opened it."

    async def new_dashboard_async(self, title: str | None = None) -> str:
        """Like :meth:`new_dashboard`, awaited by :class:`~panel_flowdash.agent.live.LiveDashboardOps`."""
        return self.new_dashboard(title)

    async def new_dashboard_from_template_async(
        self, template_id: str, bindings: dict[str, t.Any], title: str | None = None
    ) -> str:
        """Fill a template in and load it into the open canvas, which must be empty.

        :class:`~panel_flowdash.agent.live.LiveDashboardOps` creates a new
        dashboard instead.
        """
        if self.editor.read_only:
            raise PermissionError("You may only view dashboards here, so you cannot create one.")
        template, doc = await self.template_document_async(template_id, bindings)
        self._checked_title(title, template)
        self._require_edit()
        if self.editor._tile_items:
            raise OperationError(
                "The open dashboard is not empty; a template fills a new, empty dashboard."
            )
        doc.pop("title", None)
        issues = await self.replace_yaml_async(
            yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), revision=self.revision()
        )
        return self._template_result(template, doc, issues)

    def _checked_title(self, title: t.Any, template) -> str:
        from panel_flowdash.templates import TemplateError, check_title

        try:
            return check_title(title, template.name)
        except TemplateError as exc:
            raise OperationError(str(exc)) from exc

    def _template_result(self, template, doc: dict, issues: t.Sequence[Issue] = ()) -> str:
        from panel_flowdash.templates import PLACEHOLDER_COMPONENT

        unfilled = [
            name
            for name, node in (doc.get("nodes") or {}).items()
            if isinstance(node, dict)
            and node.get("component") == PLACEHOLDER_COMPONENT
            and template.document["nodes"].get(name, {}).get("component") != PLACEHOLDER_COMPONENT
        ]
        message = f"Filled in the template {template.name}."
        if unfilled:
            message += (
                " These tiles show what they still need, since a slot they need was left "
                f"unbound: {', '.join(unfilled)}."
            )
        if issues:
            message += "\n" + "\n".join(f"- {issue}" for issue in issues)
        return message

    def open_dashboard(self, dashboard_id: str, *, discard: bool = False) -> str:
        """Load a stored dashboard into the editor and return it as YAML.

        A dashboard the user may only view is opened read-only, and when it
        hides its definition from viewers (see :meth:`get_dashboard`) a note
        saying so is returned instead.

        Raises
        ------
        OperationError
            If the editor has unsaved changes and *discard* is not set.
        """
        model = self._stored(dashboard_id)
        editor = self.editor
        if editor.dirty and not discard:
            raise OperationError(
                "The open dashboard has unsaved changes; save them first or pass discard=True."
            )
        editor.read_only = not editor._dashboard_authorized(model, "edit")
        editor.load_model(model)
        if not self._can_read_source(model):
            return f"Opened '{model.title}' read-only; its definition is hidden from viewers."
        return self.get_dashboard()

    def _parse(self, text: str | dict, canvas: DashboardSnapshot | None = None) -> dict:
        """Read YAML text once, with the format's limits, into a document.

        *canvas* is the editor's canvas when the caller already read it.
        """
        if isinstance(text, dict):
            return text
        try:
            doc = parse_yaml(text)
        except DashboardYAMLError as exc:
            raise OperationError(str(exc)) from exc
        self._resolve_web_snapshots(doc, canvas)
        return doc

    def _resolve_web_snapshots(self, doc: dict, canvas: DashboardSnapshot | None = None) -> None:
        """Only the canvas can supply the rows and provenance behind a saved marker."""
        nodes = doc.get("nodes")
        if not isinstance(nodes, dict):
            return
        current = None
        for name, node in nodes.items():
            config = node.get("config") if isinstance(node, dict) else None
            if not isinstance(config, dict) or config.get("snapshot") is None:
                continue
            if (
                self.editor._resolve_component_id(str(node.get("component")))
                != web_tables.COMPONENT
            ):
                continue
            if config["snapshot"] != {"saved": True}:
                raise OperationError(
                    "Config 'snapshot' of 'Web table' is set by the app, not through YAML edits."
                )
            if current is None:
                current = (canvas or self._read()).document.get("nodes", {})
            original = current.get(name, {})
            snapshot = original.get("config", {}).get("snapshot")
            if original.get("component") != web_tables.COMPONENT or not snapshot:
                raise OperationError("Keep the name of the saved web table.")
            config["snapshot"] = snapshot

    def _turns(self, canvas: DashboardSnapshot | None = None) -> list[dict]:
        """Return the editor's turns as the YAML writes them."""
        return (canvas or self._read()).document.get("turns") or []

    def _provenance_issues(self, doc: dict, canvas: DashboardSnapshot) -> list[Issue]:
        """Warn that turns and node origins *doc* changes are ignored, see :func:`without_provenance`."""
        current = canvas.document
        nodes = doc.get("nodes") if isinstance(doc.get("nodes"), dict) else {}
        current_nodes = current.get("nodes") or {}
        changed = "turns" in doc and doc["turns"] != current.get("turns", [])
        # Only nodes already on the canvas: a renamed or copied node keeping its
        # origin line is a new node, whose origin is ignored as expected.
        for name, node in nodes.items():
            if isinstance(node, dict) and "origin" in node and name in current_nodes:
                changed |= node["origin"] != current_nodes[name].get("origin")
        if not changed:
            return []
        return [
            Issue(
                "turns",
                "changes to turns and node origins are ignored, since FlowDash records them.",
                "warning",
            )
        ]

    def validate(
        self,
        text: str | dict | None = None,
        *,
        standalone: bool = False,
        checks: bool = True,
    ) -> list[Issue]:
        """Check YAML against the components the user may place and the canvas it is meant for.

        Defaults to the editor's dashboard. The canvas's restricted nodes and
        their connections must stay as they are, see
        :func:`~panel_flowdash.agent.validate_dashboard`, unless *standalone*
        is set, for YAML of a new dashboard rather than one for this canvas.

        With *checks*, the config of each node whose component declares a
        ``check_config`` is checked too, against the inputs it will have: the
        literals the YAML gives its unconnected inputs, and the live values
        of the connected ones when the node of the same name on the canvas
        is of the same component and has the same incoming edges. Its
        problems are errors at ``nodes.<name>.config``.
        """
        issues, planned, _ = self._validation_plan(text, standalone, checks)
        for path, spec, config, inputs, stored in planned:
            problems = run_check_sync(
                spec, config, inputs, editor=self.editor, timeout=self.check_timeout, stored=stored
            )
            issues += _check_issues(path, problems)
        return issues

    async def validate_async(
        self, text: str | dict | None = None, *, standalone: bool = False, checks: bool = True
    ) -> list[Issue]:
        """Like :meth:`validate`, awaiting the config checks one at a time, in the order of the nodes.

        The checks run as :func:`~panel_flowdash.config_check.run_check`
        runs them, so the event loop keeps serving other work meanwhile, and
        see a :class:`~panel_flowdash.config_check.DetachedDashboard` copy of
        the editor as the current dashboard.

        Raises
        ------
        OperationError
            If the dashboard was switched or changed, or the user's rights to
            it or to a checked component changed, while a check ran: the
            problems found are about a dashboard that is gone.
        """
        issues, planned, reads_source = self._validation_plan(text, standalone, checks)
        if not planned:
            return issues
        bound = (self._dashboard_id(), self.revision())
        detached = DetachedDashboard(self.editor)
        for path, spec, config, inputs, stored in planned:
            problems = await run_check(
                spec,
                config,
                inputs,
                editor=detached.copy(),
                timeout=self.check_timeout,
                stored=stored,
            )
            self._refuse_stale_validation(bound, reads_source, [p[1] for p in planned])
            issues += _check_issues(path, problems)
        return issues

    def _refuse_stale_validation(
        self, bound: tuple[str | None, str], reads_source: bool, specs: list[ComponentSpec]
    ):
        """Refuse a validation whose canvas or rights changed while it awaited a check."""
        editor = self.editor
        canvas = self._read()
        if (
            self._dashboard_id() != bound[0]
            or canvas.revision != bound[1]
            or (reads_source and not self._source_visible())
            or not all(editor._component_authorized(spec.component_id) for spec in specs)
        ):
            raise OperationError(
                "The dashboard or your access to it changed while its config was being "
                "checked. Call get_dashboard and validate again."
            )

    def _validation_plan(
        self,
        text: str | dict | None,
        standalone: bool,
        checks: bool,
        canvas: DashboardSnapshot | None = None,
        *,
        prepared: bool = False,
    ) -> tuple[list[Issue], list[tuple[str, t.Any, dict, dict, dict | None]], bool]:
        """Return the problems the document has, the config checks still to run on it and whether they read the canvas.

        Everything here reads the canvas once and runs on the caller's
        thread; only the checks the plan lists call component code. A
        document whose structure is invalid gets only that problem, since
        the other checks read it as mappings. *prepared* says *text* is a
        document :meth:`_document` already returned.

        The checks read the canvas when they check the editor's dashboard,
        or a node of the canvas with its stored config and live inputs. A
        draft is checked like that only while the user may see the
        dashboard's definition; otherwise its nodes are checked on their
        own, against the literals the draft gives them.
        """
        if text is None:
            self._require_open_dashboard()
        standalone = standalone or not self.has_open_dashboard
        editor = self.editor
        entries = editor._component_entries
        visible = None
        if canvas is None:
            model = editor.to_model()
            visible = self._source_visible(model)
            if text is None and not visible:
                raise PermissionError(_HIDDEN_SOURCE)
            canvas = read_canvas(editor, model)
        try:
            if text is None:
                doc = canvas.document
            elif prepared and isinstance(text, dict):
                doc = text
            else:
                doc = self._document(text, canvas)
        except OperationError as exc:
            path, _, message = str(exc).partition(": ")
            return [Issue(path, message)], [], False
        doc, issues = check_structure(doc)
        if issues:
            return issues, [], False
        if not standalone and visible is None:
            visible = self._source_visible(canvas._model)
        hidden = standalone or not visible
        issues = check_semantics(
            doc,
            self._authorized_specs(),
            settings_class=editor.settings_class,
            aliases=editor._component_aliases(),
            controls=[cid for cid, e in entries.items() if e.metadata.sidebar],
            singletons=[cid for cid, e in entries.items() if e.metadata.singleton],
            restricted_nodes=None if standalone else canvas.restricted,
            restricted_edges=None if standalone else canvas.restricted_edges(),
            # The live options of a hidden dashboard's nodes would show its data.
            live_inputs=None if hidden else self._live_inputs(canvas),
        )
        # A node already on the canvas whose component is not offered (any more)
        # is kept as is, like on import, so it does not stop the YAML loading.
        names = canvas.names
        unavailable = {
            f"nodes.{names[item['instance_id']]}.component"
            for item in editor._tile_items
            if "placeholder" in item and not item["placeholder"].private
        }
        issues = [
            Issue(i.path, f"{i.message} It is kept on the dashboard as is.", "warning")
            if i.path in unavailable and i.message.startswith("Unknown component")
            else i
            for i in issues
        ]
        issues += self._refused_nodes(doc, standalone, canvas)
        if not checks:
            return issues, [], False
        planned = self._doc_checks(doc, issues, hidden, canvas)
        reads_source = text is None or any(stored is not None for *_, stored in planned)
        return issues, planned, reads_source

    def _live_inputs(self, canvas: DashboardSnapshot) -> LiveInputs:
        """Return the live Parameters of the inputs of nodes the canvas has, see `check_semantics`."""
        editor = self.editor
        restricted = canvas.restricted
        placed = {
            name: item
            for item in editor._tile_items
            if (name := canvas.names.get(item["instance_id"])) is not None
            and name not in restricted
            and "placeholder" not in item
        }

        def live(name: str, spec: ComponentSpec, port: InputPort) -> param.Parameter | None:
            item = placed.get(name)
            if (
                item is None
                or editor._resolve_component_id(item["component_id"]) != spec.component_id
            ):
                return None
            return editor._live_parameter(item["instance_id"], port)

        return live

    def _refused_nodes(
        self, doc: dict, standalone: bool, canvas: DashboardSnapshot
    ) -> list[Issue]:
        """Return an error for each node *doc* adds of a component the user may not add.

        A node the canvas already has under that name, of that component, is
        left alone: dashboards keep the components an admin turned off since.
        """
        editor = self.editor
        placed = {}
        if not standalone:
            names = canvas.names
            placed = {
                names[item["instance_id"]]: editor._resolve_component_id(item["component_id"])
                for item in editor._tile_items
                if item["instance_id"] in names
            }
        issues = []
        for name, node in (doc.get("nodes") or {}).items():
            if not isinstance(node, dict) or not isinstance(node.get("component"), str):
                continue
            cid = editor._resolve_component_id(node["component"])
            if cid not in editor._component_entries or placed.get(name) == cid:
                continue
            refusal = editor._placement_refusal(cid)
            if refusal is not None:
                title = editor._component_entries[cid].title
                issues.append(
                    Issue(f"nodes.{name}.component", f"'{title}' can't be added: {refusal}.")
                )
        return issues

    def _doc_checks(
        self, doc: dict, issues: list[Issue], standalone: bool, canvas: DashboardSnapshot
    ) -> list[tuple[str, t.Any, dict, dict, dict | None]]:
        """Return what to check for each node of *doc* whose component has a config check.

        A node that already has an error is left out. A node of the same
        component and incoming edges as the canvas node of the same name gets
        that node's live inputs, with the literals *doc* gives it in place of
        the canvas node's; any other node gets, on each input *doc* connects
        nothing to, its literal in *doc* or the value a new node starts with.
        """
        editor = self.editor
        specs = self._authorized_specs()
        incoming = _incoming(doc.get("edges"))
        canvas_incoming = {} if standalone else _incoming(canvas.document.get("edges"))
        failing = {".".join(i.path.split(".")[:2]) for i in issues if i.severity == "error"}
        ids = {} if standalone else canvas.ids
        live = {i["instance_id"]: i for i in editor._tile_items}
        checks = []
        for name, node in (doc.get("nodes") or {}).items():
            if not isinstance(node, dict) or f"nodes.{name}" in failing:
                continue
            spec = specs.get(editor._resolve_component_id(str(node.get("component"))))
            if spec is None or spec.check_config is None:
                continue
            inputs, stored = {}, None
            item = live.get(ids.get(name, ""))
            same = (
                item is not None
                and "placeholder" not in item
                and editor._resolve_component_id(item["component_id"]) == spec.component_id
            )
            if same:
                stored = node_config(editor, item["instance_id"], spec)
            literals = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
            edges, wired = incoming.get(name, ([], set()))
            if same and edges == canvas_incoming.get(name, ([], set()))[0]:
                current = editor._dataflow_graph.literals(item["instance_id"])
                changes = {**dict.fromkeys(current), **literals}
                inputs = planned_inputs(editor, item["instance_id"], spec, changes)
            else:
                inputs = _unwired_inputs(
                    spec,
                    literals,
                    wired,
                    partial(editor._live_parameter, item["instance_id"]) if same else None,
                )
            config = effective_config(spec, node.get("config"))
            checks.append((f"nodes.{name}.config", spec, config, inputs, stored))
        return checks

    def _canvas_issues(self, problems: dict[str, CheckResult]) -> list[Issue]:
        names = self._names()
        return [
            issue
            for instance_id, found in problems.items()
            for issue in _check_issues(
                f"nodes.{names.get(instance_id, instance_id)}.config", found
            )
        ]

    def _checked_nodes(self, editor: FlowDash) -> list[str]:
        return [
            item["instance_id"]
            for item in editor._tile_items
            if "placeholder" not in item
            and getattr(editor._component_specs.get(item["component_id"]), "check_config", None)
        ]

    def _canvas_problems(self, editor: FlowDash) -> dict[str, CheckResult]:
        """Check the config of every node of *editor* that has a check, against its live inputs.

        Returns the results with problems or warnings, by instance id.
        """
        found = {
            instance_id: check_node_sync(editor, instance_id, timeout=self.check_timeout)
            for instance_id in self._checked_nodes(editor)
        }
        return {iid: result for iid, result in found.items() if result or result.warnings}

    async def _canvas_problems_async(self, editor: FlowDash) -> dict[str, CheckResult]:
        instance_ids = self._checked_nodes(editor)
        results = await asyncio.gather(
            *(check_node(editor, iid, timeout=self.check_timeout) for iid in instance_ids)
        )
        return {
            iid: result
            for iid, result in zip(instance_ids, results, strict=True)
            if result or result.warnings
        }

    def preview(self, text: str | None = None, *, rows: int = 5) -> dict[str, t.Any]:
        """Run a dashboard without showing it and report the health of each node.

        In a running server use :meth:`preview_async`.

        Parameters
        ----------
        text
            YAML to run in a separate editor, leaving this one untouched.
            Names map to the nodes of this editor's canvas, as for
            :meth:`replace_yaml`; YAML that names none of them is previewed
            as a new dashboard. Defaults to the editor's dashboard as it is now.
        rows
            How many rows or items each output sample shows, at most 20.

        Returns
        -------
        dict
            See :func:`~panel_flowdash.agent.preview.preview_editor`. Output
            samples are left out for someone the dashboard hides its outputs
            from, and only the overall status is given to someone it hides
            its definition from.
        """
        if text is None:
            self._require_open_dashboard()
            return self._preview(self.editor, rows, self._canvas_problems(self.editor))
        self._check_draft()
        data = self._preview_data(text)
        scratch = self._scratch_editor()
        try:
            scratch.import_dashboard(data)
            return self._preview(
                scratch, rows, self._canvas_problems(scratch), self._changed_nodes(scratch)
            )
        finally:
            scratch.dispose()

    async def preview_async(
        self, text: str | None = None, *, rows: int = 5, timeout: float = DEFAULT_TIMEOUT
    ) -> dict[str, t.Any]:
        """Like :meth:`preview`, importing the components' modules off the event loop.

        *timeout* bounds the imports and async component bodies; creating a
        component synchronously still runs on the event loop. Previewing
        *text* also waits for its async outputs to finish, within what is
        left of *timeout*.
        """
        if text is None:
            self._require_open_dashboard()
            invalid = await self._canvas_problems_async(self.editor)
            return self._preview(self.editor, rows, invalid)
        self._check_draft()
        data = self._preview_data(text)
        scratch = self._scratch_editor()
        deadline = time.monotonic() + timeout
        try:
            model = scratch._imported_model(data)
            await self._within(scratch.load_model_async(model), timeout)
            invalid = await self._canvas_problems_async(scratch)
            # Whatever is still computing then is reported pending.
            await scratch._pending.settled(max(deadline - time.monotonic(), 0))
            return self._preview(scratch, rows, invalid, self._changed_nodes(scratch))
        finally:
            scratch.dispose()

    async def view_problems_async(
        self, doc: dict, names: t.Collection[str], *, timeout: float = DEFAULT_TIMEOUT
    ) -> dict[str, str]:
        """Run the dashboard *doc* beside this one and say which of the nodes *names* cannot show their data.

        A node fails when drawing it raises, e.g. a view that needs columns
        its input does not have, or when a table at one of its inputs has no
        rows. Returns the problem by node name; nothing is shown or saved.
        """
        import pandas as pd

        from panel_flowdash.dataflow_engine import exception_text

        scratch = self._scratch_editor()
        problems: dict[str, str] = {}
        try:
            model = scratch._imported_model(without_provenance(copy.deepcopy(doc)))
            await self._within(scratch.load_model_async(model), timeout)
            await scratch._pending.settled(timeout)
            graph = scratch.graph
            for name in names:
                instance = scratch._component_instances.get(name)
                if instance is None:
                    continue
                state = graph.get_state(name)
                node = model.node(name)
                component = node.component_id if node is not None else None
                spec = scratch._component_specs.get(component)
                for port in spec.inputs if spec is not None and state is not None else ():
                    value = getattr(state, port.name, None) if port.name in state.param else None
                    if isinstance(value, pd.DataFrame) and value.empty:
                        problems[name] = f"its input '{port.name}' has no rows"
                if name in problems or not callable(getattr(instance, "__panel__", None)):
                    continue
                try:
                    instance.__panel__()
                except Exception as exc:
                    problems[name] = exception_text(exc)
        finally:
            scratch.dispose()
        return problems

    def _check_draft(self):
        """Refuse to run a draft of the open dashboard for someone who may not edit it.

        A draft runs every node it names, so a viewer could otherwise query
        any source the dashboard's owner may use.
        """
        if self.has_open_dashboard:
            self._check_edit()
        elif self.editor.read_only:
            raise PermissionError("You may only view this dashboard, so it cannot be changed.")

    def _document(self, text: str | dict, canvas: DashboardSnapshot | None = None) -> dict:
        canvas = canvas or self._read()
        return without_provenance(self._parse(text, canvas), self._turns(canvas))

    def _preview_data(self, text: str) -> dict:
        canvas = self._read()
        doc = self._document(text, canvas)
        if not self.has_open_dashboard:
            self._refuse_invalid(doc, standalone=True, canvas=canvas)
            return dashboard_from_dict(doc, base=None)
        # YAML that names none of the canvas's nodes is a new draft, previewed on its own.
        nodes = doc.get("nodes")
        standalone = not (isinstance(nodes, dict) and set(nodes) & set(canvas.ids))
        self._refuse_invalid(doc, standalone=standalone, canvas=canvas)
        # Names map to this canvas, so restricted stand-ins find their stored items.
        return dashboard_from_dict(doc, base=None if standalone else canvas._export)

    @staticmethod
    async def _within(awaitable, timeout: float):
        try:
            await asyncio.wait_for(awaitable, timeout)
        except TimeoutError as exc:
            raise OperationError(
                f"Loading the dashboard's components took longer than {timeout:g} seconds."
            ) from exc

    def _changed_nodes(self, scratch: FlowDash) -> set[str]:
        """Name the nodes of *scratch* that are new or differ from the canvas's, inputs included."""

        def nodes(doc: dict) -> dict[str, tuple]:
            edges: dict[str, list] = {}
            for edge in doc.get("edges") or []:
                edges.setdefault(edge["to"].split(".")[0], []).append(edge)
            return {
                name: (
                    *(node.get(key) for key in ("component", "config", "inputs")),
                    edges.get(name, []),
                )
                for name, node in (doc.get("nodes") or {}).items()
            }

        before = nodes(self._read().document) if self.has_open_dashboard else {}
        return {
            name
            for name, node in nodes(dashboard_to_dict(scratch)).items()
            if before.get(name) != node
        }

    def _preview(
        self,
        editor: FlowDash,
        rows: int,
        invalid: dict[str, list[str]] | None = None,
        keep: t.Collection[str] | None = None,
    ) -> dict[str, t.Any]:
        names = node_names(editor._tile_items)
        if not self._source_visible():
            report = preview_editor(editor, names, samples=False, invalid=invalid)
            return {
                "status": report["status"],
                "message": "This dashboard hides its definition from viewers.",
            }
        return preview_editor(
            editor, names, samples=self._can_sample(), rows=rows, invalid=invalid, keep=keep
        )

    def _scratch_editor(self, cls: type | None = None) -> FlowDash:
        """Build an editor with the same components and rights, which nobody sees and nothing saves.

        *cls* is the editor class to build, by default the editor's own.
        """
        editor = self.editor
        doc = pn.state.curdoc
        session_editor = _SESSION_EDITORS.get(doc) if doc is not None else None
        scratch = (cls or type(editor))(
            components=editor._registry,
            include_builtin_components=False,
            authorize_component=editor.authorize_component,
            authorize_dashboard=editor.authorize_dashboard,
            refuse_placement=editor.refuse_placement,
            project=editor.project,
            asset_kinds=editor.asset_kinds,
            import_unknown_components=editor.import_unknown_components,
            settings_class=editor.settings_class,
            propagate_failures=editor.propagate_failures,
            inspect_outputs=editor.inspect_outputs,
            notifications=False,
            user=editor.user,
            context=copy_context(editor.context),
            history=False,
        )
        # The session's components keep finding the editor on screen, not this one.
        if session_editor is not None:
            _SESSION_EDITORS[doc] = session_editor
        if self.has_open_dashboard and editor.dashboard is not None:
            scratch.dashboard = copy.deepcopy(editor.dashboard)
        return scratch

    # ------------------------------------------------------------------
    # Changing
    # ------------------------------------------------------------------

    def _refuse_invalid(
        self,
        doc: dict,
        *,
        standalone: bool = False,
        canvas: DashboardSnapshot | None = None,
    ):
        issues, _, _ = self._validation_plan(doc, standalone, False, canvas, prepared=True)
        errors = [i for i in issues if i.severity == "error"]
        if errors:
            raise OperationError(
                "The dashboard has errors:\n" + "\n".join(f"- {issue}" for issue in errors)
            )

    def _check_replace(
        self, text: str | dict, revision: str | None
    ) -> tuple[dict, str, str | None, list[Issue]]:
        """Check a replace may go ahead.

        Returns the document without turns and origins, the revision, the
        dashboard id and the warning that changed turns or origins are ignored.
        """
        self._require_edit()
        if isinstance(text, str):
            revision = revision or read_revision(text)
        elif running_tool() is not None:
            raise OperationError("Tools must supply dashboard YAML, not a parsed document.")
        if revision is None:
            raise OperationError(
                "Replacing needs the revision the YAML was read at: start from "
                "get_dashboard's output and keep its first line, '# revision: ...'."
            )
        canvas = self._read()
        self._check_current(revision, self._dashboard_id(), canvas)
        if (tool := running_tool()) is not None:
            from .tools import _changes_sensitive

            if _changes_sensitive(text, self, tool.sensitive, canvas):
                raise OperationError(
                    f"{tool.tool} may not add, remove or change a sensitive node by replacing "
                    "the dashboard: that needs the person's approval."
                )
        raw = self._parse(text, canvas)
        doc = without_provenance(raw, self._turns(canvas))
        self._refuse_invalid(doc, canvas=canvas)
        return doc, revision, self._dashboard_id(), self._provenance_issues(raw, canvas)

    def _dashboard_id(self) -> str | None:
        current = self.editor.dashboard
        return current.asset_id if current is not None else None

    def _check_current(
        self, revision: str, dashboard_id: str | None, canvas: DashboardSnapshot | None = None
    ):
        current = canvas.revision if canvas is not None else self.revision()
        if revision != current or dashboard_id != self._dashboard_id():
            raise OperationError(
                "The dashboard changed since this YAML was read, e.g. by the user's own "
                "edits. Call get_dashboard again and apply your change to that."
            )

    def replace_yaml(self, text: str, *, revision: str | None = None) -> list[Issue]:
        """Replace the editor's dashboard with YAML, as importing a dashboard file does.

        Node names that are already on the canvas keep their components'
        identity. The dashboard's turns and the origins of its nodes are
        kept as the editor recorded them, and those the YAML gives are
        ignored: nodes already on the canvas keep their origin and new nodes
        get the turn of whoever replaces the dashboard, the agent or the
        person. Restricted nodes and their connections must stay as
        :meth:`get_dashboard` wrote them; a restricted node can only be taken
        off with :meth:`remove_node`. In a running server use
        :meth:`replace_yaml_async`.

        Parameters
        ----------
        text
            The whole dashboard in the YAML format.
        revision
            The revision the text is based on. Defaults to the ``# revision:``
            first line :meth:`get_dashboard` writes; one of the two is
            required. Pass ``revision=ops.revision()`` to replace the canvas
            whatever it holds now.

        Returns
        -------
        list of Issue
            The warnings about the loaded dashboard, e.g. inputs still
            unconnected or turns the YAML changed to no effect, one for each
            node that failed once loaded, and as errors the problems the config
            checks of its components found, see ``register(check_config=)``. A
            node whose check fails is loaded all the same.

        Raises
        ------
        OperationError
            If the YAML has errors, has no revision, or the canvas changed
            since that revision; nothing is changed.
        """
        doc, _, _, ignored = self._check_replace(text, revision)
        title = self._title_issue(doc)
        self.editor.import_dashboard(doc, keep_turns=True)
        checked = self._canvas_issues(self._canvas_problems(self.editor))
        return title + ignored + checked + self._warnings() + self._failures()

    async def replace_yaml_async(
        self, text: str | dict, *, revision: str | None = None, timeout: float = DEFAULT_TIMEOUT
    ) -> list[Issue]:
        """Like :meth:`replace_yaml`, importing the components' modules off the event loop.

        Only pass a parsed document with an explicit revision for a trusted version restore.

        *timeout* bounds the imports. The revision and the open dashboard are
        checked again once they are done, so edits made meanwhile are never lost.
        """
        doc, revision, dashboard_id, ignored = self._check_replace(text, revision)
        editor = self.editor
        components = {
            node.get("component")
            for node in (doc.get("nodes") or {}).values()
            if isinstance(node, dict)
        }
        await self._within(editor.ensure_components_loaded_async(components), timeout)
        self._require_edit()
        self._check_current(revision, dashboard_id)
        title = self._title_issue(doc)
        editor.import_dashboard(doc, keep_turns=True)
        checked = self._canvas_issues(await self._canvas_problems_async(editor))
        return title + ignored + checked + self._warnings() + self._failures()

    def _title_issue(self, doc: dict) -> list[Issue]:
        current = self.editor.dashboard
        title = doc.get("title")
        if current is None or title in (None, current.title):
            return []
        return [
            Issue(
                "title",
                f"is ignored: the dashboard keeps its title {current.title!r}. Rename it "
                "with set_title.",
                "warning",
            )
        ]

    def _warnings(self) -> list[Issue]:
        return [i for i in self.validate(checks=False) if i.severity != "error"]

    def _failures(self) -> list[Issue]:
        """Warn about each node whose own output failed; the nodes it feeds are not repeated."""
        names = self._names()
        issues = []
        for item in self.editor._tile_items:
            if "placeholder" in item:
                continue
            failed = output_failures(self.editor, item["instance_id"])
            if failed:
                reasons = "; ".join(f"output '{p}' failed: {text}" for p, text in failed.items())
                name = names.get(item["instance_id"], item["instance_id"])
                issues.append(Issue(f"nodes.{name}", f"The node failed: {reasons}", "warning"))
        return issues

    def add_node(
        self,
        component: str,
        config: dict[str, t.Any] | None = None,
        position: tuple[float, float] | None = None,
        name: str | None = None,
        description: str | None = None,
    ) -> str:
        """Place a component and return the name of its node.

        Parameters
        ----------
        component
            A component id from the catalogue.
        config
            Values for some of its config fields.
        position
            Canvas position ``(x, y)``. Leave it out: the editor places the
            node by its dataflow and keeps it in place as it is connected.
        name
            The node's name, e.g. ``"paid_by_region"``. It becomes the node's
            instance id, as for a node a YAML file names, so the YAML, the
            export and the store keep it. It starts with a letter or
            underscore, holds only letters, digits, ``_`` and ``-`` but no
            ``__``, is at most 64 characters long, and no node on the
            dashboard may have it. Defaults to a
            generated name like ``kpi_3fa2c1``.
        description
            An optional one-line description of what this node computes or shows.

        Raises
        ------
        OperationError
            If the component is unknown, placed once already when it can only
            be placed once, *config* is invalid or refused by the component's
            config check, or *name* is invalid or taken; for a taken name the
            message suggests a free one. Warnings of the config check do not
            refuse it; they are left in :attr:`last_check`.
        PermissionError
            If the user may not use the component, or edit the dashboard.
        """
        spec, resolved = self._new_node(component, config)
        problems = run_check_sync(
            spec,
            effective_config(spec, resolved),
            {},
            editor=self.editor,
            timeout=self.check_timeout,
        )
        _refuse_config(f"'{spec.title}' was not placed", problems)
        name = self._place_node(spec, config, position, name, description=description)
        self.last_check = problems
        return self._show_in_report(name)

    async def add_node_async(
        self,
        component: str,
        config: dict[str, t.Any] | None = None,
        position: tuple[float, float] | None = None,
        name: str | None = None,
        description: str | None = None,
    ) -> str:
        """Like :meth:`add_node`, running the component's config check off the event loop."""
        spec, resolved = self._new_node(component, config)
        dashboard_id = self._dashboard_id()
        problems = await run_check(
            spec,
            effective_config(spec, resolved),
            {},
            editor=self.editor,
            timeout=self.check_timeout,
        )
        self._check_still_open(dashboard_id)
        _refuse_config(f"'{spec.title}' was not placed", problems)
        self._require_edit()
        name = self._place_node(spec, config, position, name, description=description)
        self.last_check = problems
        return self._show_in_report(name)

    def _show_in_report(self, name: str) -> str:
        """Insert a block showing node *name* in a standalone report or active inline report request.

        A report has no tile grid, so without a block nothing the agent adds
        to it is seen. Only what a dashboard shows as a tile gets one: data
        sources and transforms, whose tiles start hidden, stay on the
        Dataflow canvas.
        """
        self.last_report_block = False
        self.last_report_block_index = None
        editor = self.editor
        insert = self.report_insert
        if editor.is_report or insert is not None:
            instance_id = self._instance(name)
            on_grid = any(i["instance_id"] == instance_id for i in tile_layout.grid_tiles(editor))
            if on_grid and not editor._plumbing([instance_id]):
                at = (
                    min(insert.cursor, len(report_blocks(editor).blocks))
                    if insert is not None
                    else None
                )
                self.last_report_block = editor.show_in_report(
                    instance_id, label=f"Added {name} to the report", index=at
                )
                if self.last_report_block and insert is not None:
                    insert.inserted += 1
                    insert.auto_nodes.append(instance_id)
                    self.last_report_block_index = at
        return name

    def _check_still_open(self, dashboard_id: str | None):
        """Refuse to go on when another dashboard was opened while a check ran."""
        if self._dashboard_id() != dashboard_id:
            raise PermissionError(
                "the user opened another dashboard while the config was being checked, so "
                "nothing was changed. Stop and ask the user what to do with the dashboard "
                "they are looking at now."
            )

    def _new_node(self, component: str, config: dict[str, t.Any] | None) -> tuple[t.Any, dict]:
        self._require_edit()
        specs = self._authorized_specs()
        component_id = self.editor._resolve_component_id(component)
        if component_id not in specs:
            raise OperationError(f"Unknown component '{component}'." + _suggest(component, specs))
        refusal = self.editor._placement_refusal(component_id)
        if refusal is not None:
            raise OperationError(f"'{specs[component_id].title}' can't be added: {refusal}.")
        refusal = placement_refusal(component_id, self.editor._resolve_component_id)
        if refusal is not None:
            raise OperationError(f"{refusal}.")
        spec = specs[component_id]
        return spec, self._check_config(spec, config or {})

    # The node, its card and its tile reach the page in one message.
    @pn.io.hold()
    def _place_node(
        self,
        spec,
        config,
        position,
        name,
        description: str | None = None,
        *,
        uid: str | None = None,
        copied_from: dict[str, str] | None = None,
    ) -> str:
        try:
            instance_id = self.editor.add_component(
                spec.component_id,
                dict(config or {}),
                position,
                instance_id=name,
                arrange=True,
                description=description,
                uid=uid,
                copied_from=copied_from,
            )
        except (KeyError, ValueError) as exc:
            raise OperationError(str(exc).strip("'\"")) from exc
        return self._names()[instance_id]

    def plan_move(
        self,
        names: t.Sequence[str],
        mode: str = "move",
        *,
        target: str | None = None,
        new: str | None = None,
        title: str | None = None,
        downstream: str | None = None,
    ) -> dict[str, t.Any]:
        """Check a proposed move or copy of nodes to another asset and return it resolved.

        *target* is a dashboard or report by id or title, *new*
        ``"dashboard"`` or ``"report"`` for a new one titled *title*. The
        result holds the nodes' ``ids``, the ``target`` id or None,
        ``kind``, ``title``, ``mode`` and ``downstream``, as
        :meth:`FlowDash.move_to` takes them.
        """
        from panel_flowdash import move
        from panel_flowdash.graph_ops import DEFAULT_DOWNSTREAM, DOWNSTREAM_CHOICES

        self._require_edit()
        editor = self.editor
        if not editor.may_move():
            raise OperationError("Only a saved dashboard or report can send nodes elsewhere.")
        if mode not in move.MODES:
            raise OperationError(f"mode must be one of {', '.join(move.MODES)}.")
        if downstream is not None and downstream not in DOWNSTREAM_CHOICES:
            raise OperationError(f"downstream must be one of {', '.join(DOWNSTREAM_CHOICES)}.")
        ids = [self._instance(name) for name in names]
        if not ids:
            raise OperationError("Name at least one node.")
        if bool(target) == bool(new):
            raise OperationError("Give either a target dashboard or report, or new.")
        kind, target_id = DASHBOARD_KIND, None
        if target:
            found = move.targets(editor)
            match = next((m for m in found if m.asset_id == target), None) or next(
                (m for m in found if m.title.casefold() == target.casefold()), None
            )
            if match is None:
                raise OperationError(
                    f"No dashboard or report you may edit is called {target!r}. "
                    "Use list_dashboards, or new to make one."
                )
            kind, target_id = match.kind, match.asset_id
        elif new not in move.target_kinds(editor):
            kinds = " or ".join(repr(kind) for kind in move.target_kinds(editor))
            raise OperationError(f"new must be {kinds or 'one of the kinds this app offers'}.")
        else:
            kind = new
        return {
            "ids": ids,
            "target": target_id,
            "kind": kind,
            "title": title or "",
            "mode": mode,
            "downstream": downstream or DEFAULT_DOWNSTREAM,
        }

    def move_nodes(self, names: t.Sequence[str], mode: str = "move", **proposal) -> str:
        """Move or copy nodes to another asset as :meth:`plan_move` resolves them; return what happened."""
        planned = self.plan_move(names, mode, **proposal)
        try:
            done = self.editor.move_to(
                planned["ids"],
                planned["target"],
                kind=planned["kind"],
                title=planned["title"],
                mode=planned["mode"],
                downstream=planned["downstream"],
            )
        except _ReadOnlyEditorError as exc:
            raise PermissionError(str(exc)) from exc
        except KeyError as exc:
            raise OperationError(str(exc.args[0] if exc.args else exc)) from exc
        except (ValueError, AssetStoreError) as exc:
            raise OperationError(str(exc)) from exc
        return f"{done.label}."

    def remove_node(self, name: str) -> None:
        """Remove a node, its edges and its tile."""
        self._require_edit()
        self.editor.remove_component(self._instance(name))

    def _check_config(self, spec, config: dict[str, t.Any]) -> dict[str, t.Any]:
        fields = {f.name for f in spec.config}
        params = (
            spec.config_state_class.param.objects("existing") if spec.config_state_class else {}
        )
        resolved = {}
        problems = []
        for key, value in config.items():
            name = spec.resolve_name(key)
            if name not in fields:
                problems.append(
                    f"'{spec.title}' has no config field '{key}'."
                    + (_suggest(key, fields) if fields else " It takes no config.")
                )
                continue
            if name in params and _kept_from_agent(params[name]):
                problems.append(
                    f"Config '{key}' of '{spec.title}' is set by the app, not through edits."
                )
                continue
            resolved[name] = value
        known = {k: v for k, v in resolved.items() if k in params}
        for issue in _check_values(spec.config_state_class, known):
            problems.append(f"Config '{issue.path}': {issue.message}")
        if problems:
            raise OperationError("\n".join(problems))
        return resolved

    def set_config(
        self,
        name: str,
        config: dict[str, t.Any],
        inputs: dict[str, t.Any] | None = None,
        *,
        check: bool = True,
    ) -> dict[str, t.Any]:
        """Change some config fields of a node and return its whole config.

        *inputs* sets literal values of its unconnected inputs in the same
        edit, as :meth:`set_inputs` does.

        ``check=False`` skips the component's config check and applies a
        config it would refuse, as a dashboard saved before the check
        existed may hold one. It is for tests that need such a node; the
        fields are still checked, and :attr:`last_check` is left empty. The
        agent's ``set_config`` tool always checks; node actions, being host
        code, may pass it.

        Raises
        ------
        OperationError
            If a field does not exist or takes no such value, or the
            component's config check refuses the result; nothing is changed.
            Warnings of the config check do not refuse it; they are left in
            :attr:`last_check`.
        """
        literals = self._inputs_patch(name, inputs) if inputs else {}
        instance_id, patch = self._config_patch(name, config)
        if not check:
            return self._apply_config(instance_id, patch, CheckResult(), literals)
        problems = check_node_sync(
            self.editor, instance_id, patch, literals, timeout=self.check_timeout
        )
        _refuse_config(f"The config of '{name}' was not changed", problems)
        return self._apply_config(instance_id, patch, problems, literals)

    async def set_config_async(
        self,
        name: str,
        config: dict[str, t.Any],
        inputs: dict[str, t.Any] | None = None,
        *,
        check: bool = True,
    ) -> dict[str, t.Any]:
        """Like :meth:`set_config`, running the component's config check off the event loop."""
        if not check:
            return self.set_config(name, config, inputs, check=False)
        literals = self._inputs_patch(name, inputs) if inputs else {}
        instance_id, patch = self._config_patch(name, config)
        dashboard_id = self._dashboard_id()
        graph = self.editor._dataflow_graph
        state = graph.get_state(instance_id)
        problems = await check_node(
            self.editor, instance_id, patch, literals, timeout=self.check_timeout
        )
        self._check_still_open(dashboard_id)
        # A node placed under the same id in its place has a new state; checked
        # first, as the replacement may not even have the fields or inputs.
        if (
            graph.get_state(instance_id) is not state
            or self._config_patch(name, config)[0] != instance_id
        ):
            raise OperationError(f"'{name}' was replaced while its config was being checked.")
        _refuse_config(f"The config of '{name}' was not changed", problems)
        return self._apply_config(instance_id, patch, problems, literals)

    def _config_patch(self, name: str, config: dict[str, t.Any]) -> tuple[str, dict[str, t.Any]]:
        self._require_edit()
        instance_id, item = self._changeable(name)
        cid = self.editor._resolve_component_id(item["component_id"])
        return instance_id, self._check_config(self.editor.component_specs[cid], config)

    def _apply_config(
        self,
        instance_id: str,
        patch: dict[str, t.Any],
        checked: CheckResult,
        inputs: dict[str, t.Any] | None = None,
    ) -> dict[str, t.Any]:
        try:
            self.editor._apply_config_patch(instance_id, patch, inputs, atomic=True)
        except param.ValidationError as exc:
            state = self.editor.graph.get_config_state(instance_id)
            raise OperationError(
                "\n".join(str(i) if i.path else i.message for i in _field_errors(state, exc))
            ) from None
        self.last_check = checked
        return copy.deepcopy(self._item(instance_id).get("config", {}))

    def set_inputs(self, name: str, inputs: dict[str, t.Any]) -> CheckResult:
        """Set literal values on inputs of a node, used while nothing is connected to them.

        A connection always wins over a literal, which applies again once the
        connection is removed. A value of None removes the input's literal.

        Returns
        -------
        CheckResult
            What the config check of the node's component found with the new
            inputs, like :meth:`connect`.

        Raises
        ------
        OperationError
            If the node has no such input, the input cannot hold a literal,
            e.g. a DataFrame, or it refuses the value; nothing is changed.
        """
        instance_id = self._set_inputs(name, inputs)
        return self._rechecked(
            check_node_sync(self.editor, instance_id, timeout=self.check_timeout)
        )

    async def set_inputs_async(self, name: str, inputs: dict[str, t.Any]) -> CheckResult:
        """Like :meth:`set_inputs`, checking the node off the event loop."""
        instance_id = self._set_inputs(name, inputs)
        return self._rechecked(
            await recheck_node(self.editor, instance_id, timeout=self.check_timeout)
        )

    def _set_inputs(self, name: str, inputs: dict[str, t.Any]) -> str:
        resolved = self._inputs_patch(name, inputs)
        instance_id = self._changeable(name)[0]
        self.editor._apply_config_patch(instance_id, {}, resolved)
        return instance_id

    def _inputs_patch(self, name: str, inputs: dict[str, t.Any]) -> dict[str, t.Any]:
        """Return *inputs* by current port name, refusing any the node's inputs would."""
        self._require_edit()
        if not isinstance(inputs, dict):
            raise OperationError(
                f"inputs must be a mapping of input names to values, not {inputs!r}."
            )
        instance_id, item = self._changeable(name)
        spec = self.editor.component_specs[item["component_id"]]
        ports = {p.name: p for p in spec.inputs}
        resolved = {}
        for key, value in inputs.items():
            port = ports.get(spec.resolve_name(key))
            if port is None:
                raise OperationError(_no_input(name, spec, key))
            live = self.editor._live_parameter(instance_id, port)
            if value is not None and (reason := check_literal(port, value, live)) is not None:
                raise OperationError(f"Input '{key}' of '{name}': {reason}")
            resolved[port.name] = value
        return resolved

    def connect(
        self, source: str, target: str, transform: list[dict[str, t.Any]] | None = None
    ) -> CheckResult:
        """Connect the output *source* to the input *target*, both ``"<node>.<port>"``.

        Returns
        -------
        CheckResult
            What the config check of the target node's component found once
            the node has its new input, see ``register(check_config=)``; empty
            without a check. Problems do not undo the connection: the node is
            reported invalid by :meth:`preview` and :meth:`validate` until its
            config is fixed. It is left in :attr:`last_check` too.

        Raises
        ------
        OperationError
            If a port does not exist, the types do not match, the input is
            taken, the edge would close a cycle or the transform is invalid.
        """
        target_id = self._connect(source, target, transform)
        return self._rechecked(check_node_sync(self.editor, target_id, timeout=self.check_timeout))

    async def connect_async(
        self, source: str, target: str, transform: list[dict[str, t.Any]] | None = None
    ) -> CheckResult:
        """Like :meth:`connect`, checking the target node off the event loop.

        Checks of one node that follow each other quickly, e.g. on several
        connections into it, are coalesced: at most one runs while another
        waits, and the latest state wins.
        """
        target_id = self._connect(source, target, transform)
        return self._rechecked(
            await recheck_node(self.editor, target_id, timeout=self.check_timeout)
        )

    def _compatible_sources(self, source_id: str, target_id: str, target_port: str) -> list[str]:
        """Return authorized placeable components whose output fits *target_id*.*target_port*."""
        target_item = self._item(target_id)
        target_spec = self.editor.component_specs.get(target_item["component_id"])
        if target_spec is None:
            return []
        port = next((p for p in target_spec.inputs if p.name == target_port), None)
        if port is None:
            return []
        expected = connection_type(port)
        if normalize_port_type(expected) in (None, ANY):
            return []
        source_cid = self._item(source_id)["component_id"]
        entries = self.editor._component_entries

        def is_control(cid: str, spec: t.Any | None) -> bool:
            entry = entries.get(cid)
            if entry is None:
                return False
            if entry.metadata.sidebar:
                return True
            return (
                component_role(
                    entry,
                    spec.inputs if spec is not None else (),
                    spec.outputs if spec is not None else (),
                    ports_known=spec is not None,
                )
                == "widget"
            )

        source_is_control = is_control(source_cid, self.editor.component_specs.get(source_cid))
        controls: list[str] = []
        others: list[str] = []
        for cid, spec in sorted(self._authorized_specs().items()):
            if cid == source_cid or self.editor._placement_refusal(cid) is not None:
                continue
            ports = [
                out.name
                for out in spec.outputs
                if normalize_port_type(out.type) not in (None, ANY)
                and port_types_compatible(out.type, expected)
            ]
            if not ports:
                continue
            label = f"{cid} ({', '.join(ports)})"
            if is_control(cid, spec):
                controls.append(label)
            else:
                others.append(label)
        chosen = controls if (source_is_control and controls) else [*controls, *others]
        if len(chosen) > 5:
            return [*chosen[:5], "..."]
        return chosen

    def _connect(self, source: str, target: str, transform) -> str:
        self._require_edit()
        source_ref = self._port(source, "source")
        target_id, target_port = self._port(target, "target")
        transform = self.editor._form_transform(
            source_ref[0], split_port(source, "source")[1], target_id, target_port, transform
        )
        result = self.editor.connect(
            *source_ref, target_id, target_port, transform, adjust_target=True
        )
        if result is not True:
            if not transform and (
                kind := self.editor._bridge(*source_ref, target_id, target_port)
            ):
                column = '{"op": "column", "column": "<name>"}, ' if kind == "column" else ""
                result += (
                    f" Connect it with a transform reducing it to one value, e.g. "
                    f'[{column}{{"op": "aggregate", "how": "sum"}}].'
                )
            elif not transform and isinstance(result, str) and result.startswith("Type mismatch:"):
                matches = self._compatible_sources(source_ref[0], target_id, target_port)
                if matches:
                    result += (
                        f" Components with a compatible output: {', '.join(matches)}. "
                        "Check output and input port types before calling add_node."
                    )
                else:
                    result += (
                        " Check output and input port types in the catalogue or "
                        "list_components before calling add_node."
                    )
            raise OperationError(result)
        return target_id

    def _rechecked(self, result: CheckResult) -> CheckResult:
        self.last_check = result
        return result

    def _edge(self, source: str, target: str) -> tuple[str, str, str, str]:
        key = (*self._port(source, "source"), *self._port(target, "target"))
        if not any(
            (e["source"], e["source_port"], e["target"], e["target_port"]) == key
            for e in self.editor.graph.edges
        ):
            raise OperationError(f"There is no edge from {source} to {target}.")
        return key

    def disconnect(self, source: str, target: str) -> CheckResult:
        """Remove the edge from the output *source* to the input *target*.

        Returns what the config check of the target node found without the
        input, like :meth:`connect`.
        """
        target_id = self._disconnect(source, target)
        return self._rechecked(check_node_sync(self.editor, target_id, timeout=self.check_timeout))

    async def disconnect_async(self, source: str, target: str) -> CheckResult:
        """Like :meth:`disconnect`, checking the target node off the event loop."""
        target_id = self._disconnect(source, target)
        return self._rechecked(
            await recheck_node(self.editor, target_id, timeout=self.check_timeout)
        )

    def _disconnect(self, source: str, target: str) -> str:
        self._require_edit()
        edge = self._edge(source, target)
        self.editor.disconnect(*edge)
        return edge[2]

    def set_transform(
        self, source: str, target: str, transform: list[dict[str, t.Any]] | None
    ) -> None:
        """Replace the transform steps of an edge; an empty list removes them."""
        self._require_edit()
        result = self.editor.set_edge_transform(*self._edge(source, target), transform or [])
        if result is not True:
            raise OperationError(result)

    def place_tile(
        self,
        name: str,
        *,
        width: float | None = None,
        height: float | None = None,
        visible: bool | None = None,
        index: int | None = None,
        frame: t.Literal["default", "framed", "unframed"] | None = None,
        area: t.Literal["grid", "top", "sidebar"] | None = None,
        before: str | None = None,
        after: str | None = None,
    ) -> dict[str, t.Any]:
        """Change how a node's tile is laid out and return its layout entry.

        A new width or height also resizes the other tiles of the tile's row,
        as dragging its edge in the Layout tab does: a wider tile takes room
        from them and a narrower one gives it back, unless the first tile of
        the next row moves up into it. Tiles sized with this method earlier
        in the request keep their size, and :meth:`arrange_tiles` keeps it
        too. Notes on what was not applied as asked, e.g. a width bounded by
        the component or a hidden tile, are in :attr:`layout_notes`.

        Parameters
        ----------
        width
            Percent of the row, greater than 0 and at most 100.
        height
            Height in pixels. A tile that fits its content, e.g. a KPI or a
            heading, stores it but is shown at its content's height, which
            is noted in :attr:`layout_notes`.
        visible
            False hides the tile; the component keeps running in the dataflow.
        index
            Position among the tiles, 0 for the first, or among the nodes of
            its area when it is beside the grid.
        frame
            "framed" or "unframed" draws the tile as a card in view mode or
            not; "default" follows the component, then the dashboard's
            ``tile_cards`` setting.
        area
            "grid" shows the node as a tile; "top" in the bar above the grid
            and "sidebar" in the panel left of it, which only controls, KPIs
            and text fit.
        before, after
            The name of a node whose tile this one goes in front of or after,
            in its area, instead of an *index*.

        Raises
        ------
        NotApplied
            If the node does not fit in *area*, or is sized while beside the
            grid. Sizes passed with a move out of the grid are left out and
            noted in :attr:`layout_notes`.
        """
        self._check_edit()
        instance_id = self._instance(name)
        editor = self.editor
        item = self._item(instance_id)
        self.layout_notes = []
        if area is not None and area not in tile_layout.AREAS:
            raise OperationError(f"area is one of {', '.join(tile_layout.AREAS)}, got {area!r}.")
        if area not in (None, tile_layout.GRID) and not tile_layout.fits_beside(editor, item):
            raise NotApplied(tile_layout.refusal(editor, item, area) + self._kept_place(name))
        current = tile_layout.area_of(editor, item)
        placed = area or current
        sized = any(v is not None for v in (width, height, visible, frame))
        moved_note = None
        if placed not in (None, tile_layout.GRID, current) and sized:
            dropped = [
                key
                for key, value in (
                    ("width", width),
                    ("height", height),
                    ("visible", visible),
                    ("frame", frame),
                )
                if value is not None
            ]
            width = height = visible = frame = None
            sized = False
            moved_note = (
                f"Moved '{name}' to the {tile_layout.AREA_NAMES[placed]}; "
                f"left out {', '.join(dropped)}: width, height, visible and frame apply on "
                "the grid only."
            )
        if placed not in (None, tile_layout.GRID) and sized:
            raise NotApplied(
                f"'{name}' is in the {tile_layout.AREA_NAMES[placed]}, not a tile on the grid; "
                "width, height, visible and frame apply on the grid (area='grid')."
            )
        if width is not None and not 0 < width <= 100:
            raise OperationError(f"width is a percentage of the row, got {width}.")
        if height is not None and height <= 0:
            raise OperationError(f"height must be a positive number of pixels, got {height}.")
        if frame is not None and frame not in _FRAMES:
            raise OperationError(f"frame is one of {', '.join(_FRAMES)}, got {frame!r}.")
        if sum(v is not None for v in (index, before, after)) > 1:
            raise OperationError("Pass one of index, before and after.")
        if before is not None or after is not None:
            self._check_beside(instance_id, placed, before, after)
        self._require_edit()
        # The request's waiting tiles are laid out first, so the change applies to the tiles
        # as they show; that layout is part of this edit, whether or not the call applies.
        laid_out = copy.deepcopy(tile_layout._layout(editor))
        editor._settle_deferred_tiles()
        changed = False
        try:
            if before is not None or after is not None:
                index = self._index_beside(instance_id, placed, before, after)
            if width is not None:
                width = self._bounded_width(name, item, width)
            if height is not None:
                height = self._bounded_height(name, item, height)
            patch = {
                key: value
                for key, value in (("width", width), ("height", height), ("visible", visible))
                if value is not None
            }
            if frame is not None:
                patch["framed"] = _FRAMES[frame]
            if area is not None or (placed not in (None, tile_layout.GRID) and index is not None):
                tile_layout.move_to_area(editor, instance_id, placed, index=index, record=False)
                if moved_note is not None:
                    self.layout_notes.append(moved_note)
            elif index is not None:
                tile_layout.move_tile(editor, instance_id, index, record=False)
            if patch:
                follows = height is not None and editor._follows_content(instance_id)
                # Only stored when following content, so arrange_tiles still sizes it and its
                # row with the rest.
                height_held = None if follows else height
                if width is not None or height_held is not None:
                    size = self.sized_tiles.setdefault(instance_id, {})
                    size.update(
                        {k: v for k, v in (("width", width), ("height", height_held)) if v}
                    )
                tile_layout.update_tile(
                    editor,
                    instance_id,
                    rebalance={i for i, s in self.sized_tiles.items() if "width" in s},
                    hold_heights={i for i, s in self.sized_tiles.items() if "height" in s},
                    record=False,
                    **patch,
                )
                if follows:
                    self.layout_notes.append(
                        f"Height {height:g} stored but not shown: '{name}' fits its content, "
                        "so the grid sizes its tile to it in every band and the other tiles "
                        "of its row keep their heights."
                    )
                held = tile_layout.tile_entry(editor, instance_id).get("width")
                if width is not None and held is not None and abs(held - width) > 0.01:
                    self.sized_tiles[instance_id]["width"] = held
                    self.layout_notes.append(
                        f"Width {width:g} not applied: the other tiles of its row are as narrow "
                        f"as they go, so '{name}' got width {held:g}. Width 100 gives it a row "
                        "of its own; narrowing or moving the others makes room."
                    )
            changed = True
        finally:
            if changed or tile_layout._layout(editor) != laid_out:
                keys = sorted(
                    k
                    for k, v in (
                        ("width", width),
                        ("height", height),
                        ("visible", visible),
                        ("framed", frame),
                        ("index", index),
                        ("area", area),
                    )
                    if v is not None
                )
                editor._record_edit(
                    "Changed the tile layout",
                    op="layout",
                    args={"name": editor.node_name(instance_id), "keys": keys},
                )
        self._note_hidden(name, instance_id, visible, sized or index is not None)
        return {
            k: v
            for k, v in tile_layout.tile_entry(editor, instance_id).items()
            if k != "instance_id"
        }

    def _kept_place(self, name: str) -> str:
        area = tile_layout.area_of(self.editor, self._item(self._instance(name)))
        return f" '{name}' stays {'on the grid' if area == tile_layout.GRID else 'where it is'}."

    def _check_beside(
        self, instance_id: str, area: str | None, before: str | None, after: str | None
    ) -> str:
        """Refuse a tile to put another in front of or after that is not beside it; return its id."""
        other = before if before is not None else after
        other_id = self._instance(other)
        editor = self.editor
        if other_id == instance_id:
            raise OperationError(f"'{other}' is the tile being placed; name another node.")
        area = area or tile_layout.GRID
        if other in self.hidden_tiles():
            raise NotApplied(
                f"'{other}' has no tile on the dashboard (it is hidden), so nothing can go "
                f"{'in front of' if before is not None else 'after'} it; name a tile the "
                "layout shows."
            )
        if tile_layout.area_of(editor, self._item(other_id)) != area:
            raise OperationError(
                f"'{other}' is not in the {tile_layout.AREA_NAMES[area]}; "
                "before and after name a tile in the same area."
            )
        return other_id

    def _index_beside(
        self, instance_id: str, area: str | None, before: str | None, after: str | None
    ) -> int:
        """Return the index in *area* that puts a tile in front of *before* or after *after*."""
        other_id = self._check_beside(instance_id, area, before, after)
        editor = self.editor
        area = area or tile_layout.GRID
        order = [
            i["instance_id"]
            for i in tile_layout.area_items(editor, area)
            if i["instance_id"] != instance_id
        ]
        return order.index(other_id) + (after is not None)

    def _bounded_width(self, name: str, item: dict, width: float) -> float:
        """Return *width* within the narrowest and widest its tile is laid out, noting a change.

        The bounds are the component's ``min_size`` and ``max_size``, and the
        narrowest a tile of its kind stays legible at, e.g. a chart's.
        """
        editor = self.editor
        spec = editor._tile_spec(item)
        reference, _ = editor._tile_bands()
        box = editor._tile_box(item)
        low, high = auto_layout.width_bounds(box, reference)
        bounded = min(max(width, low), high)
        if bounded != width:
            if bounded > width:
                pixels = round(low * reference / 100)
                own = ((spec and spec.min_size) or {}).get("width") or 0
                what = f"'{name}'" if own >= pixels else f"a {box.kind} tile"
                bound = "at least"
            else:
                pixels = ((spec and spec.max_size) or {}).get("width")
                what, bound = f"'{name}'", "at most"
            self.layout_notes.append(
                f"Width {width:g} not applied: {what} is {bound} {pixels:g} px wide, "
                f"{bounded:g}% of the {reference} px grid, so '{name}' got width {bounded:g}."
            )
        return bounded

    def _bounded_height(self, name: str, item: dict, height: float) -> float:
        """Return *height* within the height bounds the component gives its tile, noting a change."""
        spec = self.editor._tile_spec(item)
        low = ((spec and spec.min_size) or {}).get("height")
        high = ((spec and spec.max_size) or {}).get("height")
        bounded = height
        if low:
            bounded = max(bounded, low)
        if high:
            bounded = min(bounded, high)
        if bounded != height:
            bound = "at least" if bounded > height else "at most"
            self.layout_notes.append(
                f"Height {height:g} not applied: '{name}' is {bound} {bounded:g} px tall, so it "
                f"got height {bounded:g}."
            )
        return bounded

    def _note_hidden(self, name: str, instance_id: str, visible: bool | None, changed: bool):
        """Note that a tile laid out but not shown on the dashboard stays out of sight, and why."""
        if visible is not None or not changed:
            return
        hidden = next(
            (o for o in tile_layout.off_grid(self.editor) if o.instance_id == instance_id), None
        )
        if hidden is None or not hidden.hidden:
            return
        why = hidden.reason.removesuffix(f" · {tile_layout.HIDDEN}")
        role = (
            f"a {why}, whose tile is hidden by default" if why != tile_layout.HIDDEN else "hidden"
        )
        self.layout_notes.append(
            f"'{name}' is not shown on the dashboard ({role}), so the change is not visible. "
            "Pass visible=True to show its tile, or show its result with a chart or table node."
        )

    def hidden_tiles(self) -> list[str]:
        """Return the names of the nodes whose tiles are hidden, e.g. data sources and transforms."""
        names = self._names()
        return [
            names.get(o.instance_id, o.instance_id)
            for o in tile_layout.off_grid(self.editor)
            if o.hidden
        ]

    def _shown_height(self, instance_id: str) -> float | None:
        """Return the height a tile without one of its own is shown at, None when its content sizes it."""
        editor = self.editor
        height = editor._fill_heights.get(instance_id)
        if height is None:
            tile = editor._inspect_tiles.get(instance_id)
            if tile is not None and _fills_tile(tile.view):
                height = FILL_HEIGHT
        return height

    def describe_layout(self) -> str:
        """Describe the layout as it is now: the top bar, the sidebar and the grid's rows.

        Each tile is named with its width in percent of the row and its
        height in pixels, or ``auto`` with the height the dashboard gives it
        when it has none of its own; hidden tiles are listed last.
        """
        editor = self.editor
        names = self._names()
        lines = []
        for area in (tile_layout.TOP, tile_layout.SIDEBAR):
            items = tile_layout.area_items(editor, area)
            if items:
                shown = ", ".join(names.get(i["instance_id"], i["instance_id"]) for i in items)
                lines.append(f"{tile_layout.AREA_NAMES[area].capitalize()}: {shown}")
        for number, row in enumerate(tile_layout.row_layout(editor), start=1):
            tiles = " | ".join(
                _tile_text(names, entry, self._shown_height(entry["instance_id"])) for entry in row
            )
            lines.append(f"Row {number}: {tiles}")
        if not any(line.startswith("Row") for line in lines):
            lines.append("No tiles on the grid.")
        hidden = self.hidden_tiles()
        if hidden:
            lines.append(f"Hidden: {', '.join(hidden)}")
        return "\n".join(lines)

    def group_nodes(
        self, nodes: list[str], label: str | None = None, name: str | None = None
    ) -> dict[str, t.Any]:
        """Frame nodes together on the canvas as one group, which can be collapsed into one node.

        Returns the group's name and its ports: one input per outside output
        feeding the group, with the inner ports it connects to, and one output
        per inner output read from outside.
        """
        self._require_edit()
        ids = [self._instance(node) for node in nodes]
        try:
            group_id = self.editor.group_nodes(ids, label, group_id=name)
        except ValueError as exc:
            raise OperationError(str(exc)) from exc
        self._group_auto_report_nodes(group_id, ids)
        return self.group(group_id)

    def _group_auto_report_nodes(self, group_id: str, instance_ids: list[str]):
        """Collapse auto-inserted report node blocks from an inline Ask run into their new group."""
        from panel_flowdash.report import group_members

        insert = self.report_insert
        if insert is None:
            return
        grouped = set(instance_ids) & set(insert.auto_nodes)
        current = self.editor.report
        if grouped and current is not None:
            blocks = list(current["blocks"])
            indices = [i for i, b in enumerate(blocks) if b.get("node") in grouped]
            if indices:
                first = indices[0]
                new_blocks: list[dict[str, t.Any]] = []
                for i, block in enumerate(blocks):
                    if i == first:
                        new_blocks.append({"group": group_id})
                    elif i not in indices:
                        new_blocks.append(block)
                self.editor.set_report(
                    {**current, "blocks": new_blocks},
                    label=f"Grouped {group_id} in the report",
                    coalesce=False,
                )
                insert.inserted = max(0, insert.inserted - (len(indices) - 1))
                insert.auto_nodes = [iid for iid in insert.auto_nodes if iid not in grouped]
                return
        if group_members(self.editor, group_id):
            base = (
                current if current is not None else {"blocks": report_blocks(self.editor).blocks}
            )
            if not any(b.get("group") == group_id for b in base["blocks"]):
                at = min(insert.cursor, len(base["blocks"]))
                self.editor.set_report(
                    insert_block(base, at, {"group": group_id}),
                    label=f"Added group {group_id} to the report",
                    coalesce=False,
                )
                insert.inserted += 1

    def group(self, name: str) -> dict[str, t.Any]:
        """Return a group's label, nodes, whether it is collapsed, and its ports."""
        editor = self.editor
        group = editor.groups.get(name)
        if group is None:
            raise NotFound(f"No group '{name}'." + _suggest(name, list(editor.groups)))
        names = self._names()
        inputs, outputs = editor._group_ports(group)

        def ports(items):
            return [
                {"name": port.name, "connects": [f"{names[n]}.{p}" for n, p in port.ends]}
                for port in items
            ]

        return {
            "group": group.id,
            "label": group.title,
            "nodes": [names[n] for n in group.nodes],
            "collapsed": group.collapsed,
            "inputs": ports(inputs),
            "outputs": ports(outputs),
        }

    def ungroup(self, name: str) -> list[str]:
        """Remove a group's frame, keeping its nodes; returns their names."""
        self._require_edit()
        if name not in self.editor.groups:
            raise NotFound(f"No group '{name}'." + _suggest(name, list(self.editor.groups)))
        names = self._names()
        return [names[n] for n in self.editor.ungroup(name)]

    def arrange_canvas(self) -> None:
        """Lay out every node on the canvas by its dataflow, sources left and views right.

        Nodes added without a position are placed this way already; this
        also moves the nodes people placed, so call it only when asked to
        tidy the canvas.
        """
        self._require_edit()
        self.editor.arrange_canvas()

    def arrange_tiles(
        self, order: t.Sequence[str] | None = None, style: str = "grid", keep_sizes: bool = True
    ) -> None:
        """Lay out every visible tile again in one edit, for each screen size.

        With the ``"grid"`` style controls go first, then KPIs in a row,
        charts two to a row and tables at full width, with headings kept in
        front of the tile they title; ``"stack"`` puts the tiles one to a row
        at full width. *order* names nodes whose tiles go first, in that
        order within their kind; the others follow in their current order.
        This also rearranges the tiles people laid out. The tiles sized with
        :meth:`place_tile` in this request keep their size, with their rows
        rebalanced around them, unless *keep_sizes* is False.
        """
        self._require_edit()
        if style not in ("grid", "stack"):
            raise OperationError(f"Unknown style {style!r}; use 'grid' or 'stack'.")
        ids = [self._instance(name) for name in order or ()]
        if not keep_sizes:
            self.sized_tiles.clear()
        known = {item["instance_id"] for item in self.editor._tile_items}
        sizes = {iid: size for iid, size in self.sized_tiles.items() if iid in known}
        self.editor.arrange_layout(order=ids, style=style, sizes=sizes)

    def set_settings(self, settings: dict[str, t.Any]) -> dict[str, t.Any]:
        """Change some dashboard settings and return them all."""
        self._require_edit()
        editor = self.editor
        # A schedule only runs with refresh on, so asking for one turns it on.
        if settings.get("refresh_period") and "refresh_enabled" not in settings:
            settings = {**settings, "refresh_enabled": True}
        allowed = set(editor._settings_names).intersection(settings)
        try:
            parameter_patch(editor.settings, settings, apply=True, subset=allowed)
        except param.ValidationError as exc:
            problems = []
            for issue in _field_errors(editor.settings, exc):
                if issue.path in settings and issue.path not in allowed:
                    problems.append(
                        f"No setting '{issue.path}'."
                        + _suggest(issue.path, editor._settings_names)
                    )
                else:
                    problems.append(f"settings.{issue}" if issue.path else issue.message)
            raise OperationError("\n".join(problems)) from None
        return editor._settings_values()

    # ------------------------------------------------------------------
    # Title
    # ------------------------------------------------------------------

    def set_title(self, title: str, description: str | None = None) -> str:
        """Rename the open dashboard, and change its description when given; return the title.

        Both are unsaved changes like any other edit, stored when the dashboard
        is saved; only the dashboard's owner or an administrator may rename it.

        Raises
        ------
        OperationError
            If no dashboard is open, or the title is empty or too long.
        PermissionError
            If the user may not rename the dashboard.
        """
        self._check_edit()
        current = self.editor.dashboard
        if current is None:
            raise OperationError("No dashboard is open, so there is nothing to title.")
        title = _clean_title(title)
        renamed = title != current.title
        if renamed and not self.editor.may_rename():
            raise PermissionError(
                "Only the dashboard's owner or an administrator may rename it; you may change "
                "its contents but not its title."
            )
        if description is not None:
            if issues := _check_values(self.editor.settings, {"description": description}):
                raise OperationError(str(issues[0]))
        self._require_edit()
        if renamed:
            self.editor.set_title(title)
        if description is not None:
            self.set_settings({"description": description})
        return title

    # ------------------------------------------------------------------
    # Global filters
    # ------------------------------------------------------------------

    def filters(self) -> list[dict[str, t.Any]]:
        """Return the dashboard's global filters, the views they exclude by node name."""
        names = self._names()
        filters = self.editor.filters
        for entry in filters:
            if "exclude" in entry:
                entry["exclude"] = [names.get(iid, iid) for iid in entry["exclude"]]
        return filters

    def filter_reach(self, column: str) -> tuple[list[str], dict[str, str]]:
        """Return the views a global filter on *column* filters, and why each other view with data does not.

        Views are named as in the YAML. Views that take no data, e.g. text, are left out.
        """
        editor = self.editor
        state = editor._global_filters
        names = self._names()
        entry = state.entry(column) or {"column": column}
        fed = {edge["target"] for edge in editor._dataflow_graph.edges}
        applies: list[str] = []
        cannot: dict[str, str] = {}
        for iid in state.targets():
            name = names.get(iid, iid)
            columns = state.columns(iid)
            if iid in entry.get("exclude", ()):
                cannot[name] = "it opts out of this filter"
            elif columns is None:
                if reason := self._no_columns(iid, iid in fed):
                    cannot[name] = reason
            elif column not in columns:
                cannot[name] = f"its data has no column {column!r}"
            elif column in (mismatched := state.mismatched(iid)):
                cannot[name] = f"its column {column!r} {mismatched[column]}"
            elif column in (reported := state._reported.get(iid, {})):
                cannot[name] = reported[column]
            else:
                applies.append(name)
        return applies, cannot

    def _no_columns(self, instance_id: str, fed: bool) -> str | None:
        """Say why a view whose columns are not known cannot follow a filter, None for one without data."""
        editor = self.editor
        if accepts_filters(editor._component_instances.get(instance_id)):
            return "it has not reported its columns yet; it may follow once its query has run"
        item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
        spec = editor._component_specs.get(item["component_id"]) if item else None
        if spec is not None and any("DataFrame" in str(p.type) for p in spec.inputs):
            return "it has no data yet, so whether it has the column is not known"
        if fed:
            return (
                "it receives no table, e.g. a single number computed upstream, so it shows the "
                "same whatever the filter keeps"
            )
        return None

    def add_filter(
        self,
        column: str,
        label: str | None = None,
        widget: str | None = None,
        value: list[t.Any] | None = None,
    ) -> dict[str, t.Any]:
        """Add a global filter on *column* to the dashboard's filter bar, or change the one it has.

        Returns the filter, whether it is new, which views it filters and why
        the others with data do not (see :meth:`filter_reach`), and the views
        it filters that a Filter node upstream already filters on the column
        (see :meth:`filtered_locally`), which then keep only the rows both keep.

        Raises
        ------
        OperationError
            If no view on the dashboard has the column, or the filter is malformed.
        """
        self._check_edit()
        editor = self.editor
        state = editor._global_filters
        _check_column(column)
        filters = editor.filters
        existing = next((f for f in filters if f["column"] == column), None)
        if existing is None:
            self._check_filter_column(column)
        entry = dict(existing or {"column": column})
        if label is not None:
            entry.pop("label", None)
            if label.strip():
                entry["label"] = label.strip()
        if widget is not None:
            entry["widget"] = widget
        elif "widget" not in entry:
            entry["widget"] = state.widget(entry)
        if value is not None:
            entry["value"] = value
        filters = (
            [entry if f is existing else f for f in filters] if existing else [*filters, entry]
        )
        try:
            if value is not None:
                check_value(value, entry["widget"], "value")
            check_filters(filters)
        except (FilterError, ValueError) as exc:
            raise OperationError(str(exc)) from exc
        self._require_edit()
        action = "Changed" if existing else "Added"
        try:
            editor.set_filters(filters, label=f"{action} the {filter_label(entry)} filter")
        except (FilterError, ValueError) as exc:
            raise OperationError(str(exc)) from exc
        applies, cannot = self.filter_reach(column)
        shown = {k: v for k, v in entry.items() if k != "exclude"}
        return {
            "filter": shown,
            "new": existing is None,
            "filters": applies,
            "cannot": cannot,
            "filtered_locally": self.filtered_locally(column, applies),
        }

    def filtered_locally(self, column: str, views: t.Iterable[str]) -> dict[str, str]:
        """Return the *views* a Filter node upstream already filters on *column*, by view name.

        A Filter node is a transform tagged ``filter`` whose ``field`` or
        ``column`` config names the column; it is named as in the YAML.
        """
        names = self._names()
        ids = {name: iid for iid, name in names.items()}
        items = {i["instance_id"]: i for i in self.editor._tile_items}
        found = {}
        for view in views:
            iid = ids.get(view, view)
            for node in self.editor._global_filters.local_filters(iid):
                config = (items.get(node) or {}).get("config") or {}
                if column in (config.get("field"), config.get("column")):
                    found[view] = names.get(node, node)
                    break
        return found

    def _check_filter_column(self, column: str):
        """Refuse a filter on a column no view on the dashboard has, unless some views do not know theirs yet."""
        state = self.editor._global_filters
        known: set[str] = set()
        pending = False
        for iid in state.targets():
            columns = state.columns(iid)
            if columns is None:
                pending = pending or self._no_columns(iid, False) is not None
            else:
                known |= columns
        if column in known or pending:
            return
        if not known:
            raise OperationError(
                "No view on the dashboard shows a table yet, so there is nothing to filter. "
                "Add the views first."
            )
        listed = ", ".join(sorted(known)) if len(known) <= 40 else ""
        raise OperationError(
            f"No view on the dashboard has a column {_short(column)}; a global filter matches "
            "columns by their exact name."
            + _suggest(column, known).split(" Available:")[0]
            + (f" The views' columns: {listed}." if listed else "")
        )

    def remove_filter(self, column: str) -> None:
        """Remove the global filter on *column* from the dashboard's filter bar.

        Raises
        ------
        OperationError
            If the dashboard has no filter on *column*.
        """
        self._check_edit()
        editor = self.editor
        filters = editor.filters
        kept = [f for f in filters if f["column"] != column]
        if len(kept) == len(filters):
            columns = [f["column"] for f in filters]
            raise OperationError(
                f"The dashboard has no global filter on {_short(column)}."
                + (f" Its filters: {', '.join(columns)}." if columns else " It has none.")
            )
        self._require_edit()
        editor.set_filters(kept, label=f"Removed the {column} filter")

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------

    def report(self) -> dict[str, t.Any]:
        """Return the open dashboard's report with nodes by name, as the YAML writes it.

        A dashboard without a report of its own gives the one derived from
        its groups and tile layout, with ``derived`` set; editing it makes it
        the dashboard's own.
        """
        self._require_open_dashboard()
        self._require_source()
        editor = self.editor
        resolved = report_blocks(editor)
        names = self._names()
        report: dict[str, t.Any] = {}
        own = editor.report
        if own is not None and own.get("title"):
            report["title"] = own["title"]
        blocks = []
        for block in resolved.blocks:
            entry = copy.deepcopy(dict(block))
            if "node" in entry:
                entry["node"] = names.get(entry["node"], entry["node"])
            blocks.append(entry)
        report["blocks"] = blocks
        if resolved.derived:
            report["derived"] = True
        return report

    def _report_revision(self, report: dict | None = None) -> str:
        """Return a token identifying the report as it is now, nodes by name."""
        report = self.report() if report is None else report
        return text_revision(json.dumps(report, sort_keys=True, default=str))

    def report_revision(self) -> str:
        """Return the token :meth:`get_report` writes, which :meth:`edit_report` can check."""
        return self._report_revision()

    def _check_report_revision(self, revision: str | None):
        if revision is not None and revision != self._report_revision():
            raise OperationError(
                "The report changed since it was read, e.g. by the user's own edits, so its "
                "indices may have moved. Nothing was changed; call get_report again and apply "
                "your change to that."
            )

    def get_report(self) -> str:
        """Return the report as YAML, each block preceded by a ``# <index>`` comment.

        The first line is a ``# revision: <token>`` comment, which
        :meth:`edit_report` and :meth:`set_report` check. The indices are
        those :meth:`edit_report` takes. A question not run yet, or one
        answered, has its question in the comment.
        """
        report = self.report()
        turns = {turn.id: turn for turn in self.editor.turns}
        lines = [f"# revision: {self._report_revision(report)}"]
        if report.pop("derived", False):
            lines.append(
                "# derived: the dashboard has no report of its own yet; these blocks follow its "
                "groups and tiles. Editing the report makes them its own."
            )
        if report.get("title"):
            lines.append(_yaml({"title": report["title"]}).rstrip())
        lines.append("blocks:" if report["blocks"] else "blocks: []")
        for index, block in enumerate(report["blocks"]):
            note = ""
            turn = turns.get(block.get("turn"))
            if turn is not None:
                state = "question not run yet" if turn.status == "pending" else "answered"
                question = " ".join((turn.question or "").split())
                if len(question) > 160:
                    question = question[:159] + "…"
                note = f", {state}: {question}" if question else f", {state}"
            lines.append(f"# {index}{note}")
            lines.append(_yaml([block]).rstrip())
        return "\n".join(lines) + "\n"

    def report_text(self) -> str:
        """Return the report as Markdown, as a reader sees it, placeholders filled with current values.

        Nodes are named, with their title, rather than rendered; a group
        lists its shown nodes and an answered question the nodes of its answer.
        """
        from panel_flowdash.report import fill_report_text, group_members, turn_outputs
        from panel_flowdash.ui.tile_layout import tile_title

        self._require_open_dashboard()
        self._require_source()
        editor = self.editor
        resolved = report_blocks(editor)
        names = self._names()
        items = {item["instance_id"]: item for item in editor._tile_items}
        turns = {turn.id: turn for turn in editor.turns}

        def node(instance_id: str, block: t.Mapping | None = None) -> str:
            item = items.get(instance_id)
            title = tile_title(editor, item) if item is not None else instance_id
            line = f"[node {names.get(instance_id, instance_id)}: {title}"
            if block is not None and block.get("show") == "table":
                line += ", as a table"
            line += "]"
            if block is not None and block.get("caption"):
                line += f"\n*{block['caption']}*"
            return line

        parts = [f"# {resolved.title}"]
        if resolved.filters:
            parts.append("Filters: " + ", ".join(names.get(iid, iid) for iid in resolved.filters))
        for block in resolved.blocks:
            kind = block_kind(block)
            if kind == "heading":
                parts.append("#" * (block.get("level", 1) + 1) + " " + block["heading"])
            elif kind == "text":
                parts.append(fill_report_text(editor, block["text"]))
            elif kind == "node":
                parts.append(node(block["node"], block))
            elif kind == "group":
                group = editor.groups.get(block["group"])
                label = group.title if group is not None and group.title else block["group"]
                members = group_members(editor, block["group"])
                parts.append(f"## {label}\n\n" + "\n".join(node(iid) for iid in members))
            else:
                turn = turns.get(block["turn"])
                if turn is None:
                    continue
                question = turn.question or "A question"
                if turn.status == "pending":
                    parts.append(f"> Not run yet ({turn.id}): {question}")
                else:
                    answer = [node(iid) for iid in turn_outputs(editor, turn.id)]
                    parts.append(
                        f"### {question}\n\n"
                        + ("\n".join(answer) or "(the nodes of this answer are gone)")
                    )
        return "\n\n".join(parts) + "\n"

    def _report_ids(self) -> dict[str, str]:
        return {name: iid for iid, name in self._names().items()}

    def _report_text_problems(self, report: dict[str, t.Any], known: list[Issue]) -> list[Issue]:
        """Return warnings about text placeholders that read a column or row the current data lacks."""
        from panel_flowdash.report import text_problems

        seen = {(i.path, i.message) for i in known}
        issues = []
        for i, block in enumerate(report.get("blocks") or []):
            if not isinstance(block, dict) or not isinstance(block.get("text"), str):
                continue
            path = f"report.blocks[{i}].text"
            for problem in text_problems(self.editor, block["text"]):
                if (path, problem) not in seen:
                    seen.add((path, problem))
                    issues.append(Issue(path, problem, "warning"))
        return issues

    def node_placeholder_hint(self, name: str) -> PlaceholderHint | None:
        """Return the :class:`~panel_flowdash.report.PlaceholderHint` of node *name*, None without one.

        The component's own ``__flowdash_placeholder_hint__`` comes first,
        then :attr:`placeholder_hint`.
        """
        editor = self.editor
        instance_id = {n: iid for iid, n in self._names().items()}.get(name)
        if instance_id is None or editor._node_restricted(instance_id):
            return None
        return self._placeholder_hint(name, instance_id)

    def _placeholder_hint(self, name: str, instance_id: str) -> PlaceholderHint | None:
        """:meth:`node_placeholder_hint` of a node the user may read, by its instance id."""
        editor = self.editor
        instance = editor._component_instances.get(instance_id)
        hint = call_placeholder_hint(instance)
        if hint is None and self.placeholder_hint is not None:
            try:
                hint = self.placeholder_hint(self._item(instance_id)["component_id"], instance)
            except Exception:
                logger.exception("placeholder_hint failed for %s", name)
                return None
            if not (hint is None or isinstance(hint, PlaceholderHint)):
                logger.warning("placeholder_hint returned %r for %s", hint, name)
                return None
        return hint

    def _placeholder_suggestion(self, name: str, data: t.Any = None) -> str:
        """Return sentences pointing a placeholder on node *name* at data it can read; empty if none.

        A node without data outputs of its own, such as a chart, is pointed at
        the nearest node upstream with data, following the input its
        :class:`~panel_flowdash.report.PlaceholderHint` names first. *data*
        is the ``report_data._Data`` of the call, so outputs are sampled once
        across its suggestions.
        """
        from .report_data import _Data

        data = data if data is not None else _Data(self)
        instance_id = data.ids.get(name)
        if instance_id is None:
            return ""
        hint = self._placeholder_hint(name, instance_id)
        parts = []
        if data.outputs(name):
            found = data.example(name)
            parts.append(
                f"'{name}' has data placeholders can read, e.g. '{found}'."
                if found is not None
                else f"'{name}' has a table with no column a placeholder can name; "
                "rename its columns in the query."
            )
        else:
            upstream = data.upstream(name, hint.upstream if hint is not None else None)
            if upstream is not None:
                found = data.example(upstream)
                parts.append(
                    f"'{name}' has no data of its own; it reads '{upstream}', so read that instead"
                    + (f", e.g. '{found}'." if found is not None else ".")
                )
        if hint is not None and hint.note:
            parts.append(hint.note)
        return " ".join(parts)

    def _refuse_broken_text(self, report: dict[str, t.Any], warnings: list[Issue]) -> list[Issue]:
        """Raise OperationError if a new or changed text block has a placeholder that cannot show; return the other warnings.

        Text already in the report is not checked again, so an edit is never
        refused for what someone else wrote.
        """
        from panel_flowdash.report import placeholder_refs

        before = {
            block["text"]
            for block in self.report().get("blocks") or []
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        }
        errors: list[str] = []
        kept: list[Issue] = []
        changed: dict[str, str] = {}
        for i, block in enumerate(report.get("blocks") or []):
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                if block["text"] not in before:
                    changed[f"report.blocks[{i}].text"] = block["text"]
        found: dict[str, list[str]] = {}
        data = None
        for issue in warnings:
            if issue.path in changed:
                found.setdefault(issue.path, []).append(issue.message)
            else:
                kept.append(issue)
        for path, text in changed.items():
            problems = found.get(path, [])
            not_data = value_problems(self.editor, text)
            problems += [p for _, p in not_data if p not in problems]
            problems += [p for p in bare_braces(text) if p not in problems]
            if not problems:
                continue
            nodes = {name for name, _ in not_data}
            for node in dict.fromkeys(name for name, _ in placeholder_refs(text)):
                mention = re.compile(rf"'{re.escape(node)}'|\{{\{{\s*{re.escape(node)}\.")
                if any(mention.search(p) for p in problems):
                    nodes.add(node)
            if data is None:
                from .report_data import _Data

                data = _Data(self)
            hints = [
                hint
                for node in dict.fromkeys(name for name, _ in placeholder_refs(text))
                if node in nodes and (hint := self._placeholder_suggestion(node, data))
            ]
            errors += [f"- {path}: {p}" for p in problems] + [f"  {h}" for h in hints]
        if errors:
            raise OperationError(
                "Nothing was changed: placeholders in the text would not show what you meant. "
                "Fix them and try again:\n" + "\n".join(errors)
            )
        return kept

    def report_catalogue(self) -> str | None:
        """Return what the report's placeholders can read, with :attr:`report_context`'s text after it.

        See :func:`~panel_flowdash.agent.report_data.report_catalogue`. None
        when there is neither. Refused, like :meth:`report_text`, to people
        who may not read the dashboard's definition.
        """
        from .report_data import report_catalogue

        self._require_source()
        parts = [report_catalogue(self), self.report_context_text()]
        return "\n\n".join(p for p in parts if p) or None

    def report_context_text(self) -> str | None:
        """Return what :attr:`report_context` adds after the report for the agent, None without it."""
        if self.report_context is None:
            return None
        try:
            text = self.report_context(self)
        except Exception:
            logger.exception("report_context failed")
            return None
        return text if isinstance(text, str) and text.strip() else None

    def _apply_report(self, report: dict[str, t.Any], labels: list[str]) -> list[Issue]:
        """Store *report*, nodes by name, as one edit described by *labels*; return its warnings."""
        editor = self.editor
        try:
            stored = _report_doc(
                report,
                self._report_ids(),
                set(editor.groups),
                {turn.id for turn in editor.turns},
            )
        except DashboardYAMLError as exc:
            raise OperationError(str(exc)) from exc
        doc = dashboard_to_dict(editor)
        doc["report"] = copy.deepcopy(report)
        warnings = [
            issue
            for issue in self.validate(doc, checks=False)
            if issue.path.startswith("report") and issue.severity != "error"
        ]
        warnings += self._report_text_problems(report, warnings)
        warnings = self._refuse_broken_text(report, warnings)
        try:
            editor.set_report(stored, label=labels, coalesce=False)
        except ValueError as exc:
            raise OperationError(str(exc)) from exc
        return warnings

    def _anchor_insert(self, report: dict[str, t.Any], operation: t.Any) -> t.Any:
        """Return an insert *operation* placed ``before`` or ``after`` a node as one placed by index."""
        from panel_flowdash.report import group_members

        if not isinstance(operation, dict) or operation.get("op") != "insert":
            return operation
        anchors = [key for key in ("before", "after") if key in operation]
        if not anchors:
            return operation
        if len(anchors) > 1 or "index" in operation:
            raise ReportError(anchors[-1], "give one of index, before and after.")
        key = anchors[0]
        node = operation[key]
        blocks = report.get("blocks") or []
        names = self._names()
        found = next((i for i, b in enumerate(blocks) if b.get("node") == node), None)
        if found is None:
            found = next(
                (
                    i
                    for i, b in enumerate(blocks)
                    if "group" in b
                    and node in {names.get(m, m) for m in group_members(self.editor, b["group"])}
                ),
                None,
            )
        if found is None:
            shown = [b["node"] for b in blocks if "node" in b]
            raise ReportError(
                key,
                f"no block of the report shows {node!r}"
                + (f"; those shown are {', '.join(shown)}." if shown else "; give an index.")
                + " A node shown through another, e.g. a query behind a chart, is not a block.",
            )
        placed = {k: v for k, v in operation.items() if k != key}
        placed["index"] = found if key == "before" else found + 1
        return placed

    def edit_report(
        self, operations: list[dict[str, t.Any]], revision: str | None = None
    ) -> list[Issue]:
        """Change the report's blocks by index, in one edit, and return warnings about the result.

        Each operation is a mapping with an ``op``:

        - ``{"op": "insert", "block": {...}, "index": 2}`` inserts a block
          before the block at ``index``, or last without it; ``"before":
          "<node>"`` or ``"after": "<node>"`` in place of ``index`` puts it
          next to the block showing that node, or its group;
        - ``{"op": "update", "index": 2, "block": {...}}`` changes keys of a
          block, a null value removing the key;
        - ``{"op": "move", "index": 2, "to": 0}`` moves a block to ``to``;
        - ``{"op": "remove", "index": 2}`` removes a block;
        - ``{"op": "title", "title": "..."}`` renames the report, an empty
          title giving it the dashboard's.

        Operations apply in order, each to the blocks the earlier ones left.
        A dashboard without a report of its own starts from the derived one.
        Nothing changes unless every operation applies, the result names
        only nodes, groups and turns the dashboard has and the placeholders
        of new or changed text can show a value. With *revision*, the
        token :meth:`get_report` gave, nothing changes either if the report
        changed since, as its indices may have moved.

        Raises
        ------
        OperationError
            If an operation is malformed, the result is invalid or the report
            changed since *revision*.
        """
        self._require_edit()
        self._check_report_revision(revision)
        if not isinstance(operations, list) or not operations:
            raise OperationError("operations: give a list of at least one operation.")
        report = self.report()
        report.pop("derived", None)
        insert = self.report_insert
        # Track tentative cursor changes on a copy so a refused edit leaves `report_insert` intact.
        pending_insert = (
            ReportInsertion(
                index=insert.index,
                inserted=insert.inserted,
                explicit_blocks=insert.explicit_blocks,
                auto_nodes=list(insert.auto_nodes),
            )
            if insert is not None
            else None
        )
        labels: list[str] = []
        for i, operation in enumerate(operations):
            try:
                if pending_insert is not None and isinstance(operation, dict):
                    operation = self._prepare_insert_op(report, operation, pending_insert)
                operation = self._anchor_insert(report, operation)
                report, label = _report_operation(report, operation)
                if pending_insert is not None and isinstance(operation, dict):
                    self._note_insert_op(operation, pending_insert)
            except ReportError as exc:
                raise OperationError(f"operations[{i}].{exc.key}: {exc.reason}") from None
            if label not in labels:
                labels.append(label)
        warnings = self._apply_report(report, labels)
        if insert is not None and pending_insert is not None:
            insert.index = pending_insert.index
            insert.inserted = pending_insert.inserted
            insert.explicit_blocks = pending_insert.explicit_blocks
            insert.auto_nodes = pending_insert.auto_nodes
        return warnings

    def _prepare_insert_op(
        self,
        report: dict[str, t.Any],
        operation: dict[str, t.Any],
        insert: ReportInsertion,
    ) -> dict[str, t.Any]:
        """Default omitted insert indices to the inline cursor and deduplicate auto-inserted nodes."""
        if operation.get("op") != "insert":
            return operation
        blocks = report.get("blocks") or []
        block = operation.get("block")
        if isinstance(block, dict) and insert.auto_nodes:
            names = self._names()
            drop_ids: set[str] = set()
            if isinstance(block.get("node"), str):
                target_name = block["node"]
                drop_ids = {iid for iid in insert.auto_nodes if names.get(iid) == target_name}
            elif isinstance(block.get("group"), str):
                from panel_flowdash.report import group_members

                members = set(group_members(self.editor, block["group"]))
                drop_ids = {iid for iid in insert.auto_nodes if iid in members}
            if drop_ids:
                drop_names = {names.get(iid, iid) for iid in drop_ids}
                explicit_idx = operation.get("index")
                removed_before = 0
                removed_above = 0
                kept: list[dict[str, t.Any]] = []
                removed = 0
                for idx, existing in enumerate(blocks):
                    if existing.get("node") in drop_names:
                        removed += 1
                        if idx < insert.index:
                            removed_above += 1
                        if isinstance(explicit_idx, int) and idx < explicit_idx:
                            removed_before += 1
                    else:
                        kept.append(existing)
                if removed:
                    report["blocks"] = kept
                    blocks = kept
                    insert.index = max(0, insert.index - removed_above)
                    insert.inserted = max(0, insert.inserted - (removed - removed_above))
                    insert.auto_nodes = [iid for iid in insert.auto_nodes if iid not in drop_ids]
                    if isinstance(explicit_idx, int):
                        operation = {**operation, "index": max(0, explicit_idx - removed_before)}
        if not any(k in operation for k in ("index", "before", "after")):
            operation = {**operation, "index": min(insert.cursor, len(blocks))}
        return operation

    @staticmethod
    def _note_insert_op(operation: dict[str, t.Any], insert: ReportInsertion):
        op = operation.get("op")
        block = operation.get("block")
        if op == "insert":
            idx = operation.get("index")
            if isinstance(idx, int):
                if idx < insert.index:
                    insert.index += 1
                elif idx <= insert.cursor:
                    insert.inserted += 1
                    if isinstance(block, dict) and ("text" in block or "heading" in block):
                        insert.explicit_blocks = True
        elif (
            op == "update" and isinstance(block, dict) and ("text" in block or "heading" in block)
        ):
            insert.explicit_blocks = True
        elif op == "remove":
            idx = operation.get("index")
            if isinstance(idx, int):
                if idx < insert.index:
                    insert.index = max(0, insert.index - 1)
                elif idx < insert.cursor:
                    insert.inserted = max(0, insert.inserted - 1)
        elif op == "move":
            src, dst = operation.get("index"), operation.get("to")
            if isinstance(src, int) and isinstance(dst, int) and src != dst:
                was_above = src < insert.index
                was_inside = insert.index <= src < insert.cursor
                if was_above:
                    insert.index = max(0, insert.index - 1)
                elif was_inside:
                    insert.inserted = max(0, insert.inserted - 1)
                if dst < insert.index or (not was_inside and dst == insert.index):
                    insert.index += 1
                elif (was_inside and dst <= insert.cursor) or (insert.index < dst < insert.cursor):
                    insert.inserted += 1

    def set_report(self, blocks_yaml: str) -> list[Issue]:
        """Replace the report with YAML: a list of blocks, or a mapping with ``title`` and ``blocks``.

        A list keeps the report's title. Returns warnings about the result.
        YAML starting with the ``# revision:`` line :meth:`get_report`
        writes is refused if the report changed since.

        Raises
        ------
        OperationError
            If the YAML is malformed, names a node, group or turn the dashboard
            does not have, or new or changed text has a placeholder that cannot show a value.
        """
        self._require_edit()
        if isinstance(blocks_yaml, str):
            self._check_report_revision(read_revision(blocks_yaml))
        try:
            value = load_yaml(blocks_yaml) if isinstance(blocks_yaml, str) else blocks_yaml
        except DashboardYAMLError as exc:
            raise OperationError(str(exc)) from exc
        current = self.report()
        derived = current.pop("derived", False)
        if isinstance(value, list):
            report = {**current, "blocks": value}
        elif isinstance(value, dict):
            report = dict(value)
        else:
            raise OperationError(
                "blocks_yaml: give a list of blocks, or a mapping with title and blocks."
            )
        label = "Wrote the report" if derived else "Rewrote the report"
        warnings = self._apply_report(report, [label])
        if self.report_insert is not None:
            self.report_insert.explicit_blocks = True
        return warnings

    def ask_in_report(self, question: str, after: int | None = None) -> str:
        """Add a question to the report, not run yet, and return its turn id.

        Its block goes after the block at index *after*, or last without it.
        Running it (:meth:`run_pending`, or the Run button in the app) asks
        the agent, whose answer then fills the block.
        """
        self._require_edit()
        editor = self.editor
        blocks = report_blocks(editor).blocks
        if after is not None and (
            isinstance(after, bool) or not isinstance(after, int) or not 0 <= after < len(blocks)
        ):
            raise OperationError(
                f"after: must be the index of a block, 0 to {len(blocks) - 1}, got {after!r}."
                if blocks
                else "after: the report has no blocks yet; leave after out."
            )
        try:
            return editor.ask_in_report(question, None if after is None else after + 1)
        except ValueError as exc:
            raise OperationError(str(exc)) from exc

    def pending_question(self, turn: str) -> str:
        """Return the question of the pending turn *turn*, raising OperationError if there is none."""
        found = next((t for t in self.editor.turns if t.id == turn), None)
        if found is None or found.status != "pending":
            pending = [t.id for t in self.editor.turns if t.status == "pending"]
            raise OperationError(
                f"No question waiting to be run has the id {turn!r}."
                + (f" Those waiting are: {', '.join(pending)}." if pending else "")
            )
        return found.question or ""

    def run_pending(self, turn: str, run_id: str | None = None) -> str:
        """Answer the pending turn *turn* with the agent request *run_id*'s next edits; return its question.

        Defaults to the panel-agents run the call is made in. The request's
        edits so far keep their turn; those it makes from now on are the
        answer, see :meth:`FlowDash.answer_pending`.
        """
        self._require_edit()
        question = self.pending_question(turn)
        if run_id is None:
            source = _agent_source()
            run_id = source.run if source is not None else None
        self.editor.answer_pending(turn, run_id)
        return question

    async def export_report(self, format: str = "html", *, include_pending: bool = False):
        """Export the report as a file, as the Report view's Export does, and return the file.

        Pending questions are never run; with *include_pending* they are
        written as not answered yet. Raises
        :class:`~panel_flowdash.export.ExportUnavailable` when the format needs
        a package that is not installed.
        """
        from panel_flowdash.export import check_format, export_report_async

        self._require_open_dashboard()
        try:
            check_format(format)
        except ValueError as exc:
            raise OperationError(str(exc)) from None
        return await export_report_async(self.editor, format, include_pending=include_pending)

    def send_file(self, file) -> bool:
        """Make the user's browser save an exported *file*; False when there is no page to send it to."""
        export = getattr(self.editor, "_report_export", None)
        if export is None or not export.downloader._models:
            return False
        export.send(file)
        return True

    # ------------------------------------------------------------------
    # Parameters
    # ------------------------------------------------------------------

    def parameters(self) -> dict[str, dict[str, t.Any]]:
        """Return the dashboard's parameters by name, as the YAML writes them."""
        self._require_source()
        return copy.deepcopy(dashboard_to_dict(self.editor).get("parameters") or {})

    def declare_parameter(
        self,
        name: str,
        node: str,
        field: str,
        *,
        type: str = "value",
        description: str | None = None,
    ) -> dict[str, t.Any]:
        """Declare a parameter on a node's config field, or redeclare one, and return it.

        What its contract expects is computed by the node's component, see
        :meth:`~panel_flowdash.editor.FlowDash.declare_parameter`.

        Raises
        ------
        OperationError
            If the node does not exist or the name, field or type is malformed.
        """
        self._require_edit()
        instance_id, _ = self._changeable(node)
        try:
            self.editor.declare_parameter(name, instance_id, field, type, description)
        except ParameterError as exc:
            raise OperationError(f"Parameter '{name}': {exc}") from None
        return self.parameters()[name]

    def remove_parameter(self, name: str) -> None:
        """Remove a parameter; its node keeps the value the field holds."""
        self._require_edit()
        if not self.editor.remove_parameter(name):
            raise OperationError(
                f"'{name}' is not a parameter." + _suggest(name, self.parameters())
            )

    def bind_parameters(self, values: dict[str, t.Any]) -> list[Issue]:
        """Write values into their parameters' fields as one edit, and return the warnings.

        Values given as text are read as their parameter's type. The
        contract of each parameter checks its value first, then each changed
        node's config check runs; nothing changes unless all pass. Parameters
        on nodes the user may not use are not found.

        Raises
        ------
        OperationError
            If a name is not a parameter, a value is not of its type, a
            contract refuses a value (naming the nodes that would fail) or a
            config check refuses the result.
        """
        self._require_edit()
        editor = self.editor
        try:
            patches, problems, warnings = editor._binding(values, timeout=self.check_timeout)
            editor._apply_binding(values, patches)
        except (ParameterError, ContractError) as exc:
            raise OperationError(str(exc)) from None
        self.last_check = CheckResult(warnings=warnings)
        return [
            Issue(f"parameters.{name}", str(problem), "warning")
            for name, items in problems.items()
            for problem in items
        ]

    def save(self) -> str:
        """Store the editor's dashboard and return its id.

        Raises
        ------
        PermissionError
            If the user may not edit the dashboard.
        AssetStoreError
            If the store refuses, e.g. because it was saved from another
            session since it was opened.
        """
        self._require_edit()
        try:
            model = self.editor.save()
        except _ReadOnlyEditorError as exc:
            raise PermissionError(str(exc)) from exc
        return model.asset_id
