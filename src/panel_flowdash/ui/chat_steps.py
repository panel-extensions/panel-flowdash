"""The chat page's answers: "What I did" in plain words, notices, and a failed run's Retry.

:class:`AnswerChat` is panel-agents' ``AgentChat`` in its document layout,
with each run's tool and model calls folded into one :class:`WhatIDid` block
instead of a row per call. The block is panel-agents' compact ``StepList``:
collapsed, one line ("Worked for 3.6 s · 2 steps · looked at turbines, drew a
chart") with any failed step pinned under it with its reason; open, a row per
step in plain words (see :mod:`panel_flowdash.agent.step_text`) with what it
touched and its time, each opening to the tool's arguments, SQL and reason,
and the model and call count at its foot, with the model calls and the trace
one click further. It opens itself while the answer is made. Tokens and cost
are never shown under an answer. :func:`use_what_i_did` gives another chat,
e.g. the dashboard drawer's, the same block.

A step can raise a notice (:class:`~panel_flowdash.agent.step_text.ChatNotice`),
e.g. data outside the chat's scope, and a run that stopped with an error
raises one with Retry, Retry with another model and Show details. The latest
answer's notices show with their actions in the stack above the input
(:class:`ChatNotices`) until the next question is asked; the answer keeps a
one-line marker of each, without buttons.
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
import typing as t
from collections.abc import Mapping

import panel as pn
import param
from panel.util import edit_readonly
from panel_agents import AgentChat, Notice as StackNotice, NoticeStack, StepList
from panel_agents.artifacts.model import root_run_id
from panel_agents.components.model_picker import ModelChoice
from panel_agents.state import MessageState, ModelCallState, ToolCallState

from panel_flowdash.agent.step_text import (
    NOTICE_ACTIONS,
    STORED_STEP_TOOL,
    ChatNotice,
    NoticeAction,
    StepText,
    describe,
    format_duration,
    notice_for,
    summary_parts,
    tool_text,
)
from panel_flowdash.agent.steps import RETRIED, RETRY_FAILED, RETRYING
from panel_flowdash.audit import is_secret_name, redact, redact_text
from panel_flowdash.ui.chat_turn import (
    CHAT_GUTTER_CSS,
    COMPACT_GUTTER_CSS,
    apply_turn_message_defaults,
    style_answer_message,
    style_question_message,
    turn_column_styles,
)
from panel_flowdash.ui.compiled import stylesheet
from panel_flowdash.ui.tokens import m

_STEP_TYPES = (ToolCallState, ModelCallState)

# FlowDash's tools that change what the chat holds, so a run that stopped after one changed it.
_EDITING_TOOLS = frozenset(
    {"add_node", "set_config", "connect", "disconnect", "remove_node", "set_transform"}
)

_RETRY_NOTES = (RETRYING, RETRIED, RETRY_FAILED)

#: The longest tool arguments a step opens to, in characters.
MAX_DETAILS = 2000

_STATUSES = frozenset({"success", "failed", "denied", "running", "pending", "stopped"})
_NOTICE_ICONS = {"info": "filter_alt", "warning": "lock", "error": "error_outline"}


def _status(call: ToolCallState) -> str:
    return call.status if call.status in _STATUSES else "running"


def _call_time(call: ToolCallState | ModelCallState) -> float | None:
    start, end = call.started_at, call.ended_at
    if start is None:
        return None
    if end is None:
        return time.time() - start
    return end - start


def approval_text(call: ToolCallState) -> str | None:
    """Say how the approval *call* waited for was decided, e.g. "Approved by ada", or None."""
    request = call.approval
    if request is None or request.status == "pending":
        return None
    if request.status == "approved":
        text = "Approved with edits" if request.edited else "Approved"
    else:
        text = "Denied"
    if request.user:
        text += f" by {request.user}"
    if request.reason:
        text += f": “{request.reason}”"
    return text


#: What a step shows instead of text that names a credential, e.g. SQL creating a secret.
WITHHELD = "*** (withheld: it may hold a credential)"


def _may_hold_credential(text: str) -> bool:
    # Free text naming a credential (``CREATE SECRET``, ``s3_secret_access_key='…'``) is
    # withheld whole rather than trusted to the text scrubber, which knows only some forms.
    return redact_text(text) != text or is_secret_name(text)


def _args_complete(call: ToolCallState) -> bool:
    # While arguments stream ("pending"), after a run stopped mid-stream ("not_run"), or when
    # the model ended the call inside its JSON (the state keeps a best-effort partial parse),
    # they may end inside a credential the scrubbers can't recognise yet, e.g. a URL cut
    # before its "@", so nothing derived from them is shown until they are complete.
    if call.status in ("pending", "not_run"):
        return False
    if not call.args_text:
        return True
    try:
        return isinstance(json.loads(call.args_text), dict)
    except ValueError:
        return False


#: The field names a mapping key may show as is; any other key naming a credential is withheld.
_FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")


def _withhold_keys(value: t.Any) -> t.Any:
    if isinstance(value, Mapping):
        safe: dict[t.Any, t.Any] = {}
        for i, (k, v) in enumerate(value.items()):
            plain = isinstance(k, str) and _FIELD_NAME.fullmatch(k)
            key = f"{WITHHELD} #{i + 1}" if not plain and _may_hold_credential(str(k)) else k
            safe[key] = _withhold_keys(v)
        return safe
    if isinstance(value, (list, tuple)):
        return [_withhold_keys(v) for v in value]
    return value


def _withhold(value: t.Any) -> t.Any:
    if isinstance(value, dict):
        return {k: _withhold(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_withhold(v) for v in value]
    if isinstance(value, str) and is_secret_name(value):
        return WITHHELD
    return value


def safe_args(call: ToolCallState) -> dict:
    """Return *call*'s arguments as a step may show them, or {} while they are incomplete.

    Free-form mapping keys naming a credential are withheld, values under
    credential-like field names masked, text scrubbed and still naming a
    credential withheld, and opaque values named by their type.
    """
    if not call.args or not _args_complete(call):
        return {}
    return _withhold(redact(_withhold_keys(call.args), max_text=None))


@dataclasses.dataclass(frozen=True)
class _ShownCall:
    # What step text is derived from: the call with its arguments made safe to show.
    tool_name: str
    args: dict
    result: t.Any
    status: str


def _describe(call: ToolCallState) -> StepText:
    """Return :func:`describe` for *call*, derived from its safe arguments.

    Text a step derives by cutting its arguments short could otherwise end
    inside a credential where the scrubbers no longer recognise it.
    """
    if not _args_complete(call):
        return tool_text(call.tool_name)
    shown = _ShownCall(call.tool_name, safe_args(call), call.result, call.status)
    return describe(t.cast(ToolCallState, shown))


def _details(call: ToolCallState) -> str:
    """Return the tool and its arguments, as a step's row opens to them."""
    args = safe_args(call)
    if not args:
        return call.tool_name
    text = json.dumps(args, indent=2, ensure_ascii=False)
    if len(text) > MAX_DETAILS:
        text = text[: MAX_DETAILS - 1].rstrip() + "…"
    return f"{call.tool_name}\n{text}"


