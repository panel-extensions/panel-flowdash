"""Shared helpers for the app shell and the embeddable editor."""

from __future__ import annotations

import asyncio
import contextvars
import html
import inspect
import logging
import pathlib
import threading
import typing as t
import weakref
from collections import OrderedDict
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial

import panel as pn
import param
from panel.io.state import set_curdoc

from panel_flowdash.session_state import check_requirements
from panel_flowdash.ui.waiting import WaitingPlaceholder
from panel_flowdash.value_text import redact_secrets

if t.TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    from bokeh.document import Document
    from panel.viewable import Viewable

    from panel_flowdash.component_spec import InputPort

logger = logging.getLogger("panel_flowdash")

_LOG_LEVELS = {
    "success": logging.INFO,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}

ReactiveError = param.ReactiveError


@dataclass(frozen=True)
class Skipped:
    """The value a closed gate sends downstream in place of data: nothing behind it runs.

    ``reason`` is what the skipped nodes say, e.g. ``"Skipped: plausible p =
    0.32 < 0.70"``; ``report`` the line a report shows in place of a skipped
    block; ``source`` the gate's node, filled in as the skip travels.
    ``kind`` is ``"skipped"``, ``"not_chosen"`` for a branch a route did not
    take, or ``"review"`` for a branch held until a person decides.
    """

    reason: str
    report: str | None = None
    kind: str = "skipped"
    source: str | None = None

    def __str__(self) -> str:
        """Return the reason, as a node card or tile shows it."""
        return self.reason


def is_skipped(value: t.Any) -> bool:
    """Whether *value* is a :class:`Skipped`, i.e. whether a gate closed the branch it travels."""
    return isinstance(value, Skipped)


def is_failure(value: t.Any) -> bool:
    """Whether *value* is a failure carried along an edge as a ``param.ReactiveError``."""
    return isinstance(value, ReactiveError)


class ResultCache[K, V]:
    """A process-wide cache of results by key that keeps the *size* most recently used.

    A key of None names a result that must not be shared, so it reads and
    keeps nothing.
    """

    def __init__(self, size: int):
        self.size = size
        self._entries: OrderedDict[K, V] = OrderedDict()

    def __len__(self) -> int:
        """Return how many results are kept."""
        return len(self._entries)

    def get(self, key: K | None) -> V | None:
        """Return the result kept under *key*, None if there is none."""
        if key is None or (result := self._entries.get(key)) is None:
            return None
        self._entries.move_to_end(key)
        return result

    def put(self, key: K | None, result: V) -> None:
        """Keep *result* under *key*, dropping the least recently used beyond the size."""
        if key is None:
            return
        self._entries[key] = result
        self._entries.move_to_end(key)
        while len(self._entries) > self.size:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()


# One dialog per served session. Once rendered, the dialog's models reference their
# document, which would keep a weak key alive forever, so the entry is also dropped
# explicitly when the session is destroyed.
_dialogs: weakref.WeakKeyDictionary[Document, pn.ui.Dialog] = weakref.WeakKeyDictionary()
# Under threaded Panel two callbacks of one session may ask for the dialog at once.
_dialogs_lock = threading.Lock()
# The ``open`` watcher of the confirmation a dialog shows, until it is answered or replaced,
# and the function that cancels it when another dialog replaces it.
_confirmations: weakref.WeakKeyDictionary[
    pn.ui.Dialog, tuple[param.parameterized.Watcher, Callable[[], None]]
] = weakref.WeakKeyDictionary()


def is_async_gen(obj: t.Any) -> bool:
    """Whether *obj* is an async generator function, seen through decorators.

    ``param.output`` and ``functools.wraps`` return sync wrappers around async
    functions, which the plain :mod:`inspect` predicates report as sync, so
    unwrap before asking.
    """
    return inspect.isasyncgenfunction(inspect.unwrap(obj))


def is_coroutine(obj: t.Any) -> bool:
    """Whether *obj* is a coroutine function, seen through decorators."""
    return inspect.iscoroutinefunction(inspect.unwrap(obj))


def is_async(obj: t.Any) -> bool:
    """Whether *obj* is a coroutine or async generator function."""
    return is_coroutine(obj) or is_async_gen(obj)


