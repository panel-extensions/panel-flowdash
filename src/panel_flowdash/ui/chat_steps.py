"""The chat page's answers: "What I did" in plain words, notices, and a failed run's Retry.

:class:`AnswerChat` is panel-agents' ``AgentChat`` in its document layout,
with each run's tool and model calls folded into one :class:`WhatIDid` block
instead of a row per call. Collapsed, the block is one sentence built from the
steps ("Looked at turbines · drew a chart · 3.6 s"); open, it lists each step
in plain words (see :mod:`panel_flowdash.agent.step_text`) with what it
touched and its time, and the model and call count at its foot, with the model
calls and the trace one click further. It opens itself while the answer is
made and when a step failed. Tokens and cost are never shown under an answer.

A step can raise a notice (:class:`~panel_flowdash.agent.step_text.ChatNotice`),
shown under the block with its actions, e.g. data outside the chat's scope;
a run that stopped with an error shows one with Retry, Retry with another
model and Show details.
"""

from __future__ import annotations

import time
import typing as t
from html import escape

import panel as pn
import panel_material_ui as pmui
import param
from panel_agents import AgentChat
from panel_agents.artifacts.model import root_run_id
from panel_agents.components.model_picker import ModelChoice
from panel_agents.state import MessageState, ModelCallState, ToolCallState

from panel_flowdash.agent.step_text import (
    ChatNotice,
    NoticeAction,
    describe,
    format_duration,
    notice_for,
    summary_parts,
)
from panel_flowdash.agent.steps import RETRIED
from panel_flowdash.ui.text import escape_markdown, text_typography

_STEP_TYPES = (ToolCallState, ModelCallState)

# FlowDash's tools that change what the chat holds, so a run that stopped after one changed it.
_EDITING_TOOLS = frozenset(
    {"add_node", "set_config", "connect", "disconnect", "remove_node", "set_transform"}
)

#: How often a running answer's elapsed time is brought up to date, in milliseconds.
TICK_MS = 1000

_ICONS = {
    "success": ("check_circle", "success.main"),
    "failed": ("error", "error.main"),
    "denied": ("block", "error.main"),
    "running": ("progress_activity", "primary.main"),
    "pending": ("progress_activity", "primary.main"),
    "stopped": ("error", "text.secondary"),
}

_NOTICE_ICONS = {"info": "filter_alt", "warning": "lock", "error": "error_outline"}

_CSS = """
:host { width: 100%; }
.fd-step { display: grid; grid-template-columns: 24px 1fr auto; column-gap: 8px; align-items: start;
  padding: 6px 0; font-size: 0.875rem; color: var(--mui-palette-text-primary); }
.fd-step-icon { font-family: 'Material Icons', 'Material Symbols Outlined'; font-size: 20px; line-height: 20px;
  font-feature-settings: 'liga'; -webkit-font-feature-settings: 'liga'; }
.fd-step-icon.success { color: var(--mui-palette-success-main); }
.fd-step-icon.failed, .fd-step-icon.denied { color: var(--mui-palette-error-main); }
.fd-step-approval { font-size: 0.8125rem; color: var(--mui-palette-success-main); }
.fd-step-approval.denied { color: var(--mui-palette-error-main); }
.fd-step-icon.stopped { color: var(--mui-palette-text-secondary); }
.fd-step-icon.running, .fd-step-icon.pending { color: var(--mui-palette-primary-main);
  animation: fd-spin 1.2s linear infinite; }
@keyframes fd-spin { to { transform: rotate(360deg); } }
.fd-step-title { font-weight: 500; }
.fd-step.running .fd-step-title { color: var(--mui-palette-primary-main); }
.fd-step.failed .fd-step-title { color: var(--mui-palette-error-main); }
.fd-step-detail { color: var(--mui-palette-text-secondary); font-size: 0.8125rem; margin-top: 2px;
  overflow-wrap: anywhere; }
.fd-step-error { color: var(--mui-palette-error-main); font-size: 0.8125rem; margin-top: 2px; white-space: pre-line; }
.fd-step-time { color: var(--mui-palette-text-secondary); font-size: 0.8125rem; white-space: nowrap;
  font-variant-numeric: tabular-nums; }
.fd-step-sql { grid-column: 2 / 4; margin: 6px 0 0; padding: 10px 12px; border-radius: 6px;
  background: var(--mui-palette-action-hover); font-size: 0.8125rem; white-space: pre-wrap; overflow-x: auto; }
.fd-model-calls { font-size: 0.8125rem; color: var(--mui-palette-text-secondary); padding: 4px 0 4px 32px; }
.fd-model-calls div { padding: 2px 0; font-variant-numeric: tabular-nums; }
"""

