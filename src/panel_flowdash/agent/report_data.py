"""What the report's placeholders can read: the data catalogue the agent's get_report adds.

Whether an output is data is judged by its current value, as placeholders
judge it: text, numbers, dates and lists or mappings of them, or a table. An
output holding any other object, such as a data source or a pipeline, is
never offered, so the catalogue needs nothing declared per port. A node with
no data of its own that reads another node, such as a chart, is mapped to
the nearest node upstream that has data, following the input its
:class:`~panel_flowdash.report.PlaceholderHint` names first.
"""

from __future__ import annotations

import typing as t
from collections import deque

from panel_flowdash.port_types import convert_value, table_conversion
from panel_flowdash.queryable import try_as_queryable
from panel_flowdash.report import (
    TableSample,
    _plain,
    _plural,
    _unwrap,
    output_value,
    placeholder_text,
    sample_table,
)
from panel_flowdash.text_fill import _frame

if t.TYPE_CHECKING:
    from .ops import DashboardOps

#: The most characters the catalogue takes; nodes past it are counted, not described.
MAX_CATALOGUE = 6000
# Sample rows and columns shown per table, and the longest cell text.
_SAMPLE_ROWS = 3
_SAMPLE_COLUMNS = 6
_CELL = 40
_TYPE_NAME = type.__dict__["__name__"]
# How far upstream a view is followed to its data.
_MAX_DEPTH = 12


class _Data:
    """The nodes the user may read and their data outputs, each sampled at most once.

    It lives for one call: outputs change with every edit.
    """

    def __init__(self, ops: DashboardOps, names: t.Mapping[str, str] | None = None):
        editor = ops.editor
        self.ops = ops
        if names is None:
            names = {
                iid: name for iid, name in ops._names().items() if not editor._node_restricted(iid)
            }
        self.names = dict(names)
        self.ids = {name: iid for iid, name in self.names.items()}
        self.tile_items = {item["instance_id"]: item for item in editor._tile_items}
        self._outputs: dict[str, list[tuple[str, t.Any]]] = {}
        self._incoming: dict[str, list[dict]] | None = None

    def outputs(self, name: str) -> list[tuple[str, t.Any]]:
        """Return ``(port, value)`` for each data output of node *name*, a table as a :class:`TableSample`."""
        if name not in self._outputs:
            self._outputs[name] = self._sample(name)
        return self._outputs[name]

    def _sample(self, name: str) -> list[tuple[str, t.Any]]:
        editor = self.ops.editor
        instance_id = self.ids.get(name)
        item = self.tile_items.get(instance_id) if instance_id is not None else None
        spec = editor._component_specs.get(item["component_id"]) if item is not None else None
        if spec is None:
            return []
        found = []
        for port in spec.outputs:
            value = output_value(editor, name, port.name, self.ids)
            if value is None:
                continue
            if not (_frame(value) or _plain(value) or try_as_queryable(value) is not None) and (
                chain := table_conversion(port.type)
            ):
                try:
                    value = convert_value(
                        value, chain, editor._component_instances.get(instance_id)
                    )
                except Exception:
                    continue
            if _frame(value) or (not _plain(value) and try_as_queryable(value) is not None):
                try:
                    value = sample_table(value, rows=_SAMPLE_ROWS, columns=_SAMPLE_COLUMNS)
                except Exception:
                    continue
                if value is not None:
                    found.append((port.name, value))
            elif _plain(value):
                found.append((port.name, value))
        return found

    def upstream(self, name: str, first: str | None = None) -> str | None:
        """Return the nearest node upstream of *name* with data outputs, see :func:`data_upstream`."""
        names, ids = self.names, self.ids
        if name not in ids:
            return None
        if self._incoming is None:
            self._incoming = {}
            for edge in self.ops.editor._dataflow_graph.edges:
                self._incoming.setdefault(edge["target"], []).append(edge)
        incoming = self._incoming

        def walk(port: str | None) -> str | None:
            seen = {ids[name]}
            queue: deque[tuple[str, int]] = deque([(ids[name], 0)])
            while queue:
                target, depth = queue.popleft()
                if depth >= _MAX_DEPTH:
                    continue
                for edge in incoming.get(target, ()):
                    source = edge["source"]
                    if source not in names or source in seen:
                        continue
                    if depth == 0 and port is not None and edge["target_port"] != port:
                        continue
                    seen.add(source)
                    if self.outputs(names[source]):
                        return names[source]
                    queue.append((source, depth + 1))
            return None

        return (walk(first) if first is not None else None) or walk(None)

    def example(self, name: str) -> str | None:
        outputs = self.outputs(name)
        for port, value in outputs:
            if isinstance(value, TableSample) and value.quotable:
                return f"{{{{ {name}.{port}.{value.quotable[0]} }}}}"
        for port, value in outputs:
            if not isinstance(value, TableSample):
                return f"{{{{ {name}.{port} }}}}"
        return None


