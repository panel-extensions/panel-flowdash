"""The approval card of a chat or Explore answer: a held tool call, why it asks, and who may decide.

It is panel-agents' ``ApprovalCard``, so the tool call card still embeds
it and the decision still goes through ``RunState.resolve_approval``. On top
of it, only the person who asked may decide: the card says so under the
arguments, and anyone else, or anyone on a read-only chat, sees what is
asked and that it waits, without the buttons. An argument that names an
answer of the chat, such as the chart to post, is shown as a chip.
"""

from __future__ import annotations

import html
import json
import re
import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel_agents.components.approval import ApprovalCard

from panel_flowdash.mcp import parse_mcp_tool_name
from panel_flowdash.ui.answer_card import MENTION_PATTERN
from panel_flowdash.ui.chips import chip as role_chip

_CSS = """
.fd-approval-args { display: grid; grid-template-columns: minmax(80px, max-content) 1fr;
  border: 1px solid var(--mui-palette-divider); border-radius: var(--fd-radius-sm, 4px); font-size: 0.875rem; }
.fd-approval-args > div { padding: 8px 12px; border-bottom: 1px solid var(--mui-palette-divider);
  min-width: 0; overflow-wrap: anywhere; }
.fd-approval-args > div:nth-last-child(-n+2) { border-bottom: 0; }
.fd-approval-key { color: var(--mui-palette-text-secondary);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: var(--fd-text-md, 0.8125rem);
  background: var(--mui-palette-action-hover); }
.fd-approval-val { color: var(--mui-palette-text-primary); white-space: pre-wrap; }
.fd-approval-val code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: var(--fd-text-md, 0.8125rem); }
.fd-approval-chip { display: inline-flex; align-items: center; gap: var(--fd-space-2, 4px); padding: var(--fd-space-1, 2px) var(--fd-space-4, 12px);
  border-radius: var(--fd-radius-full, 999px); border: 1px solid var(--mui-palette-primary-main);
  color: var(--mui-palette-primary-main); font-size: 0.8125rem; }
.fd-approval-chip .material-icons-outlined { font-size: 1rem; }
"""

_MENTION = re.compile(rf"^\s*{MENTION_PATTERN}\s*$")


def tool_parts(tool_name: str) -> tuple[str | None, str]:
    """Return the MCP server of *tool_name*, if it is an MCP tool, and the tool's own name."""
    parsed = parse_mcp_tool_name(tool_name)
    return parsed if parsed is not None else (None, tool_name)


def why_it_asks(tool_name: str) -> str:
    """Say why the project holds a call to *tool_name* back."""
    server, _ = tool_parts(tool_name)
    if server is not None:
        return (
            f"The {server} MCP server's tools act outside FlowDash, "
            "so the project asks before each one."
        )
    return "The project asks before the assistant does this."