# The block is a plain line while collapsed and a card while open.
_BOX_CSS = """
:host(.fd-what-i-did.open) { border: 1px solid var(--mui-palette-divider); border-radius: 10px;
  padding: 4px 14px 8px 10px; }
:host(.fd-what-i-did) { width: 100%; box-sizing: border-box; }
"""

_DETAILS_CSS = """
.fd-notice-details-text { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font-family: monospace;
  font-size: 0.8rem; color: var(--mui-palette-text-secondary); }
"""

_NOTICE_CSS = """
:host(.fd-chat-notice) { border-radius: 10px; padding: 12px 16px; box-sizing: border-box; width: 100%; }
:host(.fd-chat-notice.info) { background: color-mix(in srgb, var(--mui-palette-primary-main) 9%, transparent); }
:host(.fd-chat-notice.warning) { background: color-mix(in srgb, var(--mui-palette-warning-main) 14%, transparent); }
:host(.fd-chat-notice.error) { background: color-mix(in srgb, var(--mui-palette-error-main) 10%, transparent); }
"""

# Follow-ups stack as turns, a divider above each.
_FOLLOW_UP_CSS = """
.chat-message-meta .MuiTypography-caption.chat-message-hover { opacity: 1 !important; }
:host(.fd-follow-up) { border-top: 1px solid var(--mui-palette-divider); padding-top: 20px; margin-top: 20px !important; }
"""

_PLACEHOLDER_HTML = """
<div class="fd-placeholder" role="status">
  <div class="fd-placeholder-note"><span class="material-icons" aria-hidden="true">bar_chart</span>
  The answer will appear here when it's ready<span class="fd-dots" aria-hidden="true"><i></i><i></i><i></i></span></div>
  <div class="fd-placeholder-bars" aria-hidden="true"><i style="height:90%"></i><i style="height:38%"></i>
  <i style="height:34%"></i><i style="height:28%"></i><i style="height:24%"></i><i style="height:20%"></i>
  <i style="height:16%"></i><i style="height:12%"></i></div>
</div>
"""

_PLACEHOLDER_CSS = """
:host { width: 100%; }
.fd-placeholder { border: 1.5px dashed var(--mui-palette-divider); border-radius: 10px; padding: 14px 16px 16px; }
.fd-placeholder-note { display: flex; align-items: center; gap: 8px; color: var(--mui-palette-text-secondary);
  font-size: 0.875rem; }
.fd-placeholder-note .material-icons { font-size: 18px; padding: 4px; border-radius: 6px;
  background: var(--mui-palette-action-hover); }
.fd-dots i { display: inline-block; width: 5px; height: 5px; margin-left: 3px; border-radius: 50%;
  background: var(--mui-palette-text-secondary); animation: fd-dot 1.2s infinite ease-in-out; }
.fd-dots i:nth-child(2) { animation-delay: 0.2s; } .fd-dots i:nth-child(3) { animation-delay: 0.4s; }
@keyframes fd-dot { 0%, 80%, 100% { opacity: 0.3; } 40% { opacity: 1; } }
.fd-placeholder-bars { display: flex; align-items: flex-end; gap: 14px; height: 130px; margin-top: 14px;
  border-bottom: 1px solid var(--mui-palette-divider); }
.fd-placeholder-bars i { flex: 1; border-radius: 3px 3px 0 0; background: var(--mui-palette-action-hover); }
"""

_SPIN_CSS = """
:host(.running) .MuiButton-startIcon { animation: fd-spin 1.2s linear infinite; }
@keyframes fd-spin { to { transform: rotate(360deg); } }
"""