def panel_call(app: Callable, /, **kwargs) -> Viewable:
    """Call a component callable and return a renderable view of the result.

    Sync callables are called immediately. Async ones must not be: calling them
    here would only produce an un-awaited coroutine, which ``pn.panel`` wraps as
    a string. Instead they are deferred to a zero-argument closure that Panel's
    ``ParamFunction`` awaits (or iterates, for async generators) on the event
    loop when the view is rendered.
    """
    if is_async_gen(app):

        async def view():
            async for obj in app(**kwargs):
                yield obj

        return pn.panel(view)

    if is_coroutine(app):

        async def view():
            return await app(**kwargs)

        return pn.panel(view)

    result = app(**kwargs)
    if inspect.isawaitable(result) or inspect.isasyncgen(result):
        # A sync callable that returns an awaitable, so the predicates above
        # could not have caught it. Rendering it directly would leak it
        # un-awaited, so hand it to Panel to resolve on the event loop.
        return pn.panel(_as_deferred(result))
    return pn.panel(result)


class _Stepped:
    """Await *awaitable*, running each of its synchronous steps inside ``step()``.

    A coroutine only runs between two suspensions, so wrapping every
    ``send``/``throw`` attributes exactly the code of this coroutine to the
    context, never that of other tasks interleaved at its awaits.

    `resume` builds one that carries on an already started ``__await__``
    iterator, first throwing a pending error into it. Given a *context*, every
    step runs in it, so the coroutine sees one set of context variables.
    """

    def __init__(
        self,
        awaitable,
        step: Callable[[], AbstractContextManager] = nullcontext,
        context: contextvars.Context | None = None,
    ):
        self._awaitable = awaitable
        self._step = step
        self._context = context
        self._inner = None
        self._error: BaseException | None = None
        self._started = False

    def close(self) -> None:
        """Close the wrapped coroutine unless it already started, so an unused run doesn't warn that it was never awaited."""
        if not self._started and inspect.iscoroutine(self._awaitable):
            self._awaitable.close()

    @classmethod
    def resume(
        cls, inner, error: BaseException | None = None, context: contextvars.Context | None = None
    ):
        stepped = cls(None, context=context)
        stepped._inner, stepped._error = inner, error
        return stepped

    def __await__(self):
        self._started = True
        inner = self._inner if self._inner is not None else self._awaitable.__await__()
        run = self._context.run if self._context is not None else _call
        value, error = None, self._error
        while True:
            with self._step():
                try:
                    yielded = (
                        run(inner.throw, error) if error is not None else run(inner.send, value)
                    )
                except StopIteration as stop:
                    return stop.value
            value, error = None, None
            try:
                value = yield yielded
            except GeneratorExit:
                inner.close()
                raise
            except BaseException as exc:
                error = exc


def _call(func: Callable, *args):
    return func(*args)


async def _stepped_gen(agen, step: Callable[[], AbstractContextManager]):
    """Iterate *agen*, running each of its steps inside ``step()``."""
    try:
        while True:
            try:
                item = await _Stepped(agen.__anext__(), step)
            except StopAsyncIteration:
                return
            yield item
    finally:
        await _Stepped(agen.aclose(), step)


def _stepped_result(result, step: Callable[[], AbstractContextManager]):
    """Wrap an awaitable or async generator *result* so it runs inside ``step()``."""
    if inspect.isasyncgen(result):
        return _stepped_gen(result, step)
    if inspect.isawaitable(result):
        return _Stepped(result, step)
    return result


def stepped(app: Callable, step: Callable[[], AbstractContextManager]) -> Callable:
    """Wrap a component callable so its asynchronous body runs step by step inside ``step()``.

    Both the coroutine and the async generator forms are supported and the
    wrapper keeps the form, so ``panel_call`` still defers it to render time.
    A sync callable is called as is, but an awaitable or async generator it
    returns runs inside ``step()`` too, wherever it is awaited.
    """
    if is_async_gen(app):

        async def gen_wrapper(**kwargs):
            async for item in _stepped_gen(app(**kwargs), step):
                yield item

        return gen_wrapper

    if is_coroutine(app):

        async def wrapper(**kwargs):
            return await _Stepped(app(**kwargs), step)

        return wrapper

    def sync_wrapper(**kwargs):
        return _stepped_result(app(**kwargs), step)

    return sync_wrapper


