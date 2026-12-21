"""Keeps a drag in the editor from selecting text on the page.

The tile grid, the canvas, the palette and the report's blocks are each
dragged by a library or script of their own, which at best keeps the dragged
element from being selected, not the text of the tiles, nodes or blocks the
pointer passes over. :class:`DragGuard` turns text selection off for the
whole page from the press on a drag handle until the drop, and clears any
selection the browser makes during the drag, keeping one made before it.
"""

from __future__ import annotations

import typing as t

from panel_flowdash.ui.compiled import AssetSheet, CompiledJSComponent

#: What a drag starts from: tile handles (drag and resize), the handles of the
#: components beside the grid, anything on the canvas (nodes, ports, the empty
#: pane and its panels), and the report's block handles. Native drags of ``draggable`` elements, e.g. palette
#: entries, are guarded from the press, and from their ``dragstart``.
HANDLES = (
    ".muuri-handle",
    ".fd-control-handle",
    ".react-flow",
    ".fd-report-handle",
    "[draggable='true']",
)


class DragGuard(CompiledJSComponent):
    """Turns off text selection on the page while something in the editor is dragged.

    From a press on one of :data:`HANDLES`, or a native ``dragstart`` of one, until
    the pointer is released or the native drag ends, the body's
    ``user-select`` is ``none``; afterwards its own inline value is put back.
    A selection the browser makes during the drag all the same, as WebKit
    does, is cleared, while one made before the drag is kept through it (WebKit
    itself collapses it on the press); a click there, moving less than a drag,
    clears it as a click elsewhere does. Presses in text fields, and on parts
    of a node marked ``nodrag``, are left alone.
    It takes no space on the page.
    """

    _constants: t.ClassVar[dict] = {"handles": HANDLES}
    _asset_stylesheets = (AssetSheet("hidden-bridge"),)

    def __init__(self, **params):
        params.setdefault("margin", 0)
        params.setdefault("width", 0)
        params.setdefault("height", 0)
        super().__init__(**params)