class ChatApprovalCard(ApprovalCard):
    """panel-agents' ``ApprovalCard`` for a chat: only the person who asked decides.

    ``asked_by`` is who asked the question whose run waits, ``you`` the
    person looking at the card; on a ``read_only`` chat nobody decides here.
    ``attachments`` names the answer an argument refers to, e.g. a node's
    card title, or returns None.
    """

    asked_by = param.String(
        default=None, allow_None=True, doc="Who asked the question that waits."
    )

    you = param.String(default=None, allow_None=True, doc="The person looking at the card.")

    read_only = param.Boolean(default=False, doc="Whether the chat is read-only here.")

    attachments = param.Callable(
        default=None,
        allow_None=True,
        doc="""
        Called with an argument's text; returns the title of the answer it
        names, shown as a chip, or None.""",
    )

    def __init__(self, request=None, state=None, **params):
        params.setdefault("user", params.get("you"))
        super().__init__(request=request, state=state, can_approve=self._may_decide, **params)
        server, tool = tool_parts(self.request.tool_name)
        self._tool_chip = pn.pane.HTML(
            f"<code>{html.escape(f'{server} · {tool}' if server else tool)}</code>",
            margin=(0, 4),
            styles={"color": "var(--mui-palette-text-secondary)", "font-size": "0.8125rem"},
            css_classes=["fd-approval-tool"],
        )
        self._waiting_chip = role_chip(
            "Needs your OK",
            "status",
            tone="warning",
            margin=(0, 4),
            css_classes=["fd-approval-status"],
        )
        self._why = pmui.Typography(
            why_it_asks(self.request.tool_name),
            variant="body2",
            color="text.secondary",
            margin=(0, 4, 8, 4),
            css_classes=["fd-approval-why"],
        )
        self._note = pmui.Typography(
            "",
            variant="body2",
            color="text.secondary",
            margin=(0, 4),
            align="center",
            css_classes=["fd-approval-note"],
        )
        # The note and the buttons share a line, and the buttons wrap under it when narrow.
        self._actions_row.objects = [
            pmui.FlexBox(
                self._note,
                pn.Row(self._deny, self._approve, margin=0, styles={"margin-left": "auto"}),
                flex_wrap="wrap",
                justify_content="space-between",
                align_items="center",
                gap="4px",
                sizing_mode="stretch_width",
                margin=0,
            )
        ]
        self._args_pane.param.update(object=self._args_markup(), stylesheets=[_CSS])
        self._layout.css_classes = [*self._layout.css_classes, "fd-chat-approval"]
        self._sync_embedded()
        self._update_controls()

    def _may_decide(self, request, user) -> bool:
        return not self.read_only and self.asked_by is not None and user == self.asked_by

    @property
    def mine(self) -> bool:
        """Whether the person looking at the card asked, and so may decide."""
        return self._may_decide(self.request, self.current_user)

    @param.depends("embedded", watch=True)
    def _sync_embedded(self):
        super()._sync_embedded()
        if not hasattr(self, "_why"):
            return
        status = pn.Row(
            self._tool_chip,
            pn.Spacer(sizing_mode="stretch_width"),
            self._waiting_chip,
            margin=0,
            sizing_mode="stretch_width",
            styles={"align-items": "center"},
        )
        # Embedded in a tool call card, whose header already says the call needs approval.
        self._waiting_chip.visible = not self.embedded
        objects = list(self._pending_view.objects)
        objects[1:1] = [status, self._why]
        self._pending_view.objects = objects

    @param.depends(
        "require_reason",
        "can_approve",
        "user",
        "policy_message",
        "error",
        "asked_by",
        "you",
        "read_only",
        watch=True,
    )
    def _update_controls(self):
        super()._update_controls()
        if not hasattr(self, "_note"):
            return
        mine = self.mine
        for widget in (self._approve, self._deny, self._edit_toggle, self._reason):
            widget.visible = mine
        self._edit_toggle.visible = mine and bool(
            self.request.args or (self.request.schema or {}).get("properties")
        )
        self._policy.visible = False
        if mine:
            note, chip = "Only you can approve: you asked for it.", "Needs your OK"
        elif self.read_only:
            note, chip = (
                "This chat is read-only here, so the request is shown without its buttons.",
                "Waiting",
            )
        elif self.asked_by:
            note, chip = (
                f"Only {self.asked_by} can approve: they asked for it.",
                f"Waiting for {self.asked_by}",
            )
        else:
            note, chip = "Only the person who asked can approve.", "Waiting"
        self._note.object = note
        self._waiting_chip.label = chip

    def _chip(self, value: str) -> str | None:
        title = None
        match = _MENTION.match(value)
        if match is not None:
            title = match.group("label").strip('"')
            if self.attachments is not None and match.group("node"):
                title = self.attachments(match.group("node")) or title
        elif self.attachments is not None:
            try:
                title = self.attachments(value)
            except Exception:
                title = None
        if not title:
            return None
        return (
            '<span class="fd-approval-chip">'
            '<span class="material-icons-outlined" aria-hidden="true">insert_chart</span>'
            f"{html.escape(title)}</span>"
        )

    def _value_markup(self, value: t.Any) -> str:
        if isinstance(value, str):
            chip = self._chip(value)
            return chip if chip is not None else html.escape(value)
        if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            chips = [self._chip(v) for v in value]
            if all(chips):
                return " ".join(t.cast(list[str], chips))
        return f"<code>{html.escape(json.dumps(value, default=str))}</code>"

    def _args_markup(self) -> str:
        args = self.request.args or {}
        if not args:
            return '<div class="pa-empty">No arguments</div>'
        rows = "".join(
            f'<div class="fd-approval-key">{html.escape(str(key))}</div>'
            f'<div class="fd-approval-val">{self._value_markup(value)}</div>'
            for key, value in args.items()
        )
        return f'<div class="fd-approval-args">{rows}</div>'


__all__ = ["ChatApprovalCard", "tool_parts", "why_it_asks"]
