"""One append-only audit log of approvals, model and tool calls and data access.

Every entry names the person, the asset they had open, its kind and when it
happened. ``"approval"`` entries come from panel-agents' ``AuditLog`` (the
decision, who made it and whether the arguments were edited), ``"tool_call"``
and ``"model_call"`` entries from its ``Recorder`` (the tool and its arguments,
the model and its tokens), and ``"data_access"`` entries from
:func:`record_data_access`, which a component calls for each query it runs on
a source: the source and the table, never the rows.

Arguments are copied with their credentials masked, as FlowDash masks them in
specs and errors, and long values are cut short, so no secret and no full
result reaches the log.

A project directory keeps the log in ``.flowdash/audit.jsonl``. Without one
the log is kept in memory only, so an app nobody gave a directory writes
nothing to the working directory. ``FlowDashApp.audit_sink`` replaces the
file with any callable, as a ``Recorder``'s sink, e.g. to send entries to a
company's own log store.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import logging
import os
import re
import threading
import typing as t
import weakref
from collections import deque
from collections.abc import Callable, Mapping
from pathlib import Path

from panel_flowdash.value_text import redact_secrets

if t.TYPE_CHECKING:
    from panel_agents import RunState

logger = logging.getLogger(__name__)

AUDIT_FILE = Path(".flowdash") / "audit.jsonl"

#: The kinds of entry, with how the admin view names them.
KINDS = {
    "approval": "Approval",
    "tool_call": "Tool call",
    "model_call": "Model call",
    "data_access": "Data access",
}

#: The columns of an exported log, in order.
CSV_COLUMNS = (
    "time",
    "kind",
    "person",
    "asset",
    "asset_title",
    "asset_kind",
    "tool",
    "decision",
    "status",
    "model",
    "source",
    "table",
    "details",
)

#: How many entries a log keeps in memory, for the admin view of a log without a file.
MEMORY_SIZE = 5000

#: The longest text value an entry keeps; anything longer is cut short.
MAX_TEXT = 300

# A key naming a credential, e.g. ``api_key`` or ``access_token``, but not ``input_tokens``.
_SECRET_NAME = re.compile(
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|authorization|credentials?)$", re.I
)

AuditSink = str | os.PathLike | Callable[[dict[str, t.Any]], t.Any]


def redact(value: t.Any, depth: int = 0) -> t.Any:
    """Return a copy of *value* safe to log: secrets masked, long text cut short.

    A mapping's values under a secret-like key (``password``, ``api_key``,
    ``Authorization``, ...) become ``"***"``; text has a URL's password,
    tokens and secret assignments masked and is cut to ``MAX_TEXT``
    characters; anything that is not plain data is named by its type.
    """
    if depth > 6:
        return "…"
    if isinstance(value, Mapping):
        return {
            str(k): "***" if _SECRET_NAME.search(str(k)) else redact(v, depth + 1)
            for k, v in list(value.items())[:50]
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [redact(v, depth + 1) for v in list(value)[:50]]
        return [*items, "…"] if len(value) > 50 else items
    if isinstance(value, str):
        text = redact_secrets(value)
        return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return f"<{type(value).__name__}>"


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class AuditTrail:
    """The audit log of one project: a sink to append entries to and the entries to show.

    *sink* is a JSON Lines file to append to, a callable receiving each
    entry, or None to keep entries in memory only. The last
    ``MEMORY_SIZE`` entries are kept in memory too, which is what
    `entries` lists when the sink is not a file.
    """

    def __init__(self, sink: AuditSink | None = None):
        self.sink = sink
        self.path = Path(sink) if isinstance(sink, (str, os.PathLike)) else None
        self._memory: deque[dict[str, t.Any]] = deque(maxlen=MEMORY_SIZE)
        self._lock = threading.Lock()

    def record(
        self,
        kind: str,
        *,
        person: str | None,
        asset: Mapping[str, t.Any] | None = None,
        **fields: t.Any,
    ) -> dict[str, t.Any]:
        """Append an entry of *kind* by *person* on *asset* (its ``id``, ``title`` and ``kind``)."""
        asset = asset or {}
        entry = {
            "time": fields.pop("time", None) or _now(),
            "kind": kind,
            "person": person,
            "asset": asset.get("id"),
            "asset_title": asset.get("title"),
            "asset_kind": asset.get("kind"),
            **redact({k: v for k, v in fields.items() if v is not None}),
        }
        with self._lock:
            self._memory.append(entry)
            self._write(entry)
        return entry

    def _write(self, entry: dict[str, t.Any]):
        sink = self.sink
        if sink is None:
            return
        try:
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, default=str) + "\n")
            else:
                sink(dict(entry))
        except Exception:
            # Logging must never end an agent run or a query.
            logger.exception("Could not write an audit entry")

    def entries(self) -> list[dict[str, t.Any]]:
        """Return the entries, oldest first: the file's, or those kept in memory."""
        if self.path is None:
            with self._lock:
                return list(self._memory)
        if not self.path.is_file():
            return []
        entries = []
        with self._lock, self.path.open(encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    logger.warning("Skipping a line of %s that is not JSON", self.path)
        return entries

    def watch(
        self,
        state: RunState,
        person: Callable[[], str | None],
        asset: Callable[[], Mapping[str, t.Any] | None],
    ) -> Callable[[], None]:
        """Log the approvals, tool calls and model calls of the runs applied to *state*.

        *person* and *asset* are asked at each event who asked and on what.
        Returns a function that stops logging.
        """
        from panel_agents import AuditLog, Recorder

        def approved(record: dict[str, t.Any]):
            decision = record.get("decision")
            self.record(
                "approval",
                person=person(),
                asset=asset(),
                time=_iso(record.get("timestamp")),
                tool=record.get("tool_name"),
                decision=decision,
                decided_by=record.get("user"),
                edited=record.get("edited") or None,
                reason=record.get("reason"),
                args=record.get("final_args")
                if decision == "approved"
                else record.get("original_args"),
                run=record.get("run_id"),
            )

        def recorded(record: dict[str, t.Any]):
            kind = record.get("type")
            if kind == "TOOL_CALL_RESULT":
                call = state.tool_calls.get(record.get("tool_call_id"))
                if call is None:
                    return
                self.record(
                    "tool_call",
                    person=person(),
                    asset=asset(),
                    time=_iso(record.get("timestamp")),
                    tool=call.tool_name,
                    status="failed"
                    if record.get("is_error") or call.status == "failed"
                    else "success",
                    args=dict(call.args or {}),
                    run=record.get("run_id"),
                )
            elif kind == "USAGE":
                self.record(
                    "model_call",
                    person=person(),
                    asset=asset(),
                    time=_iso(record.get("timestamp")),
                    model=record.get("model"),
                    status="failed" if record.get("error") else "success",
                    input_tokens=record.get("input_tokens"),
                    output_tokens=record.get("output_tokens"),
                    cost_usd=record.get("cost_usd"),
                    run=record.get("run_id"),
                )

        audit = AuditLog(state, sink=approved)
        recorder = Recorder(state, sink=recorded)

        def stop():
            audit.detach()
            recorder.close()

        return stop


def _iso(timestamp: t.Any) -> str | None:
    if not isinstance(timestamp, (int, float)):
        return None
    return dt.datetime.fromtimestamp(timestamp, dt.UTC).isoformat(timespec="seconds")


def to_csv(entries: t.Iterable[Mapping[str, t.Any]]) -> str:
    """Return *entries* as CSV: the common columns, then the rest of each entry as JSON."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    known = set(CSV_COLUMNS)
    for entry in entries:
        rest = {k: v for k, v in entry.items() if k not in known}
        row = [entry.get(c) for c in CSV_COLUMNS[:-1]]
        writer.writerow(
            [*("" if v is None else v for v in row), json.dumps(rest, default=str) if rest else ""]
        )
    return out.getvalue()


_TRAILS: dict[t.Any, AuditTrail] = {}
_TRAILS_LOCK = threading.Lock()


def trail_for(directory: str | os.PathLike | None, sink: AuditSink | None = None) -> AuditTrail:
    """Return the audit log of the project in *directory*, or the one writing to *sink*.

    Without either, the log is kept in memory, never in the working directory.
    """
    if sink is not None:
        key: t.Any = (
            "sink",
            str(Path(sink).resolve()) if isinstance(sink, (str, os.PathLike)) else id(sink),
        )
    elif directory is not None:
        sink = Path(directory).resolve() / AUDIT_FILE
        key = ("sink", str(sink))
    else:
        key = None
    with _TRAILS_LOCK:
        if key not in _TRAILS:
            _TRAILS[key] = AuditTrail(sink)
        return _TRAILS[key]


# The session each Bokeh document belongs to, for `record_data_access`.
_SESSIONS: weakref.WeakKeyDictionary[t.Any, Callable[..., t.Any]] = weakref.WeakKeyDictionary()


def bind_session(document: t.Any, record: Callable[..., t.Any]):
    """Send the `record_data_access` calls made in *document*'s session to *record*."""
    if document is not None:
        _SESSIONS[document] = record


def record_data_access(source: str, table: str | None = None, **details: t.Any) -> dict | None:
    """Log that a node queried *table* of *source* in the current session.

    Call it from a component each time it runs a query on a source, e.g.
    ``record_data_access("warehouse", "orders", node="orders_by_month")``.
    The entry names the person and the asset open in the session; pass
    nothing that holds the rows. Returns the entry, or None outside a
    FlowDash session.
    """
    import panel as pn

    record = _SESSIONS.get(pn.state.curdoc) if pn.state.curdoc is not None else None
    if record is None:
        return None
    return record(source=source, table=table, **details)


__all__ = [
    "AUDIT_FILE",
    "KINDS",
    "AuditTrail",
    "record_data_access",
    "redact",
    "to_csv",
    "trail_for",
]
