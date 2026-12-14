"""FlowDash's one text editor: Markdown in, Markdown out, for comments, report text and text tiles.

:class:`TextEditor` is what every free-text surface edits with. Its value is
always Markdown, so the engine underneath (panel-mde's ``MarkdownEditor``
today) can be swapped for another without touching stored text; everything
specific to that engine stays inside this module. :func:`render_markdown_html`
renders the Markdown a person typed as sanitized HTML.
"""

from __future__ import annotations

import html
import re
import typing as t
import weakref
from collections.abc import Callable

import panel as pn
import param
from markdown_it import MarkdownIt
from panel.custom import JSComponent
from panel.viewable import Viewer

from panel_flowdash.ui.text import markdown_renderer

#: The formatting actions a :class:`TextEditor` toolbar offers, by FlowDash's names.
ACTIONS: dict[str, str] = {
    "bold": "bold",
    "italic": "italic",
    "strikethrough": "strikethrough",
    "heading": "heading",
    "code": "code",
    "quote": "quote",
    "list": "unordered-list",
    "ordered-list": "ordered-list",
    "link": "link",
}

# What a key does in every editor: Mod-Enter submits, Escape cancels.
_SHORTCUTS = {"Mod-Enter": "submit", "Escape": "cancel"}

# The inline editor open in each session, keyed by its document (None outside a session):
# opening one closes the other, so a page holds one live editor at a time.
_OPEN: weakref.WeakValueDictionary[t.Any, TextEditor] = weakref.WeakValueDictionary()


def _renderer(breaks: bool, images: bool) -> MarkdownIt:
    md = markdown_renderer("commonmark", breaks=breaks, nofollow=True)
    md.enable(["table", "strikethrough"])
    if not images:
        # A picture is shown as its alt text rather than as a stray "!" and a link.
        md.add_render_rule(
            "image",
            lambda renderer, tokens, idx, options, env: html.escape(
                renderer.renderInlineAsText(tokens[idx].children or [], options, env), quote=False
            ),
        )
    return md


_RENDERERS = {
    (breaks, images): _renderer(breaks, images)
    for breaks in (False, True)
    for images in (False, True)
}


def render_markdown_html(
    text: str,
    *,
    breaks: bool = False,
    images: bool = False,
    highlight: tuple[re.Pattern, str] | None = None,
) -> str:
    """Render the Markdown *text* a person typed as sanitized HTML.

    Raw HTML is shown as typed, never interpreted; links open in a new tab and
    only safe schemes are linked (``javascript:`` and the like stay text).
    *images* allows images, *breaks* turns each line break into ``<br>`` so
    plain text reads as it was typed. *highlight* is a pattern and a class:
    each match in the prose (not in code) is wrapped in a ``<span>`` of that
    class.
    """
    md = _RENDERERS[(breaks, images)]
    if highlight is None:
        return md.render(text or "")
    pattern, css_class = highlight
    opening = f'<span class="{html.escape(css_class)}">'
    tokens = md.parse(text or "")
    for token in tokens:
        for child in token.children or ():
            if child.type == "text" and pattern.search(child.content):
                escaped = html.escape(child.content, quote=False)
                child.type = "html_inline"
                child.content = pattern.sub(lambda m: f"{opening}{m.group(0)}</span>", escaped)
    return md.renderer.render(tokens, md.options, {})


_HEADING_SCALES = {
    "body": (1.5, 1.3, 1.15, 1.0),
    "small": (1.25, 1.15, 1.08, 1.0),
}


def heading_css(scale: str, rendered: str, editing: str = "") -> str:
    """CSS for a restrained heading scale: *rendered* selects the HTML headings, *editing* the CodeMirror ones.

    Sizes are in em so they follow the body text, and the editing and rendered
    views share them so the text does not jump when the editor opens.
    """
    sizes = _HEADING_SCALES[scale]
    levels = (*sizes, sizes[3], sizes[3])
    rules = []
    for n, size in enumerate(levels, 1):
        rules.append(
            f"{rendered} h{n} {{ font-size: {size}em; font-weight: 600; line-height: 1.3; margin: 0.6em 0 0.3em; }}"
        )
        if editing:
            rules.append(
                f"{editing} .cm-header-{n} {{ font-size: {size}em; font-weight: 600; line-height: 1.3; margin-bottom: 0; }}"
            )
    return "\n".join(rules)