#: The reason a step shows when its arguments were cut short, instead of an error echoing them.
INCOMPLETE_ARGS = "The model sent incomplete arguments."


def _split_note(error: str) -> tuple[str, str]:
    """Split the note on a retry that :func:`~panel_flowdash.agent.steps.mark_refusals` adds off *error*."""
    head, _, last = error.rpartition("\n")
    return (head, last) if head and last in _RETRY_NOTES else (error, "")


def step_data(call: ToolCallState, live: bool = True, sql_link: bool = False) -> dict:
    """Return what :class:`StepList` shows for the step *call*; *live* while its run runs."""
    complete = _args_complete(call)
    # Until its arguments are complete a step is named by its tool alone.
    text = _describe(call)
    status = _status(call)
    if not live and status in ("running", "pending"):
        # The run stopped before the step ended.
        status = "stopped"
    running = status in ("running", "pending")
    if running:
        title = f"{text.running}…"
    elif status in ("failed", "denied", "stopped"):
        title = text.failed
    else:
        title = text.title
    step: dict[str, t.Any] = {
        "id": call.tool_call_id,
        "status": status,
        "label": title,
        "details": _details(call),
    }
    if text.detail:
        step["detail"] = text.detail
    if status in ("failed", "denied") and call.error:
        step["error"], note = _split_note(call.error)
        if note:
            step["note"] = note
        if not complete:
            # A validation error would echo the incomplete input.
            step["error"] = INCOMPLETE_ARGS
    if (decision := approval_text(call)) is not None:
        step["approval"] = decision
    if call.tool_name != STORED_STEP_TOOL:
        if call.started_at is not None and call.ended_at is not None:
            step["duration"] = call.ended_at - call.started_at
        elif running and call.started_at is not None:
            step["started"] = call.started_at
    for key in ("label", "detail", "error", "note", "approval"):
        if key in step:
            step[key] = redact_text(step[key])
    # Masked SQL would not run, so SQL holding a credential is not offered for copying at all.
    sql = describe(call).sql if complete else ""
    if sql and not _may_hold_credential(sql):
        step["code"] = sql
        step["code_label"] = "Copy the SQL"
    if sql_link:
        step["action_label"] = "SQL on the card"
    return step


def _model_line(call: ModelCallState) -> str:
    parts = [call.model or "Model", f"{call.input_tokens:,} in", f"{call.output_tokens:,} out"]
    if call.cost_usd is not None:
        parts.append(f"${call.cost_usd:.4f}")
    if (seconds := _call_time(call)) is not None:
        parts.append(format_duration(seconds))
    if call.status == "failed":
        parts.append("failed")
    return " · ".join(parts)


def notice_data(notice: ChatNotice) -> dict:
    """Return the ``NoticeStack`` row for *notice*: its text, icon and action buttons.

    A click on a row comes back with the action's index and, for a menu
    action, the index of the item picked; :class:`ChatNotices` turns them
    back into the :class:`~panel_flowdash.agent.step_text.NoticeAction`.
    """
    actions = []
    for action in notice.actions:
        item: dict[str, t.Any] = {
            "label": action.label,
            "icon": action.icon or "",
            "variant": "contained" if action.primary else ("text" if action.quiet else "outlined"),
        }
        if action.menu:
            item["menu"] = [str(entry.get("label", "")) for entry in action.menu]
        if action.action == "details":
            item["details"] = True
        actions.append(item)
    return {
        "severity": notice.severity,
        "title": notice.title,
        "text": notice.text,
        "details": notice.details,
        "icon": notice.icon or _NOTICE_ICONS.get(notice.severity, ""),
        "actions": actions,
    }


