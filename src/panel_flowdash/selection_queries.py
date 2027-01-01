"""Run linked SQL reads without holding the dashboard's document lock."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import panel as pn

from panel_flowdash.queryable import _duckdb_lock

logger = logging.getLogger("panel_flowdash")


@dataclass
class _Read:
    fetch: Callable
    apply: Callable
    interrupt: Callable | None
    tile: Any
    pending: bool = False
    cancelled: bool = False
    running: bool = False
    state_lock: threading.Lock = field(default_factory=threading.Lock)

    def run(self, source):
        with _duckdb_lock(source):
            with self.state_lock:
                if self.cancelled:
                    return None
                self.running = True
            try:
                return self.fetch()
            finally:
                # Drop ownership before the connection can pass to another session.
                with self.state_lock:
                    self.running = False

    def cancel(self):
        with self.state_lock:
            self.cancelled = True
            if self.running and self.interrupt is not None:
                self.interrupt()

    def show_pending(self):
        if self.tile is not None:
            self.tile.set_status("pending")
            self.pending = True


class SelectionQueries:
    """Keep one outstanding read per tile, serializing access to shared connections."""

    def __init__(self):
        self._reads: dict[str, _Read] = {}
        # Limit each dashboard to one worker, even with many queued tiles.
        self._lock = asyncio.Lock()

    @property
    def pending_nodes(self):
        return tuple(self._reads)

    def cancel(self, node):
        read = self._reads.pop(node, None)
        if read is None:
            return
        read.cancel()
        if read.pending:
            read.tile.set_status(None)

    def submit(self, editor, node, source, fetch, apply, *, on_error=None):
        self.cancel(node)
        doc = pn.state.curdoc
        if doc is None or doc.session_context is None:
            with _duckdb_lock(source):
                result = fetch()
            apply(result)
            return
        interrupt = getattr(source, "interrupt", None)
        if source.frame.implementation.is_duckdb():
            # DuckDB 2 exposes the owning connection on its relation; older
            # versions can only discard the result, not stop the query.
            connection = getattr(source.to_native(), "_con", None)
            interrupt = getattr(connection, "interrupt", None)
        read = _Read(fetch, apply, interrupt, editor._inspect_tiles.get(node))
        self._reads[node] = read

        def pending():
            if self._reads.get(node) is read:
                read.show_pending()

        def finish(result, error):
            if self._reads.get(node) is not read:
                return
            self.cancel(node)
            if error is not None:
                if on_error is not None:
                    on_error(error)
                    return
                logger.error("Linked query for %s failed: %s", node, error)
                if read.tile is not None:
                    read.tile.set_status("failed")
            else:
                read.apply(result)

        async def run():
            async with self._lock:
                if self._reads.get(node) is not read:
                    return
                try:
                    result = await asyncio.to_thread(read.run, source)
                except Exception as exc:  # cleanup: ignore[blind-except] report backend errors
                    doc.add_next_tick_callback(lambda err=exc: finish(None, err))
                else:
                    doc.add_next_tick_callback(lambda: finish(result, None))

        doc.add_timeout_callback(pending, 1000)
        pn.state.execute(run)