class RenderedText(JSComponent):
    """The rendered text an inline :class:`TextEditor` shows until it is clicked or entered."""

    html = param.String(default="")

    placeholder = param.String(default="")

    editable = param.Boolean(default=True)

    label = param.String(default="Edit this text")

    headings = param.Selector(default="body", objects=list(_HEADING_SCALES))

    _esm = """
    export function render({ model, el }) {
      const view = document.createElement("div")
      view.className = "fd-text-view"
      el.append(view)
      const show = () => {
        if (model.html) {
          view.innerHTML = model.html
        } else {
          view.innerHTML = ""
          const empty = document.createElement("p")
          empty.className = "fd-text-empty"
          empty.textContent = model.editable ? model.placeholder : ""
          view.append(empty)
        }
        view.classList.toggle("fd-text-editable", model.editable)
        if (model.editable) {
          view.tabIndex = 0
          view.setAttribute("role", "button")
          view.setAttribute("aria-label", model.label)
        } else {
          view.removeAttribute("tabindex")
          view.removeAttribute("role")
          view.removeAttribute("aria-label")
        }
      }
      const open = () => { if (model.editable) { model.send_msg({ open: true }) } }
      // A press and release in place, rather than a click: a tile grid that
      // drags its tiles swallows the click that follows a press on a tile.
      let press = null
      view.addEventListener("pointerdown", (event) => {
        press = event.button === 0 ? { x: event.clientX, y: event.clientY } : null
      })
      view.addEventListener("pointerup", (event) => {
        const start = press
        press = null
        if (start == null || Math.hypot(event.clientX - start.x, event.clientY - start.y) > 4) { return }
        if (event.target.closest && event.target.closest("a")) { return }
        const selection = view.getRootNode().getSelection?.() ?? window.getSelection()
        if (selection && !selection.isCollapsed && view.contains(selection.anchorNode)) { return }
        open()
      })
      view.addEventListener("keydown", (event) => {
        if (event.target === view && (event.key === "Enter" || event.key === " ")) {
          event.preventDefault()
          open()
        }
      })
      model.on(["html", "placeholder", "editable", "label"], show)
      model.on("headings", () => view.setAttribute("data-headings", model.headings))
      view.setAttribute("data-headings", model.headings)
      show()
    }
    """

    _stylesheets: t.ClassVar[list[str]] = [
        heading_css("body", ".fd-text-view"),
        heading_css("small", '.fd-text-view[data-headings="small"]'),
        """
    :host { display: block; width: 100%; }
    .fd-text-view { border-radius: var(--fd-radius-sm, 4px); min-height: 1.5em; outline: 1px solid transparent; }
    .fd-text-view > :first-child { margin-top: 0; }
    .fd-text-view > :last-child { margin-bottom: 0; }
    .fd-text-editable { position: relative; cursor: text; margin: -4px -8px; padding: 4px 8px; transition: background-color 120ms, outline-color 120ms; }
    .fd-text-editable:hover {
      background: var(--mui-palette-action-hover, rgba(127, 127, 127, 0.08));
      outline: 1px dashed var(--mui-palette-primary-main, var(--panel-primary-color, #0072b5));
    }
    .fd-text-editable:focus-visible {
      background: var(--mui-palette-action-hover, rgba(127, 127, 127, 0.08));
      outline: 2px solid var(--mui-palette-primary-main, var(--panel-primary-color, #0072b5));
    }
    .fd-text-editable::after {
      content: "Click to edit";
      position: absolute; top: 4px; right: 8px; padding: 0 4px;
      border-radius: var(--fd-radius-sm, 4px);
      font-family: var(--mui-typography-fontFamily, Roboto, sans-serif);
      font-size: var(--fd-text-xs, 0.6875rem); line-height: 1.6;
      color: var(--mui-palette-text-secondary, #666);
      background: var(--mui-palette-background-paper, #fff);
      opacity: 0; pointer-events: none; transition: opacity 120ms;
    }
    .fd-text-editable:hover::after, .fd-text-editable:focus-visible::after { opacity: 1; }
    .fd-text-empty { color: var(--mui-palette-text-secondary, rgba(127, 127, 127, 0.9)); font-style: italic; }
    """,
    ]

    def __init__(self, on_open: Callable[[], None], **params):
        super().__init__(**params)
        self._on_open = on_open

    def _handle_msg(self, msg):
        if isinstance(msg, dict) and msg.get("open"):
            self._on_open()


