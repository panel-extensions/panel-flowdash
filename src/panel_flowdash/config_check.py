"""Run a component's ``check_config`` hook against the config a node is about to get.

A component declares the hook with ``@register(check_config=check)``. It is
called as ``check(config, inputs)``, sync or async, where ``config`` is the
node's whole effective config with the proposed change applied and ``inputs``
holds the node's input values that are set and not failed, with any literal
values the change sets on unconnected inputs, see :func:`planned_inputs`. It returns
``None``, a string or an iterable of strings, each non-empty string a problem;
it may also raise ``ValueError`` with the problem as its message. A
:class:`CheckWarning` in place of a string, alone or in the list, is a warning
instead: the change is applied, and the warning shown with it. A
:class:`CheckDiagnostic` is a problem that also says which field and where in
its text it lies, so a code editor can mark the line. Any other result or
exception is logged and counts as a failed check.

A sync check runs in a worker thread of this module's own pool, so a check
that hangs past its timeout cannot use up the event loop's default executor.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import copy
import inspect
import logging
import threading
import typing as t
import weakref
from collections.abc import Callable, Iterable, Mapping
from types import MappingProxyType, SimpleNamespace

from panel_flowdash._threads import SharedThreadPool
from panel_flowdash.input_literals import port_literal
from panel_flowdash.util import is_failure
from panel_flowdash.value_text import error_text

if t.TYPE_CHECKING:
    from panel_flowdash.component_spec import ComponentSpec
    from panel_flowdash.editor import FlowDash

logger = logging.getLogger("panel_flowdash")

# Seconds a check may take before its config is refused as unchecked.
CHECK_TIMEOUT = 10.0


def default_config(spec: ComponentSpec) -> dict[str, t.Any]:
    """Return the config a newly placed node of *spec* starts with."""
    cls = spec.config_state_class
    if cls is not None:
        return {
            name: copy.deepcopy(p.default)
            for name, p in cls.param.objects("existing").items()
            if name != "name"
        }
    return {f.name: copy.deepcopy(f.default) for f in spec.config}


def effective_config(
    spec: ComponentSpec,
    base: t.Mapping[str, t.Any] | None = None,
    patch: t.Mapping[str, t.Any] | None = None,
) -> dict[str, t.Any]:
    """Merge *patch* over *base* over the defaults, with former field names resolved."""
    config = default_config(spec)
    for overlay in (base or {}, patch or {}):
        for key, value in overlay.items():
            config[spec.resolve_name(key)] = value
    return config


def node_config(editor: FlowDash, instance_id: str, spec: ComponentSpec) -> dict[str, t.Any]:
    """Return the effective config of a placed node."""
    state = editor._dataflow_graph.get_config_state(instance_id)
    if state is None:
        item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), {})
        return effective_config(spec, item.get("config"))
    return {name: getattr(state, name) for name in state.param if name != "name"}


def node_inputs(editor: FlowDash, instance_id: str, spec: ComponentSpec) -> dict[str, t.Any]:
    """Return a placed node's input values, leaving out unset and failed ones."""
    graph = editor._dataflow_graph
    state = graph.get_state(instance_id)
    if state is None:
        return {}
    failures = graph.get_failures(instance_id)
    failed = failures.failed if failures is not None else {}
    inputs = {}
    for port in spec.inputs:
        if port.name in failed or port.name not in state.param:
            continue
        value = getattr(state, port.name)
        if value is None or is_failure(value):
            continue
        inputs[port.name] = value
    return inputs


def planned_inputs(
    editor: FlowDash,
    instance_id: str,
    spec: ComponentSpec,
    literals: t.Mapping[str, t.Any] | None = None,
) -> dict[str, t.Any]:
    """Return a placed node's input values as they will be once *literals* are set.

    *literals* holds new literal values of inputs, by port name or a former
    one, None removing one, as :meth:`FlowDash.set_input_values` takes them.
    A connected input keeps the value of its connection, or stays out when
    that failed, since a connection wins over a literal; an unconnected one
    takes its new literal. Removing a literal sets an unconnected input back
    to what :meth:`DataflowGraph.clear_literal` does, its default or an empty
    list, and leaves an input without a literal as it is. The other inputs
    are those of :func:`node_inputs`.
    """
    inputs = node_inputs(editor, instance_id, spec)
    graph = editor._dataflow_graph
    state = graph.get_state(instance_id)
    if not literals or state is None:
        return inputs
    ports = {p.name: p for p in spec.inputs}
    current = graph.literals(instance_id)
    resolved = {spec.resolve_name(key): value for key, value in literals.items()}
    for name, value in resolved.items():
        port = ports.get(name)
        if port is None or name not in state.param or graph.is_wired(instance_id, name):
            continue
        if value is not None:
            value = port_literal(port, copy.deepcopy(value))
        elif name not in current:
            continue
        elif graph._is_list_input(instance_id, name):
            value = []
        else:
            value = graph._default(instance_id, name)
        if value is None:
            inputs.pop(name, None)
        else:
            inputs[name] = value
    return inputs