def _as_deferred(awaitable) -> Callable:
    """Wrap an already-created awaitable or async generator for ``ParamFunction``."""
    if inspect.isasyncgen(awaitable):

        async def view():
            async for obj in awaitable:
                yield obj

    else:

        async def view():
            return await awaitable

    return view


def _served(doc: Document | None) -> bool:
    return doc is not None and doc.session_context is not None


def call_locked(doc: Document | None, callback: Callable[[], t.Any]) -> None:
    """Call *callback* under *doc*'s lock, with *doc* as the current document.

    In a served session the call is a next tick callback, which Bokeh runs
    under the document's lock, so it may be scheduled from an unlocked task or
    another thread and its changes still go out in order with the session's
    own. They also go out as one message: Panel sends each change a next
    tick callback makes on its own unless the document is held. Outside a
    session *callback* is called at once.
    """
    if not _served(doc):
        callback()
        return

    def locked():
        with set_curdoc(doc), pn.io.hold(doc):
            callback()

    doc.add_next_tick_callback(locked)


# The open sessions offered a project file's models, by document: the project they
# read, its file's resolved path and how they offer the models it lists now.
_MODEL_SESSIONS: weakref.WeakKeyDictionary[
    Document, tuple[t.Any, str | None, Callable[[], t.Any]]
] = weakref.WeakKeyDictionary()


def _resolved(path: t.Any) -> str | None:
    return str(pathlib.Path(path).resolve()) if path else None


def watch_models(doc: Document | None, project: t.Any, refresh: Callable[[], t.Any]):
    """Call *refresh* under *doc*'s lock whenever `models_changed` is called for *project*.

    *project* is a ``Project`` or the path of the project file the session
    reads its models from.
    """
    if doc is None:
        return
    path = getattr(project, "path", project)
    _MODEL_SESSIONS[doc] = (project, _resolved(path), refresh)
    doc.on_session_destroyed(lambda _context: _MODEL_SESSIONS.pop(doc, None))


def models_changed(project: t.Any):
    """Tell every open session reading *project*'s models that they changed, e.g. after an admin saved them."""
    path = _resolved(project.path)
    for doc, (theirs, their_path, refresh) in list(_MODEL_SESSIONS.items()):
        if theirs is project or (path is not None and their_path == path):
            call_locked(doc, refresh)


async def run_locked(doc: Document | None, awaitable: t.Awaitable) -> t.Any:
    """Await *awaitable*, running each of its synchronous steps under *doc*'s lock.

    A task handed to ``pn.state.execute`` runs without the document lock, so
    the changes it makes to the page can reach it after ones made later under
    the lock. Here each step, from one suspension to the next, runs in a next
    tick callback as `call_locked` does, while its waits run outside the lock,
    so a slow load or check never holds up the session. Every step runs in one
    copy of the caller's context, as a task's would, so a context variable set
    before an await is still set after it. Outside a session *awaitable* is
    simply awaited, and once the session ends the rest of it runs unlocked.
    """
    if not _served(doc):
        return await awaitable

    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    inner = awaitable.__await__()
    error: BaseException | None = None
    pending: list[asyncio.Future] = []

    def ended(_session_context):
        # The session drops its pending callbacks, so a step not yet started never runs.
        for stepped in pending:
            if not stepped.done():
                stepped.set_result(None)

    doc.on_session_destroyed(ended)
    try:
        while _served(doc):
            stepped = loop.create_future()
            pending[:] = [stepped]

            # A coroutine, though it never waits: Bokeh may run a locked sync
            # callback on a worker thread, but always runs a coroutine on the loop.
            async def step(error=error, stepped=stepped):
                if stepped.done():
                    return
                # Started, so a session ending from here on lets it finish.
                pending.clear()
                call, arg = (inner.throw, error) if error is not None else (inner.send, None)
                try:
                    yielded = _locked_step(doc, context, call, arg)
                except StopIteration as stop:
                    stepped.set_result((True, stop.value))
                except BaseException as exc:
                    stepped.set_exception(exc)
                else:
                    stepped.set_result((False, yielded))

            doc.add_next_tick_callback(step)
            outcome = await stepped
            if outcome is None:
                break
            finished, value = outcome
            if finished:
                return value
            error = None
            try:
                # A coroutine awaiting a future yields it and reads its result
                # itself once sent None, as an asyncio task would send it.
                if value is None:
                    await asyncio.sleep(0)
                else:
                    await asyncio.wait([value])
            except asyncio.CancelledError as exc:
                if value is not None:
                    value.cancel()
                error = exc
    finally:
        if doc.session_context is not None:
            doc.callbacks.session_destroyed_callbacks.discard(ended)
    return await _Stepped.resume(inner, error, context)