_HEADER_SX = {
    "textTransform": "none",
    "fontWeight": 400,
    "justifyContent": "flex-start",
    "color": "text.secondary",
    "px": 0.5,
    "minWidth": 0,
}


def _status(call: ToolCallState) -> str:
    return call.status if call.status in _ICONS else "running"


def _call_time(call: ToolCallState | ModelCallState, now: float | None = None) -> float | None:
    start, end = call.started_at, call.ended_at
    if start is None:
        return None
    if end is None:
        return (now or time.time()) - start
    return end - start


def approval_text(call: ToolCallState) -> str | None:
    """Say how the approval *call* waited for was decided, e.g. "Approved by ada", or None."""
    request = getattr(call, "approval", None)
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


def _step_html(call: ToolCallState, now: float, live: bool = True) -> str:
    text = describe(call)
    status = _status(call)
    if not live and status in ("running", "pending"):
        # The run stopped before the step ended.
        status = "stopped"
    running = status in ("running", "pending")
    if running:
        title = f"{text.running}…"
    elif status in ("failed", "denied", "stopped"):
        title = f"Tried to {text.running[:1].lower()}{text.running[1:]}"
    else:
        title = text.title
    icon = _ICONS[status][0]
    parts = [
        f'<span class="fd-step-icon {status}" aria-hidden="true">{icon}</span>',
        f'<div><div class="fd-step-title">{escape(title)}</div>',
    ]
    if text.detail:
        parts.append(f'<div class="fd-step-detail">{escape(text.detail)}</div>')
    if status in ("failed", "denied") and call.error:
        parts.append(f'<div class="fd-step-error">{escape(call.error)}</div>')
    if (decision := approval_text(call)) is not None:
        parts.append(f'<div class="fd-step-approval {status}">{escape(decision)}</div>')
    parts.append("</div>")
    seconds = _call_time(call, now) if live or call.ended_at is not None else None
    parts.append(f'<span class="fd-step-time">{escape(format_duration(seconds))}</span>')
    if running and text.sql:
        parts.append(f'<pre class="fd-step-sql">{escape(text.sql)}</pre>')
    label = escape(f"{title}. {text.detail}" if text.detail else title, quote=True)
    return f'<div class="fd-step {status}" role="listitem" aria-label="{label}">{"".join(parts)}</div>'


def _model_line(call: ModelCallState) -> str:
    parts = [call.model or "Model", f"{call.input_tokens:,} in", f"{call.output_tokens:,} out"]
    if call.cost_usd is not None:
        parts.append(f"${call.cost_usd:.4f}")
    if (seconds := _call_time(call)) is not None:
        parts.append(format_duration(seconds))
    if call.status == "failed":
        parts.append("failed")
    return f"<div>{escape(' · '.join(parts))}</div>"