def _instantiating():
    # Imported late: the editor imports the inspector, which imports this module.
    from panel_flowdash.editor import _INSTANTIATING

    return _INSTANTIATING


# How many sync checks, and async checks called from sync code, run at once.
# They run on a pool of this many threads of their own, created on the first
# check, so set it before then. A check waits for a free thread at most its
# timeout, and its timeout only starts once it runs.
CHECK_WORKERS = 8

_POOL: concurrent.futures.ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()


def _executor() -> concurrent.futures.ThreadPoolExecutor:
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = SharedThreadPool(
                max_workers=CHECK_WORKERS, thread_name_prefix="flowdash-config-check"
            )
        return _POOL


class CheckWarning(str):
    """A message a config check returns that does not refuse the config.

    Return it in place of a problem string, alone or in the list of problems,
    for something the check could not verify, e.g. a query whose probe timed
    out. The config is applied all the same, and the warning shown with it.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        """Show it as a warning, not a plain string."""
        return f"CheckWarning({str.__repr__(self)})"


class CheckDiagnostic(str):
    """A problem a config check returns with the field and the place in its text it concerns.

    It is a ``str``, the message, so a list of diagnostics is still a list of
    problems. Lines and columns count from 1, and *end_column* is the column
    just past the problem, so ``column=5, end_column=9`` covers four
    characters. *suggestion* is a replacement for that text, if the check
    knows one.

    Parameters
    ----------
    message
        What is wrong.
    field
        The config field the problem is in, e.g. ``"sql"``.
    line, column, end_column
        Where in the field's text the problem is.
    suggestion
        Text that would fix it.
    """

    def __new__(
        cls,
        message: str,
        *,
        field: str | None = None,
        line: int | None = None,
        column: int | None = None,
        end_column: int | None = None,
        suggestion: str | None = None,
    ) -> CheckDiagnostic:
        """Make the message carry its position."""
        diagnostic = super().__new__(cls, message)
        diagnostic.field = field
        diagnostic.line = line
        diagnostic.column = column
        diagnostic.end_column = end_column
        diagnostic.suggestion = suggestion
        return diagnostic

    def __repr__(self) -> str:
        """Show the position too."""
        extra = "".join(
            f", {name}={getattr(self, name)!r}"
            for name in ("field", "line", "column", "end_column", "suggestion")
            if getattr(self, name) is not None
        )
        return f"CheckDiagnostic({str.__repr__(self)}{extra})"


def _positive(value: t.Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def diagnostic(problem: str) -> CheckDiagnostic | None:
    """Return *problem* as a :class:`CheckDiagnostic` if it names a field or a line, else None.

    Any ``str`` with ``field``, ``line``, ``column``, ``end_column`` or
    ``suggestion`` attributes counts, so a component library may return its
    own diagnostic type. Positions that are not positive integers are dropped.
    """
    if isinstance(problem, CheckDiagnostic):
        return problem
    field = getattr(problem, "field", None)
    line = _positive(getattr(problem, "line", None))
    if not isinstance(field, str) and line is None:
        return None
    suggestion = getattr(problem, "suggestion", None)
    return CheckDiagnostic(
        str(problem),
        field=field if isinstance(field, str) else None,
        line=line,
        column=_positive(getattr(problem, "column", None)) if line else None,
        end_column=_positive(getattr(problem, "end_column", None)) if line else None,
        suggestion=suggestion if isinstance(suggestion, str) and suggestion else None,
    )


def _kept(problem: t.Any) -> str:
    """Return a check's problem as a str, keeping the field and position of a diagnostic."""
    if isinstance(problem, str):
        return diagnostic(problem) or str(problem)
    return str(problem)