def _locked_step(doc: Document, context: contextvars.Context, call: Callable, *args):
    """Call *call* in *context*, with *doc* current and the lock the calling callback holds marked held."""
    # Panel marks the lock as held in the locked callback's own context,
    # which the coroutine's context has to see to send its changes at once.
    lock = pn.state._document_lock.get()

    def run():
        token = pn.state._document_lock.set(lock)
        try:
            # A step never waits, so holding the document across it sends its changes as one message.
            with set_curdoc(doc), pn.io.hold(doc):
                return call(*args)
        finally:
            pn.state._document_lock.reset(token)

    return context.run(run)


class _SteppedParamMethod(pn.pane.ParamMethod):
    """A ``ParamMethod`` whose every evaluation of an async method runs step by step.

    *run* is called at each evaluation and returns the step factory for that run,
    see :func:`stepped`. ``ParamMethod.eval`` is a classmethod; it is overridden
    with an instance method here, which works since Panel only calls it as
    ``self.eval`` and detects the wrapped awaitable or async generator as such.
    """

    def __init__(
        self,
        object=None,
        *,
        run: Callable[[], Callable[[], AbstractContextManager]] | None = None,
        **params,
    ):
        self._step_factory = run
        super().__init__(object, **params)

    def clone(self, object=None, **params):
        return super().clone(object, run=self._step_factory, **params)

    def eval(self, ref):
        result = super().eval(ref)
        return (
            result if self._step_factory is None else _stepped_result(result, self._step_factory())
        )

    async def _eval_async(self, awaitable, *args, **kwargs):
        # Panel closes the coroutine of a run a newer one superseded before it
        # started, but the stepped wrapper isn't a coroutine.
        try:
            return await super()._eval_async(awaitable, *args, **kwargs)
        finally:
            if isinstance(awaitable, _Stepped):
                awaitable.close()


def panel_viewer(
    instance,
    step: Callable[[], AbstractContextManager] | None = None,
    *,
    runs: Callable[[], Callable[[], AbstractContextManager]] | None = None,
) -> Viewable:
    """Return a renderable view of a ``Viewer``, awaiting an async ``__panel__``.

    A ``Viewable`` is its own view and is returned as it is.

    ``pn.panel`` calls ``__panel__`` synchronously, so an ``async def __panel__``
    would be wrapped un-awaited. ``ParamMethod`` handles both, and additionally
    re-renders when the method declares ``param.depends``. With *step*, every
    run of an async ``__panel__`` executes inside ``step()``, as `stepped`
    does for async function components. *runs* instead is called as each run
    starts and returns the step for that run.
    """
    if not isinstance(instance, pn.viewable.Viewer):
        return instance
    if is_async(instance.__panel__):
        if runs is None and step is not None:
            runs = lambda: step
        if runs is not None:
            return _SteppedParamMethod(instance.__panel__, run=runs)
        return pn.pane.ParamMethod(instance.__panel__)
    return pn.panel(instance)


def _input_label(port: InputPort) -> str:
    if port.label:
        return port.label
    return port.parameter.label if port.parameter is not None else port.name


def _blocking_ports(state: param.Parameterized, inputs: t.Iterable[InputPort]) -> list[InputPort]:
    return [p for p in inputs if p.required and p.blocking and p.name in state.param]


