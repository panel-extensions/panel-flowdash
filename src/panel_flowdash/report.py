"""Reports: a dashboard read as a document, an ordered list of blocks over the same graph.

A report is a title and a list of blocks. Blocks hold prose and point at
nodes, groups and turns; they never hold data, so the report always shows
the nodes' current outputs. A dashboard has at most one report. In the
dashboard YAML it is a top-level ``report`` mapping, with nodes named as in
``nodes`` (the stored model keeps instance ids, like groups do)::

    report:
      title: Q3 revenue review
      blocks:
      - heading: Summary
      - text: Revenue is {{ total.value:,.0f }} this quarter.
      - node: revenue_kpi
      - group: regional
      - node: churn
        show: table
        caption: Accounts lost, by month
      - turn: t9f8e7d6c

A node may be in the report without having a tile. Removing a node removes
the blocks that show it, and turns the report refers to are kept when old
turns are trimmed. A dashboard without a report reads as the one
:func:`report_blocks` derives from its groups and tile layout.
"""

from __future__ import annotations

import copy
import datetime as dt
import decimal
import fractions
import itertools
import logging
import math
import re
import typing as t
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from panel_flowdash.auto_layout import pack_rows
from panel_flowdash.groups import GroupError, check_group_id
from panel_flowdash.port_types import conversion, convert_value, table_conversion
from panel_flowdash.text_fill import (
    _KEY,
    UNAVAILABLE,
    Filled,
    Missing,
    Unavailable,
    _cell,
    _frame,
    _nw_frame,
    _queryable,
    placeholder_pattern,
    prepare,
    resolve,
    segments,
)
from panel_flowdash.turns import TURN_ID_PATTERN

if t.TYPE_CHECKING:
    from panel_flowdash.editor import FlowDash

logger = logging.getLogger(__name__)

REPORT_KEYS = ("title", "blocks")
# The key that gives a block its kind, and the keys each kind may add.
BLOCK_KINDS = ("heading", "text", "node", "group", "turn")
BLOCK_KEYS: dict[str, tuple[str, ...]] = {
    "heading": ("level",),
    "text": (),
    "node": ("show", "caption", "height"),
    "group": (),
    "turn": (),
}
# Keys every block may have: the turn that wrote it, and a page break before it.
COMMON_BLOCK_KEYS = ("origin", "page_break")
# How a node block shows its node: as its tile does, or its first output as a table.
SHOW_CHOICES = ("view", "table")
HEADING_LEVELS = (1, 2, 3)
MAX_TITLE_LENGTH = 200
MAX_CAPTION_LENGTH = 500
# Keys starting with this are accepted, and ignored, in a report and its blocks.
EXTENSION_PREFIX = "x-"


class ReportError(ValueError):
    """A report's data is malformed. ``key`` names the offending field, e.g. ``blocks[2].node``."""

    def __init__(self, key: str, reason: str):
        self.key = key
        self.reason = reason
        super().__init__(f"{key}: {reason}")


def block_kind(block: Mapping) -> str:
    """Return the kind of a checked block, one of :data:`BLOCK_KINDS`."""
    return next(kind for kind in BLOCK_KINDS if kind in block)


