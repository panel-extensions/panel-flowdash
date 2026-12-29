"""Bottom sheets: where the editor's side panels go on a phone, and the buttons opening them."""

from __future__ import annotations

import panel as pn
import param

from panel_flowdash.ui.compiled import CompiledJSComponent, stylesheet
from panel_flowdash.ui.inspector_slot import InspectorSlot
from panel_flowdash.ui.text import text_typography

# A sheet scrolls as a whole; the panels in it take their natural height.
SHEET_SX = {"borderTopLeftRadius": 12, "borderTopRightRadius": 12, "overflowY": "auto"}

TOUCH_TARGET_SX = {"width": "44px", "height": "44px"}

INSPECTOR_SHEET_HEIGHT = "55dvh"
# Taller while it edits a spec, which needs the room more than the canvas above.
INSPECTOR_SHEET_TALL_HEIGHT = "85dvh"

# Set on a sheet button while the inspector's sheet is open, to lift it above the sheet.
ABOVE_SHEET_CLASS = "fd-above-sheet"
# Set on a sheet button while the inspector's sheet is at its tall height.
BEHIND_SHEET_CLASS = "fd-behind-sheet"


class SheetLabel(CompiledJSComponent):
    """Names the sheet it is placed in for assistive technology.

    The Drawer's paper takes no attributes, and an ``aria-labelledby`` cannot
    reach the title in another shadow root, so the label is set on the paper
    (or its dialog) from inside. A temporary sheet renders a new paper each
    time it opens, which resizes this element, so the label is set again then.
    """

    label = param.String(doc="The sheet's accessible name, its visible title.")


def bottom_sheet(title: str, css_class: str, height: str) -> tuple[pn.ui.Drawer, pn.Column]:
    """Return a modal bottom sheet with *title* and a close button, and the column it holds."""
    close = pn.ui.IconButton(
        icon="close", description="Close", margin=0, align="center", sx=TOUCH_TARGET_SX
    )
    header = pn.ui.Row(
        text_typography(title, variant="subtitle1", margin=0, sx={"fontWeight": 500}),
        close,
        SheetLabel(label=title, width=0, height=0, margin=0),
        sizing_mode="stretch_width",
        margin=0,
        sx={"alignItems": "center", "justifyContent": "space-between", "pl": 2, "pr": 1},
    )
    body = pn.Column(sizing_mode="stretch_width", margin=0)
    sheet = pn.ui.Drawer(
        header,
        body,
        anchor="bottom",
        variant="temporary",
        sx={**SHEET_SX, "height": height},
        css_classes=[css_class],
    )
    close.on_click(lambda _event: setattr(sheet, "open", False))
    return sheet, body


def inspector_sheet() -> InspectorSlot:
    """Return the inspector's sheet on a phone.

    Docked, without a scrim, so the canvas above it still takes a tap on
    another node, which the sheet then shows. The inspector brings its own
    header with the node's title and a button hiding it.
    """
    return InspectorSlot(
        docked=True,
        headless=True,
        title="Inspector",
        sheet_height=INSPECTOR_SHEET_HEIGHT,
        width=0,
        height=0,
        sizing_mode="fixed",
        css_classes=["fd-inspector-sheet"],
    )


def sheet_button(icon: str, label: str, css_class: str) -> pn.ui.Fab:
    """Return a floating button opening a bottom sheet, shown on phones only."""
    return pn.ui.Fab(
        icon=icon,
        description=label,
        color="primary",
        visible=False,
        margin=0,
        stylesheets=[stylesheet("sheet-button"), stylesheet("phone-only")],
        css_classes=[css_class],
    )
