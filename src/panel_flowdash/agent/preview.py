"""Summaries of a running dashboard: the health of each node and samples of its outputs."""

from __future__ import annotations

import json
import math
import typing as t

import param

from panel_flowdash.dataflow_engine import exception_text, failure_text
from panel_flowdash.port_types import convert_value, table_conversion
from panel_flowdash.util import is_failure, missing_inputs
from panel_flowdash.value_text import held_table_names, safe_repr, safe_str

if t.TYPE_CHECKING:
    from panel_flowdash.editor import FlowDash

_MAX_TEXT = 200
_MAX_ITEMS = 10
_MAX_COLUMNS = 50
_MAX_ROWS = 20
# Characters of JSON a whole report may take; samples are dropped past it.
_MAX_REPORT = 20_000
_OMITTED = "omitted, the report is too long; preview fewer nodes"


def _scalar(value: t.Any) -> t.Any:
    item = getattr(value, "item", None)
    if callable(item) and getattr(value, "ndim", None) == 0:
        value = item()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, str) and len(value) > _MAX_TEXT:
            return value[:_MAX_TEXT] + "…"
        return value
    text = safe_repr(value)
    return text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT] + "…"


def sample_value(value: t.Any, rows: int = 5) -> dict[str, t.Any]:
    """Describe *value* in a few lines of JSON: its type, size and the first few entries.

    A DataFrame gives its shape, column dtypes and first *rows* rows as
    records; a sequence its length and first items; anything else its value,
    or, for an object that is not plain data, its type and name.
    """
    if value is None:
        return {"type": None, "value": None}
    if is_failure(value):
        return {"type": "failure", "error": failure_text(value)}
    try:
        import pandas as pd
    except ImportError:
        pd = None
    rows = max(0, min(rows, _MAX_ROWS))
    if pd is not None and isinstance(value, pd.DataFrame):
        shown = value.iloc[:rows, :_MAX_COLUMNS]
        sample = {
            "type": "DataFrame",
            "rows": int(value.shape[0]),
            "columns": {safe_str(c): str(dtype) for c, dtype in shown.dtypes.items()},
            "head": [
                {safe_str(k): _scalar(v) for k, v in record.items()}
                for record in shown.to_dict(orient="records")
            ],
        }
        if value.shape[1] > _MAX_COLUMNS:
            sample["columns_not_shown"] = int(value.shape[1] - _MAX_COLUMNS)
        return sample
    from panel_flowdash.queryable import queryable_frame, try_as_queryable

    if (queryable := try_as_queryable(value)) is not None:
        try:
            schema = queryable.schema()
            shown_cols = list(schema)[:_MAX_COLUMNS]
            head_df = queryable_frame(
                queryable,
                columns=shown_cols if len(shown_cols) < len(schema) else None,
                limit=rows,
                schema=schema,
            )
            head_rows = [
                {safe_str(k): _scalar(v) for k, v in record.items()}
                for record in head_df.iter_rows(named=True)
            ]
        except Exception as exc:
            return {"type": "failure", "error": failure_text(param.ReactiveError(exc))}
        sample = {
            "type": type(value).__name__,
            "columns": {safe_str(c): schema[c].dtype for c in shown_cols},
            "head": head_rows,
        }
        if len(schema) > _MAX_COLUMNS:
            sample["columns_not_shown"] = len(schema) - _MAX_COLUMNS
        return sample
    if pd is not None and isinstance(value, pd.Series):
        return {
            "type": "Series",
            "length": len(value),
            "dtype": str(value.dtype),
            "head": [_scalar(v) for v in value.head(rows).tolist()],
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
        return {
            "type": type(value).__name__,
            "length": len(items),
            "head": [_scalar(v) for v in items[:_MAX_ITEMS]],
        }
    if isinstance(value, dict):
        keys = list(value)
        return {
            "type": "dict",
            "length": len(keys),
            "head": {safe_str(k): _scalar(value[k]) for k in keys[:_MAX_ITEMS]},
        }
    sample = {"type": type(value).__name__, "value": _scalar(value)}
    if tables := held_table_names(value):
        sample["tables"] = tables[:_MAX_ITEMS]
    return sample


def _as_table(value: t.Any, port_type: str | None, node: t.Any) -> t.Any:
    """Return an output that converts to a table, e.g. a query's lazy result, as that table.

    A conversion that fails is sampled as the failure it is.
    """
    chain = table_conversion(port_type)
    if not chain or value is None or is_failure(value):
        return value
    try:
        return convert_value(value, chain, node)
    except Exception as exc:
        return param.ReactiveError(exc)


def output_failures(editor: FlowDash, instance_id: str) -> dict[str, str]:
    """Return why each output of a placed node failed, by port, for those whose latest run failed.

    That covers an output holding a failure and one whose run raised while
    the port kept its last value: without ``propagate_failures``, and on the
    first run, which happens before the node's inputs are wired.
    """
    item = next(i for i in editor._tile_items if i["instance_id"] == instance_id)
    spec = editor._component_specs.get(item["component_id"])
    state = editor.graph.get_state(instance_id)
    if spec is None or state is None:
        return {}
    raised = editor._output_failures.get(instance_id, {})
    found = {}
    for port in spec.outputs:
        value = getattr(state, port.name, None)
        if is_failure(value):
            found[port.name] = failure_text(value)
        elif port.name in raised:
            found[port.name] = exception_text(raised[port.name])
    return found


def node_health(editor: FlowDash, instance_id: str) -> tuple[str, str | None]:
    """Return ``("ok", None)``, or ``("failed" | "waiting" | "pending", message)`` for a placed node.

    A node is failed when an input failed upstream, waiting while a
    blocking input is still missing and pending while one of its async
    outputs, or one of a node upstream of it, is computing, so its values
    are stale, as :func:`preview_editor` reports it.
    """
    graph = editor.graph
    item = next(i for i in editor._tile_items if i["instance_id"] == instance_id)
    spec = editor._component_specs.get(item["component_id"])
    state = graph.get_state(instance_id)
    failures = graph.get_failures(instance_id)
    held = failures.failed if failures is not None else {}
    if held:
        return "failed", "; ".join(
            f"input '{port}' failed upstream: {failure.text}" for port, failure in held.items()
        )
    waiting = missing_inputs(state, spec.inputs) if state is not None and spec else []
    if waiting:
        return "waiting", f"Waiting for {', '.join(waiting)}."
    pending = editor._pending.message(instance_id)
    if pending is not None:
        return "pending", pending
    return "ok", None


def _compact_schema(
    schema: dict[str, list[dict[str, str]]],
) -> dict[str, list[dict[str, str]]]:
    return {
        port: [
            {"name": _scalar(col["name"]), "type": _scalar(col["type"])}
            for col in cols[:_MAX_COLUMNS]
        ]
        for port, cols in schema.items()
    }


def preview_editor(
    editor: FlowDash,
    names: t.Mapping[str, str],
    *,
    samples: bool = True,
    rows: int = 5,
    invalid: t.Mapping[str, t.Sequence[str]] | None = None,
    keep: t.Collection[str] | None = None,
) -> dict[str, t.Any]:
    """Report the health and output samples of every node placed in *editor*.

    Parameters
    ----------
    editor
        The editor whose dataflow has run.
    names
        Node names by instance id, as in the dashboard's YAML.
    samples
        Whether to include the current value of each output. Leave it off
        for someone the dashboard hides its outputs from.
    rows
        How many rows or items each sample shows, at most 20. A table
        shows at most 50 columns. Samples are read newest node first, the
        nodes in *keep* before the others. The first sample that would grow
        the report past about 20,000 characters is read, then left out, and
        the rest are left out without being read; the newest node in *keep*
        always keeps its sample. Cached output schemas are added after the
        samples, where room is left. Every node keeps its status.
    invalid
        Problems the config checks of the components found, by instance id.
        Such a node keeps running and is reported ``invalid``.
    keep
        Names of the nodes whose samples matter most, e.g. the ones a
        previewed YAML adds or changes. By default the newest node.

    Returns
    -------
    dict
        ``status`` (the worst node status) and ``nodes``, keyed by node name,
        each with a ``status`` of ``ok``, ``pending``, ``waiting``, ``invalid``,
        ``failed``, ``restricted``, ``missing`` or ``error``, a ``message``
        explaining any other status than ``ok`` and, with *samples*,
        ``outputs`` by port. A node is ``failed`` when an input failed
        upstream or one of its own outputs failed, and ``invalid`` when its
        component's config check refuses its config. A node is
        ``pending`` while its async outputs, or those upstream of it, are
        computing: its samples are the values from before.
    """
    graph = editor.graph
    nodes: dict[str, dict[str, t.Any]] = {}
    sampled: dict[str, tuple[dict, t.Any, t.Any, t.Any]] = {}
    for item in editor._tile_items:
        instance_id = item["instance_id"]
        name = names.get(instance_id, instance_id)
        placeholder = item.get("placeholder")
        if placeholder is not None:
            status = {"denied": "restricted", "missing": "missing"}.get(
                placeholder.reason, "error"
            )
            nodes[name] = {"status": status, "message": _scalar(placeholder.message)}
            continue
        spec = editor._component_specs.get(item["component_id"])
        state = graph.get_state(instance_id)
        entry: dict[str, t.Any] = {"component": item["component_id"], "status": "ok"}
        if item.get("description"):
            entry["description"] = item["description"]
        status, message = node_health(editor, instance_id)
        if status in ("ok", "pending") and (failed := output_failures(editor, instance_id)):
            status = "failed"
            message = "; ".join(f"output '{port}' failed: {text}" for port, text in failed.items())
        problems = (invalid or {}).get(instance_id)
        if problems:
            status, message = "invalid", "; ".join([*problems, *([message] if message else [])])
        if status != "ok":
            entry["status"] = status
            entry["message"] = _scalar(message)
        if samples and spec is not None and state is not None:
            sampled[name] = (item, spec, state, editor._component_instances.get(instance_id))
        nodes[name] = entry
    order = ["ok", "pending", "waiting", "missing", "restricted", "invalid", "failed", "error"]
    status = max((n["status"] for n in nodes.values()), key=order.index, default="ok")
    # The nodes to keep are the ones the agent is asking about, so their samples are read
    # first, newest first, and the newest of them always keeps its own; the others follow,
    # newest first. Once a sample does not fit, the rest are not read at all.
    kept = [name for name in nodes if name in keep] if keep else []
    kept = kept or list(nodes)[-1:]
    first = kept[-1:]
    priority = first + kept[-2::-1] + [name for name in reversed(nodes) if name not in kept]
    # Every sampled node gets at least the omission marker, so its cost is reserved up front.
    marker = len(json.dumps({"outputs": _OMITTED}))
    size = len(json.dumps(nodes, default=str)) + marker * len(sampled)
    full = False
    for name in priority:
        if name not in sampled:
            continue
        entry = nodes[name]
        item, spec, state, node = sampled[name]
        if not full:
            outputs = {
                port.name: sample_value(
                    _as_table(getattr(state, port.name, None), port.type, node), rows
                )
                for port in spec.outputs
            }
            cost = len(json.dumps({"outputs": outputs}, default=str)) - marker
            if name in first or size + cost <= _MAX_REPORT:
                entry["outputs"] = outputs
                size += cost
                continue
            full = True
        entry["outputs"] = _OMITTED
    # Cached schemas are extras: they only take what room the samples left, in the same order.
    for name in priority:
        if name not in sampled:
            continue
        entry = nodes[name]
        cached = sampled[name][0].get("output_schema") or {}
        outputs = entry["outputs"]
        if outputs is not _OMITTED:
            cached = {
                port: cols
                for port, cols in cached.items()
                if outputs.get(port, {}).get("type") != "DataFrame"
            }
        compact = _compact_schema(cached) if cached else None
        if not compact:
            continue
        cost = len(json.dumps({"output_schema": compact}, default=str))
        if size + cost <= _MAX_REPORT:
            entry["output_schema"] = compact
            size += cost
    return {"status": status, "nodes": nodes}
