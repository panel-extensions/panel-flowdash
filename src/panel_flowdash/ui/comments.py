"""The comments side panel: an asset's threads, a composer with @mentions, resolve and reopen."""

from __future__ import annotations

import datetime as dt
import html
from collections.abc import Callable

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash.comments import (
    _MENTION,
    Comment,
    CommentAccess,
    CommentError,
    Comments,
    Thread,
    anchor_key,
    open_counts,
)
from panel_flowdash.ui.text_editor import TextEditor, heading_css, render_markdown_html

_BODY_CSS = """
:host { width: 100%; }
.fd-comment-meta { color: var(--mui-palette-text-secondary); font-size: 0.75rem; }
.fd-comment-author { color: var(--mui-palette-text-primary); font-weight: 500; }
.fd-comment-body { font-size: 0.875rem; overflow-wrap: anywhere; margin-top: 2px; line-height: 1.5; }
.fd-comment-body > :first-child { margin-top: 0; }
.fd-comment-body > :last-child { margin-bottom: 0; }
.fd-comment-body p, .fd-comment-body ul, .fd-comment-body ol, .fd-comment-body pre { margin: 4px 0; }
.fd-comment-body ul, .fd-comment-body ol { padding-left: 24px; }
.fd-comment-body a { color: var(--mui-palette-primary-text, var(--mui-palette-primary-main)); }
.fd-comment-body code {
  font-family: "Roboto Mono", monospace; font-size: 0.8125rem; padding: 0 4px;
  border-radius: var(--fd-radius-sm, 4px); background: var(--mui-palette-action-hover, rgba(127, 127, 127, 0.12));
}
.fd-comment-body pre {
  padding: 8px; overflow-x: auto; border-radius: var(--fd-radius-sm, 4px);
  background: var(--mui-palette-action-hover, rgba(127, 127, 127, 0.12));
}
.fd-comment-body pre code { padding: 0; background: none; }
{headings}
.fd-comment-mention { color: var(--mui-palette-primary-main); font-weight: 500; }
.fd-comment-deleted { color: var(--mui-palette-text-secondary); font-style: italic; }
"""
_BODY_CSS = _BODY_CSS.replace("{headings}", heading_css("small", ".fd-comment-body"))


def comment_html(comment: Comment) -> str:
    """Return a comment as HTML: its author, when and its text as sanitized Markdown, with mentions marked.

    Line breaks are kept, so a comment typed as plain text reads as it was typed.
    """
    when = _when(comment.created)
    edited = " · edited" if comment.edited else ""
    meta = (
        f'<div class="fd-comment-meta"><span class="fd-comment-author">'
        f"{html.escape(comment.author)}</span> · {when}{edited}</div>"
    )
    if comment.deleted:
        return f'{meta}<div class="fd-comment-body fd-comment-deleted">Comment deleted</div>'
    body = render_markdown_html(
        comment.body, breaks=True, highlight=(_MENTION, "fd-comment-mention")
    )
    return f'{meta}<div class="fd-comment-body">{body}</div>'


def _when(timestamp: str) -> str:
    try:
        moment = dt.datetime.fromisoformat(timestamp)
    except ValueError:
        return html.escape(timestamp)
    return f"{moment.day} {moment:%b %Y, %H:%M} UTC"


def _button(label: str, icon: str | None = None, **params) -> pmui.Button:
    return pmui.Button(
        label=label,
        icon=icon,
        variant="text",
        size="small",
        margin=0,
        sx={"minWidth": 0, "px": 1},
        **params,
    )