def _string(value: t.Any, key: str, limit: int | None = None, empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ReportError(key, f"must be a string, got {value!r}.")
    if not empty and not value.strip():
        raise ReportError(key, "must not be empty.")
    if limit is not None and len(value) > limit:
        raise ReportError(key, f"must be at most {limit} characters long.")
    return value


def _turn_id(value: t.Any, key: str) -> str:
    if not isinstance(value, str) or not TURN_ID_PATTERN.fullmatch(value):
        raise ReportError(key, f"must be a turn id, got {value!r}.")
    return value


def check_block(block: t.Any, key: str = "block") -> dict[str, t.Any]:
    """Return a copy of *block* without extension keys, raising :class:`ReportError` if malformed.

    References are checked for their form only: whether a node, group or
    turn of that name exists is up to the caller.
    """
    if not isinstance(block, Mapping):
        raise ReportError(key, f"must be a mapping, not {type(block).__name__}.")
    kinds = [kind for kind in BLOCK_KINDS if kind in block]
    if len(kinds) != 1:
        found = f"got {', '.join(kinds)}" if kinds else "got none"
        raise ReportError(key, f"must have exactly one of {', '.join(BLOCK_KINDS)}; {found}.")
    kind = kinds[0]
    allowed = (kind, *BLOCK_KEYS[kind], *COMMON_BLOCK_KEYS)
    unknown = [k for k in block if k not in allowed and not str(k).startswith(EXTENSION_PREFIX)]
    if unknown:
        raise ReportError(
            key,
            f"unknown key {', '.join(repr(k) for k in unknown)} for a {kind} block; "
            f"expected {', '.join(allowed)}.",
        )
    value = block[kind]
    if kind in ("heading", "text"):
        _string(value, f"{key}.{kind}", empty=kind == "text")
    elif kind == "node":
        if not isinstance(value, str) or not value:
            raise ReportError(f"{key}.node", f"must name a node, got {value!r}.")
    elif kind == "group":
        try:
            check_group_id(value)
        except GroupError as exc:
            raise ReportError(f"{key}.group", exc.reason) from None
    else:
        _turn_id(value, f"{key}.turn")
    checked: dict[str, t.Any] = {kind: value}
    level = block.get("level")
    if level is not None:
        if isinstance(level, bool) or level not in HEADING_LEVELS:
            raise ReportError(f"{key}.level", f"must be 1, 2 or 3, got {level!r}.")
        checked["level"] = level
    show = block.get("show")
    if show is not None:
        if show not in SHOW_CHOICES:
            raise ReportError(f"{key}.show", f"must be view or table, got {show!r}.")
        checked["show"] = show
    caption = block.get("caption")
    if caption is not None:
        checked["caption"] = _string(caption, f"{key}.caption", MAX_CAPTION_LENGTH)
    height = block.get("height")
    if height is not None:
        if (
            isinstance(height, bool)
            or not isinstance(height, (int, float))
            or not height > 0
            or height == float("inf")
        ):
            raise ReportError(
                f"{key}.height", f"must be a positive number of pixels, got {height!r}."
            )
        checked["height"] = height
    origin = block.get("origin")
    if origin is not None:
        checked["origin"] = _turn_id(origin, f"{key}.origin")
    page_break = block.get("page_break")
    if page_break is not None:
        if not isinstance(page_break, bool):
            raise ReportError(f"{key}.page_break", f"must be true or false, got {page_break!r}.")
        if page_break:
            checked["page_break"] = True
    return checked


def check_report(value: t.Any) -> dict[str, t.Any]:
    """Return a checked copy of a report, raising :class:`ReportError` if malformed."""
    if not isinstance(value, Mapping):
        raise ReportError("report", f"must be a mapping, not {type(value).__name__}.")
    unknown = [
        k for k in value if k not in REPORT_KEYS and not str(k).startswith(EXTENSION_PREFIX)
    ]
    if unknown:
        raise ReportError(
            "report",
            f"unknown key {', '.join(repr(k) for k in unknown)}; expected {', '.join(REPORT_KEYS)}.",
        )
    report: dict[str, t.Any] = {}
    title = value.get("title")
    if title is not None:
        report["title"] = _string(title, "title", MAX_TITLE_LENGTH)
    blocks = value.get("blocks")
    if blocks is None:
        blocks = []
    if not isinstance(blocks, list):
        raise ReportError("blocks", f"must be a list, not {type(blocks).__name__}.")
    report["blocks"] = [check_block(block, f"blocks[{i}]") for i, block in enumerate(blocks)]
    return report


def decode_report(value: t.Any) -> dict[str, t.Any] | None:
    """Return the report a stored dashboard holds, None if it has none; ValueError when malformed."""
    if value is None:
        return None
    return check_report(value)


def map_report(
    report: Mapping | None,
    nodes: Mapping[str, str],
    groups: Collection[str],
    turns: Collection[str],
) -> dict[str, t.Any] | None:
    """Return *report* with its node references renamed by *nodes*, dropping what it cannot keep.

    Blocks showing a node not in *nodes*, a group not in *groups* or a turn
    not in *turns* are left out, and so is an ``origin`` naming no turn in
    *turns*. Passing an identity mapping prunes a report to what a dashboard holds.
    """
    if report is None:
        return None
    blocks = []
    for block in report.get("blocks") or []:
        kind = block_kind(block)
        if kind == "node" and block["node"] not in nodes:
            continue
        if (kind == "group" and block["group"] not in groups) or (
            kind == "turn" and block["turn"] not in turns
        ):
            continue
        entry = copy.deepcopy(dict(block))
        if kind == "node":
            entry["node"] = nodes[block["node"]]
        if entry.get("origin") is not None and entry["origin"] not in turns:
            del entry["origin"]
        blocks.append(entry)
    mapped = {key: copy.deepcopy(report[key]) for key in ("title",) if report.get(key) is not None}
    mapped["blocks"] = blocks
    return mapped


def without_nodes(report: Mapping | None, instance_ids: Collection[str]) -> dict | None:
    """Return *report* without the blocks showing the nodes *instance_ids*, or *report* if none do."""
    if report is None or not any(
        block.get("node") in instance_ids for block in report.get("blocks") or []
    ):
        return report  # type: ignore[return-value]
    return {
        **copy.deepcopy(dict(report)),
        "blocks": [
            copy.deepcopy(block)
            for block in report.get("blocks") or []
            if block.get("node") not in instance_ids
        ],
    }


def report_turns(report: Mapping | None) -> set[str]:
    """Return the ids of the turns a report refers to, by turn blocks and origins."""
    turns: set[str] = set()
    for block in (report or {}).get("blocks") or []:
        turns.update(v for v in (block.get("turn"), block.get("origin")) if v is not None)
    return turns


# --------------------------------------------------------------------------
# Changing a report's blocks
# --------------------------------------------------------------------------


def _blocks(report: Mapping | None) -> list[dict[str, t.Any]]:
    return copy.deepcopy(list((report or {}).get("blocks") or []))


def _with_blocks(report: Mapping | None, blocks: list[dict[str, t.Any]]) -> dict[str, t.Any]:
    return {**copy.deepcopy(dict(report or {})), "blocks": blocks}


def _index(blocks: list, index: int, key: str = "index") -> int:
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(blocks):
        raise ReportError(
            key, f"must be the index of a block, 0 to {len(blocks) - 1}, got {index!r}."
        )
    return index


def insert_block(report: Mapping | None, index: int | None, block: Mapping) -> dict[str, t.Any]:
    """Return a copy of *report* with *block* inserted before the block at *index*, or last for None."""
    blocks = _blocks(report)
    if index is None:
        index = len(blocks)
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= len(blocks):
        raise ReportError("index", f"must be 0 to {len(blocks)}, got {index!r}.")
    blocks.insert(index, check_block(block))
    return _with_blocks(report, blocks)


def move_block(report: Mapping | None, index: int, to: int) -> dict[str, t.Any]:
    """Return a copy of *report* with the block at *index* moved so that it ends up at index *to*."""
    blocks = _blocks(report)
    _index(blocks, index)
    _index(blocks, to, "to")
    blocks.insert(to, blocks.pop(index))
    return _with_blocks(report, blocks)


def remove_block(report: Mapping | None, index: int) -> dict[str, t.Any]:
    """Return a copy of *report* without the block at *index*."""
    blocks = _blocks(report)
    del blocks[_index(blocks, index)]
    return _with_blocks(report, blocks)


def update_block(report: Mapping | None, index: int, **changes: t.Any) -> dict[str, t.Any]:
    """Return a copy of *report* with keys of the block at *index* changed; a None value removes the key."""
    blocks = _blocks(report)
    block = blocks[_index(blocks, index)]
    for key, value in changes.items():
        if value is None:
            block.pop(key, None)
        else:
            block[key] = value
    blocks[index] = check_block(block, f"blocks[{index}]")
    return _with_blocks(report, blocks)


def set_title(report: Mapping | None, title: str | None) -> dict[str, t.Any]:
    """Return a copy of *report* titled *title*; an empty or None title leaves it the dashboard's."""
    updated = _with_blocks(report, _blocks(report))
    if title is None or not str(title).strip():
        updated.pop("title", None)
    else:
        updated["title"] = _string(str(title).strip(), "title", MAX_TITLE_LENGTH)
    return updated


_ATX_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_CODE_FENCE = re.compile(r"^\s*(```|~~~)")


def blocks_from_markdown(text: str) -> list[dict[str, t.Any]]:
    """Turn assistant Markdown *text* into ordinary report blocks.

    Plain prose becomes a single ``text`` block with no heading. Only explicit
    ATX headings (``#``, ``##``, ``###``) outside fenced code blocks become
    ``heading`` blocks, splitting the surrounding prose into ``text`` blocks.
    Empty or whitespace-only text returns an empty list.
    """
    if not text.strip():
        return []
    blocks: list[dict[str, t.Any]] = []
    prose: list[str] = []
    fence: str | None = None

    def flush():
        chunk = "\n".join(prose).strip()
        prose.clear()
        if chunk:
            blocks.append({"text": chunk})

    for line in text.splitlines():
        fence_match = _CODE_FENCE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            prose.append(line)
            continue
        if fence is None and (match := _ATX_HEADING.match(line)):
            title = match.group(2).strip()
            if title:
                flush()
                level = len(match.group(1))
                block: dict[str, t.Any] = {"heading": title}
                if level != 1:
                    block["level"] = level
                blocks.append(block)
                continue
        prose.append(line)
    flush()
    return blocks


# --------------------------------------------------------------------------
# Reading a report from an editor
# --------------------------------------------------------------------------


@dataclass
class ResolvedReport:
    """The report an editor shows: the authored one, or the one derived from the dashboard.

    Attributes
    ----------
    title
        The report's title, the dashboard's when the report gives none.
    blocks
        The blocks, with nodes by instance id, as :func:`check_block` returns them.
    filters
        The instance ids of the controls the report's values depend on, in
        their order beside the grid, listed as the filters applied.
    derived
        Whether the dashboard has no report of its own and *blocks* were derived.
    """

    title: str
    blocks: list[dict[str, t.Any]] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    derived: bool = False


def _ordered_items(editor: FlowDash) -> list[dict]:
    """Return the placed items shown on the dashboard, top bar and sidebar first, then the grid."""
    from panel_flowdash.ui import tile_layout

    entries = tile_layout._entries(editor)
    shown = []
    for area in (tile_layout.TOP, tile_layout.SIDEBAR, tile_layout.GRID):
        shown += [
            item
            for item in tile_layout.area_items(editor, area, entries)
            if entries.get(item["instance_id"], {}).get("visible") is not False
        ]
    return shown


def _is_control(editor: FlowDash, item: dict) -> bool:
    return "placeholder" not in item and editor._tile_box(item).kind == "control"


def group_members(editor: FlowDash, group_id: str) -> list[str]:
    """Return the shown members of a group in the order the dashboard shows them, controls left out."""
    group = editor._groups.get(group_id)
    if group is None:
        return []
    members = set(group.nodes)
    return [
        item["instance_id"]
        for item in _ordered_items(editor)
        if item["instance_id"] in members and not _is_control(editor, item)
    ]


def dashboard_nodes(editor: FlowDash) -> set[str]:
    """Return the instance ids of the nodes the dashboard shows, controls included."""
    return {item["instance_id"] for item in _ordered_items(editor)}


def turn_outputs(editor: FlowDash, turn_id: str) -> list[str]:
    """Return the nodes a turn made that no other node it made reads from, in dashboard order.

    They are the turn's answer, which its block in the report shows.
    """
    from panel_flowdash.ui import tile_layout

    made = [
        item["instance_id"]
        for item in editor._tile_items
        if editor.node_origin(item["instance_id"]) == turn_id
    ]
    feeding = {
        edge["source"]
        for edge in editor._dataflow_graph.edges
        if edge["source"] in made and edge["target"] in made
    }
    leaves = [iid for iid in made if iid not in feeding]
    order = {
        item["instance_id"]: i
        for i, item in enumerate(tile_layout.area_items(editor, tile_layout.GRID))
    }
    return sorted(leaves, key=lambda iid: order.get(iid, len(order)))


def shows_table(editor: FlowDash, item: dict, block: Mapping) -> bool:
    """Whether a node block shows its first output's value rather than the node's view.

    It does when the block asks for a table, and for a data node, whose
    table is what a report reader wants, as in the Explore view.
    """
    from panel_flowdash.port_types import port_types_compatible
    from panel_flowdash.ui.node_preview import describe_object

    spec = editor._component_specs.get(item["component_id"])
    if spec is None or not spec.outputs or "placeholder" in item:
        return False
    if block.get("show") == "table":
        return True
    if editor._node_role(item["component_id"]) in ("view", "widget"):
        return False
    if not port_types_compatible(spec.outputs[0].type, "DataFrame"):
        return False
    # A chart on an untyped output, e.g. a HoloViews image, is shown as the view draws it.
    state = editor.graph.get_state(item["instance_id"])
    return describe_object(getattr(state, spec.outputs[0].name, None)) is None


@dataclass(frozen=True)
class CompactGroup:
    """Declared width constraints for a group of report tiles, excluding gaps."""

    index: int
    minimum: int
    maximum: int


def compact_groups(
    editor: FlowDash, report: ResolvedReport, *, static: bool = False
) -> dict[str, CompactGroup]:
    """Group consecutive width-limited rows within each run of nodes, group or turn."""
    if not editor.settings.compact_rows:
        return {}
    items = {item["instance_id"]: (item, i) for i, item in enumerate(editor._tile_items)}
    layout = {entry["instance_id"]: entry for entry in editor.layout}
    groups = {}
    seen = set()

    def add(nodes):
        entries = []
        limits = {}
        for iid, block in nodes.items():
            if iid in seen or iid not in items:
                continue
            seen.add(iid)
            item, index = items[iid]
            view = editor._tile_object(index)
            entry = layout.get(iid, {"instance_id": iid})
            entries.append(entry)
            box = editor._tile_box(item)
            minimum = max(100, box.min_size.get("width", 0))
            if "max_width" in entry:
                cap = entry["max_width"]
                if isinstance(cap, (int, float)) and 0 < cap < math.inf:
                    limits[iid] = (minimum, cap)
            elif (
                view is not None
                and editor._has_natural_width(item, view)
                and not shows_table(editor, item, block)
            ):
                # Static HTML has no live pane to measure. Use its declared width,
                # falling back to the component's hints or the HTML card basis.
                width = (
                    view.width
                    or view.max_width
                    or box.default_size.get("width")
                    or box.max_size.get("width")
                )
                if static and not width and box.kind == "text":
                    # Only short, single-line text is likely to fit in a card.
                    config = item.get("config") or {}
                    lines = (str(config.get(key, "")) for key in ("text", "subtitle"))
                    if item["component_id"] == "Text/Divider" or any(
                        len(line) > 100 or "\n" in line for line in lines
                    ):
                        continue
                width = width or 160
                width = min(width, box.max_size.get("width", width))
                limits[iid] = (max(minimum, width), None)

        rows = [[entry["instance_id"] for entry, _ in row] for row in pack_rows(entries)]
        for capped, run in itertools.groupby(rows, key=lambda row: all(i in limits for i in row)):
            if not capped:
                continue
            ids = [iid for row in run for iid in row]
            bounds = [limits[iid] for iid in ids]
            natural = max((w for w, cap in bounds if cap is None), default=math.inf)
            ceiling = min((cap for _, cap in bounds if cap is not None), default=math.inf)
            cap = min(natural, ceiling)
            group = CompactGroup(len(groups), min(cap, max(w for w, _ in bounds)), cap)
            groups.update(dict.fromkeys(ids, group))

    nodes = {}
    for block in report.blocks:
        kind = block_kind(block)
        if nodes and (kind != "node" or block.get("page_break")):
            add(nodes)
            nodes = {}
        if kind == "node":
            nodes.setdefault(block["node"], block)
        elif kind == "group":
            add(dict.fromkeys(group_members(editor, block["group"]), block))
        elif kind == "turn":
            add(dict.fromkeys(turn_outputs(editor, block["turn"]), block))
    add(nodes)
    return groups


def report_blocks(editor: FlowDash) -> ResolvedReport:
    """Return the report *editor*'s dashboard reads as, authored or derived.

    A dashboard with a report gives its blocks, without those referring to
    nodes, groups or turns it no longer has. One without derives them from
    the dashboard: a group block for each group with a shown node, where its
    first tile is, and a node block for every other shown tile, heading and
    Markdown tiles included, in the order of the top bar, the sidebar and
    the grid. Controls are not blocks; they are the report's filters.
    """
    current = editor.dashboard
    title = current.title if current is not None else "Untitled"
    shown = _ordered_items(editor)
    controls = [item for item in editor._tile_items if _is_control(editor, item)]
    order = {item["instance_id"]: i for i, item in enumerate(shown)}
    filters = [
        item["instance_id"]
        for item in sorted(controls, key=lambda item: order.get(item["instance_id"], len(order)))
    ]
    report = editor.report
    if report is not None:
        return ResolvedReport(report.get("title") or title, report["blocks"], filters)
    membership = {iid: g.id for g in editor._groups.values() for iid in g.nodes}
    blocks: list[dict[str, t.Any]] = []
    placed_groups: set[str] = set()
    for item in shown:
        if _is_control(editor, item):
            continue
        group_id = membership.get(item["instance_id"])
        if group_id is None:
            blocks.append({"node": item["instance_id"]})
        elif group_id not in placed_groups:
            placed_groups.add(group_id)
            blocks.append({"group": group_id})
    return ResolvedReport(title, blocks, filters, derived=True)


# --------------------------------------------------------------------------
# Live values in text blocks
# --------------------------------------------------------------------------

# ``{{ <node>.<port> }}``, then keys, columns and ``[n]`` rows, and a format spec after a colon;
# see :mod:`panel_flowdash.text_fill`, also for ``{{#each <node>.<port>}}`` blocks.
_ROOT = r"[A-Za-z_][A-Za-z0-9_-]*\.[A-Za-z_][\w-]*"
PLACEHOLDER = placeholder_pattern(_ROOT)

# Exactly these types: a subclass may format itself however it likes.
_PLAIN_TYPES = (
    str,
    bool,
    int,
    float,
    decimal.Decimal,
    fractions.Fraction,
    dt.date,
    dt.datetime,
    dt.time,
    dt.timedelta,
)
_PANDAS_SCALARS = ("Timestamp", "Timedelta")
_MAX_PLAIN_DEPTH = 3


def _unwrap(value: t.Any) -> t.Any:
    """Return a NumPy scalar as the Python value it holds; anything else as it is."""
    if type(value).__module__ == "numpy" and getattr(value, "ndim", None) == 0:
        try:
            return value.item()
        except Exception:
            return value
    return value


def _plain(value: t.Any, depth: int = 0) -> bool:
    """Whether *value* is data a placeholder may write out: text, numbers, dates and lists or mappings of them.

    Any other object, one only its own ``str``, ``repr`` or ``format`` could
    describe, is never written out, since those can show whatever it holds.
    """
    value = _unwrap(value)
    kind = type(value)
    if value is None or kind in _PLAIN_TYPES:
        return True
    if kind.__module__.startswith("pandas") and kind.__name__ in _PANDAS_SCALARS:
        return True
    if depth >= _MAX_PLAIN_DEPTH:
        return False
    if kind in (list, tuple):
        return all(_plain(v, depth + 1) for v in value)
    if kind is dict:
        return all(_plain(k, depth + 1) and _plain(v, depth + 1) for k, v in value.items())
    return False


class _Outputs:
    """The outputs of one node, read by port name only when a placeholder names them."""

    __slots__ = ("editor", "ids", "name")

    def __init__(self, editor: FlowDash, name: str, ids: t.Mapping[str, str]):
        self.editor, self.name, self.ids = editor, name, ids


def _lookup(value: t.Any, key: str | None) -> t.Any:
    if key is None:
        return value
    if type(value) is _Outputs:
        return output_value(value.editor, value.name, key, value.ids, UNAVAILABLE)
    if type(value) is dict:
        return value.get(key)
    if type(value).__module__.startswith("pandas") and type(value).__name__ == "Series":
        try:
            return value.get(key)
        except Exception:
            return None
    return None


def placeholder_text(value: t.Any, spec: str = "") -> str:
    """Return *value* as a placeholder writes it in a report: plain data formatted, else its type's name.

    Text, numbers, dates and lists and mappings of them are formatted as the
    Markdown component formats them, by *spec* if it applies. Any other
    object gives only its type's name, so a value that holds a credential
    never shows it. Prose reads two values as a range ("1981 to 2022"), and a
    whole number from 1000 to 9999 as a year, without a thousands separator,
    unless *spec* says otherwise.
    """
    from panel_flowdash.text_components import format_value
    from panel_flowdash.util import is_failure

    value = _unwrap(value)
    if value is None or is_failure(value):
        return ""
    if not _plain(value):
        return type(value).__name__
    if type(value) in (list, tuple) and len(value) == 2:
        ends = [_unwrap(v) for v in value]
        if all(_scalar(v) for v in ends):
            return " to ".join(placeholder_text(v, spec) for v in ends)
    if not spec and type(value) is int and 1000 <= value <= 9999:
        return str(value)
    return format_value(value, spec)


def control_text(editor: FlowDash, instance_id: str, port: str) -> str:
    """Return the value a control node's *port* holds as a report writes it, by its option's label.

    A Selector whose options are labelled, ``{"CO₂ per person": "co2_per_capita"}``,
    gives the label the control shows rather than the value it outputs.
    """
    state = editor.graph.get_state(instance_id)
    value = getattr(state, port, None) if state is not None else None
    instance = editor._component_instances.get(instance_id)
    params = getattr(instance, "param", None)
    parameter = params[port] if params is not None and port in params else None
    names = getattr(parameter, "names", None)
    if isinstance(names, dict) and names:
        label = _option_label(names, value)
        if label is not None:
            return label
        if type(value) in (list, tuple) and value:
            found = [_option_label(names, v) for v in value]
            if all(f is not None for f in found):
                return ", ".join(found)
    return placeholder_text(value)


def _option_label(names: dict, value: t.Any) -> str | None:
    """Return the label of the option *value* is, of a Selector's ``{label: value}`` options, or None.

    Options are compared by type and equality, so ``1`` is not ``True`` and a
    list option matches a copy of it.
    """
    value = _unwrap(value)
    for label, option in names.items():
        option = _unwrap(option)
        if option is value:
            return label if isinstance(label, str) else None
        if type(option) is not type(value):
            continue
        try:
            equal = bool(option == value)
        except Exception:
            continue
        if equal:
            return label if isinstance(label, str) else None
    return None


def _scalar(value: t.Any) -> bool:
    return value is not None and type(value) not in (list, tuple, dict)


def output_value(
    editor: FlowDash,
    name: str,
    port: str,
    ids: t.Mapping[str, str] | None = None,
    failed: t.Any = None,
) -> t.Any:
    """Return the current value of output *port* of the node called *name*, None if it has none to show.

    None too when there is no such node or output and when the node is one
    the editor's user may not use; *failed* when the output failed. *ids* maps node
    names to instance ids, to look up many outputs without naming the nodes each time.
    """
    from panel_flowdash.agent.preview import output_failures

    instance_id = (_node_ids(editor) if ids is None else ids).get(name)
    if instance_id is None or editor._node_restricted(instance_id):
        return None
    item = next(i for i in editor._tile_items if i["instance_id"] == instance_id)
    spec = editor._component_specs.get(item["component_id"])
    if spec is None:
        return None
    resolved = spec.resolve_name(port)
    if not any(p.name == resolved for p in spec.outputs):
        return None
    if resolved in output_failures(editor, instance_id):
        return failed
    state = editor.graph.get_state(instance_id)
    value = getattr(state, resolved, None) if state is not None else None
    node = editor._component_instances.get(instance_id)
    try:
        value = spec.read_output(port, value, node)
    except ValueError:
        return failed
    return _as_number(spec, resolved, value, node) if spec.output_form(port) is None else value


def _as_number(spec: t.Any, port: str, value: t.Any, node: t.Any) -> t.Any:
    """Return an output that is no table but converts to a number, e.g. a query's lazy result of one row of one number, as that number.

    A table output stays a table, so ``{{ node.rows.total }}`` keeps reading
    its column. Any other value, and one that does not fit, is returned as
    it is.
    """
    output = next((p for p in spec.outputs if p.name == port), None)
    if output is None or value is None or _plain(value) or not table_conversion(output.type):
        return value
    chain = conversion(output.type, "Number")
    if not chain:
        return value
    try:
        return convert_value(value, chain, node)
    except Exception:
        return value


def _node_ids(editor: FlowDash) -> dict[str, str]:
    from panel_flowdash.agent.yaml_format import node_names

    return {name: iid for iid, name in node_names(editor._tile_items).items()}


def _prepare(editor: FlowDash | None, text: str, problems: list[str] | None = None) -> Filled:
    ids = {} if editor is None else _node_ids(editor)
    nodes = {name: _Outputs(editor, name, ids) for name in ids}
    return prepare(
        text, _ROOT, nodes, lambda v, spec: placeholder_text(v, spec.strip()), _lookup, problems
    )


def render_report_text(editor: FlowDash | None, text: str, value_class: str | None = None) -> str:
    """Render a text block as HTML, filling its ``{{ node.port }}`` placeholders from current outputs.

    Without *editor* every placeholder is left empty, e.g. while its report loads.

    Placeholders are filled as the Markdown component fills its own: after
    the Markdown is parsed, so a value is literal text, and never in a link or
    image URL. A placeholder naming no node or output or a restricted node is
    left empty, one reading a failed output shows ``[unavailable]`` and one
    naming a column or row its table lacks a marker saying so, each marker a
    quiet ``<span>`` of class ``fd-text-missing``. With *value_class* each value in the text is
    a ``<span>`` of that class, which the Report view shows as a chip.
    """
    from panel_flowdash.text_components import markdown_with_placeholders

    filled = _prepare(editor, text)
    return markdown_with_placeholders(filled.template, filled.pattern, filled.fill, value_class)


def fill_report_text(editor: FlowDash, text: str) -> str:
    """Return a text block's Markdown with its placeholders filled, each value escaped as literal text."""
    from panel_flowdash.text_components import fill_placeholders
    from panel_flowdash.ui.text import escape_markdown

    filled = _prepare(editor, text)
    return fill_placeholders(
        filled.template, filled.pattern, filled.fill, escape_markdown, markdown=True
    )


def text_problems(editor: FlowDash | None, text: str) -> list[str]:
    """Return the problems filling *text* from current outputs meets, e.g. a column a table lacks.

    Without *editor* only those of the text itself, such as an unclosed block.
    """
    from panel_flowdash.text_components import fill_placeholders

    problems: list[str] = []
    filled = _prepare(editor, text, problems)
    fill_placeholders(filled.template, filled.pattern, filled.fill)
    return problems


@dataclass(frozen=True)
class PlaceholderHint:
    """What a node tells the agent about writing placeholders for it in report text.

    A component declares one with ``__flowdash_placeholder_hint__(self)``,
    returning a hint or None; a host can give one for any component with
    ``FlowDashApp(agent_placeholder_hint=...)``. A node without data of its
    own, such as a chart, is pointed at the nearest node upstream with data
    outputs, whatever the hint; *upstream* says which input to follow first
    when it has several.

    Parameters
    ----------
    upstream
        The input of the node its data arrives on, followed first when
        looking upstream for the node placeholders should read instead.
    note
        One line for the agent, e.g. which columns are worth citing.
    """

    upstream: str | None = None
    note: str | None = None


PLACEHOLDER_HINT_HOOK = "__flowdash_placeholder_hint__"


def call_placeholder_hint(instance: t.Any) -> PlaceholderHint | None:
    """Return what ``instance.__flowdash_placeholder_hint__`` declares, or None if it has no hook or it fails."""
    hook = getattr(instance, PLACEHOLDER_HINT_HOOK, None)
    if not callable(hook):
        return None
    try:
        value = hook()
    except Exception:
        logger.exception("The placeholder hint of %s failed", type(instance).__name__)
        return None
    if value is None or isinstance(value, PlaceholderHint):
        return value
    logger.warning("The placeholder hint of %s returned %r", type(instance).__name__, value)
    return None


def value_problems(editor: FlowDash, text: str) -> list[tuple[str, str]]:
    """Return ``(node, problem)`` for each placeholder of *text* reading a value that is not data.

    Such a placeholder, e.g. one reading a view or a whole table, shows only
    the value's type's name.
    """
    ids = _node_ids(editor)
    nodes = {name: _Outputs(editor, name, ids) for name in ids}
    problems: list[tuple[str, str]] = []
    for match in PLACEHOLDER.finditer(text or ""):
        root = match.group("root")
        if root is None:
            continue
        parts = segments(root, match.group("path"))
        value = resolve(nodes, parts, _lookup)
        if value is None or isinstance(value, (Missing, Unavailable)) or _plain(value):
            continue
        ref = match.group(0)
        if _frame(value):
            problem = (
                f"'{ref}' reads a whole table, which shows only as its type's name; read a "
                f"cell, e.g. '{{{{ {root}.column }}}}', or repeat rows with "
                f"'{{{{#each {root} limit=5}}}}- {{{{ .column }}}}{{{{/each}}}}'."
            )
        else:
            problem = (
                f"'{ref}' reads a {type(value).__name__}, not data, so it shows only as its "
                "type's name."
            )
        if (parts[0], problem) not in problems:
            problems.append((str(parts[0]), problem))
    return problems


_CODE = re.compile(r"```.*?```|`[^`\n]+`", re.DOTALL)
_BRACES = re.compile(r"\{\{[^{}]*\}\}")


def bare_braces(text: str) -> list[str]:
    """Return a problem for each ``{{ ... }}`` outside code that is no placeholder, e.g. ``{{ value }}``.

    Such text names no node and output, so readers see the braces as typed.
    """
    problems = []
    for match in _BRACES.finditer(_CODE.sub("", text or "")):
        if PLACEHOLDER.fullmatch(match.group(0)):
            continue
        problem = (
            f"'{match.group(0)}' names no node and output, so it shows as typed; write "
            "'{{ node.port }}', e.g. '{{ total.value }}' or '{{ sales.data.region }}'."
        )
        if problem not in problems:
            problems.append(problem)
    return problems


_EACH_REF = re.compile(rf"\{{\{{\s*#each\s+({_ROOT})")


def placeholder_refs(text: str) -> Iterable[tuple[str, str]]:
    """Yield the ``(node, port)`` each placeholder and block of a text block reads."""
    text = text or ""
    for match in _EACH_REF.finditer(text):
        name, port = match.group(1).split(".")
        yield name, port
    for match in PLACEHOLDER.finditer(text):
        if match.group("root") is not None:
            name, port = match.group("root").split(".")
            yield name, port


# Columns of one table Insert value offers at most, and characters of a value's preview.
_MAX_VALUE_COLUMNS = 8
_PREVIEW_LENGTH = 40


def _own_title(item: Mapping) -> str | None:
    """Return the label or title a node was given, None if it goes by its component's title."""
    config = item.get("config") or {}
    for key in ("label", "title"):
        value = config.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _shorten(text: str, limit: int = _PREVIEW_LENGTH) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def _kpi_formats(editor: FlowDash) -> dict[tuple[str, str], str]:
    """Return the number format of the KPI each output feeds, keyed by ``(instance id, port)``."""
    from panel_flowdash.widgets import KPI

    formats: dict[tuple[str, str], str] = {}
    for edge in editor._dataflow_graph.edges:
        if edge.get("target_port") != "value":
            continue
        kpi = editor._component_instances.get(edge["target"])
        spec = getattr(kpi, "format", None) if isinstance(kpi, KPI) else None
        if isinstance(spec, str) and spec.strip():
            formats.setdefault((edge["source"], edge["source_port"]), spec.strip())
    return formats


def _report_order(editor: FlowDash) -> list[str]:
    """Return the nodes the report shows or quotes, each followed by the nodes feeding it, then its filters."""
    ids = _node_ids(editor)
    sources: dict[str, list[str]] = {}
    for edge in editor._dataflow_graph.edges:
        sources.setdefault(edge["target"], []).append(edge["source"])
    resolved = report_blocks(editor)
    order: dict[str, None] = {}
    for block in resolved.blocks:
        kind = block_kind(block)
        if kind == "node":
            shown = [block["node"]]
        elif kind == "group":
            shown = group_members(editor, block["group"])
        elif kind == "turn":
            shown = turn_outputs(editor, block["turn"])
        elif kind == "text":
            shown = [ids[name] for name, _port in placeholder_refs(block["text"]) if name in ids]
        else:
            shown = []
        for iid in shown:
            order[iid] = None
            order.update(dict.fromkeys(sources.get(iid, ())))
    order.update(dict.fromkeys(resolved.filters))
    return list(order)


def _quotable(column: t.Any) -> bool:
    """Return whether a placeholder can name a column: only a plain text name of word characters and dashes.

    A ``str`` subclass is not plain text, since its own formatting would
    write the examples that name it.
    """
    return type(_unwrap(column)) is str and _KEY.fullmatch(column) is not None


@dataclass(frozen=True)
class TableSample:
    """The first rows of a table and the column labels placeholders can name in it."""

    #: The columns a placeholder can name, in the table's order.
    quotable: list[str]
    #: The other column labels, as the table has them.
    others: list[t.Any]
    #: How many rows the table has, None when that is unknown.
    rows: int | None
    #: The first rows, each holding the first quotable columns by label.
    head: list[dict[str, t.Any]]
    #: Whether the table was seen to hold more rows than :attr:`head`, even when :attr:`rows` is unknown.
    more: bool = False


def sample_table(value: t.Any, *, rows: int, columns: int) -> TableSample | None:
    """Return the first *rows* rows of a table and what placeholders can name in it, None if it is no table.

    Column labels stay as the table has them: only a text name of word
    characters and dashes is quotable, so a column labelled ``1`` is listed
    among the others and never looked up by its text. The rows hold the
    first *columns* quotable columns. A lazy table is asked for those
    columns and one row more than *rows*, so its row count is known only
    when it reports its shape or has no more rows than that, and whether it
    has more is known only when that extra row came back. A lazy table with
    no quotable column is not read at all.
    """
    from panel_flowdash.queryable import queryable_frame

    if _frame(value) or _nw_frame(value):
        labels = list(value.columns)
        quotable = [c for c in labels if _quotable(c)]
        shown = quotable[:columns]
        head = []
        for i in range(min(rows, len(value))):
            if _frame(value):
                row = dict(zip(value.columns, value.iloc[i], strict=False))
                head.append({c: row[c] for c in shown})
            else:
                head.append({c: value[c][i] for c in shown})
        others = [c for c in labels if not _quotable(c)]
        return TableSample(quotable, others, len(value), head, len(value) > rows)
    q = _queryable(value)
    if q is None:
        return None
    schema = q.schema()
    labels = list(schema)
    quotable = [c for c in labels if _quotable(c)]
    others = [c for c in labels if not _quotable(c)]
    shown = quotable[:columns]
    shape = getattr(value, "shape", None)
    known = (
        shape[0]
        if isinstance(shape, tuple) and len(shape) == 2 and isinstance(shape[0], int)
        else None
    )
    if not shown:
        more = known is not None and known > rows
        return TableSample(quotable, others, known, [], more)
    df = queryable_frame(q, columns=shown, limit=rows + 1, schema=schema)
    count = known if known is not None else (len(df) if len(df) <= rows else None)
    present = [c for c in shown if c in df.columns]
    head = [{c: df[c][i] for c in present} for i in range(min(rows, len(df)))]
    return TableSample(quotable, others, count, head, len(df) > rows or (count or 0) > rows)


def _table_cells(
    value: t.Any, lazy: bool = True
) -> tuple[list[str], int | None, dict[str, t.Any]] | None:
    """Return a table's quotable columns, its row count (None if unknown) and its first row, None if it is no table.

    A lazy table is asked for two rows only, so its count is known only when
    it has fewer; with ``lazy`` false it is not queried and offers nothing.
    """
    if not lazy and not (_frame(value) or _nw_frame(value)) and _queryable(value) is not None:
        return [], None, {}
    sample = sample_table(value, rows=1, columns=_MAX_VALUE_COLUMNS)
    if sample is None:
        return None
    first = {c: _cell(cell) for c, cell in sample.head[0].items()} if sample.head else {}
    return sample.quotable, sample.rows, first


def _choices_of(
    editor: FlowDash,
    item: dict,
    name: str,
    ids: t.Mapping[str, str],
    formats: Mapping,
    lazy: bool = True,
) -> list[dict[str, t.Any]]:
    """Return what Insert value offers for one node, before it is labelled."""
    spec = editor._component_specs.get(item["component_id"])
    if spec is None:
        return []
    found: list[dict[str, t.Any]] = []
    for port in spec.outputs:
        try:
            value = output_value(editor, name, port.name, ids, UNAVAILABLE)
            if value is None or isinstance(value, Unavailable):
                continue
            table = _table_cells(value, lazy)
        except Exception:
            logger.debug("Insert value could not read %s.%s", name, port.name, exc_info=True)
            continue
        if table is not None:
            _columns, rows, first = table
            if not first:
                continue
            where = "first row" if rows is None else f"first of {_plural(rows, 'row')}"
            for column, cell in list(first.items())[:_MAX_VALUE_COLUMNS]:
                if cell is None or not _plain(cell):
                    continue
                text = placeholder_text(cell)
                found.append(
                    {
                        "port": port.name,
                        "column": column,
                        "ref": f"{name}.{port.name}.{column}",
                        "preview": text if rows == 1 else f"{text} · {where}",
                        "more": rows != 1,
                    }
                )
            continue
        value = _unwrap(value)
        if not _plain(value):
            continue
        if type(value) is dict:
            # A record, e.g. a selection by field: each of its single values reads well alone.
            for key, field_value in list(value.items())[:_MAX_VALUE_COLUMNS]:
                field_value = _unwrap(field_value)
                if not isinstance(key, str) or not _KEY.fullmatch(key) or field_value is None:
                    continue
                if type(field_value) is dict:
                    continue
                found.append(
                    {
                        "port": port.name,
                        "column": key,
                        "ref": f"{name}.{port.name}.{key}",
                        "preview": placeholder_text(field_value) or "empty",
                        "more": False,
                    }
                )
            continue
        fmt = formats.get((item["instance_id"], port.name), "")
        text = placeholder_text(value, fmt)
        found.append(
            {
                "port": port.name,
                "column": None,
                "ref": f"{name}.{port.name}" + (f":{fmt}" if fmt else ""),
                "preview": text or "empty",
                "more": False,
            }
        )
    return found


def value_choices(editor: FlowDash) -> list[dict[str, t.Any]]:
    """Return the values a report's text can quote, as its Insert value menu lists them.

    Each is a dict with the ``label`` the menu shows (the node's name, and
    the port and column when the node has several), its ``secondary`` text
    (the node's own title and a preview of the value as the report writes
    it), the ``ref`` a placeholder reads and whether it goes under ``more``.
    Single values come first: numbers, text, dates, a control's selection,
    the entries of a mapping and the cells of a one-row table. The first
    row's cells of a longer table are under ``more``, and a value no
    placeholder can write out, such as a source, a chart or a whole table,
    is left out.
    Nodes the report shows or quotes, and the nodes feeding them, come first,
    in the report's order; the number a KPI shows is quoted in its format.
    Lazy tables are queried only for those nodes, so opening the menu costs
    no query per node of a large dashboard.
    """
    from panel_flowdash.agent.yaml_format import node_names

    names = node_names(editor._tile_items)
    ids = {name: iid for iid, name in names.items()}
    items = {item["instance_id"]: item for item in editor._tile_items}
    formats = _kpi_formats(editor)
    shown = _report_order(editor)
    order = list(dict.fromkeys([*shown, *items]))
    queried = set(shown)
    main: list[dict[str, t.Any]] = []
    more: list[dict[str, t.Any]] = []
    seen: set[str] = set()
    for iid in order:
        item = items.get(iid)
        if item is None or "placeholder" in item or editor._node_restricted(iid):
            continue
        found = _choices_of(editor, item, names[iid], ids, formats, iid in queried)
        ports = {entry["port"] for entry in found}
        title = _own_title(item)
        for entry in found:
            if entry["ref"] in seen:
                continue
            seen.add(entry["ref"])
            label = names[iid]
            if len(ports) > 1:
                label += f".{entry['port']}"
            if entry["column"] is not None:
                label += f" · {entry['column']}"
            preview = _shorten(entry["preview"])
            choice = {
                "label": label,
                "secondary": f"{title} · {preview}" if title else preview,
                "ref": entry["ref"],
                "more": entry["more"],
            }
            (more if entry["more"] else main).append(choice)
    return main + more


__all__ = [
    "BLOCK_KEYS",
    "BLOCK_KINDS",
    "COMMON_BLOCK_KEYS",
    "REPORT_KEYS",
    "PlaceholderHint",
    "ReportError",
    "ResolvedReport",
    "bare_braces",
    "call_placeholder_hint",
    "check_block",
    "check_report",
    "dashboard_nodes",
    "decode_report",
    "fill_report_text",
    "group_members",
    "insert_block",
    "map_report",
    "move_block",
    "placeholder_text",
    "remove_block",
    "render_report_text",
    "report_blocks",
    "report_turns",
    "set_title",
    "text_problems",
    "turn_outputs",
    "update_block",
    "value_choices",
    "value_problems",
    "without_nodes",
]