def marker_data(notice: ChatNotice) -> dict:
    """Return the one-line marker an answer keeps of *notice*, without its text or buttons."""
    return {
        "severity": notice.severity,
        "title": notice.title,
        "icon": notice.icon or _NOTICE_ICONS.get(notice.severity, ""),
    }


#: The ids of an answer's notices in the stack start with this.
ANSWER_NOTICE = "answer:"


class ChatNotices:
    """The notices above a chat's input, shown as :class:`~panel_flowdash.agent.step_text.ChatNotice`.

    It wraps the chat's panel-agents ``NoticeStack``: :meth:`show` puts a
    notice under an id in a group, ``"environment"`` (what the chat runs on:
    the model, a connection, data still loading) or ``"needs_you"``, and
    :meth:`clear` takes it away. An action click calls *on_action* given to
    :meth:`show` with the :class:`~panel_flowdash.agent.step_text.NoticeAction`
    and the menu item picked, or else the chat's own handler, which carries
    out the actions an answer's notices may have (see ``NoticeAction``).
    Notices that say why sending is held should pass ``dismissible=False``
    and be cleared when that ends.
    """

    def __init__(
        self,
        stack: NoticeStack,
        act: t.Callable[[NoticeAction, str | None, t.Any], t.Any] | None = None,
    ):
        self.stack = stack
        self._act = act

    def show(
        self,
        id: str,
        notice: ChatNotice,
        *,
        group: str = "environment",
        dismissible: bool = True,
        on_action: t.Callable[[NoticeAction, t.Any], t.Any] | None = None,
        on_dismiss: t.Callable[[], t.Any] | None = None,
        run_id: str | None = None,
    ) -> None:
        """Show *notice* under *id* in *group*, replacing the one shown under *id*.

        *run_id* is handed to the chat's handler with an action, as for an
        answer's notice, and is part of the row's identity: a click the browser
        sends for the same notice of another run is ignored. *on_dismiss* is
        called when the person dismisses it.
        """

        def clicked(payload: dict):
            index, item = payload.get("action"), payload.get("item")
            if not _valid_index(index, len(notice.actions)):
                return
            action = notice.actions[index]
            picked = (
                dict(action.menu[item])
                if action.menu and _valid_index(item, len(action.menu))
                else None
            )
            if on_action is not None:
                on_action(action, picked)
            elif self._act is not None:
                self._act(action, run_id, picked)

        shown = StackNotice.coerce(notice_data(notice))
        if run_id is not None:
            shown = dataclasses.replace(
                shown, key=f"{shown.key}@{run_id}" if shown.key else f"@{run_id}"
            )
        self.stack.show(
            id,
            shown,
            group=group,
            dismissible=dismissible,
            on_action=clicked,
            on_dismiss=(lambda _payload: on_dismiss()) if on_dismiss is not None else None,
        )

    def clear(self, id: str | None = None, *, group: str | None = None) -> None:
        """Remove the notice under *id*, every notice of *group*, or with neither, every notice."""
        self.stack.clear(id, group=group)

    def __contains__(self, id: object) -> bool:
        """Whether a notice is shown under *id*, dismissed or not."""
        return id in self.stack


def failed_notice(
    state,
    item: MessageState,
    models: t.Sequence = (),
    model_id: str | None = None,
    readonly: bool = False,
) -> ChatNotice:
    """Return the notice of a run that stopped with the error *item*: Retry, Retry with another model and Show details.

    Retrying is offered with the *models* other than *model_id* unless the chat is *readonly*.
    """
    error = item.content or ""
    lowered = error.lower()
    timeout = "timeout" in lowered or "timed out" in lowered
    run_id = root_run_id(state.runs, item.run_id)
    model = next(
        (
            c.model
            for c in state.model_calls.values()
            if c.model and root_run_id(state.runs, c.run_id) == run_id
        ),
        None,
    )
    who = model or "The model"
    changed = any(
        call.status == "success" and call.tool_name in _EDITING_TOOLS
        for call in state.tool_calls.values()
        if root_run_id(state.runs, call.run_id) == run_id
    )
    title = "The model didn't answer in time" if timeout else "The answer stopped with an error"
    text = (
        f"{who} stopped responding before the answer was done."
        if timeout
        else f"{who} ran into a problem before the answer was done."
    )
    text += " The steps it finished are kept." if changed else " Nothing in this chat was changed."
    others = [
        {"label": choice.name, "model_id": choice.id}
        for choice in (ModelChoice.coerce(m) for m in models)
        if choice.id != model_id
    ]
    actions = []
    if not readonly:
        actions.append(NoticeAction("Retry", "retry", icon="refresh", primary=True))
        if others:
            actions.append(
                NoticeAction("Retry with another model", "retry_with", menu=tuple(others))
            )
    actions.append(NoticeAction("Show details", "details", quiet=True))
    return ChatNotice("error", title, text, tuple(actions), details=error)


