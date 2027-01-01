"""Building blocks of the admin sections: their base class, headings, chips, drawers and form helpers."""

from __future__ import annotations

import contextlib
import contextvars
import html
import logging
import types
import typing as t
from collections.abc import Sequence

import panel as pn
import param
from panel.util import edit_readonly
from panel.viewable import Viewer

from panel_flowdash.admin.access import has_sign_in
from panel_flowdash.project import Problem, Project, ProjectError, ProjectSection
from panel_flowdash.ui.compiled import AssetHTML, AssetSheet, sheet_params
from panel_flowdash.ui.text import escape_markdown, text_typography
from panel_flowdash.ui.tokens import MUI_SPACING_UNIT

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.auth import Identity

logger = logging.getLogger(__name__)

KIT_CSS = AssetSheet("admin-kit")

HEADING_SX = {
    "color": "text.secondary",
    "fontSize": "0.75rem",
    "fontWeight": 500,
    "letterSpacing": "1.2px",
    "textTransform": "uppercase",
}

LOCK_SVG = (
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 8h-1V6c0-2.76-2.24-5-5-5S7 '
    "3.24 7 6v2H6c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2m-6 "
    "9c-1.1 0-2-.9-2-2s.9-2 2-2 2 .9 2 2-.9 2-2 2m3.1-9H8.9V6c0-1.71 1.39-3.1 3.1-3.1s3.1 "
    '1.39 3.1 3.1z"/></svg>'
)

KEY_SVG = (
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12.65 10C11.83 7.67 9.61 6 7 6c-3.31 '
    "0-6 2.69-6 6s2.69 6 6 6c2.61 0 4.83-1.67 5.65-4H17v4h4v-4h2v-4zM7 14c-1.1 0-2-.9-2-2s.9-2 "
    '2-2 2 .9 2 2-.9 2-2 2"/></svg>'
)

LINK_SVG = (
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M17 16l-4-4V8.82C14.16 8.4 15 7.3 15 '
    "6c0-1.66-1.34-3-3-3S9 4.34 9 6c0 1.3.84 2.4 2 2.82V12l-4 4H3v5h5v-3.05l4-4.2 4 4.2V21h5v-5z"
    '"/></svg>'
)


def esc(value: t.Any) -> str:
    """Return *value* as escaped text."""
    return html.escape(str(value), quote=True)


def chip(text: str, tone: str = "") -> str:
    """Return a small chip's HTML; *tone* is ``success``, ``error``, ``warning``, ``primary`` or ``outlined``.

    For a chip widget in one of FlowDash's roles, see :func:`panel_flowdash.ui.chip`.
    """
    return f'<span class="chip {tone}">{esc(text)}</span>'


def lock(text: str, where: str | None = None) -> str:
    """Return the lock note of something set in code: *text*, with *where* as its tooltip."""
    return f'<span class="lock" title="{esc(where or "Set in code")}">{LOCK_SVG}{esc(text)}</span>'


def cell(markup: str, **params) -> pn.pane.HTML:
    """Return an HTML cell in the kit's style; *markup* must already be escaped."""
    params.setdefault("margin", 0)
    params.setdefault("sizing_mode", "stretch_width")
    stylesheets = [KIT_CSS, *params.pop("stylesheets", [])]
    return AssetHTML(f'<div class="k">{markup}</div>', stylesheets=stylesheets, **params)


# The inset of a control's visible part from its box: a small text button's inline
# padding and a Switch's track. At a content edge the control is pulled out by it, so
# a button's label lines up with the text above it and a switch's track ends on the
# row's edge. Without a minimum width a short label ("Test", "Set up") would also
# stay centred in MUI's 64 px box.
EDGE_INSET = MUI_SPACING_UNIT
EDGE_BUTTON_SX = {"minWidth": 0, "px": f"{EDGE_INSET}px"}


