"""Building blocks of the admin sections: headings, chips and a table of Panel components."""

from __future__ import annotations

import html
import typing as t
from collections.abc import Sequence

import panel as pn
from panel.util import edit_readonly

from panel_flowdash.ui.compiled import AssetHTML, AssetSheet, stylesheet
from panel_flowdash.ui.text import text_typography
from panel_flowdash.ui.tokens import MUI_SPACING_UNIT, SURFACE_CARD, host_limits, m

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


# The narrowest a share of the table's width gets before the table scrolls inside its box.
_MIN_FR_WIDTH = 56
_ROW_GAP = 12
_ROW_PAD_X = 12

_HEADER_SX = {"fontWeight": 500, "fontSize": "0.875rem", "letterSpacing": "0.15px"}


def _sized(obj, width: str):
    if width.endswith("fr"):
        flex = f"{width[:-2]} 1 0"
        styles = {"flex": flex}
    else:
        styles = {"flex": f"0 0 {width}"}
    return pn.ui.Column(
        obj,
        margin=0,
        styles={**styles, "align-self": "center"},
        stylesheets=[host_limits(min_width=0)],
    )


class Table(pn.viewable.Viewer):
    """A table of Panel components in an outlined box, with a header row and an optional footer.

    fd's own tables use :class:`panel_flowdash.ui.data_table.DataTable`, which
    holds its rows as data; this one stays for the tables built on it elsewhere.

    *columns* pairs each title (text, or a component such as a select-all
    checkbox) with its width: ``"64px"`` or a share of what is left,
    ``"2fr"``. Each row is a sequence of components, one per column.
    """

    def __init__(
        self,
        columns: Sequence[tuple[t.Any, str]],
        *,
        toolbar: t.Any = None,
        footer: t.Any = None,
        empty: str = "Nothing here yet.",
        css_classes: Sequence[str] = (),
    ):
        super().__init__()
        self._columns = list(columns)
        self._empty = empty
        header = pn.ui.Row(
            *(
                _sized(
                    text_typography(title, sx=_HEADER_SX, margin=0)
                    if isinstance(title, str)
                    else title,
                    width,
                )
                for title, width in self._columns
            ),
            margin=0,
            sizing_mode="stretch_width",
            sx={"alignItems": "center", "gap": f"{_ROW_GAP}px"},
            styles=self._row_styles(header=True),
            stylesheets=self._row_limits(),
        )
        self._rows = pn.ui.Column(margin=0, sizing_mode="stretch_width")
        body = pn.ui.Column(
            header,
            self._rows,
            margin=0,
            sizing_mode="stretch_width",
            styles={"overflow-x": "auto", "overflow-y": "hidden"},
            css_classes=["flowdash-admin-table-body"],
        )
        parts = [p for p in (toolbar, body, footer) if p is not None]
        self._layout = pn.ui.Paper(
            *parts,
            variant="outlined",
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-table", *css_classes],
            sx={"overflow": "hidden", "bgcolor": SURFACE_CARD},
        )

    def _min_width(self) -> int:
        """Return the width the row needs before it scrolls.

        That is its px columns, each fr column at its minimum, the gaps and the
        padding. Other widths (auto, minmax) add nothing.
        """
        widths = [w for _, w in self._columns]
        fixed = sum(float(w[:-2]) for w in widths if w.endswith("px"))
        shares = sum(float(w[:-2]) for w in widths if w.endswith("fr"))
        return round(
            fixed + shares * _MIN_FR_WIDTH + _ROW_GAP * (len(widths) - 1) + 2 * _ROW_PAD_X
        )

    def _row_styles(self, header: bool = False) -> dict[str, str]:
        return {
            "padding": f"{14 if header else 10}px {_ROW_PAD_X}px",
            "border-bottom": "1px solid var(--mui-palette-divider)",
            "width": "100%",
            "box-sizing": "border-box",
        }

    def _row_limits(self) -> list[str]:
        return [host_limits(min_width=self._min_width())]

    def set_rows(self, rows: Sequence[tuple[str, Sequence[t.Any]]]):
        """Show *rows*, each a key (its CSS class suffix) and its cells."""
        if not rows:
            self._rows[:] = [cell(f'<span class="muted">{esc(self._empty)}</span>', margin=m(4))]
            return
        self._rows[:] = [
            pn.ui.Row(
                *(
                    _sized(obj, width)
                    for obj, (_, width) in zip(cells, self._columns, strict=False)
                ),
                margin=0,
                sizing_mode="stretch_width",
                sx={"alignItems": "center", "gap": f"{_ROW_GAP}px"},
                styles=self._row_styles(),
                stylesheets=self._row_limits(),
                css_classes=["flowdash-admin-row", f"flowdash-admin-row-{_css(key)}"],
            )
            for key, cells in rows
        ]

    def __panel__(self):
        """Render the table."""
        return self._layout


def _css(key: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in key).strip("-").lower()


CAPTION_SX = {"color": "text.secondary", "letterSpacing": "0.25px"}


def caption(text: str, **params) -> pn.ui.Typography:
    """Return secondary caption text, shown as typed."""
    params.setdefault("margin", 0)
    return text_typography(text, variant="caption", sx=CAPTION_SX, **params)


def clear_text(widget) -> None:
    """Empty a text field, including what the browser last reported typing."""
    with edit_readonly(widget):
        widget.param.update(value="", value_input="")
