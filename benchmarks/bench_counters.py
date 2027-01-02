"""Deterministic work counters recorded next to the benchmark timings.

Timings and memory move with the machine and its load; how much work a
scenario does (Bokeh patches sent, watchers run, nodes executed, queries
issued, objects created) does not. :class:`CounterProbe` counts that work
while it is active, so CI can gate the counters strictly and the timings
leniently.

The probe wraps a handful of library entry points for the duration of a
``with`` block and restores them afterwards:

- ``DocumentCallbackManager.change_callbacks``: every change delivered to
  the subscribers of a document a client is connected to (changes before a
  client connects travel in the document it pulls, not as patches). Bokeh and
  Panel both deliver changes through it, including the ones a hold releases,
  whichever path dispatches them. Each one is serialized as it is delivered,
  as the ``PATCH-DOC`` message a Bokeh server sends per event, which gives
  ``bokeh_patches`` and ``ws_patch_bytes`` (content, metadata and binary
  buffers; the header only carries a message id). Serializing then, before
  the next change, matters: a model is sent in full until a patch has sent
  it, and by id afterwards, and a model removed since its change would be
  sent in full again. This is a server-side estimate, not the traffic a
  browser receives: Panel may batch several events into one message. The
  bytes match a live session only if the document's models count as synced
  to the client, as after its ``PULL-DOC-REPLY``: see
  ``run_benchmarks.connect_client``.
- ``Parameters._run_watchers`` (``_execute_watcher`` before Param 2.6, which
  calls synchronous watchers inline): ``param_watchers`` counts the watcher
  calls Param schedules.
- ``panel_flowdash.editor._current``, which every evaluation of a node's
  output method enters, and ``panel_flowdash.editor.panel_call``, which calls
  a function component's body when its node is placed: ``node_executions``.
- ``NarwhalsQueryable`` / ``XarrayQueryable`` reads and the SQLite asset
  store's statements: ``queries`` is their sum, also reported apart as
  ``queryable_reads`` and ``store_statements``.
- ``bokeh.model.Model.__init__`` and ``param.Parameterized.__init__``:
  ``bokeh_models_created`` and ``parameterized_created``.
"""

from __future__ import annotations

import functools
import sqlite3
import typing as t

import param
from bench_helpers import message_bytes
from bokeh.document.callbacks import DocumentCallbackManager
from bokeh.document.events import DocumentPatchedEvent
from bokeh.io.doc import patch_curdoc
from bokeh.model import Model
from bokeh.protocol import Protocol

from panel_flowdash import editor as fd_editor
from panel_flowdash.asset_store import AssetStore
from panel_flowdash.queryable import NarwhalsQueryable

try:
    from panel_flowdash.queryable_xarray import XarrayQueryable
except ImportError:  # xarray is optional
    XarrayQueryable = None

# Where Param runs a batch of watchers: Param 2.6 calls synchronous ones there
# directly, earlier versions call each through _execute_watcher.
WATCHER_ENTRY = (
    "_run_watchers"
    if hasattr(param.parameterized.Parameters, "_run_watchers")
    else "_execute_watcher"
)

# How ``bokeh_patches`` and ``ws_patch_bytes`` are counted, recorded with each
# run so the gate only compares patch counts taken the same way.
PATCH_COUNTING = "at-delivery"

COUNTER_KEYS = (
    "bokeh_patches",
    "ws_patch_bytes",
    "param_watchers",
    "node_executions",
    "queries",
    "queryable_reads",
    "store_statements",
    "bokeh_models_created",
    "parameterized_created",
)

_QUERY_METHODS = ("to_frame", "distinct_values", "column_span", "apply_filters")


