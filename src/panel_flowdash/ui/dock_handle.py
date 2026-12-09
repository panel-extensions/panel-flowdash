"""A bar dragged to resize the panel docked beside or under it."""

from __future__ import annotations

import typing as t

import param
from panel.custom import JSComponent


class DockHandle(JSComponent):
    """A bar dragged to resize the layout holding it, which reports its new :attr:`size`.

    A horizontal bar sits on top of a layout docked under the page and sets
    its height; a vertical one sits on the inner edge of a layout docked to
    the side and sets its width: on the left of one docked to the right, or
    on the right of one docked to the left (``edge="end"``). While dragging, the layout follows the pointer
    in the page; :attr:`size` is set once the pointer is released. Arrow keys
    resize it by 24 pixels when the bar has focus. A width it sets stays
    within ``max_ratio`` of the window as the window narrows, and comes back
    as the window widens again.

    The bar is a separator reporting the layout's size, and with
    :attr:`region` it names the layout as a region it controls.
    """

    size = param.Integer(
        default=None, allow_None=True, doc="The height or width the bar resized its layout to."
    )

    min_size = param.Integer(default=160)

    max_size = param.Integer(default=None, allow_None=True, doc="The largest size, if any.")

    label = param.String(default="Resize the code panel", doc="The bar's accessible name.")

    max_ratio = param.Number(
        default=0.8, doc="The largest share of the parent's height or width it may take."
    )

    orientation = param.Selector(
        default="horizontal",
        objects=["horizontal", "vertical"],
        doc="A horizontal bar resizes the height, a vertical one the width.",
    )

    region = param.String(
        default=None,
        allow_None=True,
        doc="The accessible name of the layout it resizes, which is then a region the bar controls.",
    )

    edge = param.Selector(
        default="start",
        objects=["start", "end"],
        doc="""
        Which edge of its layout a vertical bar sits on: the left ("start"),
        for a layout docked to the right, or the right ("end"), for one
        docked to the left, which grows as the bar is dragged right.""",
    )

    _stylesheets: t.ClassVar[list[str]] = [
        """
        :host { cursor: row-resize; }
        :host(.fd-dock-vertical) { cursor: col-resize; }
        .fd-dock-handle { height: 7px; display: flex; align-items: center; justify-content: center;
          touch-action: none; outline: none; }
        .fd-dock-handle.vertical { height: 100%; width: 7px; }
        .fd-dock-handle::after { content: ""; width: 32px; height: 3px; border-radius: var(--fd-radius-full, 999px);
          background: var(--mui-palette-divider, rgba(0, 0, 0, 0.2)); }
        .fd-dock-handle.vertical::after { width: 3px; height: 32px; }
        .fd-dock-handle:hover::after, .fd-dock-handle:focus-visible::after, .fd-dock-handle.dragging::after {
          background: var(--mui-palette-primary-main, #0072b5); }
        """
    ]

    _esm = "dock_handle.js"

    def __init__(self, **params):
        super().__init__(**params)
        if self.orientation == "vertical":
            self.css_classes = [*self.css_classes, "fd-dock-vertical"]
