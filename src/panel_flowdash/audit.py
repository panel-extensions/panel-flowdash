"""One append-only audit log of approvals, model and tool calls and data access.

Every entry names the person, the asset they had open, its kind and when it
happened. ``"approval"`` entries come from panel-agents' ``AuditLog`` (the
decision, who made it and whether the arguments were edited), ``"tool_call"``
and ``"model_call"`` entries from its ``Recorder`` (the tool and its arguments,
the model and its tokens), and ``"data_access"`` entries from
:func:`record_data_access`, which a component calls for each query it runs on
a source: the source and the table, never the rows. ``"review"`` entries are
a person's verdict on a decision a gate held for review (see
:mod:`panel_flowdash.gate_nodes`), and ``"source"`` entries an admin testing,
connecting, editing, checking, refreshing or disconnecting a source in the
admin view's Sources section (see :mod:`panel_flowdash.sources`). ``"project"``
entries are a project exported or imported (see
:mod:`panel_flowdash.project_archive`).
``"comment"`` entries are a comment posted, edited, deleted, resolved or
reopened (see :mod:`panel_flowdash.comments`): the action, the comment and
whom it mentions, never its text. ``"feedback"`` entries are a person rating a
chat's answer, and an admin reviewing or exporting ratings (see
:mod:`panel_flowdash.feedback`). ``"schedule"`` entries are an admin adding,
changing, pausing or deleting a scheduled report or alert, and
``"delivery"`` entries each time one is sent, with how many people got it
(see :mod:`panel_flowdash.schedules`).

Arguments are copied with their credentials masked, as FlowDash masks them in
specs and errors, and long values are cut short, so no secret and no full
result reaches the log.

A project directory keeps the log in ``.flowdash/audit.jsonl``, as does a
project file the admin settings were saved to (``flowdash.yaml`` in the
working directory), as for the usage ledger. Without either the log is kept
in memory only, so an app nobody gave a directory writes nothing to the
working directory. ``FlowDashApp.audit_sink`` replaces the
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

from panel_flowdash.project import file_lock, host_storage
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
    "review": "Review",
    "source": "Source",
    "project": "Project",
    "feedback": "Feedback",
    "schedule": "Schedule",
    "delivery": "Delivery",
    "comment": "Comment",
    "access": "Access",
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

# A key naming a credential anywhere in it, e.g. ``api_key``, ``aws_secret_access_key``,
# ``private_key`` or ``Set-Cookie``. A token is singular, so ``access_token`` and
# ``accessToken`` are masked but ``input_tokens`` and ``max_tokens`` stay readable.
_SECRET_NAME = re.compile(
    r"password|passwd|pwd|secret|passphrase|credential|cookie|token(?!s)|jwt"
    r"|api[_-]?key|private[_-]?key|access[_-]?key|session[_-]?id|authorization"
    r"|(?<![a-z])auth(?![a-z])",
    re.I,
)
# Credentials recognisable by their value alone: a PEM private key and an AWS access key id.
_SECRET_VALUE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    re.S,
)

AuditSink = str | os.PathLike | Callable[[dict[str, t.Any]], t.Any]


def is_secret_name(key: t.Any) -> bool:
    """Whether a mapping key names a credential, e.g. ``api_key``, ``apiKey`` or ``Cookie``."""
    return bool(_SECRET_NAME.search(str(key)))


def _secret_env_values() -> list[str]:
    # The values of the server's secret-named environment variables, longest first,
    # so a key the model copies into an argument is masked whatever it is called.
    values = {v for k, v in os.environ.items() if len(v) >= 8 and is_secret_name(k)}
    return sorted(values, key=len, reverse=True)


def _redact_text(value: str, env_values: list[str]) -> str:
    text = _SECRET_VALUE.sub("***", redact_secrets(value))
    for secret in env_values:
        text = text.replace(secret, "***")
    return text


def redact_text(value: str) -> str:
    """Return *value* with the credentials :func:`redact` masks in text masked, never cut short."""
    return _redact_text(value, _secret_env_values())


def redact(
    value: t.Any,
    depth: int = 0,
    _env: list[str] | None = None,
    *,
    max_text: int | None = MAX_TEXT,
) -> t.Any:
    """Return a copy of *value* safe to log: secrets masked, long text cut short.

    A mapping's values under a credential-like key (``password``, ``api_key``,
    ``Authorization``, ``private_key``, ``cookie``, ...) become ``"***"``;
    text has a URL's password, bearer tokens, secret assignments, private
    keys, AWS access key ids and the values of the server's secret
    environment variables masked, and is cut to ``MAX_TEXT`` characters
    (a mapping's keys are masked the same way but never cut);
    anything that is not plain data is named by its type. A *max_text*
    of None keeps text whole.
    """
    if depth > 6:
        return "…"
    if _env is None:
        _env = _secret_env_values()
    if isinstance(value, Mapping):
        return {
            _redact_text(str(k), _env): (
                "***" if is_secret_name(k) else redact(v, depth + 1, _env, max_text=max_text)
            )
            for k, v in list(value.items())[:50]
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [redact(v, depth + 1, _env, max_text=max_text) for v in list(value)[:50]]
        return [*items, "…"] if len(value) > 50 else items
    if isinstance(value, str):
        text = _redact_text(value, _env)
        return text if max_text is None or len(text) <= max_text else text[: max_text - 1] + "…"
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
    `entries` lists when the sink is not a file. With ``max_bytes`` set,
    rotate a full file before the next write, keeping one backup as ``.1``.
    """

    def __init__(self, sink: AuditSink | None = None, *, max_bytes: int | None = None):
        self.max_bytes = max_bytes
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
        strict: bool = False,
        **fields: t.Any,
    ) -> dict[str, t.Any]:
        """Append an entry of *kind* by *person* on *asset* (its ``id``, ``title`` and ``kind``).

        An entry that can't be written is logged and kept in memory; with
        *strict*, `OSError` is raised then too, for a caller that tells the
        person.
        """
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
        written = self._write(entry)
        if strict and written is False:
            raise OSError("The audit entry couldn't be written")
        return entry

    def _write(self, entry: dict[str, t.Any]) -> bool:
        """Write *entry* to the sink; False when that failed, which is logged."""
        sink = self.sink
        if sink is None:
            return True
        try:
            if self.path is not None:
                line = (json.dumps(entry, default=str) + "\n").encode("utf-8")
                # Other processes serving the project append to the same file;
                # the lock keeps their lines whole where appends are not atomic.
                with file_lock(self.path.with_name(self.path.name + ".lock")):
                    if (
                        self.max_bytes
                        and self.path.exists()
                        and self.path.stat().st_size >= self.max_bytes
                    ):
                        self.path.replace(self.path.with_name(self.path.name + ".1"))
                    with self.path.open("ab+") as f:
                        # A line left without its newline by a crash or a full disk
                        # is closed first, so it doesn't swallow this entry too.
                        if f.seek(0, os.SEEK_END):
                            f.seek(-1, os.SEEK_END)
                            if f.read(1) != b"\n":
                                line = b"\n" + line
                        f.write(line)
            else:
                sink(dict(entry))
        except Exception:
            # Logging must never end an agent run or a query.
            logger.exception("Could not write an audit entry")
            return False
        return True

    def entries(self, limit: int | None = None) -> list[dict[str, t.Any]]:
        """Return the entries, oldest first: the file's, or those kept in memory.

        *limit* keeps only the latest that many, without parsing the rest of the file.
        """
        if self.path is None:
            with self._lock:
                memory = list(self._memory)
            return memory[-limit:] if limit else memory
        if not self.path.is_file():
            return []
        try:
            log = self.path.open("rb")
        except FileNotFoundError:
            return []
        with log as f:
            if limit:
                remaining = limit + 1
                pos = f.seek(0, os.SEEK_END)
                while pos and remaining > 0:
                    size = min(pos, 65536)
                    pos -= size
                    f.seek(pos)
                    remaining -= f.read(size).count(b"\n")
                f.seek(pos)
                if pos:
                    f.readline()
            # A line without its newline is still being written by another process;
            # the next write closes one a crash left behind.
            lines = deque(
                (line for line in f if line.strip() and line.endswith(b"\n")),
                maxlen=limit or None,
            )
        entries = []
        for line in lines:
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


