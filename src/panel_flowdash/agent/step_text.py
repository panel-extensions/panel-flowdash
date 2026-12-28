"""What an agent's steps did, in plain words, for the "What I did" summary of a chat's answer.

Each tool call is described by a :class:`StepText`: a title that says what the
step did ("Added Capacity Over Time"), what it touched ("as capacity_by_year")
and a short fragment for the one-sentence summary of the whole answer ("drew a
chart"). FlowDash describes its own tools; a host describes its tools with
:func:`register_step_text`, e.g. Lumen's ``run_sql`` as "Ran a query".

A tool nobody described falls back on its label in the assistant's steps
(:data:`~panel_flowdash.agent.chrome.TOOL_LABELS`), and else on its name.
"""

from __future__ import annotations

import functools
import inspect
import logging
import typing as t
from dataclasses import dataclass, field, replace

if t.TYPE_CHECKING:
    from panel_agents.state import ToolCallState

logger = logging.getLogger(__name__)

# The host hooks that raised, logged once each rather than on every redraw.
_FAILED: set[tuple[str, str]] = set()


def _log_failure(kind: str, tool: str) -> None:
    if (kind, tool) not in _FAILED:
        _FAILED.add((kind, tool))
        logger.exception("The %s for the tool %r raised", kind, tool)


@dataclass(frozen=True)
class StepText:
    """A step of an answer in plain words.

    Attributes
    ----------
    title
        What the step did, in the past tense, e.g. ``"Ran a query"``.
    detail
        What it touched, e.g. ``"capacity_by_year: 13 rows by 3 columns"``.
    summary
        A fragment for the answer's one-sentence summary, e.g. ``"ran 1 query"``.
        Steps with the same fragment are said once; empty leaves the step out.
    running
        What the step is doing while it runs, e.g. ``"Running a query"``.
        Empty derives it from the tool's label.
    sql
        The SQL the step ran, if any: the step then links to its answer's SQL.
    failed
        What the step could not do, for a step that failed, was denied or
        stopped, e.g. ``"Couldn't read the metric sales"``. Empty derives it
        from the tool's label, e.g. ``"Couldn't read the dashboard"``.
    """

    title: str
    detail: str = ""
    summary: str = ""
    running: str = ""
    sql: str = ""
    failed: str = ""


#: A tool's description: a :class:`StepText`, a title, or a callable taking the
#: call's arguments and result and returning either.
Describer = StepText | str | t.Callable[[dict, t.Any], "StepText | str | None"]


def _component(args: dict) -> str:
    return str(args.get("component") or "a component").split("/")[-1].replace("_", " ")


def _node(value: t.Any) -> str:
    return str(value or "").split(".")[0] or "a node"


def _sql(args: dict) -> str:
    config = args.get("config")
    sql = config.get("sql") if isinstance(config, dict) else None
    return sql if isinstance(sql, str) else ""


def _add_node(args: dict, _result: t.Any) -> StepText:
    component = str(args.get("component") or "")
    section = component.split("/")[0].lower() if "/" in component else ""
    name = args.get("name")
    detail = f"as {name}" if name else ""
    what = _component(args)
    if sql := _sql(args):
        return StepText(
            "Ran a query",
            detail,
            running="Running a query",
            sql=sql,
            failed="Couldn't run the query",
        )
    if section in ("sources", "source"):
        return StepText(
            f"Looked at {what}", detail, f"looked at {what}", failed=f"Couldn't look at {what}"
        )
    if section in ("views", "view", "charts"):
        return StepText(f"Drew {what}", detail, "drew a chart", failed=f"Couldn't draw {what}")
    if section in ("transforms", "transform"):
        return StepText(
            f"Shaped the data with {what}",
            detail,
            "shaped the data",
            failed=f"Couldn't shape the data with {what}",
        )
    return StepText(f"Added {what}", detail, f"added {what}", failed=f"Couldn't add {what}")


def _viewed(args: dict) -> str:
    """Return what view_dashboard pictured, as its chrome label names it."""
    if args.get("node"):
        return f"tile {args['node']}"
    return f"the {args.get('view') or 'dashboard'}"