def data_outputs(
    ops: DashboardOps, name: str, names: t.Mapping[str, str] | None = None
) -> list[tuple[str, t.Any]]:
    """Return ``(port, value)`` for each output of node *name* holding data a placeholder can show.

    A table is given as a :class:`~panel_flowdash.report.TableSample` of its
    first rows; a lazy one is read once, for those rows and columns only.
    *names* maps the instance ids of the nodes the user may read to their
    names, to look at many nodes without working it out each time.
    """
    return _Data(ops, names).outputs(name)


def data_upstream(ops: DashboardOps, name: str, first: str | None = None) -> str | None:
    """Return the nearest node upstream of *name* with data outputs, None without one.

    With *first*, e.g. a hint's ``upstream``, the nodes feeding that input
    are searched before the node's other inputs. Restricted nodes are
    neither returned nor walked through.
    """
    return _Data(ops).upstream(name, first)


def example(ops: DashboardOps, name: str) -> str | None:
    """Return a placeholder reading node *name*'s data, e.g. ``{{ sales.data.region }}``."""
    return _Data(ops).example(name)


def _cell(value: t.Any) -> str:
    text = " ".join(placeholder_text(value).split())
    return text if len(text) <= _CELL else text[: _CELL - 1] + "…"


def _label(label: t.Any) -> str:
    """Return a column label a placeholder cannot name as plain text: its value if it is plain data, else only its type.

    Only exact built-in types are written out, as placeholders write them,
    and the type's name is read past any metaclass, so no code of the
    label's own runs.
    """
    label = _unwrap(label)
    if type(label) is str:
        text = repr(label)
    elif _plain(label):
        text = str(label)
    else:
        text = f"<{_TYPE_NAME.__get__(type(label))} label>"
    return text if len(text) <= _CELL else text[: _CELL - 1] + "…"


def _data_entry(data: _Data, name: str, title: str) -> str:
    lines = [f"- {name} ({title})"]
    for port, value in data.outputs(name):
        if not isinstance(value, TableSample):
            lines.append(f"  {{{{ {name}.{port} }}}} is now {_cell(value)}")
            continue
        shown = value.quotable[:_SAMPLE_COLUMNS]
        if value.rows is not None:
            size = f"a table of {_plural(value.rows, 'row')}"
        elif value.more:
            size = f"a table of more than {_plural(_SAMPLE_ROWS, 'row')}"
        else:
            size = "a table"
        many = value.rows is None or value.rows > 1
        lines.append(
            f"  {name}.{port}: {size}; "
            + (
                "e.g. "
                + ", ".join(f"{{{{ {name}.{port}.{c} }}}}" for c in shown[:3])
                + (f", {{{{#each {name}.{port} limit=5}}}}...{{{{/each}}}}" if many else "")
                if shown
                else "no column a placeholder can name"
            )
        )
        if value.others:
            lines.append(
                "  columns placeholders cannot name (rename them in the query): "
                + ", ".join(_label(c) for c in value.others[:_SAMPLE_COLUMNS])
            )
        if shown and value.head:
            lines.append("    " + " | ".join(shown))
            for row in value.head:
                lines.append("    " + " | ".join(_cell(row.get(c)) for c in shown))
    return "\n".join(lines)


def report_catalogue(ops: DashboardOps) -> str | None:
    """Return what the report's placeholders can read on the open dashboard, None if nothing.

    Lists each node that shows another node's data with the node holding it,
    then each node with data outputs: its current values, or a table's rows,
    columns and first rows, with placeholders that read them. Restricted nodes
    are left out, and the text stops near :data:`MAX_CATALOGUE` characters.
    """
    from panel_flowdash.ui.tile_layout import tile_title

    editor = ops.editor
    data = _Data(ops)
    names = data.names
    with_data = [name for name in names.values() if data.outputs(name)]
    fed = {e["target"] for e in editor._dataflow_graph.edges}
    views = []
    for iid, name in names.items():
        if name in with_data or iid not in fed:
            continue
        hint = ops._placeholder_hint(name, iid)
        upstream = data.upstream(name, hint.upstream if hint is not None else None)
        if upstream is None:
            continue
        line = (
            f"- {name} ({tile_title(editor, data.tile_items[iid])}) reads its data from {upstream}"
        )
        if hint is not None and hint.note:
            line += f"; {hint.note}"
        views.append(line)
    entries = [
        _data_entry(data, name, tile_title(editor, data.tile_items[iid]))
        for iid, name in names.items()
        if name in with_data
    ]
    sections = []
    budget = MAX_CATALOGUE
    for heading, lines in (
        ("Nodes without data of their own; write placeholders for the node they read", views),
        ("Data placeholders can read", entries),
    ):
        kept = []
        for i, line in enumerate(lines):
            if kept and len(line) > budget:
                kept.append(f"- ... and {len(lines) - i} more")
                break
            kept.append(line)
            budget -= len(line)
        if kept:
            sections.append(f"{heading}:\n" + "\n".join(kept))
    return "\n\n".join(sections) or None


__all__ = ["MAX_CATALOGUE", "data_outputs", "data_upstream", "example", "report_catalogue"]