def missing_inputs(state: param.Parameterized, inputs: t.Iterable[InputPort]) -> list[str]:
    """Return the labels of the blocking inputs of *state* that are still None."""
    ports = _blocking_ports(state, inputs)
    requires = [{"key": p.name, "required": True, "blocking": True} for p in ports]
    labels = {p.name: _input_label(p) for p in ports}
    return [labels[u["key"]] for u in check_requirements(state, requires)]


def gate_view(
    view: Viewable,
    state: param.Parameterized,
    inputs: t.Iterable[InputPort],
    message: str | None = None,
    sources: Callable[[str], list[str]] | None = None,
) -> tuple[Viewable, Callable[[], None] | None]:
    """Show a placeholder instead of *view* while a blocking input of *state* is None.

    Blocking follows :func:`~panel_flowdash.session_state.check_requirements`.
    Returns the view to display and a callable that stops it following
    *state*, or *view* itself and ``None`` when no input can block. Otherwise
    *view* is built once and only its container is hidden, so toggling neither
    re-renders the view nor recreates its models.

    *sources* returns the names of the nodes connected to an input, so the
    placeholder of a connected input says it waits for them; the returned
    view's ``refresh_gate`` says it again after the connections changed.
    """
    ports = _blocking_ports(state, inputs)
    if not ports:
        return view, None
    labels = {p.name: _input_label(p) for p in ports}
    requires = [{"key": p.name, "required": True, "blocking": True} for p in ports]

    placeholder = WaitingPlaceholder()
    # The view is wrapped rather than toggled itself, since a component may
    # manage the `visible` of the objects it returns.
    body = pn.Column(view, margin=0, sizing_mode="stretch_both")

    def update(*_):
        missing_keys = {u["key"] for u in check_requirements(state, requires)}
        missing_ports = [p for p in ports if p.name in missing_keys]
        missing = [labels[p.name] for p in missing_ports]
        waiting_on: list[str] = []
        if missing and sources is not None:
            unconnected = False
            for port in missing_ports:
                connected = sources(port.name) or []
                unconnected = unconnected or not connected
                waiting_on.extend(n for n in connected if n not in waiting_on)
            if unconnected:
                waiting_on = []
        with pn.io.hold():
            if missing:
                placeholder.show(missing, message, waiting_on)
            placeholder.visible = bool(missing)
            body.visible = not missing

    update()
    # One plain watcher rather than bound refs, so the editor can release it
    # with the rest of the node's wiring when the node is removed.
    watcher = state.param.watch(update, [p.name for p in ports])
    gated = pn.Column(placeholder, body, margin=0, sizing_mode="stretch_both")
    gated.refresh_gate = update
    return gated, partial(state.param.unwatch, watcher)


def notify(
    severity: str,
    message: str,
    *,
    duration: int = 3000,
    enabled: bool = True,
) -> None:
    """Emit a Panel notification, falling back to the logger.

    ``pn.state.notifications`` is ``None`` outside a served session (a plain
    script, a test, or a notebook without the notifications extension), so
    calling it unguarded raises. Embedders can also opt out entirely by passing
    ``enabled=False``.
    """
    if not enabled:
        return
    message = redact_secrets(message)
    notifications = pn.state.notifications
    if notifications is None:
        logger.log(_LOG_LEVELS.get(severity, logging.INFO), message)
        return
    # Panel's own notification area (notyf) renders messages as HTML, the
    # Material one as text; messages carry dashboard titles and file names.
    if not isinstance(notifications, pn.ui.NotificationArea):
        message = html.escape(message)
    getattr(notifications, severity)(message, duration=duration)


def _forget_confirmation(dialog: pn.ui.Dialog, watcher=None) -> None:
    with _dialogs_lock:
        current = _confirmations.get(dialog)
        if current is None or (watcher is not None and current[0] is not watcher):
            return
        del _confirmations[dialog]
    dialog.param.unwatch(current[0])


def _replace_confirmation(dialog: pn.ui.Dialog) -> Callable[[], None]:
    """Detach the confirmation *dialog* shows, if any, because something replaces it.

    Returns the function that cancels it. The caller runs it once the replacement
    is registered and shown, so an ``on_cancel`` that opens a dialog of its own
    replaces the replacement cleanly instead of being overwritten by it.
    """
    with _dialogs_lock:
        current = _confirmations.pop(dialog, None)
    if current is None:
        return lambda: None
    watcher, withdraw = current
    dialog.param.unwatch(watcher)
    return withdraw