class Notice(pn.viewable.Viewer):
    """A notice under an answer: what happened, and what to do about it."""

    def __init__(
        self, notice: ChatNotice, on_action: t.Callable[[NoticeAction], None] | None = None
    ):
        super().__init__()
        self.notice = notice
        icon, color = (
            _NOTICE_ICONS.get(notice.severity, "info"),
            {
                "info": "primary.main",
                "warning": "warning.dark",
                "error": "error.main",
            }.get(notice.severity, "primary.main"),
        )
        self.buttons: list = []
        for action in notice.actions:
            if action.menu:
                button = pmui.MenuButton(
                    label=action.label,
                    items=[dict(item) for item in action.menu],
                    variant="outlined",
                    size="small",
                    margin=(0, 8, 0, 0),
                    sx={"textTransform": "none"},
                    css_classes=["fd-notice-action"],
                )
                button.on_click(lambda item, a=action: on_action and on_action(a, item))
            else:
                button = pmui.Button(
                    label=action.label,
                    icon=action.icon or None,
                    variant="contained"
                    if action.primary
                    else ("text" if action.quiet else "outlined"),
                    size="small",
                    margin=(0, 8, 0, 0),
                    sx={"textTransform": "none"},
                    css_classes=["fd-notice-action"],
                )
                button.on_click(lambda _event, a=action: on_action and on_action(a, None))
            self.buttons.append(button)
        self.details = pn.pane.HTML(
            f'<pre class="fd-notice-details-text">{escape(notice.details or "")}</pre>',
            visible=False,
            margin=(8, 0, 0, 0),
            sizing_mode="stretch_width",
            stylesheets=[_DETAILS_CSS],
            css_classes=["fd-notice-details"],
        )
        body = pn.Column(
            text_typography(
                notice.title, variant="subtitle2", margin=0, css_classes=["fd-notice-title"]
            ),
            *(
                [
                    text_typography(
                        notice.text, variant="body2", margin=0, css_classes=["fd-notice-text"]
                    )
                ]
                if notice.text
                else []
            ),
            *([pn.Row(*self.buttons, margin=(10, 0, 0, 0))] if self.buttons else []),
            self.details,
            margin=0,
            sizing_mode="stretch_width",
        )
        self._layout = pn.Row(
            pmui.Typography(
                f'<span class="material-icons" aria-hidden="true">{icon}</span>',
                margin=(0, 12, 0, 0),
                sx={"color": color, "lineHeight": 1},
            ),
            body,
            margin=(8, 0),
            sizing_mode="stretch_width",
            css_classes=["fd-chat-notice", notice.severity],
            stylesheets=[_NOTICE_CSS],
        )

    def toggle_details(self):
        self.details.visible = not self.details.visible

    def __panel__(self):
        """Render it."""
        return self._layout


