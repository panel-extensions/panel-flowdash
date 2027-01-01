"""FlowDash's multi-selects, which keep the height of the single-value fields beside them.

Panel's MultiChoice shows a chip per pick and wraps them, so a field with a
few long picks grows a row per pick. A compact field (a filter bar, a tile's
widget) shows its picks on one line instead, and a form keeps its chips but
scrolls them past a couple of rows.
"""

from __future__ import annotations

import typing as t

import panel as pn
import param

from panel_flowdash.ui.compiled import sheet_params


def _label_of(widget: pn.ui.MultiChoice, value: t.Any) -> str:
    for label, option in zip(widget.labels, widget.values, strict=False):
        try:
            if option is value or bool(option == value):
                return label
        except (TypeError, ValueError):
            continue
    return str(value)


def one_line_label(widget: pn.ui.MultiChoice) -> str:
    """Return the label showing *widget*'s picks on one line: how many and its first.

    One pick or none shows as Panel shows it, the pick or the placeholder.
    """
    value = list(widget.value or [])
    if len(value) < 2:
        return ""
    return f"{len(value)} selected: {_label_of(widget, value[0])}"


class OneLineMultiChoice(pn.ui.MultiChoice):
    """A multi-select showing its picks on one line, as high as a select beside it.

    It shows how many picks there are, then the first, e.g. ``5 selected: Atlas Grid
    Energy``, so the count stays visible when the first name is cut off; the menu lists
    every pick, checked.
    """

    chip = param.Boolean(default=False)

    def __init__(self, **params):
        params.update(
            sheet_params(
                "multichoice-oneline",
                css_classes=params.get("css_classes", []),
                stylesheets=params.get("stylesheets", []),
            )
        )
        super().__init__(**params)
        self._update_one_line()

    @param.depends("value", "options", watch=True)
    def _update_one_line(self):
        self.value_label = one_line_label(self)


class ChipsMultiChoice(pn.ui.MultiChoice):
    """A multi-select of chips that scrolls past a couple of rows rather than growing, for forms."""

    def __init__(self, **params):
        params.update(
            sheet_params(
                "multichoice-chips",
                css_classes=params.get("css_classes", []),
                stylesheets=params.get("stylesheets", []),
            )
        )
        super().__init__(**params)
