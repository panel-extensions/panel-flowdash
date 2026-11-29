"""Which async outputs of a dashboard are computing, and waiting until none are."""

from __future__ import annotations

import asyncio
import logging
import typing as t
import weakref

import param

logger = logging.getLogger(__name__)


class NodePending(param.Parameterized):
    """Whether a node's value is being computed, for the views that show its status."""

    message = param.String(
        default=None,
        allow_None=True,
        doc="""
        Why the node is pending, or None: one of its own async outputs is
        running, or a node upstream of it is.""",
    )


class PendingOutputs:
    """Track the async outputs of a dashboard that are running.

    An output is running from the moment its dependencies change until it
    publishes, skips, fails or is superseded, as Param's ``rx.updating()``
    reports it. A node is pending while one of its own outputs runs, or one
    of a node upstream of it does, since its inputs are then stale.

    Parameters
    ----------
    links
        Returns the dataflow's edges as ``(source, target)`` instance ids.
    """

    def __init__(self, links: t.Callable[[], t.Iterable[tuple[str, str]]]):
        self._links = links
        self._running: dict[str, set[str]] = {}
        # Kept alive by the watchers of the views showing them, and gone with those.
        self._nodes: weakref.WeakValueDictionary[str, NodePending] = weakref.WeakValueDictionary()
        self._waiters: set[asyncio.Future] = set()
        self._names: t.Callable[[str], str] = lambda node_id: node_id

    def set_namer(self, names: t.Callable[[str], str]):
        """Name nodes in the messages with *names*, e.g. by their YAML name."""
        self._names = names

    def track(self, node_id: str, port: str, outlet: param.Parameterized) -> t.Callable[[], None]:
        """Follow whether the async output *port* of *node_id*, held on *outlet*, is running.

        Returns the function that stops following it.
        """
        updating = outlet.param.value.rx().rx.updating()

        def changed(running: bool):
            self._set(node_id, port, bool(running))

        watcher = updating.rx.watch(changed)
        self._set(node_id, port, bool(updating.rx.value))

        def release():
            try:
                updating.rx.unwatch(watcher)
                updating.rx.dispose()
            except Exception:
                logger.debug("Releasing the pending state of %s.%s failed", node_id, port)
            self._set(node_id, port, False)

        return release

    def running(self, node_id: str | None = None) -> dict[str, list[str]]:
        """Return the running outputs by node, of *node_id* only when given."""
        if node_id is not None:
            ports = self._running.get(node_id)
            return {node_id: sorted(ports)} if ports else {}
        return {node: sorted(ports) for node, ports in self._running.items() if ports}

    def _sources(self) -> dict[str, set[str]]:
        """Return the nodes feeding each node, by target."""
        sources: dict[str, set[str]] = {}
        for source, target in self._links():
            sources.setdefault(target, set()).add(source)
        return sources

    @staticmethod
    def _reach(node_ids: t.Iterable[str], neighbours: dict[str, set[str]]) -> set[str]:
        seen: set[str] = set()
        todo = list(node_ids)
        while todo:
            node = todo.pop()
            if node in seen:
                continue
            seen.add(node)
            todo.extend(neighbours.get(node, ()))
        return seen

    def downstream(self, node_ids: t.Iterable[str]) -> set[str]:
        """Return *node_ids* and every node downstream of them."""
        targets: dict[str, set[str]] = {}
        for source, target in self._links():
            targets.setdefault(source, set()).add(target)
        return self._reach(node_ids, targets)

    def busy(
        self,
        node_ids: t.Iterable[str] | None = None,
        sources: dict[str, set[str]] | None = None,
    ) -> list[str]:
        """Return the nodes with a running output, among *node_ids* and their upstream, or all.

        *sources* are the edges by target, when already worked out.
        """
        running = [node for node, ports in self._running.items() if ports]
        if node_ids is None or not running:
            return sorted(running)
        upstream = self._reach(node_ids, self._sources() if sources is None else sources)
        return sorted(node for node in running if node in upstream)

    def message(self, node_id: str, sources: dict[str, set[str]] | None = None) -> str | None:
        """Say why *node_id* is pending, or return None when it is not."""
        own = self._running.get(node_id)
        if own:
            ports = ", ".join(f"'{port}'" for port in sorted(own))
            return f"Updating {ports}."
        if not self._running:
            return None
        upstream = [node for node in self.busy([node_id], sources) if node != node_id]
        if upstream:
            names = ", ".join(f"'{self._names(node)}'" for node in upstream)
            return f"Waiting for {names} to finish."
        return None

    def node(self, node_id: str) -> NodePending:
        """Return the object whose ``message`` follows whether *node_id* is pending."""
        pending = self._nodes.get(node_id)
        if pending is None:
            pending = self._nodes[node_id] = NodePending(message=self.message(node_id))
        return pending

    def refresh(self):
        """Work out again which nodes are pending, once the edges changed."""
        if self._running or any(pending.message for pending in list(self._nodes.values())):
            self._refresh()

    def _set(self, node_id: str, port: str, running: bool):
        ports = self._running.setdefault(node_id, set())
        if running == (port in ports):
            return
        if running:
            ports.add(port)
        else:
            ports.discard(port)
            if not ports:
                del self._running[node_id]
        self._refresh()

    def _refresh(self):
        sources = self._sources() if self._running else {}
        for node_id, pending in list(self._nodes.items()):
            message = self.message(node_id, sources)
            if pending.message != message:
                try:
                    pending.message = message
                except Exception:
                    logger.exception("Showing the pending state of '%s' failed", node_id)
        for waiter in list(self._waiters):
            if not waiter.done():
                waiter.get_loop().call_soon_threadsafe(_wake, waiter)

    async def settled(
        self, timeout: float = 10.0, node_ids: t.Iterable[str] | None = None
    ) -> bool:
        """Wait until no output of *node_ids* or their upstream (by default any) is running.

        Returns True once settled and False when *timeout* seconds pass first.
        A settled output can start a consumer's async output in the same
        step, so it checks again after yielding to the event loop once.
        """
        node_ids = list(node_ids) if node_ids is not None else None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            while self.busy(node_ids):
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return False
                waiter = loop.create_future()
                self._waiters.add(waiter)
                try:
                    await asyncio.wait_for(waiter, remaining)
                except TimeoutError:
                    return not self.busy(node_ids)
                finally:
                    self._waiters.discard(waiter)
            await asyncio.sleep(0)
            if not self.busy(node_ids):
                return True


def _wake(waiter: asyncio.Future):
    if not waiter.done():
        waiter.set_result(None)