class CheckResult(list):
    """The problems a config check found, a list of strings, empty when it passes.

    Its :attr:`warnings` are the :class:`CheckWarning` messages the check
    returned, which do not refuse the config. Problems that say where they
    are, see :class:`CheckDiagnostic`, are kept as diagnostics; see
    :meth:`diagnostics`.
    """

    def __init__(self, problems: Iterable[str] = (), warnings: Iterable[str] = ()):
        super().__init__(_kept(p) for p in problems)
        self.warnings: list[str] = [str(w) for w in warnings]

    def diagnostics(self, field: str | None = None) -> list[CheckDiagnostic]:
        """Return the problems that name a field or a line, those of *field* only if given.

        A problem with a line but no field is taken to be about *field*, the
        component having a single text field the check reads.
        """
        found = [p for p in self if isinstance(p, CheckDiagnostic)]
        if field is None:
            return found
        return [p for p in found if p.field == field or (p.field is None and p.line)]

    def __repr__(self) -> str:
        """Show the warnings too, which list equality ignores."""
        return f"CheckResult({list(self)!r}, warnings={self.warnings!r})"


class _TimedOut(TimeoutError):
    """The check did not finish within the time allowed."""


class _NoWorker(_TimedOut):
    """No thread was free to run the check within the time allowed."""


class _BadResult(TypeError):
    """The check returned something other than None, a string or strings."""


def _problems(result: t.Any) -> CheckResult:
    if result is None:
        return CheckResult()
    if isinstance(result, str):
        items = [result]
    elif not isinstance(result, Iterable) or isinstance(result, (Mapping, bytes)):
        raise _BadResult(type(result).__name__)
    else:
        items = list(result)
    if not all(isinstance(item, str) for item in items):
        kinds = sorted({type(item).__name__ for item in items if not isinstance(item, str)})
        raise _BadResult(f"{type(result).__name__} holding {', '.join(kinds)}")
    return CheckResult(
        [item for item in items if item and not isinstance(item, CheckWarning)],
        [item for item in items if item and isinstance(item, CheckWarning)],
    )


def _failed(spec: ComponentSpec, exc: BaseException) -> CheckResult:
    return CheckResult(_failure(spec, exc))


def _failure(spec: ComponentSpec, exc: BaseException) -> list[str]:
    if isinstance(exc, _NoWorker):
        return [
            f"The config check of '{spec.title}' could not start within the time allowed, "
            "since other checks are still running, so the config was not applied."
        ]
    if isinstance(exc, _TimedOut):
        return [
            f"The config check of '{spec.title}' did not finish within the time allowed, "
            "so the config was not applied."
        ]
    if isinstance(exc, _BadResult):
        logger.error(
            "The config check of %s returned a %s; it must return None, a string or a list "
            "of strings",
            spec.component_id,
            exc,
        )
        return [f"The config check of '{spec.title}' failed (it returned a {exc})."]
    if isinstance(exc, ValueError):
        message = exc.args[0] if len(exc.args) == 1 and isinstance(exc.args[0], str) else None
        if message and (found := diagnostic(message)) is not None:
            return [found]
        return [error_text(exc) or f"'{spec.title}' refused the config."]
    logger.error("The config check of %s failed", spec.component_id, exc_info=exc)
    return [f"The config check of '{spec.title}' failed ({type(exc).__name__})."]


def _call(check: Callable, config: dict, inputs: dict, started: t.Callable[[], None]) -> t.Any:
    """Call *check* in this thread, running an async result to completion on its own loop."""
    started()
    result = check(config, inputs)
    if inspect.isawaitable(result):

        async def finish():
            return await result

        result = asyncio.run(finish())
    return result


class DetachedDashboard:
    """What :func:`~panel_flowdash.current_dashboard` returns to a config check run against a copy of the editor.

    Validating YAML while the event loop keeps serving the session runs
    synchronous checks in worker threads, where the session may change the
    live editor meanwhile. They see this instead: the editor's ``context``
    (a read-only view of its entries when the validation started, each
    dict, list or set in it copied as the editor copies them, so neither
    side sees the other replace an entry in one), ``settings`` values,
    ``dashboard`` model, ``user`` and ``read_only``. :meth:`copy` gives each
    check its own copy of the containers, so no check sees what another
    changed in them.
    """

    def __init__(self, editor: FlowDash | DetachedDashboard):
        from panel_flowdash.editor import copy_context

        self.context = MappingProxyType(copy_context(editor.context))
        settings = editor.settings
        values = (
            vars(settings) if isinstance(settings, SimpleNamespace) else settings.param.values()
        )
        self.settings = SimpleNamespace(**{k: copy.deepcopy(v) for k, v in values.items()})
        self.dashboard = copy.deepcopy(editor.dashboard)
        self.user = editor.user
        self.read_only = editor.read_only

    def copy(self) -> DetachedDashboard:
        """Return a copy that shares no dict, list or set of the context, nor settings, with this one."""
        return DetachedDashboard(self)