#: FlowDash's tools in plain words, by tool name.
STEP_TEXT: dict[str, Describer] = {
    "list_components": StepText("Looked up the components", running="Looking up components"),
    "get_dashboard": StepText("Read the dashboard", running="Reading the dashboard"),
    "list_dashboards": StepText("Looked at the dashboards", running="Looking at the dashboards"),
    "preview_dashboard": StepText(
        "Looked at the data", summary="looked at the data", running="Looking at the data"
    ),
    "validate_dashboard": StepText("Checked the answer", running="Checking the answer"),
    "view_dashboard": lambda a, _r: StepText(
        f"Looked at {_viewed(a)}",
        summary="looked at the dashboard",
        running=f"Looking at {_viewed(a)}",
    ),
    "search_web_tables": StepText("Searched for web tables", running="Looking for web tables"),
    "add_web_table": lambda _args, result: StepText("Added a web table", str(result or "")),
    "add_node": _add_node,
    "set_config": lambda a, _r: StepText(
        f"Changed {a.get('name') or 'a node'}",
        summary="" if _sql(a) else "adjusted it",
        sql=_sql(a),
    ),
    "connect": lambda a, _r: StepText(
        f"Connected {_node(a.get('source'))} to {_node(a.get('target'))}"
    ),
    "disconnect": lambda a, _r: StepText(
        f"Disconnected {_node(a.get('source'))} from {_node(a.get('target'))}"
    ),
    "remove_node": lambda a, _r: StepText(f"Removed {a.get('name') or 'a node'}"),
    "set_transform": lambda a, _r: StepText(
        f"Shaped the data from {_node(a.get('source'))}", summary="shaped the data"
    ),
}


def register_step_text(texts: t.Mapping[str, Describer]) -> None:
    """Describe a host's tools in the "What I did" of a chat's answers.

    *texts* maps tool names to a :class:`StepText`, a past-tense title, or a
    callable taking the call's arguments and its result (None while it runs)
    and returning either, e.g.::

        register_step_text({
            "run_sql": lambda args, result: StepText(
                "Ran a query", detail=args.get("name", ""), summary="ran 1 query",
                running="Running a query", sql=args.get("sql", ""),
            ),
        })

    A description given for one of FlowDash's tools replaces FlowDash's.
    """
    STEP_TEXT.update(texts)


def _humanise(name: str) -> str:
    words = name.replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else "A step"


def _couldnt(label: str) -> str:
    return f"Couldn't {label[:1].lower()}{label[1:]}"


def tool_text(tool_name: str) -> StepText:
    """Return a step's text from its tool's name alone, e.g. while its arguments stream."""
    label = _humanise(tool_name)
    return StepText(label, running=label, failed=_couldnt(label))


def _label(call: ToolCallState) -> str:
    from .chrome import TOOL_LABELS

    label = TOOL_LABELS.get(call.tool_name)
    if callable(label):
        try:
            label = label(call.args or {})
        except Exception:
            _log_failure("tool label", call.tool_name)
            label = None
    return str(label) if label else _humanise(call.tool_name)


#: Synthetic tool name used when replaying saved turn summaries as collapsed steps.
STORED_STEP_TOOL = "_stored_step"


def describe(call: ToolCallState) -> StepText:
    """Return what the tool call *call* did, or is doing, in plain words."""
    if call.tool_name == STORED_STEP_TOOL:
        label = str((call.args or {}).get("label") or "Recorded step")
        return StepText(title=label, summary=label)
    described = STEP_TEXT.get(call.tool_name)
    result = call.result if call.status == "success" else None
    text: StepText | str | None = None
    if callable(described) and not isinstance(described, StepText):
        try:
            text = described(dict(call.args or {}), result)
        except Exception:
            _log_failure("step text", call.tool_name)
    else:
        text = described
    if isinstance(text, str):
        text = StepText(text)
    if text is None:
        text = StepText(_label(call))
    if not text.running or not text.failed:
        label = _label(call)
        text = replace(
            text,
            running=text.running or label,
            failed=text.failed or _couldnt(label),
        )
    return text