class Notice(pn.viewable.Viewer):
    """A notice of an answer: what happened, and what to do about it.

    Its actions are shown in the stack above the input; under a run the
    run's :class:`WhatIDid` shows its marker, and on its own, e.g. for a
    failed run, it renders its marker as a :class:`StepList` holding only it.
    """

    def __init__(
        self, notice: ChatNotice, on_action: t.Callable[[NoticeAction, t.Any], None] | None = None
    ):
        super().__init__()
        self.notice = notice
        self._on_action = on_action
        self._view: StepList | None = None

    def __panel__(self):
        """Render it."""
        if self._view is None:
            self._view = StepList(notices=[marker_data(self.notice)], show_steps=False)
        return self._view

    def on_stack_action(self, action: NoticeAction, picked: t.Any):
        """Carry out *action* clicked in the stack, with the menu item *picked*."""
        if self._on_action is not None:
            self._on_action(action, picked)


def _valid_index(value: t.Any, length: int) -> bool:
    return type(value) is int and 0 <= value < length


class WhatIDid:
    """The steps of one run as one block: a sentence that opens to a row per step.

    It is the chat's ``step_group`` row, rendered as one :class:`StepList`
    with the run's notices and, while it runs, where the answer will land.
    It lists the steps itself, so ``expanded``, whether the chat shows the
    steps' own messages, stays False and ``open`` says whether the block is
    open. Elapsed times count up in the browser.
    """

    def __init__(self, chat: AgentChat, user: str):
        self.chat = chat
        # A plain AgentChat, e.g. the dashboard drawer's, has no SQL link, trace or chat scope.
        self._answers = isinstance(chat, AnswerChat)
        self.calls: list = []
        self.expanded = False
        self.open = False
        # Whether the person opened or closed it, which then sticks.
        self._chosen: bool | None = None
        self._watched: set[int] = set()
        self._notice_keys: list = []
        self.notice_views: list[Notice] = []
        self.view = StepList(trace_label="Open the trace")
        self.view.on_toggle(self._on_toggle)
        self.view.on_action(self._on_action)
        self.message = chat.step_message(self.view, user, css_classes=["fd-what-i-did-message"])

    @property
    def run_id(self) -> str | None:
        if not self.calls:
            return None
        return root_run_id(self.chat.state.runs, self.calls[0].run_id)

    @property
    def tool_calls(self) -> list[ToolCallState]:
        return [c for c in self.calls if isinstance(c, ToolCallState)]

    @property
    def model_calls_of(self) -> list[ModelCallState]:
        return [c for c in self.calls if isinstance(c, ModelCallState)]

    def update(self, calls: list):
        for call in calls:
            if id(call) not in self._watched:
                self._watched.add(id(call))
                names = ["status", "result", "error", "args", "ended_at"]
                if isinstance(call, ModelCallState):
                    names = ["status", "output_tokens", "ended_at"]
                self.chat._watch(call, lambda *_: self._sync(), names)
        same = [id(c) for c in calls] == [id(c) for c in self.calls]
        self.calls = list(calls)
        run = self._run()
        watch_run = run is not None and id(run) not in self._watched
        if watch_run:
            self._watched.add(id(run))
            self.chat._watch(
                run, lambda *_: self._sync(), ["status", "started_at", "ended_at", "notices"]
            )
        # The chat regroups every block whenever any item comes in, so in a long chat a
        # settled block would redraw once per later item. Its own calls and run are
        # watched, so it only redraws when they change.
        if same and self.calls and not watch_run and not self._running():
            return
        self._sync()

    def toggle(self):
        self._chosen = not self.open
        self._sync()

    def release(self):
        """Nothing to stop: the elapsed times tick in the browser."""

    # ------------------------------------------------------------------

    def _on_toggle(self, opened: bool):
        self._chosen = opened
        self._sync()

    def _on_action(self, kind: str, msg: dict):
        if kind == "trace":
            self.chat.open_trace(self.run_id)
        elif kind == "step_action" and self._answers and self.chat.on_show_sql is not None:
            step = msg.get("step")
            call = next((c for c in self.tool_calls if c.tool_call_id == step), None)
            if call is not None:
                self.chat.on_show_sql(self.run_id, call)

    def _run(self):
        run_id = self.run_id
        return self.chat.state.runs.get(run_id) if run_id else None

    def _running(self) -> bool:
        run = self._run()
        return run is not None and run.status == "running"

    def _failed(self) -> list[ToolCallState]:
        return [c for c in self.tool_calls if c.status in ("failed", "denied")]

    def _started(self) -> float | None:
        run = self._run()
        if run is not None and run.started_at is not None:
            return run.started_at
        starts = [c.started_at for c in self.calls if c.started_at is not None]
        return min(starts) if starts else None

    def _stored_only(self) -> bool:
        tools = self.tool_calls
        return bool(tools) and all(c.tool_name == STORED_STEP_TOOL for c in tools)

    def _seconds(self, now: float) -> float | None:
        if self._stored_only():
            return None
        run = self._run()
        if run is not None and run.started_at is not None:
            end = run.ended_at if run.ended_at is not None and not self._running() else now
            return end - run.started_at
        starts = [c.started_at for c in self.calls if c.started_at is not None]
        ends = [c.ended_at for c in self.calls if c.ended_at is not None]
        return max(ends) - min(starts) if starts and ends else None

    def _summary(self) -> tuple[str, str]:
        """Return what the steps did, e.g. "looked at turbines, drew a chart", and the failure note.

        The ``StepList`` reads it after the run's time and step count; while
        the run runs it shows the step it is on instead.
        """
        failed = self._failed()
        running = self._running()
        summary = ""
        if not running:
            done = [c for c in self.tool_calls if c.status == "success"]
            shown = [
                _ShownCall(c.tool_name, safe_args(c), c.result, c.status)
                for c in done
                if _args_complete(c)
            ]
            parts = summary_parts(t.cast(list[ToolCallState], shown))
            if not parts and done:
                # No step said what it adds to the summary: the first one's title stands for them.
                parts = [_describe(done[0]).title]
            summary = redact_text(", ".join(parts))
        note = ""
        if failed and not running:
            retried = [c for c in failed if RETRIED in (c.error or "")]
            n = len(failed)
            if retried and len(retried) == n:
                note = f"{n} failed and {'was' if n == 1 else 'were'} fixed"
            else:
                note = f"{n} failed"
        return summary, note

    def _sync(self):
        running = self._running()
        failed = bool(self._failed())
        # Failed steps stay in sight with their reason on the closed block.
        expanded = self._chosen if self._chosen is not None else running
        self.open = expanded
        summary, note = self._summary()
        run = self._run()
        status = "running" if running else ("failed" if failed else "success")
        if run is not None and run.status in ("error", "cancelled"):
            status = "stopped"
        sql = self._answers and self.chat.on_show_sql is not None
        models = self.model_calls_of
        names = sorted({c.model for c in models if c.model})
        calls = f"{len(models)} model call{'s' * (len(models) != 1)}"
        self._sync_notices()
        self.view.param.update(
            summary=summary,
            note=note,
            status=status,
            open=expanded,
            started=self._started() if running else None,
            duration=None if running else self._seconds(time.time()),
            clock=time.time(),
            steps=[
                step_data(
                    c, running, sql_link=sql and c.status == "success" and bool(_describe(c).sql)
                )
                for c in self.tool_calls
            ],
            model_label=" · ".join([*names[:2], calls]) if models else "",
            model_calls=[_model_line(c) for c in models],
            show_trace=self._answers
            and self.chat.can_trace(self.run_id)
            and not self._stored_only(),
            notices=[marker_data(view.notice) for view in self.notice_views],
            placeholder=running,
        )

    def _sync_notices(self):
        run_id = self.run_id
        feed = self.chat.notice_feed if self._answers else None
        found = [
            (c.tool_call_id, n)
            for c in self.tool_calls
            if (n := notice_for(c, run_id=run_id, feed=feed)) is not None
        ]
        if found == self._notice_keys:
            return
        self._notice_keys = found
        self.notice_views = [
            Notice(
                n if self._answers else _drawer_notice(n),
                lambda action, item, run=self.run_id: self._notice_action(action, run, item),
            )
            for _, n in found
        ]
        if self._answers:
            self.chat._sync_answer_notices()
        elif (sync := getattr(self.chat, "_sync_drawer_notices", None)) is not None:
            sync()

    def _notice_action(self, action: NoticeAction, run_id: str | None, picked: t.Any = None):
        if self._answers:
            self.chat.notice_action(action, run_id, picked)
        elif action.action == "ask" and action.arguments.get("question"):
            if self.chat.readonly:
                return
            question = str(action.arguments["question"])

            async def ask():
                await self.chat.submit(question)

            pn.state.execute(ask, schedule=True)
        elif action.action in NOTICE_ACTIONS:
            NOTICE_ACTIONS[action.action](
                dict(action.arguments), picked=picked, run_id=run_id, feed=None
            )


