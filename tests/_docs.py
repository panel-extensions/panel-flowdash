"""A stand-in for a served document whose next tick callbacks record whether they hold its lock."""

import asyncio
import inspect
from types import SimpleNamespace

from bokeh.document import Document


class LockedDoc(Document):
    """A served document whose next tick callbacks run on the loop with ``locked`` set, as Bokeh's hold its lock."""

    def __init__(self):
        super().__init__()
        context = SimpleNamespace(
            id="session",
            request=SimpleNamespace(arguments={}, cookies={}, headers={}),
            server_context=None,
        )
        self._session_context = lambda: context
        self.locked = False
        self._tasks = set()

    def add_next_tick_callback(self, callback):
        if self.session_context is None:
            raise RuntimeError("Attempting to add session callback to already-destroyed Document")
        asyncio.get_running_loop().call_soon(self._run, callback)

    def add_timeout_callback(self, callback, timeout_milliseconds):
        pass

    def add_periodic_callback(self, callback, period_milliseconds):
        pass

    def _run(self, callback):
        if self.session_context is None:
            return
        if getattr(callback, "nolock", False):
            result = callback()
            if inspect.isawaitable(result):
                self._tasks.add(asyncio.ensure_future(result))
            return
        self.locked = True
        try:
            result = callback()
        finally:
            self.locked = False
        if inspect.isawaitable(result):
            self._tasks.add(asyncio.ensure_future(self._hold(result)))

    async def _hold(self, awaitable):
        # Bokeh keeps the lock while it awaits a locked callback's coroutine.
        self.locked = True
        try:
            await awaitable
        finally:
            self.locked = False

    def end(self):
        callbacks = list(self.session_destroyed_callbacks)
        self._session_context = None
        for callback in callbacks:
            callback(None)
