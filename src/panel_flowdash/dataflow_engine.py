"""Dataflow wiring engine with runtime validation.

Each node in the graph gets a NodeState (a dynamic Parameterized subclass)
whose parameters correspond to the node's declared input and output ports.
Every edge is a ``param.rx`` expression on its source port, extended by one
pipe per step of the edge's transform, and a connected input is bound to the
expressions feeding it as a param reference, so param itself propagates
values. All edges leaving a port follow one relay of it, which forwards each
value inside the graph's ``hold`` context, so a change reaches every consumer
before the hold releases anything. The binding checks each value against the
target first; a rejected value, like a failing transform step, is reported via
the error callback and skipped, which leaves the target on its last good value.

A change entering the graph opens a propagation pass, see
:meth:`DataflowGraph.propagation`. Within it the values reaching a node's inputs
are held and delivered together once every node upstream of it in the pass has
run, in topological order, so a node runs once per pass and never sees a mix
of new and old inputs.

A :class:`Skipped` value, such as a closed gate publishes, is never delivered:
the input keeps its last value and the node records the skip in its
:class:`InputFailures`. While any input of a node is skipped, the node does
not run: values reaching its other inputs are held, and delivered together
once the skipped input receives a value again. Every edge leaving a skipped
node carries a :class:`Skipped` of its own, so a whole branch behind a closed
gate stays unevaluated.

With ``propagate_failures`` a failure is carried along the edge instead, as a
``param.ReactiveError`` value. An input that handles failures receives it on
its port; any other input keeps its last good value, records the failure in the
node's :class:`InputFailures`, and its node passes the failure on to every
output so that nothing downstream keeps presenting stale data as current.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import partial, wraps
from typing import Any

import param

from panel_flowdash.component_spec import ComponentSpec
from panel_flowdash.input_literals import check_literal, port_literal
from panel_flowdash.port_types import (
    Converter,
    conversion,
    convert_value,
    is_registered_port_type,
    normalize_port_type,
)
from panel_flowdash.transforms import (
    As,
    StepInputError,
    Transform,
    apply_transform,
    parse_transform,
)
from panel_flowdash.util import Skipped, is_failure, is_skipped
from panel_flowdash.value_text import RESTRICTED_ERROR_TEXT, error_text, is_restricted

logger = logging.getLogger("panel_flowdash")

_RESERVED_PARAMS = set(param.Parameterized.param)

EdgeKey = tuple[str, str, str, str]

_NO_LITERAL = object()
_NOT_FORWARDED = object()

# Deliveries to one node within one pass after which it is taken to be fed back
# by its own consumers, e.g. two components that keep setting each other.
_MAX_DELIVERIES = 100

# Frames left free below the recursion limit when an update has to stop, for
# the hop already in progress to finish.
_STACK_MARGIN = 100


@dataclass
class Edge:
    """The transform steps of an edge and the expression after each of them.

    ``stages[0]`` is the source port, as forwarded by its relay and converted
    to the type the edge carries (see ``converts``), and ``stages[i]`` is the
    value after ``i`` steps. ``expr`` is what the target
    receives, which is ``stages[-1]`` unless failures propagate, when
    ``carried`` replaces it with the source node's failure, or its skip.
    """

    steps: list[Transform]
    stages: list[param.rx]
    carried: param.rx | None = None
    source: tuple[str, str] = ("", "")
    converts: list[Converter] = field(default_factory=list)

    @property
    def expr(self) -> param.rx:
        return self.stages[-1] if self.carried is None else self.carried

    def dispose(self):
        """Detach the edge's expressions from its source port.

        Called once nothing binds to the edge any more.
        """
        try:
            self.expr.rx.dispose(cascade=True)
        except RuntimeError:
            # Something outside the graph still reads the expression.
            pass


class _ConversionError(ValueError):
    """Raised when an output's value does not convert to the type an input requires."""


class _Conversion:
    """Runs a value through the converters of an edge, as its first step."""

    def __init__(self, chain: list[Converter], node: Any = None):
        self.chain = chain
        self.node = node

    def __call__(self, value):
        if value is None or is_failure(value) or is_skipped(value):
            return value
        try:
            return convert_value(value, self.chain, self.node)
        except ValueError as exc:
            raise _ConversionError(str(exc)) from exc


def failure_text(error: param.ReactiveError) -> str:
    """Describe a failure as ``Type: message``."""
    return exception_text(error.exception)


