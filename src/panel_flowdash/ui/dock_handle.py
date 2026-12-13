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

    It takes no room in the layout: the bar lies over the layout's edge.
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

    # The host takes no room in its layout, so the panel's content starts at its
    # border; the bar straddles that border, a few pixels either side, and shows
    # a line in the theme's primary color on hover, focus or drag.
    _stylesheets: t.ClassVar[list[str]] = [
        """
        :host { height: 0; flex: none; overflow: visible; z-index: 10; }
        :host(.fd-dock-vertical) { width: 0; height: auto; }
        .fd-dock-handle { position: absolute; left: 0; right: 0; top: -3px; height: 6px; cursor: row-resize;
          touch-action: none; outline: none; }
        .fd-dock-handle.vertical { top: 0; bottom: 0; left: -3px; right: auto; width: 6px; height: auto;
          cursor: col-resize; }
        .fd-dock-handle::after { content: ""; position: absolute; left: 0; right: 0; top: 2px; height: 2px;
          background: transparent; transition: background-color 120ms; }
        .fd-dock-handle.vertical::after { top: 0; bottom: 0; left: 2px; right: auto; width: 2px; height: auto; }
        .fd-dock-handle:hover::after, .fd-dock-handle:focus-visible::after, .fd-dock-handle.dragging::after {
          background: var(--mui-palette-primary-main, #0072b5); }
        """
    ]

    _esm = "dock_handle.js"

    def __init__(self, **params):
        super().__init__(**params)
        if self.orientation == "vertical":
            self.css_classes = [*self.css_classes, "fd-dock-vertical"]
