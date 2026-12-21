"""What FlowDash does around each tool call on the open asset, for its own tools and an extension's.

Needs the ``panel-flowdash[agent]`` extra.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import functools
import inspect
import json
import logging
import typing as t
import weakref
from collections.abc import Collection

from panel_agents import current_run_id
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ToolReturn

from panel_flowdash.turns import agent_edits
from panel_flowdash.value_text import error_text

from .ops import NotApplied, NothingChanged, OperationError, OutputUnavailable
from .steps import NOT_APPLIED, NOT_AVAILABLE, REFUSED

if t.TYPE_CHECKING:
    from .tools import FlowDashDeps

logger = logging.getLogger(__name__)

# Operations that change more than asked keep one call's rollback and notes at a time
# (begin_call ... abort_call or take_notes), so calls on them take turns, also a read
# the model calls alongside an edit. Each lock is held only for the call's own work.
_CALL_LOCKS: weakref.WeakKeyDictionary[t.Any, asyncio.Lock] = weakref.WeakKeyDictionary()
# The call each such operation is running, and the calls this task is inside: a call made
# inside another on the same operation, also from a task it started, neither waits on it nor
# starts a call of its own, so the outer call keeps its rollback and notes and takes back the
# inner call's changes with its own.
_ACTIVE: weakref.WeakKeyDictionary[t.Any, object] = weakref.WeakKeyDictionary()
_IN_CALL: contextvars.ContextVar[frozenset[object]] = contextvars.ContextVar(
    "flowdash_in_call", default=frozenset()
)


class ToolText(str):
    """A tool's message to the model, carrying what it found as :attr:`data` too.

    A tool call reads it as the text it is. Code mode hands a script
    ``{"message": text, **data}`` instead, see :mod:`panel_flowdash.agent.code_mode`.
    """

    data: dict[str, t.Any]

    def __new__(cls, text: str, **data: t.Any):
        self = super().__new__(cls, text)
        self.data = data
        return self

    def __add__(self, other: str) -> ToolText:
        """Append to the message, keeping the data."""
        return ToolText(str(self) + other, **self.data)


def retext(original: t.Any, text: str) -> str:
    """Return *text*, keeping the data of *original* when it is a :class:`ToolText`."""
    return ToolText(text, **original.data) if isinstance(original, ToolText) else text


async def run_tool_call(
    deps: FlowDashDeps,
    call: t.Callable[[], t.Any],
    *,
    run_id: str | None = None,
    lock: bool = False,
    listen: bool = False,
    repin: bool = False,
) -> t.Any:
    """Run *call*, a tool's work on ``deps.ops``, as FlowDash runs its dashboard tools.

    - A request whose user moved to another dashboard is refused
      (``deps.check_pin``). With *lock*, the call first waits for another
      request's edits of the dashboard to end (``deps.wait_to_edit``) and
      checks the pin again, since the user may have moved while it waited.
    - Operations that change more than asked, e.g. ``ExplorationOps``
      copying an earlier answer's node to change it, take that back when the
      call fails or is cancelled (``abort_call``) and report it when it
      succeeds (``take_notes``), also in a ``ToolReturn``. Calls on such
      operations take turns, also those the model makes in parallel, so one
      call's failure takes back only its own changes. A call made inside
      another on the same operations, e.g. a read the handler awaits, belongs
      to the outer call: it neither waits for it nor starts a call of its own,
      and the outer call's failure takes back its changes too.
    - The edits count as the agent's, in the turn of its run, and the edit
      history is flushed after every call.
    - With *listen*, ``deps.edit_listeners`` hear the dashboard before and
      after a call that succeeded; one that fails is logged.
    - With *repin*, the pin moves to the dashboard open after the call, for a
      call that opens another, e.g. open_dashboard.
    - A ``PermissionError`` is reported as "Refused: ...", and a request
      asking again cannot fix (``NotApplied``), an output not available yet
      (``OutputUnavailable``) and a change to what is already so
      (``NothingChanged``) are reported too, so they do not use up the
      tool's retries. Any other ``OperationError`` is a mistake the model is
      asked to fix (``ModelRetry``).

    Parameters
    ----------
    deps
        The run's ``FlowDashDeps``.
    call
        Called without arguments; its result, awaited if need be, is the tool's.
    run_id
        The run of the tool call, ``ctx.run_id``. Without
        ``deps.start_request``, a request is pinned to the dashboard open
        when its run first calls a tool, so pass it; when omitted, the call
        belongs to the run already pinned.
    lock, listen, repin
        The call's policy, see above. A tool that changes the dashboard
        takes *lock* and *listen*, and is registered with
        ``sequential=True`` so it does not run alongside the model's other
        calls of the step.
    """
    # Without the caller's run, the call belongs to the run the pin already has, so it neither
    # resets that pin nor clears its refusal; the same identity is checked again after waiting.
    pin = run_id if run_id is not None else deps._run_id
    refusal = deps.check_pin(pin)
    if refusal is not None:
        return refusal
    run = current_run_id() or pin
    if lock:
        refusal = await deps.wait_to_edit(run)
        if refusal is None:
            refusal = deps.check_pin(pin)
        if refusal is not None:
            return refusal
    ops = deps.ops
    if getattr(ops, "begin_call", None) is None:
        return await _call(deps, ops, call, run, listen, repin, own=True)
    if _ACTIVE.get(ops) in _IN_CALL.get():
        return await _call(deps, ops, call, run, listen, repin, own=False)
    async with _CALL_LOCKS.setdefault(ops, asyncio.Lock()):
        # The user may have moved while the call waited for another to end.
        refusal = deps.check_pin(pin)
        if refusal is not None:
            return refusal
        token = _ACTIVE[ops] = object()
        entered = _IN_CALL.set(_IN_CALL.get() | {token})
        try:
            return await _call(deps, ops, call, run, listen, repin, own=True)
        finally:
            _IN_CALL.reset(entered)
            del _ACTIVE[ops]


async def _call(
    deps: FlowDashDeps,
    ops: t.Any,
    call: t.Callable[[], t.Any],
    run: str | None,
    listen: bool,
    repin: bool,
    own: bool,
) -> t.Any:
    begin = abort = take_notes = None
    if own:
        begin, abort = getattr(ops, "begin_call", None), getattr(ops, "abort_call", None)
        take_notes = getattr(ops, "take_notes", None)
    if begin is not None:
        begin()
    listen = listen and bool(deps.edit_listeners)
    before = _snapshot(ops) if listen else None
    try:
        with agent_edits(run, deps.question):
            try:
                result = call()
                if inspect.isawaitable(result):
                    result = await result
            except BaseException:
                if abort is not None:
                    abort()
                raise
    except NotApplied as exc:
        return f"{NOT_APPLIED} {error_text(exc)}"
    except OperationError as exc:
        raise ModelRetry(error_text(exc)) from exc
    except PermissionError as exc:
        return f"{REFUSED} {error_text(exc)}"
    except (OutputUnavailable, NothingChanged) as exc:
        prefix = f"{NOT_AVAILABLE} " if isinstance(exc, OutputUnavailable) else ""
        return f"{prefix}{error_text(exc)}"
    finally:
        ops.editor.edit_history.flush()
    notes = take_notes() if take_notes is not None else None
    if notes:
        result = _noted(result, notes)
    if repin:
        deps.repin()
    after = _snapshot(ops) if listen else None
    if after is not None:
        for listener in list(deps.edit_listeners):
            try:
                listener(before, after)
            except Exception:
                logger.exception("An edit listener failed")
    return result


def guarded(
    func: t.Callable[..., t.Any], *, lock: bool = False, listen: bool = False, repin: bool = False
) -> t.Callable[..., t.Awaitable[t.Any]]:
    """Return tool function *func*, which takes the ``RunContext`` first, run by :func:`run_tool_call`.

    Add the result to a toolset as *func* would be; one that changes the
    dashboard runs on its own, e.g.
    ``toolset.add_function(guarded(add_chart, lock=True, listen=True), takes_ctx=True,
    sequential=True)``.
    """

    @functools.wraps(func)
    async def wrapper(ctx: RunContext[FlowDashDeps], *args: t.Any, **kwargs: t.Any) -> t.Any:
        return await run_tool_call(
            ctx.deps,
            lambda: func(ctx, *args, **kwargs),
            run_id=ctx.run_id,
            lock=lock,
            listen=listen,
            repin=repin,
        )

    return wrapper


class DashboardToolCalls(AbstractCapability[t.Any]):
    """Run an extension's tools on the open asset as FlowDash runs its dashboard tools.

    Every call of a tool in *tools* or *editing* goes through
    :func:`run_tool_call`; those in *editing*, which change the dashboard,
    with ``lock`` and ``listen``, and each on its own rather than alongside
    the model's other calls of the step. Other tools run as they are. Pass it in
    ``create_agent(capabilities=[...])``.

    Parameters
    ----------
    tools
        The names of the tools that read or change the open asset.
    editing
        Those that change it, which need not be repeated in *tools*.

    Raises
    ------
    ValueError
        If a name is one of FlowDash's own dashboard tools, which already run this way.
    """

    def __init__(self, tools: Collection[str], editing: Collection[str] = ()):
        from .tools import TOOLS

        if isinstance(tools, str) or isinstance(editing, str):
            raise TypeError("tools and editing must be collections of tool names, not a string.")
        self.editing = frozenset(editing)
        self.tools = frozenset(tools) | self.editing
        own = sorted(self.tools.intersection(func.__name__ for func in TOOLS))
        if own:
            raise ValueError(
                f"{', '.join(own)} already run as FlowDash's dashboard tools; "
                "name only your own tools."
            )

    async def prepare_tools(self, ctx, tool_defs):
        return [
            dataclasses.replace(tool_def, sequential=True)
            if tool_def.name in self.editing and not tool_def.sequential
            else tool_def
            for tool_def in tool_defs
        ]

    async def wrap_tool_execute(self, ctx, *, call, tool_def, args, handler):
        if tool_def.name not in self.tools:
            return await handler(args)
        editing = tool_def.name in self.editing
        return await run_tool_call(
            ctx.deps, lambda: handler(args), run_id=ctx.run_id, lock=editing, listen=editing
        )


def _noted(result: t.Any, notes: str) -> t.Any:
    """Append *notes* to the text the model reads of *result*, keeping a ``ToolReturn``'s artifacts."""
    if isinstance(result, ToolReturn):
        return dataclasses.replace(result, return_value=_noted(result.return_value, notes))
    return retext(result, f"{text_of(result)} {notes}")


def text_of(value: t.Any) -> str:
    """Return a tool result as the text the model reads, JSON unless it is a string."""
    return value if isinstance(value, str) else json.dumps(value, default=str, indent=1)


def _snapshot(ops: t.Any) -> str | None:
    try:
        return ops.get_dashboard()
    except (OperationError, PermissionError):
        return None