def summary_parts(calls: t.Sequence[ToolCallState]) -> list[str]:
    """Return the fragments of the one-sentence summary of *calls*, each said once, in order."""
    parts: list[str] = []
    queries = 0
    for call in calls:
        text = describe(call)
        if text.sql:
            queries += 1
            continue
        if text.summary and text.summary not in parts:
            parts.append(text.summary)
    if queries:
        parts.append("ran 1 query" if queries == 1 else f"ran {queries} queries")
    return parts


def format_duration(seconds: float | None) -> str:
    """Return *seconds* as ``"121 ms"``, ``"3.6 s"`` or ``"1 min 4 s"``."""
    if seconds is None or seconds < 0:
        return ""
    if seconds < 1:
        return f"{round(seconds * 1000)} ms"
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


@dataclass(frozen=True)
class NoticeAction:
    """A button on a :class:`ChatNotice`.

    Attributes
    ----------
    label
        What the button reads, e.g. ``"Add windfarm to this chat"``.
    action
        What it does. The chat page carries out ``"add_to_scope"`` (adds
        ``arguments["chip"]``, a data chip, to the chat's scope),
        ``"new_chat"`` (asks ``arguments["question"]`` in a new chat) and
        ``"ask"`` (asks ``arguments["question"]`` here); any other is handed
        to the host, see :func:`register_notice_action`.
    arguments
        What the action needs.
    icon, primary, quiet
        A Material icon name; a filled button; a text button.
    menu
        Items of a menu the button opens instead, as dicts with a ``label``;
        the action gets the item picked (``picked`` for a host's handler).
    """

    label: str
    action: str
    arguments: dict[str, t.Any] = field(default_factory=dict)
    icon: str = ""
    primary: bool = False
    quiet: bool = False
    menu: tuple[dict[str, t.Any], ...] = ()


@dataclass(frozen=True)
class ChatNotice:
    """A notice above the chat's input, e.g. that the data asked about is outside the chat's scope.

    An answer's notices (see :func:`register_chat_notice`) show there until
    the next question is asked, the answer keeping a one-line marker of
    each; a host shows others with ``ExploreFeed.notices``.

    Attributes
    ----------
    severity
        ``"info"``, ``"warning"`` or ``"error"``; it sets the colour and icon.
    title, text
        What happened, in a line and a sentence or two.
    actions
        What to do about it, as :class:`NoticeAction` buttons.
    details
        Text shown on Show details, e.g. the error.
    highlight_scope
        Whether the composer's scope chip is highlighted while the notice is
        the latest, so it is clear where to change the scope.
    icon
        A Material icon name in place of the severity's.
    """

    severity: str
    title: str
    text: str = ""
    actions: tuple[NoticeAction, ...] = ()
    details: str = ""
    highlight_scope: bool = False
    icon: str = ""


#: The notices a tool's call may raise, by tool name: callables taking the
#: call's arguments and result (and ``tool_call_id=``, ``run_id=`` and
#: ``feed=`` when they accept them) and returning a :class:`ChatNotice` or None.
NOTICES: dict[str, t.Callable[..., ChatNotice | None]] = {}

#: The host's handlers of notice actions the chat page does not carry out, by action name.
NOTICE_ACTIONS: dict[str, t.Callable[..., t.Any]] = {}