class WhatIDid:
    """The steps of one run as one block: a sentence that opens to a row per step.

    It stands in for panel-agents' folded step group, so it has the group's
    ``message``, ``calls``, ``expanded``, ``update``, ``toggle`` and ``release``.
    """

    def __init__(self, chat: AnswerChat, user: str):
        self.chat = chat
        self.calls: list = []
        self.expanded = False
        # Whether the person opened or closed it, which then sticks.
        self._chosen: bool | None = None
        self._watched: set[int] = set()
        self._tick = None
        self._show_models = False
        self.header = pmui.Button(
            variant="text",
            size="small",
            margin=0,
            sx=_HEADER_SX,
            css_classes=["fd-what-i-did-summary"],
            stylesheets=[_SPIN_CSS],
            on_click=lambda _event: self.toggle(),
        )
        self.failed_note = pmui.Typography(
            "",
            variant="body2",
            visible=False,
            margin=(0, 0, 0, 4),
            sx={"color": "error.main", "whiteSpace": "nowrap", "alignSelf": "center"},
            css_classes=["fd-what-i-did-failed"],
        )
        self.steps = pn.pane.HTML(
            "", margin=0, sizing_mode="stretch_width", stylesheets=[_CSS], css_classes=["fd-steps"]
        )
        self.sql_links = pn.Row(margin=(0, 0, 0, 32), css_classes=["fd-step-sql-links"])
        self.model_label = pmui.Typography(
            "",
            variant="caption",
            margin=0,
            disable_math=True,
            sx={"color": "text.secondary", "alignSelf": "center"},
        )
        self.models_button = pmui.Button(
            label="Show model calls",
            variant="text",
            size="small",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["fd-show-model-calls"],
            on_click=lambda _event: self._toggle_models(),
        )
        self.trace_button = pmui.Button(
            label="Open the trace",
            variant="text",
            size="small",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["fd-open-trace"],
            on_click=lambda _event: self.chat.open_trace(self.run_id),
        )
        self.model_calls = pn.pane.HTML(
            "", margin=0, visible=False, stylesheets=[_CSS], css_classes=["fd-model-call-list"]
        )
        self.foot = pn.Row(
            self.model_label,
            pn.layout.HSpacer(),
            self.models_button,
            self.trace_button,
            margin=(4, 0, 0, 32),
            sizing_mode="stretch_width",
            css_classes=["fd-what-i-did-foot"],
        )
        self.body = pn.Column(
            self.steps,
            self.sql_links,
            self.foot,
            self.model_calls,
            margin=0,
            sizing_mode="stretch_width",
            visible=False,
        )
        self.notices = pn.Column(margin=0, sizing_mode="stretch_width", css_classes=["fd-notices"])
        # Where the answer will land, while it is made.
        self.placeholder = pn.pane.HTML(
            _PLACEHOLDER_HTML,
            margin=(12, 0, 0, 0),
            sizing_mode="stretch_width",
            visible=False,
            stylesheets=[_PLACEHOLDER_CSS],
            css_classes=["fd-answer-placeholder"],
        )
        self._notice_keys: list = []
        self.notice_views: list[Notice] = []
        self.box = pn.Column(
            pn.Row(self.header, self.failed_note, margin=0),
            self.body,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-what-i-did"],
            stylesheets=[_BOX_CSS],
        )
        self.message = pmui.ChatMessage(
            pn.Column(
                self.box, self.notices, self.placeholder, margin=0, sizing_mode="stretch_width"
            ),
            **chat._message_params(
                user, None, compact=True, css_classes=["fd-what-i-did-message"]
            ),
        )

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
        self.calls = list(calls)
        self._sync()

    def toggle(self):
        self._chosen = not self.expanded
        self._sync()

    def release(self):
        self._stop_tick()

    # ------------------------------------------------------------------

    def _run(self):
        run_id = self.run_id
        return self.chat.state.runs.get(run_id) if run_id else None

    def _running(self) -> bool:
        run = self._run()
        return run is not None and run.status == "running"

    def _failed(self) -> list[ToolCallState]:
        return [c for c in self.tool_calls if c.status in ("failed", "denied")]

    def _summary(self, now: float) -> tuple[str, str]:
        """Return the sentence the block reads, and the failure note beside it."""
        run = self._run()
        tools = self.tool_calls
        failed = self._failed()
        running = self._running()
        if run is not None and run.started_at is not None:
            end = run.ended_at if run.ended_at is not None and not running else now
            seconds = end - run.started_at
        else:
            starts = [c.started_at for c in self.calls if c.started_at is not None]
            ends = [c.ended_at for c in self.calls if c.ended_at is not None]
            seconds = max(ends) - min(starts) if starts and ends else None
        duration = format_duration(seconds)
        if running:
            n = len(tools)
            parts = ["Working", f"step {n}" if n else "thinking"]
        elif run is not None and run.status in ("error", "cancelled"):
            n = len(tools)
            parts = [f"Stopped after {n} step{'s' * (n != 1)}"]
        else:
            done = [c for c in tools if c.status == "success"]
            parts = summary_parts(done)
            if not parts and done:
                # No step said what it adds to the summary: the first one's title stands for them.
                more = len(done) - 1
                parts = [
                    describe(done[0]).title
                    + (f" and {more} more step{'s' * (more != 1)}" if more else "")
                ]
            elif not parts:
                n = len(tools)
                parts = [f"{n} step{'s' * (n != 1)}"]
            if parts:
                parts[0] = parts[0][:1].upper() + parts[0][1:]
        if duration:
            parts.append(duration)
        note = ""
        if failed and not running:
            retried = [c for c in failed if RETRIED in (c.error or "")]
            n = len(failed)
            if retried and len(retried) == n:
                note = f"{n} failed and {'was' if n == 1 else 'were'} fixed"
            else:
                note = f"{n} failed"
        return " · ".join(parts), note

    def _sync(self):
        now = time.time()
        running = self._running()
        failed = bool(self._failed())
        expanded = self._chosen if self._chosen is not None else (running or failed)
        self.expanded = expanded
        summary, note = self._summary(now)
        run = self._run()
        status = "running" if running else ("failed" if failed else "success")
        if run is not None and run.status in ("error", "cancelled"):
            status = "stopped"
        icon, color = _ICONS[status]
        self.header.param.update(
            label=summary,
            icon=icon,
            end_icon="expand_less" if expanded else "expand_more",
            sx={**_HEADER_SX, "& .MuiButton-startIcon": {"color": color}},
            css_classes=["fd-what-i-did-summary", *(["running"] if running else [])],
            description=f"{summary}{', ' + note if note else ''}, {'collapse' if expanded else 'expand'}",
        )
        self.failed_note.param.update(object=f"· {note}" if note else "", visible=bool(note))
        self.box.css_classes = ["fd-what-i-did", *(["open"] if expanded else [])]
        self.body.visible = expanded
        if expanded:
            rows = "".join(_step_html(c, now, running) for c in self.tool_calls)
            self.steps.object = f'<div role="list" aria-label="What I did">{rows}</div>'
            self._sync_sql_links()
            models = self.model_calls_of
            names = sorted({c.model for c in models if c.model})
            calls = f"{len(models)} model call{'s' * (len(models) != 1)}"
            self.model_label.object = (
                escape_markdown(" · ".join([*names[:2], calls])) if models else ""
            )
            self.models_button.param.update(
                visible=bool(models),
                label="Hide model calls" if self._show_models else "Show model calls",
            )
            self.trace_button.visible = self.chat.can_trace(self.run_id)
            self.model_calls.param.update(
                object="".join(_model_line(c) for c in models),
                visible=self._show_models and bool(models),
            )
        self._sync_notices()
        self.placeholder.visible = running
        if running:
            self._start_tick()
        else:
            self._stop_tick()

    def _sync_sql_links(self):
        if self.chat.on_show_sql is None:
            self.sql_links.visible = False
            return
        sql = [c for c in self.tool_calls if c.status == "success" and describe(c).sql]
        if [getattr(b, "_call", None) for b in self.sql_links] == sql:
            return
        buttons = []
        for call in sql:
            button = pmui.Button(
                label="SQL on the card",
                icon="code",
                variant="text",
                size="small",
                margin=0,
                sx={"textTransform": "none"},
                css_classes=["fd-sql-on-card"],
            )
            button._call = call
            button.on_click(lambda _event, c=call: self.chat.on_show_sql(self.run_id, c))
            buttons.append(button)
        self.sql_links[:] = buttons
        self.sql_links.visible = bool(buttons)

    def _sync_notices(self):
        found = [(c.tool_call_id, n) for c in self.tool_calls if (n := notice_for(c)) is not None]
        keys = [(cid, n) for cid, n in found]
        if keys == self._notice_keys:
            return
        self._notice_keys = keys
        self.notice_views = [
            Notice(
                n, lambda action, item, run=self.run_id: self.chat.notice_action(action, run, item)
            )
            for _, n in found
        ]
        self.notices[:] = [view.__panel__() for view in self.notice_views]
        self.chat._sync_scope_notice()

    def _toggle_models(self):
        self._show_models = not self._show_models
        self._sync()

    def _start_tick(self):
        if self._tick is not None:
            return
        doc = pn.state.curdoc
        if doc is None or doc.session_context is None:
            return
        self._tick = pn.state.add_periodic_callback(self._sync, period=TICK_MS)

    def _stop_tick(self):
        if self._tick is not None:
            self._tick.stop()
            self._tick = None


