"""The note a tile shows when a provenance warns about its numbers, e.g. that a row limit cut them."""

from __future__ import annotations

import param
from panel.custom import JSComponent

#: Below this tile width the note shows only its icon.
NARROW_TILE_WIDTH = 240

#: The widest the note's label gets, in pixels, and as a share of the tile's width.
LABEL_MAX_WIDTH = 220
LABEL_MAX_SHARE = 50


class WarningNote(JSComponent):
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

    _stylesheets = [  # noqa: RUF012
        f"""
:host {{ display: flex; min-width: 0; }}
.note {{
  align-items: center; background: transparent; border: none; border-radius: 4px;
  box-sizing: border-box; color: var(--mui-palette-text-secondary, rgba(0, 0, 0, 0.6)); cursor: pointer;
  display: inline-flex; font: inherit; font-size: var(--fd-text-md, 0.8125rem); gap: 4px; line-height: 1;
  margin: 0; min-height: 24px; min-width: 24px; padding: 0 var(--fd-space-1, 2px);
}}
.note:hover {{ background: var(--mui-palette-action-hover, rgba(0, 0, 0, 0.04)); }}
.note:focus {{ outline: none; }}
.note:focus-visible {{ outline: 2px solid var(--mui-palette-warning-main, #ed6c02); outline-offset: 0; }}
.mi {{
  color: var(--mui-palette-warning-main, #ed6c02); flex: none; font-family: 'Material Icons'; font-weight: normal; font-style: normal; font-size: 1.25rem;
  line-height: 1; letter-spacing: normal; text-transform: none; white-space: nowrap;
  -webkit-font-smoothing: antialiased; font-feature-settings: 'liga';
}}
.label {{
  max-width: min({LABEL_MAX_SHARE}cqi, {LABEL_MAX_WIDTH}px); overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap;
}}
@container (max-width: {NARROW_TILE_WIDTH - 0.02}px) {{
  .label {{ display: none; }}
}}
.detail {{
  background: rgba(97, 97, 97, 0.94); border: none; border-radius: 4px; color: #fff;
  font-family: var(--mui-typography-fontFamily, Roboto, Helvetica, Arial, sans-serif);
  font-size: var(--fd-text-sm, 0.75rem); inset: auto; line-height: 1.4; margin: 0; max-width: 300px;
  padding: 4px 8px; position: fixed;
}}
"""
    ]

    @property
    def estimated_width(self) -> str:
        """A CSS length for the note's width, for laying out the tile's hover actions beside it."""
        text = round(len(self.label) * 7)
        return f"calc(29px + min({text}px, {LABEL_MAX_SHARE}cqi, {LABEL_MAX_WIDTH}px))"


__all__ = ["NARROW_TILE_WIDTH", "WarningNote"]
