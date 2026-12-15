"""The note a tile shows when a provenance warns about its numbers, e.g. that a row limit cut them."""

from __future__ import annotations

import param
from panel.custom import JSComponent

from panel_flowdash.ui.compiled import AssetSheet, AssetStylesheets

#: Below this tile width the note shows only its icon.
NARROW_TILE_WIDTH = 240

#: The widest the note's label gets, in pixels, and as a share of the tile's width.
LABEL_MAX_WIDTH = 220
LABEL_MAX_SHARE = 50


class WarningNote(AssetStylesheets, JSComponent):
    """A warning icon and its short ``label``, which a click or tap discloses the ``detail`` of.

    It is a button named "Warning: <label>", described by the detail, which
    opens on hover, on keyboard focus and on a click or tap, and closes on
    a second click, Escape or a click elsewhere. One note is open at a
    time, and an Escape that closes one goes no further, so it does not
    also leave edit mode. Its label is ellipsised at
    half the tile's width and hidden on a tile narrower than
    :data:`NARROW_TILE_WIDTH`, which the tile's container query tells.
    """

    label = param.String(default="", doc="The short label, e.g. 'First 100,000 rows'.")

    detail = param.String(default="", doc="The sentence the note discloses.")

    icon = param.String(default="warning", doc="A Material icon name.")

    _esm = "warning_note.js"

    _asset_stylesheets = (AssetSheet("warning-note"),)

    @property
    def estimated_width(self) -> str:
        """A CSS length for the note's width, for laying out the tile's hover actions beside it."""
        text = round(len(self.label) * 7)
        return f"calc(29px + min({text}px, {LABEL_MAX_SHARE}cqi, {LABEL_MAX_WIDTH}px))"


__all__ = ["NARROW_TILE_WIDTH", "WarningNote"]