class AnswerChat(AgentChat):
    """An ``AgentChat`` whose runs say what they did in a :class:`WhatIDid` block each.

    It overrides ``AgentChat`` internals, which is why panel-agents is capped
    below 0.2. ``_regroup`` is panel-agents' own with ``WhatIDid`` in place of
    its step row; once panel-agents' ``step_group`` factory
    (panel-extensions/panel-agents#69) is released, ``step_group=WhatIDid``
    replaces the copy, with ``WhatIDid.update`` hiding its members' messages.
    """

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

    on_trace = param.Callable(
        default=None,
        allow_None=True,
        doc="Called with a run id to open its trace. None leaves Open the trace out.",
    )

    footer_lead = param.List(
        default=[],
        doc="Shown first in the composer's footer, before the model picker, e.g. the chat's scope chip.",
    )

    queued = param.String(
        default=None,
        allow_None=True,
        doc="The question typed while an answer was being made, asked once it is done.",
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

    column_width = param.Integer(
        default=None,
        allow_None=True,
        doc="The width of the reading column the messages and the composer are centred in.",
    )

    def __init__(self, state, **params):
        params.setdefault("show_usage", False)
        params.setdefault("show_model_calls", False)
        super().__init__(state, **params)
        if self.column_width and not self.readonly:
            widget = self._feed._widget
            widget.param.update(
                max_width=self.column_width,
                stylesheets=[
                    *widget.stylesheets,
                    ":host { margin-left: auto !important; margin-right: auto !important; }",
                ],
            )
        self._idle_placeholder = self.placeholder
        self.queue_note = pmui.Typography(
            "",
            disable_math=True,
            variant="caption",
            visible=False,
            margin=(0, 0, 4, 0),
            sx={"color": "text.secondary", "textAlign": "center", "display": "block"},
            sizing_mode="stretch_width",
            css_classes=["fd-queued-question"],
        )
        if not self.readonly:
            self.param.watch(lambda _event: self._sync_footer(), "footer_lead")
            self._sync_footer()
            self.state.param.watch(self._update_running, "pending_approvals")

    # ------------------------------------------------------------------
    # The composer: the footer's lead, and a question that waits
    # ------------------------------------------------------------------

    def _sync_footer(self):
        super()._sync_footer()
        lead = list(getattr(self, "footer_lead", None) or [])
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
        running = self.state.running
        if running and self.state.pending_approvals:
            placeholder = self.approval_placeholder
        elif running:
            placeholder = self.waiting_placeholder
        else:
            placeholder = getattr(self, "_idle_placeholder", self.placeholder)
        # Enter stays on, so a question typed meanwhile waits for the answer; the send button stops it.
        widget = self._feed._widget
        widget.param.update(disabled_enter=False, loading=running, placeholder=placeholder)
        if not running and getattr(self, "queue_note", None) is not None and self.queued:
            question, self.queued = self.queued, None
            self._sync_queue()

            async def ask():
                await self.submit(question)

            pn.state.execute(ask, schedule=True)

    async def submit(self, text: str):
        text = (text or "").strip()
        if text and self.readonly:
            return
        if text and self.state.running:
            self.queued = text
            self._sync_queue()
            return
        if text:
            self.scope_notice = False
        await super().submit(text)

    def _sync_scope_notice(self):
        roots = [run for run in self.state.runs.values() if run.parent_run_id is None]
        if not roots:
            return
        latest = roots[-1].run_id
        self.scope_notice = any(
            notice.highlight_scope
            for group in self._groups.values()
            if isinstance(group, WhatIDid) and group.run_id == latest
            for _, notice in group._notice_keys
        )

    def _sync_queue(self):
        queued = self.queued
        self.queue_note.param.update(
            object=f"Next: “{escape_markdown(queued)}”, asked when this answer is done"
            if queued
            else "",
            visible=bool(queued),
        )

    # ------------------------------------------------------------------
    # Folding every step of a run into its block
    # ------------------------------------------------------------------

    def _foldable(self, item) -> bool:
        if isinstance(item, ToolCallState) and item.approval is not None:
            # An approval waits on its own card; once decided it is a step like the others.
            return item.approval.status != "pending"
        return True

    def _fold_runs(self) -> dict[int, list]:
        runs: dict[str, list] = {}
        for item in self._rendered:
            if isinstance(item, _STEP_TYPES) and self._foldable(item):
                run = root_run_id(self.state.runs, item.run_id)
                runs.setdefault(run, []).append(item)
        return {
            id(calls[0]): calls
            for calls in runs.values()
            if any(isinstance(c, ToolCallState) for c in calls)
        }

    def _step_visible(self, item) -> bool:
        if id(item) in self._group_of:
            return False
        if isinstance(item, ModelCallState):
            return False
        return True

    def _regroup(self, *_, new=(), tail_from=None):
        wanted = self._fold_runs()
        stale = [key for key in self._groups if key not in wanted]
        for key in stale:
            self._groups[key].release()
        added, group_of = [], {}
        for key, calls in wanted.items():
            group = self._groups.get(key)
            if group is None:
                group = self._groups[key] = WhatIDid(self, self._agent_name(calls[0].run_id))
                added.append(group)
            for call in calls:
                group_of[id(call)] = group
        self._group_of = group_of
        for key, calls in wanted.items():
            self._groups[key].update(calls)
        for key in self._built_models:
            if key not in group_of:
                self._messages[key].visible = False
        for item in list(self._messages):
            if item in group_of and self._messages[item].visible:
                self._messages[item].visible = False
        shown = [item for item in self._unbuilt.values() if self._step_visible(item)]
        for item in shown:
            self._build_step(item)
        built = {id(item) for item in shown}
        placed = [
            item for item in new if id(item) in self._messages and id(item) not in built
        ] + shown
        self._place(placed, tail_from, added, [self._groups.pop(key) for key in stale])
        self._drop_settled()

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
                message.param.update(
                    css_classes=[
                        *message.css_classes,
                        "fd-question",
                        *(["fd-follow-up"] if earlier else []),
                    ],
                    stylesheets=[*message.stylesheets, _FOLLOW_UP_CSS],
                )
            return message
        if isinstance(item, MessageState) and item.kind == "error":
            notice = Notice(
                self._failed_notice(item),
                lambda action, picked, i=item: self._retry(action, i, picked),
            )
            self._views[id(item)] = notice
            return pmui.ChatMessage(
                notice,
                **self._message_params(
                    self._agent_name(item.run_id),
                    item.created_at,
                    compact=True,
                    css_classes=["fd-run-failed"],
                ),
            )
        return super()._build(item)

    def _failed_notice(self, item: MessageState) -> ChatNotice:
        error = item.content or ""
        lowered = error.lower()
        timeout = "timeout" in lowered or "timed out" in lowered
        run_id = root_run_id(self.state.runs, item.run_id)
        model = next(
            (
                c.model
                for c in self.state.model_calls.values()
                if c.model and root_run_id(self.state.runs, c.run_id) == run_id
            ),
            None,
        )
        who = model or "The model"
        changed = any(
            call.status == "success" and call.tool_name in _EDITING_TOOLS
            for call in self.state.tool_calls.values()
            if root_run_id(self.state.runs, call.run_id) == run_id
        )
        title = (
            "The model didn't answer in time" if timeout else "The answer stopped with an error"
        )
        text = (
            f"{who} stopped responding before the answer was done."
            if timeout
            else f"{who} ran into a problem before the answer was done."
        )
        text += (
            " The steps it finished are kept." if changed else " Nothing in this chat was changed."
        )
        others = [
            {"label": choice.name, "model_id": choice.id}
            for choice in (ModelChoice.coerce(m) for m in self.models)
            if choice.id != self.model_id
        ]
        actions = []
        if not self.readonly:
            actions.append(NoticeAction("Retry", "retry", icon="refresh", primary=True))
            if others:
                actions.append(
                    NoticeAction("Retry with another model", "retry_with", menu=tuple(others))
                )
        actions.append(NoticeAction("Show details", "details", quiet=True))
        return ChatNotice("error", title, text, tuple(actions), details=error)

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
            view = self._views.get(id(item))
            if isinstance(view, Notice):
                view.toggle_details()
            return
        question = self._question(item.run_id)
        if not question or self.readonly:
            return
        if action.action == "retry_with" and isinstance(picked, dict) and picked.get("model_id"):
            self.model_id = picked["model_id"]

        self._ask(question)

    def _ask(self, question: str):
        async def run():
            await self.submit(question)

        pn.state.execute(run, schedule=True)

    # ------------------------------------------------------------------
    # Notices and the trace
    # ------------------------------------------------------------------

    def notice_action(self, action: NoticeAction, run_id: str | None, picked: t.Any = None):
        """Carry out a notice's *action*, or hand it to ``on_notice_action``."""
        if action.action == "ask" and action.arguments.get("question"):
            if not self.readonly:
                self._ask(str(action.arguments["question"]))
            return
        if self.on_notice_action is not None:
            self.on_notice_action(action, run_id, picked)

    def can_trace(self, run_id: str | None) -> bool:
        return self.on_trace is not None and run_id is not None

    def open_trace(self, run_id: str | None):
        if self.on_trace is not None and run_id is not None:
            self.on_trace(run_id)


__all__ = ["AnswerChat", "Notice", "WhatIDid"]