def _drawer_notice(notice: ChatNotice) -> ChatNotice:
    """Return *notice* with only the actions a plain chat, e.g. the drawer's, can carry out."""
    actions = tuple(
        a
        for a in notice.actions
        if a.action == "details"
        or (a.action == "ask" and a.arguments.get("question"))
        or a.action in NOTICE_ACTIONS
    )
    return notice if actions == notice.actions else dataclasses.replace(notice, actions=actions)


def _folds_into_what_i_did(item) -> bool:
    if isinstance(item, ToolCallState):
        if item.question is not None:
            # A question and its answer are part of the conversation, as in AgentChat.
            return False
        if item.approval is not None:
            # An approval waits on its own card; once decided it is a step like the others.
            return item.approval.status != "pending"
    return True


def _fold_runs(chat: AgentChat, items: list) -> list[list]:
    runs: dict[str, list] = {}
    for item in items:
        if isinstance(item, _STEP_TYPES) and _folds_into_what_i_did(item):
            runs.setdefault(root_run_id(chat.state.runs, item.run_id), []).append(item)
    return [calls for calls in runs.values() if any(isinstance(c, ToolCallState) for c in calls)]


def clear_sent_text(chat: AgentChat) -> None:
    """Clear the server's copy of *chat*'s input as a message is sent from it.

    The browser clears the input only once the server has taken the message,
    so until its update arrives the server still holds the sent text. An
    approval docked meanwhile kept that text as the draft and put it back into
    the input once decided. The browser clears its own copy, so this one is
    cleared without echoing it back, which would drop what was typed since.
    """
    if chat.readonly or chat.feed.on_submit is None:
        return
    submit = chat.feed.on_submit

    def on_submit(event=None, instance=None):
        dock = chat.pending_dock
        # Docked, the input holds an approval's reason or a typed answer, which stays.
        owned = dock is not None and (dock.deciding is not None or dock.answering is not None)
        widget = chat.feed.active_widget
        if not owned and event is not None and event.new and widget.value_input == event.new:
            with param.discard_events(widget), edit_readonly(widget):
                widget.value_input = ""
        submit(event, instance)

    chat.feed.on_submit = on_submit