class CommentsPanel(Viewer):
    """The comments on one asset, for one person, shown in the app's side drawer.

    ``scope`` narrows the list to one anchor (a tile's node, say), and new
    comments then go there; ``None`` lists every thread, with what each is
    on. *anchor_label* names an anchor for the list, and *people* lists the
    names the composer's mention field offers, people first, then groups.
    *on_counts* is called with the open threads per anchor after each change.
    """

    asset_id = param.String(default=None, allow_None=True)

    scope = param.Dict(default=None, allow_None=True, doc="The anchor the list is narrowed to.")

    show_resolved = param.Boolean(default=False)

    def __init__(
        self,
        service: Comments,
        *,
        anchor_label: Callable[[dict | None], str] = lambda anchor: "",
        people: Callable[[], list[tuple[str, str]]] = list,
        on_counts: Callable[[dict[str, int]], None] | None = None,
        notify: Callable[[str, str], None] | None = None,
        **params,
    ):
        super().__init__(**params)
        self.service = service
        self._anchor_label = anchor_label
        self._people = people
        self._on_counts = on_counts
        self._notify = notify
        self._reply_to: Thread | None = None
        self._editing: Comment | None = None
        self._access = CommentAccess()

        self._title = pmui.Typography("Comments", variant="h6", margin=0)
        self.close_button = pmui.IconButton(
            icon="close", description="Close comments", size="small", margin=0
        )
        self._scope_text = pmui.Typography(variant="body2", margin=0, visible=False)
        self._all_button = _button("Show all", visible=False)
        self._all_button.on_click(lambda _event: self.param.update(scope=None))
        self._resolved_switch = pmui.Switch.from_param(
            self.param.show_resolved, label="Show resolved", margin=(0, 0)
        )
        self._viewers_switch = pmui.Switch(
            label="Viewers can comment", margin=(0, 0), visible=False
        )
        self._viewers_switch.param.watch(self._on_viewers_switch, "value")
        self._threads = pn.Column(
            sizing_mode="stretch_width",
            margin=0,
            styles={"gap": "8px"},
            css_classes=["fd-comment-threads"],
        )
        self._empty = pmui.Typography(
            "No comments yet.", variant="body2", margin=(8, 0), sx={"color": "text.secondary"}
        )
        self._context = pmui.Typography(variant="caption", margin=0, visible=False)
        self._cancel_button = _button("Cancel", visible=False)
        self._cancel_button.on_click(lambda _event: self._reset_composer())
        self.input = TextEditor(
            placeholder="Add a comment. Mention someone with @name, or pick them below.",
            min_rows=3,
            max_rows=12,
            on_submit=lambda _text: self.post(),
            on_cancel=self._cancel_composer,
            headings="small",
            css_classes=["fd-comment-input"],
        )
        self.mention = pmui.AutocompleteInput(
            placeholder="Mention",
            options=[],
            restrict=True,
            min_characters=0,
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["fd-comment-mention-picker"],
        )
        self.mention.param.watch(self._on_mention, "value")
        self.post_button = pmui.Button(
            label="Comment", icon="send", variant="contained", size="small", margin=0
        )
        self.post_button.on_click(lambda _event: self.post())
        self._read_only = pmui.Typography(
            "You can read the comments here. The owner has not opened commenting to viewers.",
            variant="caption",
            margin=0,
            sx={"color": "text.secondary"},
            visible=False,
        )
        self._composer = pn.Column(
            pn.Row(self._context, pn.layout.HSpacer(), self._cancel_button, margin=0),
            self.input,
            pn.Row(
                self.mention,
                self.post_button,
                margin=0,
                styles={"gap": "8px", "align-items": "center"},
            ),
            sizing_mode="stretch_width",
            margin=0,
            styles={"gap": "8px"},
        )
        self._layout = pn.Column(
            pn.Row(self._title, pn.layout.HSpacer(), self.close_button, margin=0),
            pn.Row(self._scope_text, pn.layout.HSpacer(), self._all_button, margin=0),
            pn.Row(
                self._resolved_switch,
                self._viewers_switch,
                margin=0,
                styles={"flex-wrap": "wrap", "column-gap": "16px"},
            ),
            pn.Column(
                self._empty, self._threads, sizing_mode="stretch_both", scroll=True, margin=0
            ),
            self._read_only,
            self._composer,
            sizing_mode="stretch_both",
            margin=(12, 16),
            styles={"gap": "8px"},
            css_classes=["fd-comments-panel"],
        )

    def __panel__(self):
        """Return the panel's layout."""
        return self._layout

    @param.depends("asset_id", "scope", "show_resolved", watch=True)
    def refresh(self):
        """Read the asset's comments again and redraw the list."""
        if self.asset_id is None:
            self._threads.objects = []
            return
        self._access, threads = self.service.read(self.asset_id)
        if self._on_counts is not None:
            self._on_counts(open_counts(threads))
        scope = anchor_key(self.scope) if self.scope else None
        shown = [
            th
            for th in reversed(threads)
            if (scope is None or anchor_key(th.anchor) == scope)
            and (self.show_resolved or not th.resolved)
        ]
        self._threads.objects = [self._thread(th) for th in shown]
        self._empty.object = (
            "No open comments here." if threads and not shown else "No comments yet."
        )
        self._empty.visible = not shown
        self._scope_text.object = (
            f"On {html.escape(self._anchor_label(self.scope))}" if self.scope else ""
        )
        self._scope_text.visible = self._all_button.visible = bool(self.scope)
        self._viewers_switch.param.update(
            visible=self._access.configure, value=self._access.viewers_comment
        )
        self._composer.visible = self._access.write
        self._read_only.visible = self._access.read and not self._access.write
        self.mention.options = {
            f"{name} (group)" if kind == "group" else name: name for name, kind in self._people()
        }
        if self._reply_to is not None and all(th.id != self._reply_to.id for th in threads):
            self._reset_composer()

    def _thread(self, thread: Thread) -> pmui.Paper:
        objects: list = []
        if self.scope is None and thread.anchor:
            objects.append(
                pmui.Typography(
                    f"On {html.escape(self._anchor_label(thread.anchor))}",
                    variant="caption",
                    margin=0,
                    sx={"color": "text.secondary"},
                    css_classes=["fd-comment-anchor"],
                )
            )
        for comment in thread.comments:
            objects.append(self._comment(comment, thread))
        actions = []
        if self._access.write and not thread.resolved:
            reply = _button("Reply", "reply")
            reply.on_click(lambda _event, th=thread: self._start_reply(th))
            actions.append(reply)
        if self._access.resolve:
            if thread.resolved:
                toggle = _button("Reopen", "replay")
                toggle.on_click(lambda _event, th=thread: self._resolve(th, False))
            else:
                toggle = _button("Resolve", "check")
                toggle.on_click(lambda _event, th=thread: self._resolve(th, True))
            actions.append(toggle)
        if thread.resolved:
            objects.append(
                pmui.Typography(
                    f"Resolved by {html.escape(thread.root.resolved_by or '')}",
                    variant="caption",
                    margin=0,
                    sx={"color": "success.main"},
                )
            )
        if actions:
            objects.append(pn.Row(*actions, margin=(0, 0, 0, -8), styles={"gap": "2px"}))
        classes = ["fd-comment-thread"]
        if thread.resolved:
            classes.append("fd-comment-resolved")
        return pmui.Paper(
            *objects,
            variant="outlined",
            margin=0,
            sizing_mode="stretch_width",
            sx={
                "p": 1.5,
                "gap": "8px",
                "bgcolor": "transparent",
                "opacity": 0.75 if thread.resolved else 1,
            },
            css_classes=classes,
        )

    def _comment(self, comment: Comment, thread: Thread) -> pn.Column:
        text = pn.pane.HTML(
            comment_html(comment),
            margin=0,
            sizing_mode="stretch_width",
            stylesheets=[_BODY_CSS],
            css_classes=["fd-comment"],
        )
        own = comment.author in self.service.identity.user_names
        actions = []
        if not comment.deleted and own:
            edit = _button("Edit")
            edit.on_click(lambda _event, c=comment: self._start_edit(c))
            actions.append(edit)
        if not comment.deleted and (own or self._access.moderate):
            delete = _button("Delete", color="error")
            delete.on_click(lambda _event, c=comment: self._delete(c))
            actions.append(delete)
        objects: list = [text]
        if actions:
            objects.append(pn.Row(*actions, margin=(0, 0, 0, -8), styles={"gap": "2px"}))
        indent = 12 if comment.thread else 0
        return pn.Column(*objects, margin=(0, 0, 0, indent), sizing_mode="stretch_width")

    def _on_mention(self, event):
        name = event.new
        if not name:
            return
        self.input.insert(f"@{name} ")
        self.mention.value = ""

    def _start_reply(self, thread: Thread):
        self._editing = None
        self._reply_to = thread
        self._context.object = f"Replying to {html.escape(thread.root.author)}"
        self._context.visible = self._cancel_button.visible = True
        self.post_button.label = "Reply"

    def _start_edit(self, comment: Comment):
        self._reply_to = None
        self._editing = comment
        self.input.value = comment.body
        self._context.object = "Editing your comment"
        self._context.visible = self._cancel_button.visible = True
        self.post_button.label = "Save"

    def _cancel_composer(self, _text: str = ""):
        if self._reply_to is not None or self._editing is not None:
            self._reset_composer()

    def _reset_composer(self):
        self._reply_to = self._editing = None
        self.input.clear()
        self._context.visible = self._cancel_button.visible = False
        self.post_button.label = "Comment"

    def post(self, body: str | None = None):
        """Post the composer's text: a new thread, a reply or the edit it was started for."""
        if self.asset_id is None:
            return
        text = body if body is not None else (self.input.value_input or self.input.value or "")
        try:
            if self._editing is not None:
                self.service.edit(self.asset_id, self._editing.id, text)
            elif self._reply_to is not None:
                self.service.add(self.asset_id, text, reply_to=self._reply_to.id)
            else:
                self.service.add(self.asset_id, text, anchor=self.scope)
        except CommentError as exc:
            self._fail(str(exc))
            return
        self._reset_composer()
        self.refresh()

    def _resolve(self, thread: Thread, resolved: bool):
        try:
            self.service.resolve(self.asset_id, thread.id, resolved)
        except CommentError as exc:
            self._fail(str(exc))
        self.refresh()

    def _delete(self, comment: Comment):
        try:
            self.service.delete(self.asset_id, comment.id)
        except CommentError as exc:
            self._fail(str(exc))
        if self._editing is not None and self._editing.id == comment.id:
            self._reset_composer()
        self.refresh()

    def _on_viewers_switch(self, event):
        if self.asset_id is None or event.new == self._access.viewers_comment:
            return
        try:
            self.service.set_viewers_comment(self.asset_id, event.new)
        except CommentError as exc:
            self._fail(str(exc))
        self.refresh()

    def _fail(self, message: str):
        if self._notify is not None:
            self._notify("error", message)


__all__ = ["CommentsPanel", "comment_html"]