def toolbar(*objects, **params) -> pn.Row:
    """Return a row of *objects* centred on one line, wrapping when it runs out of room."""
    styles = {"align-items": "center", "flex-wrap": "wrap", **params.pop("styles", {})}
    params.setdefault("margin", 0)
    params.setdefault("sizing_mode", "stretch_width")
    # Panel otherwise infers min_width as the sum of the children's widths, which stops flex-wrap from wrapping.
    params.setdefault("min_width", 0)
    sheets = sheet_params(
        "admin-center",
        css_classes=params.get("css_classes", []),
        stylesheets=params.pop("stylesheets", []),
    )
    params["css_classes"] = sheets["css_classes"]
    stylesheets = sheets["stylesheets"]
    return pn.Row(*objects, styles=styles, stylesheets=stylesheets, **params)


def heading(text: str, *aside, margin=(24, 0, 8, 0)) -> pn.Row:
    """Return a section heading in overline style, with *aside* on the right."""
    return toolbar(
        text_typography(text, variant="overline", sx=HEADING_SX, margin=0),
        pn.layout.HSpacer(),
        *aside,
        margin=margin,
        styles={"gap": "12px"},
    )


# A side drawer never runs past a phone's screen.
DRAWER_SX = {"maxWidth": "100vw"}


def field_size(width: int) -> dict[str, t.Any]:
    """Return the sizing of a text field *width* px wide that shrinks to fit a phone."""
    return {
        "sizing_mode": "stretch_width",
        "max_width": width,
        "styles": {"flex": f"0 1 {width}px", "min-width": "140px"},
    }


CAPTION_SX = {"color": "text.secondary", "letterSpacing": "0.25px"}


def caption(text: str, **params) -> pn.ui.Typography:
    """Return secondary caption text, shown as typed."""
    params.setdefault("margin", 0)
    return text_typography(text, variant="caption", sx=CAPTION_SX, **params)


def _text(widget) -> str:
    """Return what a text field holds, including typing the browser has not committed."""
    value = widget.value_input if widget.value_input is not None else widget.value
    return (value or "").strip()


def _redacted_log(widget, msg: str, *args, level: str = "debug") -> None:
    type(widget)._log(widget, msg, *("<redacted>" for _ in args), level=level)


def redact_log(widget):
    """Keep what *widget* holds, e.g. a secret, out of Panel's debug log; return *widget*."""
    widget._log = types.MethodType(_redacted_log, widget)
    return widget


def clear_text(widget) -> None:
    """Empty a text field, including what the browser last reported typing."""
    with edit_readonly(widget):
        widget.param.update(value="", value_input="")


_APP: contextvars.ContextVar[FlowDashApp | None] = contextvars.ContextVar(
    "panel_flowdash_admin_app", default=None
)


def current_app() -> FlowDashApp | None:
    """Return the app whose admin view is building a section's settings view, if any."""
    return _APP.get()


@contextlib.contextmanager
def using_app(app: FlowDashApp | None):
    """Make *app* the `current_app` while a settings view is built."""
    token = _APP.set(app)
    try:
        yield
    finally:
        _APP.reset(token)