class CounterProbe:
    """Count the work done inside a ``with`` block, then read the counts with :meth:`collect`.

    Serializing the patches takes time and allocates, so the block shouldn't
    also be timed or have its memory measured.
    """

    def __init__(self) -> None:
        self.counts: dict[str, int] = dict.fromkeys(COUNTER_KEYS, 0)
        self._protocol = Protocol()
        self._restore: list[tuple[t.Any, str, t.Any]] = []
        self._connections: list[sqlite3.Connection] = []

    def _patch(self, owner: t.Any, name: str, make: t.Callable[[t.Any], t.Any]) -> None:
        original = owner.__dict__[name]
        self._restore.append((owner, name, original))
        setattr(owner, name, make(original))

    def __enter__(self) -> CounterProbe:
        """Wrap the counted entry points."""
        counts = self.counts
        send = self._send

        def delivered(original):
            @functools.wraps(original)
            def wrapper(manager):
                callbacks = original(manager)
                if not callbacks:
                    return callbacks
                first, *rest = callbacks

                # Recorded by the first subscriber only, so each delivered change counts once.
                def record(event):
                    if isinstance(event, DocumentPatchedEvent):
                        send(event)
                    return first(event)

                return (record, *rest)

            return wrapper

        def count_watchers(original):
            if WATCHER_ENTRY == "_run_watchers":

                @functools.wraps(original)
                def wrapper(parameters, calls, *args, **kwargs):
                    counts["param_watchers"] += len(calls)
                    return original(parameters, calls, *args, **kwargs)

            else:

                @functools.wraps(original)
                def wrapper(parameters, watcher, events_):
                    counts["param_watchers"] += 1
                    return original(parameters, watcher, events_)

            return wrapper

        def output_run(original):
            @functools.wraps(original)
            def wrapper(editor_ref):
                counts["node_executions"] += 1
                return original(editor_ref)

            return wrapper

        def function_run(original):
            @functools.wraps(original)
            def wrapper(app, /, **kwargs):
                counts["node_executions"] += 1
                return original(app, **kwargs)

            return wrapper

        def query(original):
            @functools.wraps(original)
            def wrapper(*args, **kwargs):
                counts["queryable_reads"] += 1
                return original(*args, **kwargs)

            return wrapper

        def trace(_statement: str) -> None:
            counts["store_statements"] += 1

        def connection(original):
            @functools.wraps(original)
            def wrapper(store):
                conn = original(store)
                if conn not in self._connections:
                    conn.set_trace_callback(trace)
                    self._connections.append(conn)
                return conn

            return wrapper

        def created(key):
            def make(original):
                @functools.wraps(original)
                def wrapper(obj, *args, **kwargs):
                    counts[key] += 1
                    return original(obj, *args, **kwargs)

                return wrapper

            return make

        try:
            self._patch(DocumentCallbackManager, "change_callbacks", delivered)
            self._patch(param.parameterized.Parameters, WATCHER_ENTRY, count_watchers)
            self._patch(fd_editor, "_current", output_run)
            self._patch(fd_editor, "panel_call", function_run)
            for cls in (NarwhalsQueryable, XarrayQueryable):
                if cls is None:
                    continue
                for name in _QUERY_METHODS:
                    if name in cls.__dict__:
                        self._patch(cls, name, query)
            self._patch(AssetStore, "_connection", connection)
            self._patch(Model, "__init__", created("bokeh_models_created"))
            self._patch(param.Parameterized, "__init__", created("parameterized_created"))
        except BaseException:
            # __exit__ doesn't run when __enter__ raises.
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        """Restore what the probe wrapped."""
        for owner, name, original in reversed(self._restore):
            setattr(owner, name, original)
        self._restore.clear()
        for conn in self._connections:
            try:
                conn.set_trace_callback(None)
            except sqlite3.ProgrammingError:  # closed during the block
                pass
        self._connections.clear()

    def _send(self, event: DocumentPatchedEvent) -> None:
        """Serialize *event* as the ``PATCH-DOC`` message a Bokeh server sends for it, and count it."""
        with patch_curdoc(event.document):
            message = self._protocol.create("PATCH-DOC", [event])
        self.counts["bokeh_patches"] += 1
        self.counts["ws_patch_bytes"] += message_bytes(message)

    def collect(self) -> dict[str, int]:
        """Return the counts."""
        self.counts["queries"] = self.counts["queryable_reads"] + self.counts["store_statements"]
        return dict(self.counts)