def page_dialog() -> pn.ui.Dialog | None:
    """Return the dialog shared by every component of the current session.

    The dialog is created on first use and released with the session. It must
    be laid out once to be visible: ``FlowDashApp`` places it in every page
    layout and ``FlowDash`` in its top-level dialog host, so only code that builds
    its own page around a ``FlowDash(include_page_dialog=False)`` needs to call this.

    Returns ``None`` outside a served session, where there is no document to
    own it.
    """
    doc = pn.state.curdoc
    if doc is None:
        return None
    with _dialogs_lock:
        dialog = _dialogs.get(doc)
        if dialog is None:
            from panel_flowdash.ui.dialogs import DialogFocus, watch_open

            dialog = _dialogs[doc] = pn.ui.Dialog(
                open=False, show_close_button=True, sizing_mode="stretch_width"
            )
            watch_open(dialog, DialogFocus())
            pn.state.on_session_destroyed(lambda _context: _release_dialog(doc))
    return dialog


def _release_dialog(doc: Document) -> None:
    with _dialogs_lock:
        _dialogs.pop(doc, None)


def _session_dialog(title: str) -> pn.ui.Dialog | None:
    dialog = page_dialog()
    if dialog is None:
        logger.warning("Cannot show the dialog %r outside a served session.", title)
    return dialog


def _width_option(width: str | bool) -> str | bool:
    from panel_flowdash.ui.dialogs import DIALOG_SIZES

    return DIALOG_SIZES.get(width, width) if isinstance(width, str) else width


def _dialog_objects(dialog: pn.ui.Dialog, content: t.Any) -> list:
    from panel_flowdash.ui.dialogs import dialog_body, focus_of

    objects = [] if content is None else [dialog_body(content)]
    focus = focus_of(dialog)
    return objects if focus is None else [*objects, focus]


def _refocus(dialog: pn.ui.Dialog, was_open: bool) -> None:
    """Focus the first field of content that replaced an already open dialog's."""
    from panel_flowdash.ui.dialogs import focus_of

    focus = focus_of(dialog)
    if was_open and focus is not None:
        focus.opened += 1


def open_dialog(
    title: str,
    content: t.Any,
    *,
    width: str | bool = "medium",
    full_width: bool = True,
    actions: list | None = None,
) -> None:
    """Show *content* in the session's page dialog, replacing whatever it shows.

    The user can dismiss the dialog with its close button, the Escape key or a
    click outside it. Use :func:`close_dialog` to dismiss it from code.

    Outside a served session there is nowhere to show a dialog, so a warning is
    logged and nothing happens, as with :func:`notify`.

    Parameters
    ----------
    title
        Heading of the dialog.
    content
        Anything Panel can render.
    width
        Width of the dialog: ``"small"``, ``"medium"`` or ``"large"`` (see
        :data:`panel_flowdash.ui.dialogs.DIALOG_SIZES`), a panel-material-ui
        ``width_option`` such as ``"lg"``, or ``False`` for no limit.
    full_width
        Whether the dialog takes its whole width rather than its content's.
    actions
        Buttons for the dialog's footer, best ordered by
        :func:`panel_flowdash.ui.dialogs.dialog_actions`.
    """
    dialog = _session_dialog(title)
    if dialog is None:
        return
    withdraw_replaced = _replace_confirmation(dialog)
    was_open = dialog.open
    dialog.param.update(
        title=title,
        objects=_dialog_objects(dialog, content),
        open=True,
        actions=list(actions or []),
        close_on_click=True,
        close_on_escape=True,
        show_close_button=True,
        width_option=_width_option(width),
        sizing_mode="stretch_width" if full_width else None,
    )
    _refocus(dialog, was_open)
    withdraw_replaced()


def close_dialog() -> None:
    """Close the session's page dialog. Does nothing when it is not open."""
    doc = pn.state.curdoc
    dialog = None if doc is None else _dialogs.get(doc)
    if dialog is not None:
        dialog.open = False