async def run_hook(
    hook: Callable,
    config: t.Mapping[str, t.Any],
    inputs: t.Mapping[str, t.Any],
    *,
    editor: FlowDash | DetachedDashboard | None = None,
    timeout: float = CHECK_TIMEOUT,
) -> t.Any:
    """Call a ``hook(config, inputs)`` of a component the way checks are called and return its result.

    An async hook runs on the event loop, a sync one in a worker thread of
    this module's pool. Either kind is given *timeout* seconds, raising
    :class:`TimeoutError` if it takes longer or no worker is free in time.
    While it runs :func:`~panel_flowdash.current_dashboard` returns *editor*.
    """
    instantiating = _instantiating()
    token = instantiating.set(editor)
    try:
        if inspect.iscoroutinefunction(hook):
            future = asyncio.ensure_future(hook(dict(config), dict(inputs)))
        else:
            loop = asyncio.get_running_loop()
            running = loop.create_future()

            def started():
                loop.call_soon_threadsafe(lambda: running.done() or running.set_result(None))

            context = contextvars.copy_context()
            future = loop.run_in_executor(
                _executor(), context.run, _call, hook, dict(config), dict(inputs), started
            )
            done, _ = await asyncio.wait({running, future}, timeout=timeout)
            if not done:
                future.cancel()
                running.cancel()
                raise _NoWorker()
        done, _ = await asyncio.wait({future}, timeout=timeout)
        if not done:
            future.cancel()
            raise _TimedOut()
        return future.result()
    finally:
        instantiating.reset(token)


_STORED: contextvars.ContextVar[dict[str, t.Any] | None] = contextvars.ContextVar(
    "flowdash_stored_config", default=None
)


def stored_config() -> dict[str, t.Any] | None:
    """Return the config the node has now, while a check of a change to it runs.

    None while a node that is not placed yet is checked. A check can use it
    to refuse only what a change brings in, and to warn about values a
    dashboard already holds, so an old dashboard stays editable.
    """
    stored = _STORED.get()
    return dict(stored) if stored is not None else None


async def run_check(
    spec: ComponentSpec,
    config: t.Mapping[str, t.Any],
    inputs: t.Mapping[str, t.Any],
    *,
    editor: FlowDash | DetachedDashboard | None = None,
    timeout: float = CHECK_TIMEOUT,
    stored: t.Mapping[str, t.Any] | None = None,
) -> CheckResult:
    """Run the check of *spec* and return its problems, an empty list when it passes.

    The check is called as :func:`run_hook` calls hooks; one that takes
    longer than *timeout* counts as a problem. *stored* is the node's config
    before the change, which the check reads with :func:`stored_config`.
    """
    if spec.check_config is None:
        return CheckResult()
    token = _STORED.set(dict(stored) if stored is not None else None)
    try:
        return _problems(
            await run_hook(spec.check_config, config, inputs, editor=editor, timeout=timeout)
        )
    except Exception as exc:
        return _failed(spec, exc)
    finally:
        _STORED.reset(token)


def run_check_sync(
    spec: ComponentSpec,
    config: t.Mapping[str, t.Any],
    inputs: t.Mapping[str, t.Any],
    *,
    editor: FlowDash | None = None,
    timeout: float = CHECK_TIMEOUT,
    stored: t.Mapping[str, t.Any] | None = None,
) -> CheckResult:
    """Like :func:`run_check`, for callers that cannot await.

    The check runs in a worker thread, an async one on its own event loop
    there, and this waits for it at most *timeout* seconds once it runs,
    blocking the calling thread meanwhile, the event loop too when called on
    it.
    """
    check = spec.check_config
    if check is None:
        return CheckResult()
    instantiating = _instantiating()
    token = instantiating.set(editor)
    stored_token = _STORED.set(dict(stored) if stored is not None else None)
    try:
        context = contextvars.copy_context()
        running = threading.Event()
        future = _executor().submit(
            context.run, _call, check, dict(config), dict(inputs), running.set
        )
        if not running.wait(timeout) and future.cancel():
            raise _NoWorker()
        try:
            result = future.result(timeout)
        except TimeoutError:
            if not future.done():
                future.cancel()
                raise _TimedOut() from None
            raise
        return _problems(result)
    except Exception as exc:
        return _failed(spec, exc)
    finally:
        _STORED.reset(stored_token)
        instantiating.reset(token)


