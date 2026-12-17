"""Run linked SQL reads without holding the dashboard's document lock."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import panel as pn

logger = logging.getLogger("panel_flowdash")


@dataclass
class _Read:
    fetch: Callable
    apply: Callable
    interrupt: Callable | None
    tile: Any
    pending: bool = False

    def show_pending(self):
        if self.tile is not None:
            self.tile.set_status("pending")
            self.pending = True


class SelectionQueries:
    """Keep one outstanding read per tile, serializing access to shared connections."""

    def __init__(self):
        self._reads: dict[str, _Read] = {}
        self._running: _Read | None = None
        self._lock = asyncio.Lock()

    def cancel(self, node):
        read = self._reads.pop(node, None)
        if read is None:
            return
        if read is self._running and read.interrupt is not None:
            read.interrupt()
        if read.pending:
            read.tile.set_status(None)

    def submit(self, editor, node, source, fetch, apply):
        self.cancel(node)
        doc = pn.state.curdoc
        if doc is None or doc.session_context is None:
            apply(fetch())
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
                logger.error("Linked query for %s failed: %s", node, error)
                if read.tile is not None:
                    read.tile.set_status("failed")
            else:
                read.apply(result)

        async def run():
            async with self._lock:
                if self._reads.get(node) is not read:
                    return
                self._running = read
                try:
                    result = await asyncio.to_thread(read.fetch)
                except Exception as exc:  # cleanup: ignore[blind-except] report backend errors
                    doc.add_next_tick_callback(lambda err=exc: finish(None, err))
                else:
                    doc.add_next_tick_callback(lambda: finish(result, None))
                finally:
                    self._running = None

        doc.add_timeout_callback(pending, 1000)
        pn.state.execute(run)