class AdminSection(Viewer):
    """The base of an admin section that saves on its own.

    It holds the *project*, the *app* the section belongs to (the
    `current_app` by default) and who it acts for, and gives every section
    the same authority check, notifications, audit entries and error alert.
    Without an app nobody is an admin: `allowed` is False.
    """

    editable = param.Boolean(default=True, doc="Whether the section offers its admin controls.")

    def __init__(
        self,
        project: Project | None = None,
        editable: bool = True,
        *,
        app: FlowDashApp | None = None,
        identity: Identity | None = None,
        **params,
    ):
        super().__init__(editable=editable, **params)
        self.project = project
        self._app = app if app is not None else current_app()
        self._explicit_identity = identity
        self._alert = pn.ui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._problems: list[str] = []

    @property
    def app(self) -> FlowDashApp | None:
        """The app the section belongs to, None when it was built outside one."""
        return self._app

    def allowed(self, *, write: bool = True) -> bool:
        """Whether the session may act as an admin now.

        With *write* (the default) that is a change, which also needs an editable
        section; without it, reading what the section shows. The project file and
        permissions are read again. Fails closed: a section without an app, or an
        app that can't tell, is not allowed.
        """
        if (write and not self.editable) or self._app is None:
            return False
        try:
            return self._app.still_admin() is True
        except Exception:
            logger.exception("Could not check whether the session is still an admin")
            return False

    @property
    def identity(self) -> Identity | None:
        """Who the section acts for: the identity it was given, or the app's."""
        if self._explicit_identity is not None:
            return self._explicit_identity
        return getattr(self._app, "_identity", None)

    @property
    def user(self) -> str | None:
        """The user name the section acts for, e.g. as the owner of what it makes; None without one."""
        return getattr(self.identity, "user", None)

    def signed_in(self) -> bool:
        """Whether people sign in, which decides where encrypted secrets may be kept."""
        return has_sign_in(self.identity)

    def notify(self, severity: str, message: str, duration: int = 5000) -> None:
        """Show *message* as a notification of the app, if there is one."""
        if self._app is not None:
            self._app._notify(severity, message, duration=duration)

    def audit(self, kind: str, **fields: t.Any) -> None:
        """Record an entry of *kind* in the app's audit log; a failed write is logged, never raised."""
        if self._app is None:
            return
        try:
            self._app._audit(kind, **fields)
        except Exception:
            # The action already happened; a failed audit write must not hide that.
            logger.exception("Could not record a %s entry in the audit log", kind)

    def show_problems(
        self,
        problems: Sequence[Problem | str] | Problem | str | None,
        alert: pn.ui.Alert | None = None,
    ) -> None:
        """Show *problems* in *alert* (the section's own by default), escaped; hide it for none.

        Problem text can quote project file values and people's input, so it is
        always shown as plain text.
        """
        if problems is None or isinstance(problems, (str, Problem)):
            problems = [problems] if problems else []
        messages = [p.message if isinstance(p, Problem) else str(p) for p in problems]
        if alert is None:
            self._problems = messages
        (self._alert if alert is None else alert).param.update(
            object="\n\n".join(escape_markdown(m) for m in messages), visible=bool(messages)
        )


def virtual_section(
    name: str,
    settings_view: t.Callable[[Project, bool], t.Any],
    *,
    title: str,
    icon: str,
    description: str,
    group: str = "Content",
) -> ProjectSection:
    """Return a section listed in the admin view that is not part of the project file.

    It is not registered, and loading data for it is refused.
    """

    def loader(section):
        raise ProjectError([Problem(f"`{name}` is not a project file section.")])

    return ProjectSection(
        name,
        loader,
        title=title,
        icon=icon,
        description=description,
        settings_view=settings_view,
        group=group,
    )


def edit_drawer(
    head: Sequence[t.Any],
    fields: Sequence[t.Any],
    footer: Sequence[t.Any],
    *,
    css_class: str,
    size: int = 460,
) -> pn.ui.Drawer:
    """Return a closed side drawer that edits one item.

    *head* is the heading row's objects (its title and a close button),
    *fields* scroll between it and the row of *footer* actions.
    """
    head_row = pn.ui.Row(
        *head,
        margin=0,
        sizing_mode="stretch_width",
        styles={
            "align-items": "flex-start",
            "gap": "8px",
            "padding": "24px 24px 12px 24px",
            "box-sizing": "border-box",
            "flex": "0 0 auto",
        },
    )
    body = pn.ui.Column(
        *fields,
        margin=0,
        sizing_mode="stretch_width",
        styles={
            "gap": "12px",
            "padding": "4px 24px 24px 24px",
            "overflow-y": "auto",
            "flex": "1 1 auto",
            "min-height": "0",
            "box-sizing": "border-box",
        },
    )
    foot = pn.ui.Row(
        *footer,
        margin=0,
        sizing_mode="stretch_width",
        styles={
            "gap": "8px",
            "border-top": "1px solid var(--mui-palette-divider)",
            "padding": "16px 24px",
            "box-sizing": "border-box",
            "flex": "0 0 auto",
        },
    )
    column = pn.ui.Column(
        head_row,
        body,
        foot,
        margin=0,
        sizing_mode="stretch_width",
        styles={
            "height": "100vh",
            "display": "flex",
            "flex-direction": "column",
            "box-sizing": "border-box",
        },
        css_classes=[css_class],
    )
    return pn.ui.Drawer(
        column, anchor="right", variant="temporary", size=size, open=False, sx=DRAWER_SX
    )