_EDITOR_CSS = """
:host { width: 100%; }
.pnmde-root, .pnmde-root.pnmde-compact { font-size: FONT_SIZE; --pnmde-font-size: FONT_SIZE; }
/* panel-mde paints the paper colour, a darker well on a raised card in dark mode; show the host's surface. */
.pnmde-root:not(.pnmde-disabled) .pnmde-editor .EasyMDEContainer .CodeMirror,
.pnmde-root .pnmde-editor .editor-toolbar { background: transparent; }
"""


def _editor_css(headings: str, font_size: str = "", line_height: str = "") -> str:
    css = _EDITOR_CSS.replace("FONT_SIZE", font_size or "var(--fd-text-lg, 0.875rem)")
    if line_height:
        css += f".pnmde-root.pnmde-root .CodeMirror, .pnmde-root.pnmde-root .editor-preview {{ line-height: {line_height}; }}\n"
    return css + heading_css(headings, ".pnmde-root .editor-preview", ".pnmde-root .cm-s-easymde")


class TextEditor(Viewer):
    """A Markdown text editor, either always open (a comment composer) or ``inline``.

    An inline editor shows its rendered ``html`` until it is clicked, focused
    and Enter pressed, or :meth:`open` is called; only then is the editor
    created, so a page of many texts holds only the one being edited.
    ``value`` is committed when the editor loses focus, on Mod+Enter and Escape
    and on :meth:`close`; ``value_input`` follows every keystroke. Setting
    ``value`` from Python keeps the caret, selection and undo history of the
    open editor. Mod+Enter calls *on_submit* and Escape *on_cancel*, each
    with the committed value; an inline editor also closes on either.
    """

    value = param.String(default="", doc="The Markdown, committed.")

    value_input = param.String(default="", doc="The Markdown as typed, on every keystroke.")

    html = param.String(default="", doc="What an inline editor shows while it is closed.")

    inline = param.Boolean(
        default=False, constant=True, doc="Whether the rendered text shows until clicked."
    )

    active = param.Boolean(default=False, doc="Whether an inline editor is open.")

    headings = param.Selector(
        default="body",
        constant=True,
        objects=list(_HEADING_SCALES),
        doc="The heading scale relative to the body text; 'small' suits comments.",
    )

    font_size = param.String(
        default="",
        constant=True,
        doc="Body font size of the editor; set it to match the host's rendered text.",
    )

    line_height = param.String(
        default="", constant=True, doc="Body line height of the editor, if it differs."
    )

    compact = param.Boolean(default=True, doc="A body font and a height growing with the text.")

    toolbar = param.List(default=[], item_type=str, doc="Formatting actions, from ACTIONS.")

    placeholder = param.String(default="")

    label = param.String(default="Edit this text", doc="How an inline editor's text is announced.")

    disabled = param.Boolean(default=False, doc="Whether the text can be edited.")

    min_rows = param.Integer(default=1, bounds=(1, None))

    max_rows = param.Integer(default=10, bounds=(1, None), allow_None=True)

    def __init__(
        self,
        on_submit: Callable[[str], None] | None = None,
        on_cancel: Callable[[str], None] | None = None,
        stylesheets: list[str] | None = None,
        css_classes: list[str] | None = None,
        **params,
    ):
        unknown = [a for a in params.get("toolbar", []) if a not in ACTIONS]
        if unknown:
            raise ValueError(f"Unknown toolbar actions {unknown}; use {list(ACTIONS)}.")
        if "value" in params and "value_input" not in params:
            params["value_input"] = params["value"]
        super().__init__(**params)
        self._on_submit = on_submit
        self._on_cancel = on_cancel
        self._syncing = False
        self._editor: t.Any = None
        self._view: RenderedText | None = None
        if self.inline:
            self._view = RenderedText(
                on_open=self.open,
                html=self.html,
                placeholder=self.placeholder,
                editable=not self.disabled,
                label=self.label,
                headings=self.headings,
                margin=0,
                sizing_mode="stretch_width",
                stylesheets=list(stylesheets or []),
            )
        else:
            self._make_editor()
        self._layout = pn.Column(
            self._view if self.inline else self._editor,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-text-editor", *(css_classes or [])],
        )
        if self.inline and self.active:
            self._sync_active()

    def __panel__(self):
        """Render the editor."""
        return self._layout

    @property
    def engine(self) -> t.Any:
        """The engine's widget while one exists: panel-mde's ``MarkdownEditor``."""
        return self._editor

    def _make_editor(self):
        from panel_mde import MarkdownEditor

        self._editor = MarkdownEditor(
            value=self.value,
            compact=self.compact,
            toolbar=[ACTIONS[a] for a in self.toolbar] or False,
            placeholder=self.placeholder,
            disabled=self.disabled,
            min_rows=self.min_rows,
            max_rows=self.max_rows,
            on_keyup=False,
            shortcuts=dict(_SHORTCUTS),
            autofocus=self.inline,
            spellcheck=True,
            margin=0,
            sizing_mode="stretch_width",
            stylesheets=[_editor_css(self.headings, self.font_size, self.line_height)],
        )
        self._editor.on_key("submit", lambda event: self._key(event, self._on_submit))
        self._editor.on_key("cancel", lambda event: self._key(event, self._on_cancel))
        self._editor.param.watch(self._from_editor, ["value", "value_input"])

    def _key(self, event, callback):
        self._commit(event.value)
        if self.inline:
            self.active = False
        if callback is not None:
            callback(self.value)

    def _from_editor(self, *events):
        if self._syncing:
            return
        updates = {e.name: e.new for e in events}
        if "value" in updates:
            updates.setdefault("value_input", updates["value"])
        self._syncing = True
        try:
            self.param.update(updates)
        finally:
            self._syncing = False

    def _commit(self, text: str):
        self._syncing = True
        try:
            self.param.update(value=text, value_input=text)
        finally:
            self._syncing = False

    @param.depends("value", watch=True)
    def _to_editor(self):
        if self._syncing:
            return
        self._syncing = True
        try:
            self.value_input = self.value
            if self._editor is not None and self._editor.value != self.value:
                self._editor.value = self.value
        finally:
            self._syncing = False

    @param.depends("html", "placeholder", "disabled", "label", watch=True)
    def _sync_view(self):
        if self._view is not None:
            self._view.param.update(
                html=self.html,
                placeholder=self.placeholder,
                editable=not self.disabled,
                label=self.label,
            )
        if self._editor is not None:
            self._editor.param.update(placeholder=self.placeholder, disabled=self.disabled)
        if self.disabled and self.active:
            self.close()

    @param.depends("active", watch=True)
    def _sync_active(self):
        if not self.inline:
            return
        if self.active and self.disabled:
            self.active = False
            return
        key = pn.state.curdoc
        if self.active:
            other = _OPEN.get(key)
            if other is not None and other is not self:
                other.close()
            _OPEN[key] = self
            if self._editor is None:
                self._make_editor()
            elif self._editor.value != self.value:
                self._editor.value = self.value
            self._layout.objects = [self._editor]
        else:
            if _OPEN.get(key) is self:
                del _OPEN[key]
            self._layout.objects = [self._view]

    def open(self):
        """Open an inline editor, focused; focus an editor that is always open."""
        if not self.inline:
            self.focus()
        elif not self.disabled:
            self.active = True

    def close(self):
        """Commit what was typed and, if inline, show the rendered text again."""
        if self._editor is not None and self._editor.value_input != self.value:
            self._commit(self._editor.value_input)
            self._editor.value = self.value
        if self.inline:
            self.active = False

    def focus(self):
        """Move the keyboard focus into the editor."""
        if self._editor is not None:
            self._editor.focus()

    def clear(self):
        """Empty the editor."""
        self.value = ""
        if self._editor is not None:
            self._editor.value = ""
            self._editor.value_input = ""

    def insert(self, text: str):
        """Insert *text* at the caret, replacing the selection, and commit it."""
        editor = self._editor
        if editor is None:
            self.value = self.value + text
            return
        insert = getattr(editor, "insert", None)
        if callable(insert):
            insert(text)
            return
        # The engine cannot reach the caret: the text goes at the end, still keeping the caret.
        current = editor.value_input or ""
        spacer = "" if not current or current.endswith((" ", "\n")) else " "
        self.value = current + spacer + text
        editor.focus()


__all__ = ["ACTIONS", "TextEditor", "render_markdown_html"]