def same_config(a: t.Mapping[str, t.Any], b: t.Mapping[str, t.Any]) -> bool:
    """Whether two configs hold the same fields and equal values."""
    if a.keys() != b.keys():
        return False
    for key, value in a.items():
        other = b[key]
        if value is other:
            continue
        try:
            if not bool(value == other):
                return False
        except Exception:
            return False
    return True


def _check_args(
    editor: FlowDash,
    instance_id: str,
    patch: t.Mapping[str, t.Any] | None = None,
    literals: t.Mapping[str, t.Any] | None = None,
) -> tuple[ComponentSpec | None, dict[str, t.Any], dict[str, t.Any]]:
    """Return the spec, effective config with *patch* and inputs with *literals* of a placed node."""
    item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
    if item is None or "placeholder" in item:
        return None, {}, {}
    spec = editor._component_specs.get(item["component_id"])
    if spec is None or spec.check_config is None:
        return None, {}, {}
    config = node_config(editor, instance_id, spec)
    for key, value in (patch or {}).items():
        config[spec.resolve_name(key)] = value
    return spec, config, planned_inputs(editor, instance_id, spec, literals)


def _node_state(editor: FlowDash, instance_id: str) -> tuple | None:
    """Return what a check of a placed node reads besides upstream values, to compare.

    That is its state object, which tells it from a node placed in its place
    under the same id, and its component, config, incoming edges and input
    literals; None when it is not placed or has no check.
    """
    item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
    if item is None or "placeholder" in item:
        return None
    spec = editor._component_specs.get(item["component_id"])
    if spec is None or spec.check_config is None:
        return None
    return (
        editor._dataflow_graph.get_state(instance_id),
        item["component_id"],
        node_config(editor, instance_id, spec),
        node_wiring(editor, instance_id),
        editor._dataflow_graph.literals(instance_id),
    )


def _same_state(a: tuple | None, b: tuple | None, inputs: bool) -> bool:
    if a is None or b is None:
        return a is b
    if a[0] is not b[0] or a[1] != b[1] or not same_config(a[2], b[2]):
        return False
    return not inputs or (a[3] == b[3] and same_config(a[4], b[4]))


async def check_node(
    editor: FlowDash,
    instance_id: str,
    patch: t.Mapping[str, t.Any] | None = None,
    literals: t.Mapping[str, t.Any] | None = None,
    *,
    timeout: float = CHECK_TIMEOUT,
    attempts: int = 3,
    rewired: bool = True,
) -> CheckResult:
    """Check a placed node's config with *patch* applied, against its inputs with *literals* set.

    *literals* are new literal values of the node's inputs, see
    :func:`planned_inputs`, so a change of config and literals is checked as
    a whole. The node's component, config, edges or literals may change while
    the check runs, e.g. by another edit of the agent or the user. The check
    then runs again on the new state, so the result holds for the node the
    caller applies *patch* and *literals* to, as long as the caller applies
    them without awaiting anything first. With ``rewired=False`` only a
    change of component or config runs it again, for callers that check
    again after each change of the inputs anyway, as :func:`recheck_node`.

    A node removed, or replaced by another under the same id, is not checked
    again: the result is that of the node the check started on, and the
    caller must find out that the node is gone before applying anything.
    """
    for _ in range(attempts):
        before = _node_state(editor, instance_id)
        spec, config, inputs = _check_args(editor, instance_id, patch, literals)
        if spec is None or before is None:
            return CheckResult()
        problems = await run_check(
            spec, config, inputs, editor=editor, timeout=timeout, stored=before[2]
        )
        after = _node_state(editor, instance_id)
        if after is None or after[0] is not before[0] or _same_state(before, after, rewired):
            return problems
    return CheckResult(
        [f"The config of '{spec.title}' kept changing while it was checked; try again."]
    )


def check_node_sync(
    editor: FlowDash,
    instance_id: str,
    patch: t.Mapping[str, t.Any] | None = None,
    literals: t.Mapping[str, t.Any] | None = None,
    *,
    timeout: float = CHECK_TIMEOUT,
) -> CheckResult:
    """Like :func:`check_node`, for callers that cannot await."""
    spec, config, inputs = _check_args(editor, instance_id, patch, literals)
    if spec is None:
        return CheckResult()
    stored = node_config(editor, instance_id, spec)
    return run_check_sync(spec, config, inputs, editor=editor, timeout=timeout, stored=stored)