def use_what_i_did(chat: AgentChat, on_notices: t.Callable[[], t.Any] | None = None) -> None:
    """Fold each run of *chat* into one :class:`WhatIDid` block, as :class:`AnswerChat` does.

    For a chat built elsewhere, e.g. by ``AgentDrawer``, created with
    ``step_group=WhatIDid``. A refused or failed step is then a row of the
    block with its reason, rather than a card of its own.
    """
    if chat.step_group is not WhatIDid:
        raise ValueError("use_what_i_did needs a chat created with step_group=WhatIDid.")
    # AgentDrawer builds a plain AgentChat and takes no chat class, so its folding is set here.
    chat.fold_steps = lambda items: _fold_runs(chat, items)
    # The drawer's notices go to its stack; *on_notices* is told when a block's notices change.
    chat._sync_drawer_notices = on_notices
    chat._regroup()


class AnswerChat(AgentChat):
    """An ``AgentChat`` whose runs say what they did in a :class:`WhatIDid` block each."""

    on_show_sql = param.Callable(
        default=None,
        allow_None=True,
        doc="""
        Called with a run id and the tool call that ran SQL to show the SQL on
        the run's card. None leaves the link out.""",
    )

    on_notice_action = param.Callable(
        default=None,
        allow_None=True,
        doc="""
        Called with a notice's :class:`~panel_flowdash.agent.step_text.NoticeAction`,
        the run id and, for a menu, the item picked, for actions the chat does
        not carry out itself.""",
    )

    notice_feed = param.Parameter(
        default=None,
        doc="""
        Handed to the ``register_chat_notice`` hooks as ``feed=``: the
        :class:`~panel_flowdash.explore.ExploreFeed` showing this chat, so a
        hook can reach the session's UI or state.""",
    )

    on_trace = param.Callable(
        default=None,
        allow_None=True,
        doc="Called with a run id to open its trace. None leaves Open the trace out.",
    )

    footer_lead = param.List(
        default=[],
        doc="Shown first in the composer's footer, before the model picker, e.g. the chat's scope chip.",
    )

    waiting_placeholder = param.String(
        default="Type your next question; it waits until this answer is done",
        doc="The composer's placeholder while an answer is being made.",
    )

    approval_placeholder = param.String(
        default="Waiting for your answer above",
        doc="The composer's placeholder while the answer waits for an approval in the chat.",
    )

    scope_notice = param.Boolean(
        default=False,
        doc="""
        Whether the latest answer raised a notice pointing at the chat's scope
        (``ChatNotice.highlight_scope``), until the next question is asked.""",
    )

    answer_notices = param.ClassSelector(
        class_=ChatNotices,
        default=None,
        doc="""
        The stack above the input that the latest answer's notices go to, see
        :class:`ChatNotices`. By default the chat's own ``notices``.""",
    )

    column_width = param.Integer(
        default=None,
        allow_None=True,
        doc="The width of the reading column the messages and the composer are centred in.",
    )

    def __init__(self, state, **params):
        params.setdefault("show_usage", False)
        params.setdefault("show_model_calls", False)
        params.setdefault("step_group", WhatIDid)
        # A question asked while an answer is made waits as the stack's "Next: …" row.
        params.setdefault("queue_while_running", True)
        # The notices shown for the latest answer, by id, with the notice and run each was shown for,
        # and the run whose notices left on asking again.
        self._answer_shown: dict[str, tuple[ChatNotice, str]] = {}
        self._asked_after: str | None = None
        self._retired = False
        # Set while the runs shown may belong to a workspace that was left, until the next sync.
        self._stale = False
        # Counts the workspace switches, so an ask scheduled before one is dropped.
        self._generation = 0
        # The notice of each failed run, by root run id, with what its actions do.
        self._failed: dict[str, tuple[ChatNotice, t.Callable[[NoticeAction, t.Any], None]]] = {}
        super().__init__(state, **params)
        clear_sent_text(self)
        if self.answer_notices is None:
            self.answer_notices = ChatNotices(self.notices, self.notice_action)
        # The answers rendered while the chat was built raised their notices before it had a stack.
        self._sync_answer_notices()
        # A run started or the runs were replaced, e.g. by another workspace's.
        self._runs_watcher = self.state.param.watch(
            lambda _event: self._sync_answer_notices(), "runs"
        )
        gutter = CHAT_GUTTER_CSS if self.column_width else COMPACT_GUTTER_CSS
        self._feed._chat_log.sx = {
            **(self._feed._chat_log.sx or {}),
            "px": gutter,
            "boxSizing": "border-box",
        }
        if not self.readonly:
            self._feed._input_container.styles = {
                **self._feed._input_container.styles,
                **turn_column_styles(self.column_width),
            }
            input_layout = getattr(self._feed, "_input_layout", None)
            if input_layout is not None:
                input_layout.max_width = None
            widget = self._feed._widget
            widget.margin = top, right, _, left = m(3, 0)
            # The stack docked on the input follows the input's new margin, as AgentChat docked it on the old one.
            self.notices.margin = (0, right, 0, left)
            self.notices.styles = {**self.notices.styles, "margin-bottom": f"{-top}px"}
            for composer in self._feed._input_container.objects:
                composer.max_width = self.column_width
            if self.column_width:
                widget.param.update(
                    max_width=self.column_width,
                    stylesheets=[
                        *widget.stylesheets,
                        stylesheet("queued-question"),
                    ],
                )
        self._idle_placeholder = self.placeholder
        if not self.readonly:
            self.param.watch(lambda _event: self._sync_footer(), "footer_lead")
            self._sync_footer()
            self.state.param.watch(self._update_running, "pending_approvals")

    # ------------------------------------------------------------------
    # The composer: the footer's lead, and a question that waits
    # ------------------------------------------------------------------

    def _sync_footer(self):
        super()._sync_footer()
        lead = list(self.footer_lead)
        if not lead:
            return
        widget = self._feed._widget
        rest = [o for o in widget.footer_objects if all(o is not item for item in lead)]
        footer = [*lead, *rest]
        if len(footer) != len(widget.footer_objects) or any(
            a is not b for a, b in zip(footer, widget.footer_objects, strict=False)
        ):
            widget.footer_objects = footer

    def _update_running(self, *_):
        if self.readonly:
            return
        super()._update_running()
        running = self.state.running
        widget = self._feed._widget
        dock = self.pending_dock
        # While the dock decides or answers, the input holds the reason or the typed answer and says so.
        if dock is not None and (dock.deciding or dock.answering):
            widget.loading = running
            return
        if running and self.state.pending_approvals:
            placeholder = self.approval_placeholder
        elif running:
            placeholder = self.waiting_placeholder
        else:
            placeholder = getattr(self, "_idle_placeholder", self.placeholder)
        # Enter stays on, so a question typed meanwhile waits for the answer; the send button stops it.
        widget.param.update(loading=running, placeholder=placeholder)

    async def submit(self, text: str):
        if (text or "").strip() and self.readonly:
            return
        await super().submit(text)

    async def _dispatch(self, text: str):
        # Asking again ends the latest answer's notices; its markers stay.
        self.scope_notice = False
        self._asked_after = self._latest_run()
        self._sync_answer_notices()
        await super()._dispatch(text)

    def _latest_run(self) -> str | None:
        """Return the root run whose entries the chat shows last.

        Not the last in ``state.runs``: older runs paged in later, e.g. by
        Explore's "Show earlier requests", are added to it after the newer ones.
        A root run without entries yet is one just started.
        """
        runs = self.state.runs
        roots = [run.run_id for run in runs.values() if run.parent_run_id is None]
        if not roots:
            return None
        order: dict[str, int] = {}
        for item in self.state.items:
            root = root_run_id(runs, getattr(item, "run_id", None))
            if root is not None:
                order.setdefault(root, len(order))
        return max(reversed(roots), key=lambda run_id: (run_id not in order, order.get(run_id, 0)))

    def _sync_answer_notices(self):
        """Show the latest answer's notices in the stack, until the next question is asked."""
        if self._retired:
            return
        latest = self._latest_run()
        self._failed = {
            run: failed for run, failed in self._failed.items() if run in self.state.runs
        }
        current = not self._stale and latest is not None and latest != self._asked_after
        groups = [
            group
            for group in self._groups.values()
            if current and isinstance(group, WhatIDid) and group.run_id == latest
        ]
        self.scope_notice = any(
            notice.highlight_scope for group in groups for _, notice in group._notice_keys
        )
        if self.answer_notices is None or self.readonly:
            return
        shown: dict[str, tuple[ChatNotice, t.Callable[[NoticeAction, t.Any], None]]] = {}
        for group in groups:
            for view, (key, _) in zip(group.notice_views, group._notice_keys, strict=True):
                shown[f"{ANSWER_NOTICE}{key}"] = (view.notice, view.on_stack_action)
        if current and latest in self._failed:
            shown[f"{ANSWER_NOTICE}failed:{latest}"] = self._failed[latest]
        for gone in self._answer_shown.keys() - shown.keys():
            self.answer_notices.clear(gone)
        for nid, (notice, act) in shown.items():
            if self._answer_shown.get(nid) == (notice, latest):
                continue
            self.answer_notices.show(
                nid,
                notice,
                group="needs_you",
                on_action=self._guard(latest, act),
                run_id=latest,
            )
        self._answer_shown = {nid: (notice, latest) for nid, (notice, _) in shown.items()}

    def _guard(self, run_id: str, act: t.Callable[[NoticeAction, t.Any], None]):
        """Return *act*, dropped once *run_id* is no longer the chat's latest answer."""

        def guarded(action: NoticeAction, picked: t.Any):
            if (
                not self._retired
                and not self._stale
                and run_id in self.state.runs
                and run_id == self._latest_run()
                and run_id != self._asked_after
            ):
                act(action, picked)

        return guarded

    def clear_answer_notices(self):
        """Take the latest answer's notices and the queued question out of the stack for good."""
        self.cancel_queued()
        self._asked_after = self._latest_run()
        self._sync_answer_notices()

    def invalidate_answer_notices(self):
        """Hide the answer's notices and drop the queued question while the runs shown may be another workspace's.

        A late click on one of them, or an ask already scheduled, does nothing.
        :meth:`reconcile_answer_notices` shows the notices of the answer then
        current once the runs shown are the current workspace's again.
        """
        self.cancel_queued()
        self._stale = True
        self._generation += 1
        self._sync_answer_notices()

    def reconcile_answer_notices(self):
        """Show the current answer's notices again after :meth:`invalidate_answer_notices`."""
        if self._stale:
            self._stale = False
            self._sync_answer_notices()

    def retire(self):
        """Stop showing notices, for a chat replaced by another on the same stack."""
        self.clear_answer_notices()
        self._retired = True
        self.state.param.unwatch(self._runs_watcher)
        self.answer_notices = None
        self.notices.source = None

    # ------------------------------------------------------------------
    # Folding every step of a run into its block
    # ------------------------------------------------------------------

    def fold_steps(self, items: list) -> list[list]:
        """Fold every step of a run, its sub-runs' too, into the run's block once it has a tool call."""
        return _fold_runs(self, items)

    def _scroll(self):
        # The question stays where it is while its answer streams in below it.
        return

    def _place(self, items, tail_from, added, removed):
        super()._place(items, tail_from, added, removed)
        asked = [
            self._messages.get(id(item))
            for item in items
            if isinstance(item, MessageState) and item.role == "user" and not self._settled(item)
        ]
        if asked and asked[-1] is not None:
            # A new question goes to the top of the view, its answer filling in below.
            for index, obj in enumerate(self._feed.objects):
                if obj is asked[-1]:
                    self._feed._chat_log.scroll_to(index)
                    break

    def _message_params(self, user: str, created_at: float | None, compact: bool = False, **own):
        params = super()._message_params(user, created_at, compact=compact, **own)
        return apply_turn_message_defaults(params, column_width=self.column_width)

    def _update_cells(self, *_):
        super()._update_cells(*_)
        for row in self._cell_rows.values():
            if row.flex.margin != 0:
                row.flex.margin = 0

    # ------------------------------------------------------------------
    # A failed run
    # ------------------------------------------------------------------

    def _build(self, item):
        if isinstance(item, MessageState) and item.role == "user" and item.kind == "text":
            message = super()._build(item)
            if message is not None:
                earlier = any(
                    isinstance(other, MessageState) and other.role == "user"
                    for other in self._rendered[: self._index.get(id(item), 0)]
                )
                style_question_message(message, follow_up=earlier)
            return message
        if isinstance(item, MessageState) and item.kind == "error":
            notice = Notice(
                self._failed_notice(item),
                lambda action, picked, i=item: self._retry(action, i, picked),
            )
            self._views[id(item)] = notice
            run_id = root_run_id(self.state.runs, item.run_id)
            if run_id is not None:
                self._failed[run_id] = (notice.notice, notice.on_stack_action)
                self._sync_answer_notices()
            return pn.ui.ChatMessage(
                notice,
                **self._message_params(
                    self._agent_name(item.run_id),
                    item.created_at,
                    compact=True,
                    css_classes=["fd-run-failed"],
                ),
            )
        message = super()._build(item)
        if (
            message is not None
            and isinstance(item, MessageState)
            and item.role != "user"
            and item.kind == "text"
        ):
            style_answer_message(message)
        return message

    def _failed_notice(self, item: MessageState) -> ChatNotice:
        return failed_notice(self.state, item, self.models, self.model_id, self.readonly)

    def _question(self, run_id: str | None) -> str | None:
        root = root_run_id(self.state.runs, run_id)
        for message in self.state.messages.values():
            if (
                message.role == "user"
                and root_run_id(self.state.runs, message.run_id) == root
                and message.content
            ):
                return message.content
        return None

    def _retry(self, action: NoticeAction, item: MessageState, picked: t.Any = None):
        if action.action == "details":
            # Shown and hidden in the browser.
            return
        question = self._question(item.run_id)
        if not question or self.readonly:
            return
        if action.action == "retry_with" and isinstance(picked, dict) and picked.get("model_id"):
            self.model_id = picked["model_id"]
        self._ask(question, root_run_id(self.state.runs, item.run_id))

    def _ask(self, question: str, run_id: str | None = None):
        """Ask *question*, unless the chat no longer shows *run_id* by the time it is sent.

        The runs may be replaced, e.g. by another workspace's, between the click and the scheduled ask.
        """
        generation = self._generation

        async def run():
            if self._stale or generation != self._generation:
                return
            if run_id is not None and (self._retired or run_id not in self.state.runs):
                return
            await self.submit(question)

        pn.state.execute(run, schedule=True)

    # ------------------------------------------------------------------
    # Notices and the trace
    # ------------------------------------------------------------------

    def notice_action(self, action: NoticeAction, run_id: str | None, picked: t.Any = None):
        """Carry out a notice's *action*, or hand it to ``on_notice_action``."""
        if action.action == "ask" and action.arguments.get("question"):
            if not self.readonly:
                self._ask(str(action.arguments["question"]), root_run_id(self.state.runs, run_id))
            return
        if self.on_notice_action is not None:
            self.on_notice_action(action, run_id, picked)

    def can_trace(self, run_id: str | None) -> bool:
        return self.on_trace is not None and run_id is not None

    def open_trace(self, run_id: str | None):
        if self.on_trace is not None and run_id is not None:
            self.on_trace(run_id)


__all__ = [
    "ANSWER_NOTICE",
    "AnswerChat",
    "ChatNotices",
    "Notice",
    "WhatIDid",
    "clear_sent_text",
    "failed_notice",
    "marker_data",
    "notice_data",
    "use_what_i_did",
]