def register_chat_notice(tool: str, notice: t.Callable[..., ChatNotice | None]) -> None:
    """Show a notice for an answer whose step called *tool*, when *notice* returns one.

    The latest answer's notices show above the chat's input, with their
    actions, until the next question is asked; the answer keeps a one-line
    marker of each.

    *notice* is called with the call's arguments and its result once it
    finished, e.g. to say that a table is outside the chat's scope::

        def out_of_scope(args, result):
            if isinstance(result, dict) and result.get("out_of_scope"):
                table = result["table"]
                return ChatNotice(
                    "info", "That needs a table outside this chat's scope",
                    f"{table} is not in this chat's scope, so I didn't look there.",
                    actions=(
                        NoticeAction("Add it to this chat", "add_to_scope", {"chip": {"id": table, "label": table}}, primary=True),
                        NoticeAction("Ask in a new chat", "new_chat", {"question": result["question"]}),
                    ),
                    highlight_scope=True,
                )

        register_chat_notice("run_sql", out_of_scope)

    When *notice* accepts them (by name or with ``**kwargs``), it also gets
    ``tool_call_id=``, the id of the call, ``run_id=``, the answer's top-level
    run (the id :func:`register_notice_action` handlers get, which for a call
    made in a child run is not the child's id), and ``feed=``, the
    :class:`~panel_flowdash.explore.ExploreFeed` showing the answer. A host
    that records something about a call while it runs (a refusal, say)
    keys it by ``panel_agents.current_tool_call_id()``, which is unique
    across sessions, and looks it up here by ``tool_call_id`` rather than by
    the call's text, which another session's call may share::

        def refused(args, result, tool_call_id=None):
            if (reason := refusals.pop(tool_call_id, None)) is not None:
                return ChatNotice("warning", "I couldn't run that", reason)

    ``feed`` is for reaching the session's UI or state, not for keying a
    record; it is None for a chat that isn't shown in an Explore feed.
    """
    NOTICES[tool] = notice


def register_notice_action(action: str, handler: t.Callable[..., t.Any]) -> None:
    """Carry out the notice action *action* with *handler*.

    *handler* is called as ``handler(arguments, picked=..., run_id=..., feed=...)``:
    the action's arguments, the menu item picked (None for a button), the id
    of the run whose answer raised the notice, and the
    :class:`~panel_flowdash.explore.ExploreFeed` it was clicked in, which
    belongs to the session of the person who clicked. E.g.::

        def open_table(arguments, picked=None, run_id=None, feed=None):
            table = (picked or {}).get("table") or arguments["table"]
            ...

        register_notice_action("open_table", open_table)

    for ``NoticeAction("Open scada_raw in Data", "open_table", {"table": "scada_raw"})``.
    """
    NOTICE_ACTIONS[action] = handler


@functools.lru_cache(maxsize=256)
def _keywords(hook: t.Callable[..., t.Any]) -> frozenset[str] | None:
    """Return the keyword names *hook* takes, or None when it takes ``**kwargs``."""
    try:
        parameters = inspect.signature(hook).parameters.values()
    except (TypeError, ValueError):
        return frozenset()
    if any(p.kind is p.VAR_KEYWORD for p in parameters):
        return None
    return frozenset(
        p.name for p in parameters if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
    )


def _accepted(hook: t.Callable[..., t.Any], kwargs: dict[str, t.Any]) -> dict[str, t.Any]:
    """Return the *kwargs* that *hook* takes, so hooks written before one was added keep working."""
    try:
        names = _keywords(hook)
    except TypeError:
        names = _keywords.__wrapped__(hook)
    if names is None:
        return kwargs
    return {k: v for k, v in kwargs.items() if k in names}


def notice_for(
    call: ToolCallState, *, run_id: str | None = None, feed: t.Any = None
) -> ChatNotice | None:
    """Return the notice the finished call *call* of the run *run_id* raises, if any."""
    notice = NOTICES.get(call.tool_name)
    if notice is None or call.status not in ("success", "failed"):
        return None
    try:
        extra = _accepted(
            notice, {"tool_call_id": call.tool_call_id, "run_id": run_id, "feed": feed}
        )
        found = notice(dict(call.args or {}), call.result, **extra)
    except Exception:
        _log_failure("chat notice", call.tool_name)
        return None
    return found if isinstance(found, ChatNotice) else None


__all__ = [
    "NOTICES",
    "NOTICE_ACTIONS",
    "STEP_TEXT",
    "ChatNotice",
    "NoticeAction",
    "StepText",
    "describe",
    "format_duration",
    "notice_for",
    "register_chat_notice",
    "register_notice_action",
    "register_step_text",
    "summary_parts",
    "tool_text",
]