def _cell(value: t.Any) -> t.Any:
    # A spreadsheet runs a cell that starts like a formula, and a cell can hold a
    # model-chosen argument or a title from the data, so such text is quoted.
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def to_csv(entries: t.Iterable[Mapping[str, t.Any]]) -> str:
    """Return *entries* as CSV: the common columns, then the rest of each entry as JSON.

    Text that a spreadsheet would read as a formula is prefixed with ``'``.
    """
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    known = set(CSV_COLUMNS)
    for entry in entries:
        rest = {k: v for k, v in entry.items() if k not in known}
        row = [entry.get(c) for c in CSV_COLUMNS[:-1]]
        details = json.dumps(rest, default=str) if rest else None
        writer.writerow([_cell(v) for v in (*row, details)])
    return out.getvalue()


_TRAILS: dict[t.Any, AuditTrail] = {}
_TRAILS_LOCK = threading.Lock()


def trail_for(directory: str | os.PathLike | None, sink: AuditSink | None = None) -> AuditTrail:
    """Return the audit log of the project in *directory*, or the one writing to *sink*.

    Without either, the log is kept in memory, never in the working directory.
    A callable *sink* is one log for as long as the process runs, so pass the
    same function each time, e.g. one defined at module level: a fresh lambda
    per app would make a new log each time, whose Admin view lists only its
    own entries. A directory whose data a host keeps
    (`~panel_flowdash.project.host_directory`) gets the host's log.
    """
    if sink is None and (host := host_storage(directory)) is not None:
        return host.audit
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
    if document is None:
        return
    _SESSIONS[document] = record
    document.on_session_destroyed(lambda session_context: _SESSIONS.pop(document, None))


def record_data_access(
    source: str, table: str | None = None, *, document: t.Any = None, **details: t.Any
) -> dict | None:
    """Log that a node queried *table* of *source* in the current session.

    Call it from a component each time it runs a query on a source, e.g.
    ``record_data_access("warehouse", "orders", node="orders_by_month")``.
    The entry names the person and the asset open in the session; pass
    nothing that holds the rows. Work FlowDash runs on its preview threads
    is in its session too; on a thread of your own, pass the session's
    document as *document*. Returns the entry, or None outside a FlowDash
    session.
    """
    import panel as pn

    doc = document if document is not None else pn.state.curdoc
    record = _SESSIONS.get(doc) if doc is not None else None
    if record is None:
        logger.debug("Not logging data access to %s outside a FlowDash session", source)
        return None
    return record(source=source, table=table, **details)


__all__ = [
    "AUDIT_FILE",
    "KINDS",
    "AuditTrail",
    "is_secret_name",
    "record_data_access",
    "redact",
    "to_csv",
    "trail_for",
]