def node_wiring(editor: FlowDash, instance_id: str) -> tuple[tuple[t.Any, ...], ...]:
    """Return the edges into a node, with their transforms, in a comparable form."""
    return tuple(
        sorted(
            (e["target_port"], e["source"], e["source_port"], repr(e.get("transform")))
            for e in editor._dataflow_graph.edges
            if e["target"] == instance_id
        )
    )


class _Slot:
    """The check of one node running now, and the one queued to run after it."""

    __slots__ = ("loop", "patch", "queued", "running", "task")

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.running: asyncio.Future | None = None
        self.queued: asyncio.Future | None = None
        self.patch: dict[str, t.Any] = {}
        self.task: asyncio.Task | None = None


_SLOTS: weakref.WeakKeyDictionary[t.Any, dict[t.Hashable, _Slot]] = weakref.WeakKeyDictionary()


def _snapshot(editor: FlowDash, instance_id: str, patch: dict[str, t.Any]) -> tuple | None:
    spec, config, _ = _check_args(editor, instance_id, patch)
    if spec is None:
        return None
    return (
        config,
        node_wiring(editor, instance_id),
        editor._dataflow_graph.literals(instance_id),
    )


def _unchanged(before: tuple | None, after: tuple | None) -> bool:
    if before is None or after is None:
        return False
    return (
        same_config(before[0], after[0])
        and before[1] == after[1]
        and same_config(before[2], after[2])
    )


async def _drive(
    editor, instance_id: str, slots: dict, key: t.Hashable, slot: _Slot, patch: dict, timeout
):
    future = slot.running
    result: CheckResult | None = None
    read: tuple | None = None
    try:
        while True:
            state = _snapshot(editor, instance_id, patch)
            if result is None or not _unchanged(read, state):
                read = state
                try:
                    result = await check_node(
                        editor, instance_id, patch, timeout=timeout, rewired=False
                    )
                except Exception as exc:
                    logger.error("The config check of %s failed", instance_id, exc_info=exc)
                    result = CheckResult([f"The config check failed ({type(exc).__name__})."])
            if not future.done():
                future.set_result(result)
            if slot.queued is None:
                return
            future, patch = slot.queued, slot.patch
            slot.queued, slot.running = None, future
    finally:
        for pending in (slot.running, slot.queued):
            if pending is not None and not pending.done():
                pending.cancel()
        slot.running = slot.queued = None
        if slots.get(key) is slot:
            del slots[key]


async def recheck_node(
    editor: FlowDash,
    instance_id: str,
    patch: t.Mapping[str, t.Any] | None = None,
    *,
    timeout: float = CHECK_TIMEOUT,
) -> CheckResult:
    """Like :func:`check_node`, running at most one check of the node at a time.

    Meant for checks that follow a change, e.g. of the node's wiring, where
    only the latest state matters. While a check of the node runs, further
    requests wait for a single check queued after it, which uses the *patch*
    of the latest request and reads the node's config and inputs once it
    starts; all of them get its result. When the config and wiring it reads
    are those the running check read, the running check's result is reused
    instead. Checks with and without a *patch* are queued apart, each kind
    with at most one check running and one queued per node. A sync check
    that timed out holds its pool thread until it returns all the same.
    """
    loop = asyncio.get_running_loop()
    slots = _SLOTS.setdefault(editor, {})
    key = (instance_id, bool(patch))
    slot = slots.get(key)
    if slot is None or slot.loop is not loop:
        slot = slots[key] = _Slot(loop)
    patch = dict(patch or {})
    if slot.running is None:
        slot.running = future = loop.create_future()
        slot.task = loop.create_task(_drive(editor, instance_id, slots, key, slot, patch, timeout))
    else:
        slot.patch = patch
        if slot.queued is None:
            slot.queued = loop.create_future()
        future = slot.queued
    return await asyncio.shield(future)


__all__ = [
    "CHECK_TIMEOUT",
    "CheckDiagnostic",
    "CheckResult",
    "CheckWarning",
    "check_node",
    "check_node_sync",
    "diagnostic",
    "effective_config",
    "node_inputs",
    "node_wiring",
    "planned_inputs",
    "recheck_node",
    "run_check",
    "run_check_sync",
    "stored_config",
]