def exception_text(exc: BaseException) -> str:
    """Describe an exception as ``Type: message``, or a refusal (see ``is_restricted``) neutrally.

    The neutral text names nothing the viewer may not see; the server log keeps the error.
    """
    if is_restricted(exc):
        return RESTRICTED_ERROR_TEXT
    message = error_text(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


@dataclass(frozen=True)
class InputFailure:
    """A failure that reached an input which does not handle failures."""

    source_id: str
    source_port: str
    error: param.ReactiveError

    @property
    def text(self) -> str:
        return failure_text(self.error)


class InputFailures(param.Parameterized):
    """The inputs of one node that currently hold a failure, keyed by port name."""

    failed = param.Dict(
        default={},
        doc="""
        Failures that reached inputs which do not handle them, by input port.
        Replaced, never mutated, so a watcher sees every change.""",
    )

    skipped = param.Dict(
        default={},
        doc="""
        The :class:`Skipped` values holding inputs of the node, by input port:
        while it has any, the node does not run. Replaced, never mutated.""",
    )


def _is_list_port(port) -> bool:
    """Return True if a port's declared type indicates a list/multi-connection input."""
    if port.multiple is not None:
        return port.multiple
    if port.type is None:
        return False
    return port.type.lower() == "list"


def _item_class(port) -> type | None:
    """Return the class each item of a list input's Parameter must be, or None."""
    item_type = getattr(port.parameter, "item_type", None)
    return item_type if isinstance(item_type, type) else None


def connection_type(port) -> str | None:
    """Return the type one edge into *port* must carry.

    Each edge into a list input delivers one item, so the item type applies:
    the declared type of a ``multiple`` input that is not itself a list, or
    the ``item_type`` of a List Parameter when it names a registered port
    type. A plain ``List`` input says nothing about its items and accepts
    anything, as does an ``item_type`` of a class with no registered port
    type, whose subclasses only the check of each value can tell apart.
    """
    if not _is_list_port(port):
        return port.type
    item_class = _item_class(port)
    if item_class is not None:
        name = item_class.__name__
        return name if is_registered_port_type(name) else None
    if normalize_port_type(port.type) == "list":
        return None
    return port.type


def _check_item(port, value) -> str | None:
    """Return why a list input would reject *value* as one of its items, or None."""
    item_class = _item_class(port)
    if item_class is None or value is None or is_failure(value) or isinstance(value, item_class):
        return None
    return f"its items must be {item_class.__name__}, not {type(value).__name__}."


def _stack_deeper_than(depth: int) -> bool:
    try:
        sys._getframe(depth)
    except ValueError:
        return False
    return True


def _rewires(method):
    """Mark the graph as wiring while *method* changes what feeds an input, see `DataflowGraph.wiring`."""

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        self._wiring_depth += 1
        try:
            return method(self, *args, **kwargs)
        finally:
            self._wiring_depth -= 1

    return wrapper


def _release_refs(state: param.Parameterized):
    """Replace every reference a state follows with the value it currently resolves to."""
    # A bound input would otherwise keep firing its guard for a node the graph
    # no longer knows, and an output would keep following its component.
    with param.discard_events(state):
        for name in state.param:
            if name != "name":
                setattr(state, name, getattr(state, name))


class _Relay(param.Parameterized):
    """The value of one output port, as followed by every edge leaving it."""

    value = param.Parameter()


def build_node_state_class(spec: ComponentSpec) -> type[param.Parameterized]:
    """Create a Parameterized subclass with one param per port (inputs + outputs)."""
    params: dict[str, param.Parameter] = {}

    for port in spec.inputs:
        if port.name in _RESERVED_PARAMS:
            continue
        if (port.type or "").lower() == "list" and port.handles_failures:
            # A List param would reject the failure this port is meant to receive.
            params[port.name] = param.Parameter(
                default=port.default
                if port.default is not None
                else ([] if _is_list_port(port) else None),
                allow_None=True,
                allow_refs=True,
                instantiate=True,
            )
        elif (port.type or "").lower() == "list":
            params[port.name] = param.List(
                default=port.default
                if port.default is not None
                else ([] if _is_list_port(port) else None),
                allow_None=not _is_list_port(port),
                allow_refs=True,
            )
        else:
            # Copied per node, so a mutable fallback is not shared between nodes.
            params[port.name] = param.Parameter(
                default=port.default, allow_None=True, allow_refs=True, instantiate=True
            )

    for port in spec.outputs:
        if port.name in _RESERVED_PARAMS:
            continue
        if port.name not in params:
            params[port.name] = param.Parameter(
                default=None,
                allow_None=True,
                allow_refs=True,
            )

    class_name = f"NodeState_{spec.component_id.replace('/', '_')}"
    return type(class_name, (param.Parameterized,), params)


def _node_state_class(spec: ComponentSpec) -> type[param.Parameterized]:
    """Return *spec*'s node state class, built once per spec and shared by every session's graph.

    Specs are cached on the shared registry entries, so this saves making the
    same class again for each session; nodes are instances, with their own values.
    """
    cls = spec.__dict__.get("_node_state_class")
    if cls is None:
        cls = build_node_state_class(spec)
        # ComponentSpec is frozen; the class is a cache, not one of its fields.
        object.__setattr__(spec, "_node_state_class", cls)
    return cls


class DataflowGraph:
    """Manages node state instances and wires edges with runtime validation."""

    def __init__(
        self,
        specs: dict[str, ComponentSpec],
        on_error: Callable[[str, str, str, str, Exception], None] | None = None,
        propagate_failures: bool = False,
        hold: Callable[[], AbstractContextManager] = nullcontext,
        instance_of: Callable[[str], Any] | None = None,
    ):
        """Initialize the dataflow graph.

        Parameters
        ----------
        specs
            Component specs keyed by component_id.
        on_error
            Callback invoked when a runtime value assignment fails.
            Signature: (source_id, source_port, target_id, target_port, exception)
        propagate_failures
            Carry a failing output or edge transform downstream as a
            ``param.ReactiveError`` instead of skipping it. Applies to edges
            wired after construction, so set it here rather than later.
        hold
            Context manager every change of an output port is forwarded to
            its edges in. FlowDash holds the document with it, so a change
            fanning out to several consumers reaches the browser as one
            message.
        instance_of
            Returns the component instance of a node id, handed to converters
            that take the source ``node``, see
            :func:`~panel_flowdash.port_types.register_converter`.
        """
        self._specs = dict(specs)
        self._instance_of = instance_of
        self._state_classes: dict[str, type[param.Parameterized]] = {}
        self._nodes: dict[str, param.Parameterized] = {}
        self._deferred_outputs: dict[str, Callable[[], None]] = {}
        self._config_states: dict[str, param.Parameterized] = {}
        self._node_specs: dict[str, ComponentSpec] = {}
        self._edges: dict[EdgeKey, Edge] = {}
        self._hold = hold
        self._relays: dict[tuple[str, str], tuple[_Relay, Callable[[], None]]] = {}
        # The relays of each node by port, and the values forwarded ahead of their
        # own watcher call, see `_forward_siblings`.
        self._node_relays: dict[str, dict[str, _Relay]] = {}
        self._forwarded: dict[tuple[str, str], Any] = {}
        # Per thread, since a threaded component's change is its own pass.
        self._pass = threading.local()
        # Indexes over `_edges`, kept in step by `_store_edge` and `_drop_edge`.
        self._incoming_edges: dict[tuple[str, str], dict[EdgeKey, Edge]] = {}
        self._successors: dict[str, dict[str, int]] = {}
        self._predecessors: dict[str, dict[str, int]] = {}
        self._on_error = on_error
        self._batch_depth = 0
        self._wiring_depth = 0
        self._pending_lists: dict[tuple[str, str], None] = {}
        # Edges replaced inside batch() whose target is rebound only when the
        # pending list inputs are flushed, so they are released after that.
        self._pending_disposals: list[Edge] = []
        self._deferred: dict[tuple[str, str], None] = {}
        self._drain_scheduled = False
        self._failures: dict[str, InputFailures] = {}
        # Values that reached a skipped node, by node and port, delivered once it is not.
        self._held: dict[str, dict[str, Any]] = {}
        # Values set on unconnected inputs, by node and port, see `set_literal`.
        self._literals: dict[str, dict[str, Any]] = {}
        self.propagate_failures = propagate_failures

        for comp_id, spec in specs.items():
            self._state_classes[comp_id] = _node_state_class(spec)

    def register_specs(self, specs: dict[str, ComponentSpec]):
        """Add component specs to the graph, keeping existing nodes intact.

        Components are imported on demand, so specs arrive after the graph is
        constructed. Registering them incrementally avoids rebuilding the graph
        and losing the nodes and edges already placed on it.
        """
        for comp_id, spec in specs.items():
            if comp_id in self._state_classes:
                continue
            self._specs[comp_id] = spec
            self._state_classes[comp_id] = _node_state_class(spec)

    def add_node(self, instance_id: str, component_id: str) -> param.Parameterized:
        """Create a new node state instance."""
        spec = self._specs[component_id]
        cls = self._state_classes[component_id]
        state = cls(name=instance_id)
        self._nodes[instance_id] = state
        self._node_specs[instance_id] = spec
        self._failures[instance_id] = InputFailures()
        if spec.config_state_class is not None:
            self._config_states[instance_id] = spec.config_state_class(
                name=f"{instance_id}_config"
            )
        return state

    def remove_node(self, instance_id: str):
        """Remove a node and any edges connected to it.

        The node's state is detached from everything it was bound to, both the
        edges feeding its inputs and any references its outputs follow, so it
        stops receiving values but keeps the ones it last held.
        """
        removed = [key for key in self._edges if instance_id in (key[0], key[2])]
        edges = [edge for edge in map(self._drop_edge, removed) if edge is not None]
        for target_id, target_port in {key[2:] for key in removed}:
            if target_id == instance_id:
                continue
            self._set_failure(target_id, target_port, None)
            if not self._incoming(target_id, target_port):
                self._unskip(target_id, target_port)
            if self._is_list_input(target_id, target_port):
                self._bind_input(target_id, target_port)
            elif target_port in self._literals.get(target_id, {}):
                self._unbind_to_literal(target_id, target_port)
            else:
                # Releases the binding to the removed node but keeps its last value.
                target = self._nodes[target_id]
                setattr(target, target_port, getattr(target, target_port))

        self.clear_deferred_outputs(instance_id)
        state = self._nodes.pop(instance_id, None)
        self._failures.pop(instance_id, None)
        self._held.pop(instance_id, None)
        self._literals.pop(instance_id, None)
        self._config_states.pop(instance_id, None)
        self._node_specs.pop(instance_id, None)
        if state is not None:
            _release_refs(state)
        self._dispose_edges(edges)
        # An edge awaiting disposal keeps its source's relay, which would
        # follow the old state if a node is added again under this id.
        for source in [key for key in self._relays if key[0] == instance_id]:
            self._release_relay(source)

    def _input_port(self, target_id: str, target_port: str):
        spec = self._node_specs.get(target_id)
        if not spec:
            return None
        return next((port for port in spec.inputs if port.name == target_port), None)

    def _is_list_input(self, target_id: str, target_port: str) -> bool:
        """Return True if the target port is a List-typed multi-connection input."""
        port = self._input_port(target_id, target_port)
        return port is not None and _is_list_port(port)

    def _handles_failures(self, target_id: str, target_port: str) -> bool:
        port = self._input_port(target_id, target_port)
        return port is not None and port.handles_failures

    def _set_failure(self, node_id: str, port: str, failure: InputFailure | None):
        """Record or clear the failure held by a node's input."""
        holder = self._failures.get(node_id)
        if holder is None:
            return
        if failure is not None:
            holder.failed = {**holder.failed, port: failure}
        elif port in holder.failed:
            holder.failed = {k: v for k, v in holder.failed.items() if k != port}

    def _check_target_value(self, target_id: str, target_port: str, value):
        """Raise if the target state or the component behind it would reject *value*."""
        if value is None or is_failure(value) or is_skipped(value):
            return
        self._nodes[target_id].param[target_port]._validate(value)
        port = self._input_port(target_id, target_port)
        if port is not None and port.parameter is not None:
            from panel_flowdash.queryable import accepts_queryable_delivery, is_queryable

            if is_queryable(value) and accepts_queryable_delivery(port.parameter, port.type):
                if (reason := port.check_value(value)) is not None:
                    raise ValueError(reason)
            else:
                port.parameter._validate(value)

    def _incoming(self, target_id: str, target_port: str) -> dict[EdgeKey, Edge]:
        return self._incoming_edges.get((target_id, target_port)) or {}

    def _store_edge(self, key: EdgeKey, edge: Edge):
        if key not in self._edges:
            targets = self._successors.setdefault(key[0], {})
            targets[key[2]] = targets.get(key[2], 0) + 1
            sources = self._predecessors.setdefault(key[2], {})
            sources[key[0]] = sources.get(key[0], 0) + 1
        self._edges[key] = edge
        self._incoming_edges.setdefault(key[2:], {})[key] = edge

    def _drop_edge(self, key: EdgeKey) -> Edge | None:
        """Remove *key* from the indexes and return its edge, or None if it was not wired.

        The edge is returned rather than released here: its target may still
        be bound to it, so callers release it once the target is rebound or
        unbound.
        """
        edge = self._edges.pop(key, None)
        if edge is None:
            return None
        incoming = self._incoming_edges[key[2:]]
        del incoming[key]
        if not incoming:
            del self._incoming_edges[key[2:]]
        targets = self._successors[key[0]]
        targets[key[2]] -= 1
        if not targets[key[2]]:
            del targets[key[2]]
            if not targets:
                del self._successors[key[0]]
        sources = self._predecessors[key[2]]
        sources[key[0]] -= 1
        if not sources[key[0]]:
            del sources[key[0]]
            if not sources:
                del self._predecessors[key[2]]
        return edge

    def _dispose_edges(self, edges: list[Edge]):
        """Release edges that no input is bound to any more.

        Called only after the target input was rebound or unbound, since
        disposing an expression an input still follows would cut it off.
        """
        for edge in edges:
            edge.dispose()
        for source in {edge.source for edge in edges}:
            if not any(
                e.source == source for e in (*self._edges.values(), *self._pending_disposals)
            ):
                self._release_relay(source)

    def _relay(self, node_id: str, port: str) -> _Relay:
        """Return the relay the edges leaving *port* follow, creating it on first use.

        Each edge watching the port itself would receive a change in its own
        watcher call, so a hold could only cover one consumer at a time.
        Forwarding through one watcher lets the hold cover all of them.
        """
        entry = self._relays.get((node_id, port))
        if entry is not None:
            return entry[0]
        state = self._source_state(node_id)
        relay = _Relay(name=f"{node_id}.{port}", value=getattr(state, port))
        hold = self._hold

        def _forward(event):
            ahead = self._forwarded.pop((node_id, port), _NOT_FORWARDED)
            if event.type != "triggered" and ahead is event.new:
                return
            local = self._pass
            opened = getattr(local, "pending", None) is None
            with hold():
                if opened:
                    local.pending = {}
                try:
                    if event.type == "triggered":
                        # A trigger, e.g. after mutating a list in place, carries a
                        # value equal to the relay's, which assigning would not forward.
                        with param.discard_events(relay):
                            relay.value = event.new
                        relay.param.trigger("value")
                    else:
                        relay.value = event.new
                        if len(self._node_relays[node_id]) > 1:
                            self._forward_siblings(node_id, port)
                finally:
                    if opened:
                        try:
                            self._deliver_pending()
                        finally:
                            local.pending = None

        watcher = state.param.watch(_forward, port)
        self._relays[(node_id, port)] = (relay, partial(state.param.unwatch, watcher))
        self._node_relays.setdefault(node_id, {})[port] = relay
        return relay

    def _forward_siblings(self, node_id: str, port: str):
        """Forward the other outputs of a node that changed in the same update.

        A node setting several outputs at once has them all set before any of
        their watchers runs, so a consumer of two of them would otherwise run
        once with the first new value and the second old one.
        """
        state = self._nodes.get(node_id)
        for name, relay in self._node_relays.get(node_id, {}).items():
            if name == port or state is None:
                continue
            value = getattr(state, name, None)
            if relay.value is not value:
                self._forwarded[(node_id, name)] = value
                relay.value = value

    def _release_relay(self, source: tuple[str, str]):
        entry = self._relays.pop(source, None)
        if entry is not None:
            entry[1]()
            relays = self._node_relays.get(source[0], {})
            relays.pop(source[1], None)
            if not relays:
                self._node_relays.pop(source[0], None)
            self._forwarded.pop(source, None)

    @contextmanager
    def propagation(self) -> Iterator[None]:
        """Deliver the values reaching node inputs inside this block as one pass.

        Every value an edge carries to an input is held until the block exits,
        then each node receives all of its held values in one update, upstream
        nodes first, so a node whose inputs change together runs once with all
        of them. Values the nodes produce meanwhile join the same pass. A change
        of an output opens a pass of its own; wrap a change of several nodes at
        once, such as a refresh that runs every source again, in this block.
        Nested blocks join the outer pass.
        """
        if getattr(self._pass, "pending", None) is not None:
            yield
            return
        self._pass.pending = {}
        try:
            yield
        finally:
            try:
                with self._hold():
                    self._deliver_pending()
            finally:
                self._pass.pending = None

    def _deliver_pending(self):
        """Deliver the held input values, a node only once nothing upstream of it is held."""
        pending: dict[str, dict[str, Any]] = self._pass.pending
        delivered: dict[str, int] = {}
        while pending:
            if len(pending) == 1:
                ready = list(pending)
            else:
                blocked = self.downstream_of(pending)
                ready = [node for node in pending if node not in blocked] or list(pending)[:1]
            for node_id in ready:
                values = pending.pop(node_id)
                state = self._nodes.get(node_id)
                if state is None:
                    continue
                delivered[node_id] = count = delivered.get(node_id, 0) + 1
                if count > _MAX_DELIVERIES:
                    if self._on_error:
                        exc = RecursionError(
                            "The node keeps receiving new inputs from its own consumers."
                        )
                        for port in values:
                            self._on_error("", "", node_id, port, exc)
                    continue
                values = {
                    port: value
                    for port, value in values.items()
                    if self._incoming(node_id, port) or self._is_list_input(node_id, port)
                }
                values = self._unless_skipped(node_id, values)
                if values:
                    # Syncing keeps the inputs bound to their edges, as when
                    # param resolves the references itself.
                    with param.parameterized._syncing(state, list(values)):
                        state.param.update(values)

    def _skip(self, node_id: str, port: str, skipped: Skipped):
        """Hold the input *port* of a node on its last value because a gate closed it."""
        pending = getattr(self._pass, "pending", None)
        if pending and node_id in pending:
            pending[node_id].pop(port, None)
        holder = self._failures.get(node_id)
        if holder is not None and holder.skipped.get(port) != skipped:
            holder.skipped = {**holder.skipped, port: skipped}

    def _unskip(self, node_id: str, port: str):
        """Release an input no gate holds any more, e.g. once its edge is removed."""
        holder = self._failures.get(node_id)
        if holder is None or port not in holder.skipped:
            return
        remaining = {p: s for p, s in holder.skipped.items() if p != port}
        if not remaining:
            held = self._held.pop(node_id, {})
            state = self._nodes.get(node_id)
            if held and state is not None:
                with param.parameterized._syncing(state, list(held)):
                    state.param.update(held)
        holder.skipped = remaining

    def _unless_skipped(self, node_id: str, values: dict[str, Any]) -> dict[str, Any]:
        """Return the values a node is given now: none while an input stays skipped.

        Values for the skipped inputs reopen them; once none is skipped any
        more, the values held meanwhile are given along with them and the
        node's skip is cleared after it ran, so its consumers receive its new
        outputs rather than the ones it held.
        """
        holder = self._failures.get(node_id)
        if holder is None or not holder.skipped:
            return values
        remaining = {p: s for p, s in holder.skipped.items() if p not in values}
        if remaining:
            self._held.setdefault(node_id, {}).update(values)
            if len(remaining) != len(holder.skipped):
                holder.skipped = remaining
            return {}
        values = {**self._held.pop(node_id, {}), **values}
        state = self._nodes[node_id]
        with param.parameterized._syncing(state, list(values)):
            state.param.update(values)
        holder.skipped = {}
        return {}

    def skipped(self, instance_id: str) -> Skipped | None:
        """Return why a node is skipped, None when it is not."""
        holder = self._failures.get(instance_id)
        if holder is None or not holder.skipped:
            return None
        return next(iter(holder.skipped.values()))

    def upstream_of(self, node_id: str) -> set[str]:
        """Return every node *node_id* depends on, directly or through others."""
        seen: set[str] = set()
        queue = deque(self._predecessors.get(node_id, ()))
        while queue:
            node = queue.popleft()
            if node not in seen:
                seen.add(node)
                queue.extend(self._predecessors.get(node, ()))
        return seen

    def downstream_of(self, nodes) -> set[str]:
        """Return every node strictly downstream of any of *nodes*."""
        seen: set[str] = set()
        queue = deque(target for node in nodes for target in self._successors.get(node, ()))
        while queue:
            node = queue.popleft()
            if node not in seen:
                seen.add(node)
                queue.extend(self._successors.get(node, ()))
        return seen

    @property
    def wiring(self) -> bool:
        """Whether an edge or literal is being changed, so the inputs it sets change because of an edit."""
        return bool(self._wiring_depth)

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Defer binding list inputs until the block exits.

        Every edge into a list input rebinds it to all of its edges, so wiring
        N edges into one list input one by one costs O(N^2). Inside this block
        each list input is bound once, when the block exits, with all of its
        edges. Wiring an edge into any other input from a node downstream of a
        pending list input binds the pending inputs first, since validating
        the edge reads the value that node produces.
        """
        self._batch_depth += 1
        try:
            yield
        finally:
            self._batch_depth -= 1
            if not self._batch_depth:
                self._flush_pending_lists()

    @_rewires
    def flush_pending_lists(self, before: str | None = None):
        """Bind the pending list inputs, or only if node *before* is downstream of one.

        Inside :meth:`batch` list inputs are bound once the batch ends; this
        binds them early, e.g. to check an edge against its source's outputs.
        """
        self._flush_pending_lists(before)

    def _flush_pending_lists(self, before: str | None = None):
        """Bind the pending list inputs, or only if node *before* is downstream of one."""
        if not self._pending_lists:
            return
        if before is not None:
            pending = {target_id for target_id, _ in self._pending_lists}
            if before not in pending and before not in self.downstream_of(pending):
                return
        while self._pending_lists:
            target_id, target_port = next(iter(self._pending_lists))
            del self._pending_lists[(target_id, target_port)]
            if target_id in self._nodes:
                self._bind_input(target_id, target_port)
        disposals, self._pending_disposals = self._pending_disposals, []
        self._dispose_edges(disposals)

    def _defer_binding(
        self, target_id: str, target_port: str, error_source: tuple[str, str]
    ) -> bool:
        """Return True if an input deep down the stack should not be updated right now.

        Each hop of a chain of nodes adds a dozen or more frames to the stack of
        the update that started it, so a long enough chain would raise a
        RecursionError out of whatever set the first value and leave the rest
        of the chain stale. With an event loop running, the update continues
        from a shallow stack on the next tick instead, by re-binding the input.
        Without one it runs as deep as it safely can, then stops and is reported.
        """
        limit = sys.getrecursionlimit()
        if not _stack_deeper_than(limit // 2):
            return False
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if not _stack_deeper_than(limit - _STACK_MARGIN):
                return False
            if self._on_error:
                exc = RecursionError(
                    "The chain of connected nodes is too deep to update synchronously."
                )
                self._on_error(*error_source, target_id, target_port, exc)
            return True
        self._deferred[(target_id, target_port)] = None
        if not self._drain_scheduled:
            self._drain_scheduled = True
            param.parameterized.async_executor(self._drain_deferred)
        return True

    async def _drain_deferred(self):
        self._drain_scheduled = False
        deferred, self._deferred = list(self._deferred), {}
        # param.batch runs the watchers a cascade triggers one after another
        # instead of nested, so the rest of the chain cannot run out of stack again.
        with param.batch():
            for target_id, target_port in deferred:
                if target_id not in self._nodes:
                    continue
                incoming = self._incoming(target_id, target_port)
                is_list = self._is_list_input(target_id, target_port)
                if not (incoming or is_list):
                    continue
                # Nothing awaits this task, so an error raised here would only
                # surface as an unretrieved task exception.
                try:
                    self._bind_input(target_id, target_port)
                except Exception as exc:
                    if self._on_error:
                        source = ("", "") if is_list or not incoming else next(iter(incoming))[:2]
                        self._on_error(*source, target_id, target_port, exc)
                    else:
                        logger.exception("Failed to update input %s.%s", target_id, target_port)

    def _build_edge(self, key: EdgeKey, steps: list[Transform]) -> Edge:
        source = self._relay(key[0], key[1]).param.value
        stage = (
            param.rx(source, error_mode="propagate") if self.propagate_failures else source.rx()
        )
        chain, rest = self._conversion(key, steps)
        if chain:
            stage = stage.rx.pipe(self._run_step, _Conversion(chain, self._instance(key[0])), key)
        stages = [stage]
        for step in rest:
            stage = stage.rx.pipe(self._run_step, step, key)
            stages.append(stage)
        holder = self._failures[key[0]]
        if self.propagate_failures:
            carried = stage.rx.pipe(self._carry_failure, holder.param.failed, holder.param.skipped)
        else:
            carried = stage.rx.pipe(self._carry_skip, holder.param.skipped)
        return Edge(steps, stages, carried, source=(key[0], key[1]), converts=chain)

    def _run_step(self, value, step: Transform, key: EdgeKey):
        try:
            return step(value)
        except Exception as exc:
            if self._on_error:
                self._on_error(*key, exc)
            if self.propagate_failures:
                # The rx node turns the exception into the edge's failure.
                raise
            raise param.Skip from exc

    @staticmethod
    def _carry_failure(value, failed: dict[str, InputFailure], skipped: dict[str, Skipped]):
        """Replace *value* with the node's failure while one of its inputs holds one.

        The node presents stale data for as long as an input is failed, and every
        output is derived from its inputs, so no output can be trusted. A
        skipped node passes its skip on instead.
        """
        if failed:
            return next(iter(failed.values())).error
        return DataflowGraph._carry_skip(value, skipped)

    @staticmethod
    def _carry_skip(value, skipped: dict[str, Skipped]):
        """Replace *value* with the node's skip while a gate holds one of its inputs."""
        return next(iter(skipped.values())) if skipped else value

    @staticmethod
    def _parse(transform) -> tuple[list[Transform], str | None]:
        try:
            return parse_transform(transform), None
        except ValueError as exc:
            return [], f"Invalid transform: {error_text(exc)}"

    def _source_state(self, node_id: str) -> param.Parameterized:
        state = self.get_state(node_id)
        if state is None:
            raise KeyError(node_id)
        return state

    def _edge_value(self, key: EdgeKey, steps: list[Transform]):
        """Return the source's current value converted and run through *steps*, raising if one fails."""
        chain, steps = self._conversion(key, steps)
        value = getattr(self._source_state(key[0]), key[1], None)
        if chain:
            value = _Conversion(chain, self._instance(key[0]))(value)
        return apply_transform(steps, value)

    def _instance(self, node_id: str) -> Any:
        return self._instance_of(node_id) if self._instance_of is not None else None

    def _port_types(self, key: EdgeKey) -> tuple[str | None, str | None]:
        source_spec, target_spec = self._node_specs.get(key[0]), self._node_specs.get(key[2])
        source = (
            next((p for p in source_spec.outputs if p.name == key[1]), None)
            if source_spec
            else None
        )
        target = (
            next((p for p in target_spec.inputs if p.name == key[3]), None)
            if target_spec
            else None
        )
        return (
            source.type if source is not None else None,
            connection_type(target) if target is not None else None,
        )

    def _conversion(
        self, key: EdgeKey, steps: list[Transform]
    ) -> tuple[list[Converter], list[Transform]]:
        """Return the converters an edge runs its source's value through first, and its other steps.

        The output is converted to the type the input requires. A leading
        ``as`` step names the type instead, for an input that does not say;
        other steps work on tables, so an edge with steps carries a table,
        a Queryable where the source converts to one so the steps push down
        into it rather than fetching every row.
        """
        source_type, target_type = self._port_types(key)
        if steps and isinstance(steps[0], As):
            target_type, steps = steps[0].type, steps[1:]
        elif steps:
            target_type = "Queryable"
        chain = conversion(source_type, target_type)
        return chain or [], steps

    def edge_input(
        self,
        source_id: str,
        source_port: str,
        target_id: str,
        target_port: str,
        transform: list[dict[str, Any]] | None = None,
    ) -> Any:
        """Return the value the steps of an edge receive: the output converted to what it carries.

        Raises if the conversion does not fit the current value.
        """
        key = (source_id, source_port, target_id, target_port)
        chain, _ = self._conversion(key, parse_transform(transform))
        value = getattr(self._source_state(source_id), source_port, None)
        return _Conversion(chain, self._instance(source_id))(value) if chain else value

    def edge_conversion(
        self, source_id: str, source_port: str, target_id: str, target_port: str
    ) -> list[Converter]:
        """Return the converters a wired edge runs its source's value through, empty if none."""
        edge = self._edges.get((source_id, source_port, target_id, target_port))
        return list(edge.converts) if edge is not None else []

    def _bind_input(self, target_id: str, target_port: str, skip_initial_none: bool = False):
        """Bind an input port to the expressions of every edge feeding it.

        A list input collects the non-None values of all its edges; any other
        input follows its single edge. A list input left without edges is reset
        to empty, which also releases its previous binding.
        """
        target = self._nodes[target_id]
        incoming = self._incoming(target_id, target_port)
        is_list = self._is_list_input(target_id, target_port)
        if is_list and not incoming:
            if target_port in self._literals.get(target_id, {}):
                self._unbind_to_literal(target_id, target_port)
            else:
                setattr(target, target_port, [])
            return

        error_source = ("", "") if is_list else next(iter(incoming))[:2]
        first_call = [skip_initial_none]
        keys = list(incoming)
        binding = [True]

        def _guard(*values):
            initial = bool(first_call) and first_call.pop()
            failure = next(
                ((key, v) for key, v in zip(keys, values, strict=True) if is_failure(v)),
                None,
            )
            if is_list:
                present = [v for v in values if v is not None]
                value = [v for v in present if not is_skipped(v)]
                # A list input is skipped only when every member is: one open
                # branch is enough, which is how "Any of" gives OR.
                if present and not value and failure is None:
                    self._skip(target_id, target_port, present[0])
                    raise param.Skip
            else:
                value = values[0]
            if failure is None and initial and value is None:
                raise param.Skip
            if is_skipped(value):
                self._skip(target_id, target_port, value)
                raise param.Skip
            # A failure travels down a chain like any value, so it is deferred too.
            if self._defer_binding(target_id, target_port, error_source):
                raise param.Skip
            if failure is not None:
                value = self._receive_failure(target_id, target_port, *failure)
            else:
                try:
                    self._check_target_value(target_id, target_port, value)
                except Exception as exc:
                    if self._on_error:
                        self._on_error(*error_source, target_id, target_port, exc)
                    raise param.Skip from exc
                self._set_failure(target_id, target_port, None)
            pending = None if binding else getattr(self._pass, "pending", None)
            if pending is None:
                if self._unless_skipped_now(target_id, target_port, value):
                    raise param.Skip
                return value
            pending.setdefault(target_id, {})[target_port] = value
            raise param.Skip

        # Set on the instance's own copy of the param, so states this graph did
        # not build can be wired too.
        target.param[target_port].allow_refs = True
        exprs = (e.expr for e in incoming.values())
        # Without process_failures param skips the call instead of handing the guard a failure.
        try:
            setattr(
                target,
                target_port,
                param.bind(_guard, *exprs, process_failures=self.propagate_failures),
            )
        finally:
            binding.clear()

    def _unless_skipped_now(self, target_id: str, target_port: str, value) -> bool:
        """Outside a pass, hold *value* if the node stays skipped; return whether it was held."""
        holder = self._failures.get(target_id)
        if holder is None or not holder.skipped:
            return False
        remaining = {p: s for p, s in holder.skipped.items() if p != target_port}
        if remaining:
            self._held.setdefault(target_id, {})[target_port] = value
            holder.skipped = remaining
            return True
        held = self._held.pop(target_id, {})
        held.pop(target_port, None)
        if held:
            state = self._nodes[target_id]
            with param.parameterized._syncing(state, list(held)):
                state.param.update(held)
        holder.skipped = {}
        return False

    def _receive_failure(self, target_id: str, target_port: str, key: EdgeKey, error):
        """Hand a failure to an input that handles it, or hold it for the node otherwise.

        A list input fails as a whole: showing the members that still work would
        pass off a partial result as the full one.
        """
        if self._handles_failures(target_id, target_port):
            return error
        self._set_failure(target_id, target_port, InputFailure(key[0], key[1], error))
        raise param.Skip

    def validate_connection(
        self,
        source_id: str,
        source_port: str,
        target_id: str,
        target_port: str,
        transform: list[dict[str, Any]] | None = None,
        *,
        types: bool = True,
    ) -> str | None:
        """Return a rejection reason without changing graph state, or None if allowed.

        With *types* False the ports' types and the value the edge would carry
        are not checked, only the wiring rules: ports that exist, a free
        input, no duplicate and no cycle.
        """
        source_spec = self._node_specs.get(source_id)
        target_spec = self._node_specs.get(target_id)
        if source_id not in self._nodes or target_id not in self._nodes:
            return "Source or target node not found."
        if not source_spec or not any(port.name == source_port for port in source_spec.outputs):
            return f"Output port '{source_port}' does not exist on source node."
        if not target_spec or not any(port.name == target_port for port in target_spec.inputs):
            return f"Input port '{target_port}' does not exist on target node."

        if (source_id, source_port, target_id, target_port) in self._edges:
            return "Connection already exists."
        is_list = self._is_list_input(target_id, target_port)
        if not is_list and self._incoming(target_id, target_port):
            return f"Input '{target_port}' already has a connection. Disconnect it first."

        if self._would_create_cycle(source_id, target_id):
            return "Connection rejected: would create a cycle."

        steps, error = self._parse(transform)
        if error:
            return error
        if not types:
            return None
        # A transform changes what the edge carries, so the declared output type
        # no longer applies and only the transformed value can be checked.
        if not steps:
            error = self._check_type_compatibility(
                source_spec, source_port, target_spec, target_port
            )
            if error:
                return error
        # Untyped outputs pass the static check, so test what they hold now.
        try:
            value = self._edge_value((source_id, source_port, target_id, target_port), steps)
        except Exception as exc:
            # A list input fails as a whole, so an edge whose transform fails
            # on this value is wired and the failure reaches the input like any
            # later one. A step that cannot take this kind of value never will.
            if is_list and not isinstance(exc, (StepInputError, _ConversionError)):
                return None
            if isinstance(exc, _ConversionError):
                return f"Input '{target_port}' cannot take the current value of '{source_port}': {exc}"
            return f"Transform fails on the current value of '{source_port}': {error_text(exc)}"
        port = next(p for p in target_spec.inputs if p.name == target_port)
        reason = _check_item(port, value) if is_list else port.check_value(value)
        if reason:
            return f"Input '{target_port}' rejects the current value of '{source_port}': {reason}"
        return None

    @_rewires
    def add_edge(
        self,
        source_id: str,
        source_port: str,
        target_id: str,
        target_port: str,
        transform: list[dict[str, Any]] | None = None,
    ) -> bool | str:
        """Wire an edge, returning True on success or a rejection reason.

        Parameters
        ----------
        transform
            Steps applied to every value carried along the edge, each a dict
            naming an ``op`` from :data:`panel_flowdash.transforms.TRANSFORMS`
            plus its arguments.
        """
        if not self._is_list_input(target_id, target_port):
            self._flush_pending_lists(source_id)
        error = self.validate_connection(source_id, source_port, target_id, target_port, transform)
        if error is not None:
            return error
        key = (source_id, source_port, target_id, target_port)
        return self._wire(key, parse_transform(transform))

    @_rewires
    def set_edge_transform(
        self,
        source_id: str,
        source_port: str,
        target_id: str,
        target_port: str,
        transform: list[dict[str, Any]] | None,
    ) -> bool | str:
        """Replace the transform of an existing edge, returning True or a rejection reason.

        A rejected transform leaves the edge on its previous one.
        """
        key = (source_id, source_port, target_id, target_port)
        if key not in self._edges:
            return "Edge not found."
        steps, error = self._parse(transform)
        if error:
            return error
        return self._wire(key, steps)

    def _wire(self, key: EdgeKey, steps: list[Transform]) -> bool | str:
        _, _, target_id, target_port = key
        is_list = self._is_list_input(target_id, target_port)
        if not is_list:
            self._flush_pending_lists(key[0])
            # A connection whose first value is rejected would sit wired but
            # broken, so refuse it instead.
            try:
                self._check_target_value(target_id, target_port, self._edge_value(key, steps))
            except Exception as exc:
                return f"Connection rejected: {error_text(exc)}"

        previous = self._edges.get(key)
        self._store_edge(key, self._build_edge(key, steps))
        if is_list and self._batch_depth:
            self._pending_lists[(target_id, target_port)] = None
            if previous is not None:
                self._pending_disposals.append(previous)
            return True
        # An output nothing has set yet should not wipe the input's default.
        self._bind_input(target_id, target_port, skip_initial_none=not is_list)
        if previous is not None:
            self._dispose_edges([previous])
        return True

    def _would_create_cycle(self, source_id: str, target_id: str) -> bool:
        """Return True if adding an edge from source to target would create a cycle."""
        if source_id == target_id:
            return True
        successors = self._successors
        visited = set()
        queue = deque([target_id])
        while queue:
            node = queue.popleft()
            if node == source_id:
                return True
            if node in visited:
                continue
            visited.add(node)
            queue.extend(successors.get(node, []))
        return False

    def _check_type_compatibility(
        self,
        source_spec: ComponentSpec,
        source_port: str,
        target_spec: ComponentSpec,
        target_port: str,
    ) -> str | None:
        """Return an error message if types are incompatible, None if OK."""
        source_type = None
        for port in source_spec.outputs:
            if port.name == source_port:
                source_type = port.type
                break

        target_type = None
        for port in target_spec.inputs:
            if port.name == target_port:
                target_type = connection_type(port)
                break

        if conversion(source_type, target_type) is not None:
            return None

        return (
            f"Type mismatch: output '{source_port}' produces '{source_type}' "
            f"but input '{target_port}' expects '{target_type}'."
        )

    @_rewires
    def remove_edge(self, source_id: str, source_port: str, target_id: str, target_port: str):
        """Remove an edge and reset the target input to its literal or its default, see `_default`."""
        edge = self._drop_edge((source_id, source_port, target_id, target_port))
        self._set_failure(target_id, target_port, None)
        if not self._incoming(target_id, target_port):
            self._unskip(target_id, target_port)
        target_state = self._nodes.get(target_id)
        if target_state is not None and hasattr(target_state, target_port):
            if self._is_list_input(target_id, target_port):
                self._bind_input(target_id, target_port)
            elif target_port in self._literals.get(target_id, {}):
                self._unbind_to_literal(target_id, target_port)
            else:
                setattr(target_state, target_port, self._default(target_id, target_port))
        if edge is not None:
            self._dispose_edges([edge])

    def _unbind_to_literal(self, instance_id: str, port: str):
        setattr(self._nodes[instance_id], port, copy.deepcopy(self._literals[instance_id][port]))

    def is_wired(self, instance_id: str, port: str) -> bool:
        """Whether an edge feeds the input *port* of a node."""
        return bool(self._incoming(instance_id, port))

    def literals(self, instance_id: str) -> dict[str, Any]:
        """Return a copy of the literal values set on a node's inputs, by port."""
        return copy.deepcopy(self._literals.get(instance_id, {}))

    @_rewires
    def set_literal(self, instance_id: str, port: str, value: Any):
        """Give the input *port* of a node a literal value, used while no edge feeds it.

        The value is checked against the input first, except for the options
        of a Selector, which a component may set once it runs, e.g. from its
        data; a wired input keeps the value of its edge and takes the literal
        once the edge is removed.

        Raises
        ------
        ValueError
            If the input does not exist, cannot hold a literal or rejects *value*.
        """
        input_port = self._input_port(instance_id, port)
        if input_port is None or instance_id not in self._nodes:
            raise ValueError(f"'{instance_id}' has no input '{port}'.")
        if (reason := check_literal(input_port, value, options=False)) is not None:
            raise ValueError(reason)
        value = port_literal(input_port, copy.deepcopy(value))
        self._literals.setdefault(instance_id, {})[port] = value
        if not self._incoming(instance_id, port):
            self._unbind_to_literal(instance_id, port)

    @_rewires
    def clear_literal(self, instance_id: str, port: str):
        """Remove the literal value of an input; an unwired input goes back to its default.

        That is the port's default, or for a port without one the default of
        the component's Parameter, the value the component had before.
        """
        literals = self._literals.get(instance_id, {})
        if literals.pop(port, _NO_LITERAL) is _NO_LITERAL:
            return
        if not literals:
            self._literals.pop(instance_id, None)
        if self._incoming(instance_id, port):
            return
        if self._is_list_input(instance_id, port):
            self._bind_input(instance_id, port)
            return
        setattr(self._nodes[instance_id], port, self._default(instance_id, port))

    def _default(self, instance_id: str, port: str) -> Any:
        """Return a copy of the value an unwired input without a literal goes back to.

        That is the port's default, or for a port without one the default of
        the component's Parameter, the value the component had before.
        """
        input_port = self._input_port(instance_id, port)
        if input_port is None:
            return None
        default = input_port.default
        if default is None and input_port.parameter is not None:
            default = input_port.parameter.default
        return copy.deepcopy(default)

    def defer_outputs(self, instance_id: str, bind: Callable[[], None]):
        """Wait to bind a hidden node's outputs until a consumer asks for them."""
        self._deferred_outputs[instance_id] = bind

    def clear_deferred_outputs(self, instance_id: str):
        """Discard the binding when a component is detached, even if its node stays."""
        self._deferred_outputs.pop(instance_id, None)

    def start_outputs(self):
        """Start all remaining outputs, e.g. for previews on the canvas."""
        for instance_id in list(self._deferred_outputs):
            self.get_state(instance_id)

    def get_state(self, instance_id: str, *, outputs: bool = True) -> param.Parameterized | None:
        """Get a node's state. Input-only observers can leave its outputs dormant."""
        if outputs and (bind := self._deferred_outputs.pop(instance_id, None)):
            bind()
        return self._nodes.get(instance_id)

    def get_failures(self, instance_id: str) -> InputFailures | None:
        """Get the failures held by a node's inputs, if the node exists."""
        return self._failures.get(instance_id)

    def get_config_state(self, instance_id: str) -> param.Parameterized | None:
        """Get the config state instance for a node, if it has config."""
        return self._config_states.get(instance_id)

    def get_edge_expression(
        self,
        source_id: str,
        source_port: str,
        target_id: str,
        target_port: str,
        stage: int = -1,
    ) -> param.rx | None:
        """Return the reactive expression carrying values along an edge, if it is wired.

        Parameters
        ----------
        stage
            Number of transform steps applied: 0 is the source port's own value.
            The default -1 is what the target receives, which with
            ``propagate_failures`` is the failure of the source node while one
            of its inputs holds one.
        """
        edge = self._edges.get((source_id, source_port, target_id, target_port))
        if edge is None:
            return None
        return edge.expr if stage == -1 else edge.stages[stage]

    def get_edge_transform(
        self, source_id: str, source_port: str, target_id: str, target_port: str
    ) -> list[dict[str, Any]] | None:
        """Return the transform steps of an edge as stored, or None if it is not wired."""
        edge = self._edges.get((source_id, source_port, target_id, target_port))
        return None if edge is None else [step.to_dict() for step in edge.steps]

    @property
    def edges(self) -> list[dict[str, Any]]:
        """All current edges."""
        return [
            {
                "source": src,
                "source_port": src_port,
                "target": tgt,
                "target_port": tgt_port,
                "transform": [step.to_dict() for step in edge.steps],
            }
            for (src, src_port, tgt, tgt_port), edge in self._edges.items()
        ]

    @property
    def node_ids(self) -> list[str]:
        """All current node instance IDs."""
        return list(self._nodes.keys())
