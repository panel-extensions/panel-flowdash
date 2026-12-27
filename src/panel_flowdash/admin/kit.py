"""Building blocks of the admin sections: headings, chips and form helpers."""

from __future__ import annotations

import html
import typing as t

import panel as pn
from panel.util import edit_readonly

from panel_flowdash.ui.compiled import AssetHTML, AssetSheet, stylesheet
from panel_flowdash.ui.text import text_typography
from panel_flowdash.ui.tokens import MUI_SPACING_UNIT, host_limits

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


def cell(markup: str, **params) -> pn.ui.HTML:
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


def toolbar(*objects, **params) -> pn.ui.Row:
    """Return a row of *objects* centred on one line, wrapping when it runs out of room."""
    styles = dict(params.pop("styles", {}))
    sx = {
        "alignItems": styles.pop("align-items", "center"),
        "flexWrap": styles.pop("flex-wrap", "wrap"),
    }
    if "gap" in styles:
        sx["gap"] = styles.pop("gap")
    if "justify-content" in styles:
        sx["justifyContent"] = styles.pop("justify-content")
    sx.update(params.pop("sx", {}))
    params.setdefault("margin", 0)
    params.setdefault("sizing_mode", "stretch_width")
    # Panel otherwise infers min_width as the sum of the children's widths, which stops flex-wrap from wrapping.
    params.setdefault("min_width", 0)
    stylesheets = [stylesheet("admin-center"), *params.pop("stylesheets", [])]
    return pn.ui.Row(*objects, sx=sx, styles=styles, stylesheets=stylesheets, **params)


def heading(text: str, *aside, margin=(24, 0, 8, 0)) -> pn.ui.Row:
    """Return a section heading in overline style, with *aside* on the right."""
    return toolbar(
        text_typography(text, variant="overline", sx=HEADING_SX, margin=0),
        pn.ui.HSpacer(),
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
        "styles": {"flex": f"0 1 {width}px"},
        "stylesheets": [host_limits(min_width=140)],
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


def clear_text(widget) -> None:
    """Empty a text field, including what the browser last reported typing."""
    with edit_readonly(widget):
        widget.param.update(value="", value_input="")