def confirm(
    title: str,
    content: t.Any = None,
    *,
    on_confirm: Callable[[t.Any], t.Any],
    on_cancel: Callable[[t.Any], t.Any] | None = None,
    confirm_label: str = "Confirm",
    cancel_label: str = "Cancel",
    destructive: bool = False,
    width: str | bool = "small",
) -> None:
    """Ask the user to confirm an action in the session's page dialog.

    Opening the dialog never runs anything. Clicking *Confirm* closes the
    dialog and then calls ``on_confirm(event)``; clicking *Cancel* closes it and
    calls ``on_cancel(event)`` if one is given. Either handler may be a
    coroutine function, which Panel schedules. Only the first click counts, so
    a double click cannot run the action twice. A click outside does not
    dismiss a confirmation; closing it without an answer, with Escape, its
    close button or :func:`close_dialog`, counts as *Cancel* and ``on_cancel``
    is called with the change event of the dialog's ``open``.

    Replacing the dialog (another :func:`open_dialog` or :func:`confirm`) before
    the user answers also counts as *Cancel*: ``on_cancel`` is called with
    ``None`` once the replacement is shown, so a dialog it opens in turn replaces
    that one. An exception it raises is logged rather than passed to the code
    that replaced it.

    Outside a served session a warning is logged and neither handler runs.

    Parameters
    ----------
    title
        Heading of the dialog, usually the question.
    content
        Anything Panel can render, such as a diff of what will change.
    on_confirm
        Called with the click event after the dialog has closed.
    on_cancel
        Called with the click event after the dialog has closed, with the
        ``open`` event when it closed without an answer, or with ``None`` when
        another dialog replaced it.
    confirm_label, cancel_label
        Button labels. Name the confirming one for what it does, such as
        "Delete dashboard".
    destructive
        Whether confirming destroys something, which shows its button in the
        error colour.
    width
        See :func:`open_dialog`.
    """
    dialog = _session_dialog(title)
    if dialog is None:
        return
    from panel_flowdash.ui.dialogs import cancel_button, dialog_actions, primary_button

    cancel = cancel_button(cancel_label)
    accept = primary_button(confirm_label, destructive=destructive)
    # A lock rather than unwatching the buttons: under threaded Panel two clicks can
    # be dispatched concurrently, and only one of them may run a handler.
    answered = threading.Lock()
    watcher = None

    def claim(close: bool) -> bool:
        if not answered.acquire(blocking=False):
            return False
        _forget_confirmation(dialog, watcher)
        # A scheduled answer to a close runs later, when the dialog may show something else.
        if close:
            dialog.open = False
        return True

    def answer_with(handler, when=lambda _event: True, close=True):
        # Panel only schedules a watcher that is itself a coroutine function.
        if handler is not None and is_coroutine(handler):

            async def answer(event):
                if when(event) and claim(close):
                    await handler(event)

        else:

            def answer(event):
                if when(event) and claim(close) and handler is not None:
                    handler(event)

        return answer

    def withdraw():
        if not answered.acquire(blocking=False) or on_cancel is None:
            return
        if is_coroutine(on_cancel):
            param.parameterized.async_executor(partial(on_cancel, None))
            return
        try:
            on_cancel(None)
        except Exception:
            logger.exception("on_cancel of the replaced confirmation %r failed", title)

    cancel.on_click(answer_with(on_cancel))
    accept.on_click(answer_with(on_confirm))

    withdraw_replaced = _replace_confirmation(dialog)
    was_open = dialog.open
    watcher = dialog.param.watch(
        answer_with(on_cancel, lambda event: not event.new, close=False), "open"
    )
    with _dialogs_lock:
        _confirmations[dialog] = (watcher, withdraw)
    dialog.param.update(
        title=title,
        objects=_dialog_objects(dialog, content),
        actions=dialog_actions(accept, cancel),
        open=True,
        close_on_click=False,
        close_on_escape=True,
        show_close_button=True,
        width_option=_width_option(width),
        sizing_mode="stretch_width",
    )
    _refocus(dialog, was_open)
    withdraw_replaced()
