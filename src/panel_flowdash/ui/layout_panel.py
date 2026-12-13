"""The dashboard sections of the sidecar, shown while nothing is selected.

They are the screen size the tiles are arranged for and the placed components
that have no tile on the dashboard; "Arrange for" is shown in the Layout tab
only. The options of one tile are in the sidecar's Tile tab, see
:mod:`panel_flowdash.ui.tile_options`.
"""

from __future__ import annotations

import math
import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash.ui.text import text_typography
from panel_flowdash.ui.tile_bands import (
    BASE,
    CUSTOM,
    band_names,
    band_sources,
    band_summary,
    base_band,
)
from panel_flowdash.ui.tile_layout import GRID, move_buttons, off_grid, update_tile
from panel_flowdash.ui.tokens import SURFACE_CARD, m

if t.TYPE_CHECKING:
    from panel.viewable import Viewable

    from panel_flowdash.ui.tile_layout import OffGrid

_SECTION_SX = {"color": "text.secondary", "fontWeight": 500}


_ICON_CSS = """
span { font-family: "Material Icons"; font-size: 1.25rem; line-height: 1;
  font-feature-settings: "liga"; color: var(--mui-palette-text-secondary); }
"""


# Applied to the tile grid. TileGrid hides its handles outside edit mode, and
# the Split tab hides them too, so only the grid in the Layout tab shows them. The handles are faint icons by
# default; here every tile gets a dashed frame, a drag pill at the top and a
# resize grip in the corner that stay visible. The tiles keep the padding they
# have in view mode, where TileGrid draws no card, so content does not move
# when the dashboard switches between arranging and viewing.
GRID_EDIT_CSS = """
:host {
  --tile-padding: 0px;
}
.muuri-grid:not(.muuri-no-handles) .muuri-grid-item {
  outline: 1px dashed var(--mui-palette-divider, rgba(127, 127, 127, 0.5));
  outline-offset: 2px;
}
.muuri-grid:not(.muuri-no-handles) .muuri-grid-item:hover {
  outline: 2px solid var(--mui-palette-primary-main, #0072b5);
}
.muuri-handle { opacity: 0.7 !important; }
.muuri-grid-item:hover .muuri-handle, .muuri-handle:focus { opacity: 1 !important; }
.muuri-handle.drag {
  top: 4px;
  left: calc(50% - 18px);
  width: 36px;
  height: 16px;
  padding: 2px 9px;
  box-sizing: border-box;
  border-radius: 8px;
  -webkit-mask-image: none;
  mask-image: none;
  color: var(--mui-palette-text-secondary, rgba(0, 0, 0, 0.6));
  background: radial-gradient(circle, currentColor 1.2px, transparent 1.6px) center / 6px 6px
      repeat content-box,
    var(--mui-palette-action-selected, rgba(127, 127, 127, 0.16));
}
.muuri-handle.resize {
  width: 18px;
  height: 18px;
  bottom: 2px;
  right: 2px;
  background-color: var(--mui-palette-primary-main, #0072b5);
}
.muuri-grid:not(.muuri-no-handles) .muuri-grid-item.muuri-selected {
  outline: 2px solid var(--mui-palette-primary-main, #0072b5);
  outline-offset: 5px;
}
.muuri-grid.muuri-constrained { outline: none; border-radius: 0; }
:host(.fd-split-preview) .muuri-handle { display: none !important; }
:host(.fd-split-preview) .muuri-grid .muuri-grid-item:not(:hover):not(.muuri-selected) { outline: none; }
"""


# The components off the grid listed at most, so a large dashboard's list stays quick to build.
MAX_OFF_GRID = 20


# Starts the stylesheet band_edges_css returns, so the editor can find and replace it.
BAND_EDGES_MARKER = "/* fd-band-edges */"


def band_edges_css(width: float | None) -> str:
    """Return the stylesheet marking the edges of a screen *width* pixels wide on the tile grid.

    TileGrid narrows the grid to a previewed band's widest screen and frames it
    with a ring in the primary colour, which reads as a selection and, when the
    band is at least as wide as the pane, outlines the whole dashboard. Instead
    a faint line marks each side of the screen down the full height of the
    pane, and only while the pane is wider than the screen, so there is an
    edge to see. panel-tiles#32 makes this TileGrid's own default; this can go
    once FlowDash requires a panel-tiles release with it.
    """
    # Breakpoints from an imported dashboard file are not type checked, and
    # the width goes into a stylesheet, so anything but a positive number is dropped.
    if (
        isinstance(width, bool)
        or not isinstance(width, (int, float))
        or not math.isfinite(width)
        or width <= 0
    ):
        return ""
    edge = "var(--mui-palette-divider, rgba(127, 127, 127, 0.3))"
    return f"""{BAND_EDGES_MARKER}
.tile-grid {{ container-type: inline-size; }}
@container (width > {width:g}px) {{
  .muuri-grid.muuri-constrained {{
    min-height: 100%;
    box-shadow: -1px 0 0 0 {edge}, 1px 0 0 0 {edge};
  }}
}}
"""


def _caption(text: str, **kwargs) -> pmui.Typography:
    return pmui.Typography(text, variant="caption", sx={"color": "text.secondary"}, **kwargs)


def _heading(text: str, margin=(16, 0, 8, 0)) -> pmui.Typography:
    return pmui.Typography(text, variant="subtitle2", margin=margin, sx=_SECTION_SX)


class LayoutPanel(Viewer):
    """The bands the tiles are arranged for, and the components off the grid."""

    band = param.String(
        default=None,
        allow_None=True,
        doc="Label of the breakpoint band the tiles are arranged for, or None for the base band.",
    )

    editor = param.Parameter(doc="The FlowDash editor whose tile grid is arranged.")

    visible = param.Boolean(
        default=True, doc="Whether the Layout tab, which arranges the tiles, is shown."
    )

    def __init__(self, **params):
        super().__init__(**params)
        self._syncing = False
        self._listed: list[OffGrid] | None = None
        self.band_select = pmui.RadioButtonGroup(
            options={}, size="small", sizing_mode="stretch_width", margin=(0, 0, 8, 0)
        )
        self.band_summary = _caption("", margin=0)
        self.reset_band_button = pmui.Button(
            label="Reset to automatic",
            icon="restart_alt",
            variant="text",
            size="small",
            margin=(4, 0, 0, 0),
            sx={"textTransform": "none"},
        )
        self._bands = pn.Column(
            _heading("Arrange for", margin=(0, 0, 8, 0)),
            self.band_select,
            self.band_summary,
            self.reset_band_button,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-arrange-for"],
        )
        self.band_select.param.watch(self._on_band_selected, "value")
        self.reset_band_button.on_click(self._on_reset_band)
        self._off_grid = pn.Column(margin=0, sizing_mode="stretch_width")
        self.off_grid_section = pn.Column(
            _heading("Not on the dashboard"),
            _caption(
                "Placed components without a tile: those shown beside the dashboard "
                "and hidden tiles, such as the data sources the assistant left off. "
                "Show a hidden one to put it back.",
                margin=(0, 0, 8, 0),
            ),
            self._off_grid,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-off-grid"],
        )
        # Tiles hidden in the browser arrive as a new layout.
        self.editor._tile_grid.param.watch(self._on_layout, ["layout", "objects"])
        self.editor._tile_grid.param.watch(lambda _event: self.sync_bands(), "responsive_layouts")
        self.editor._view_controls.param.watch(self._on_layout, "placed")
        self.sync_bands()

    @property
    def arrange_section(self) -> Viewable:
        """The band picker, shown only when the grid has more than one band."""
        return self._bands

    def _on_layout(self, _event):
        if self.editor.editable and not self._syncing and self._shown():
            self.refresh()

    def _shown(self) -> bool:
        """Whether the list is on screen: in the sidecar's summary, or the phone's Layout sheet."""
        editor = self.editor
        inspector = getattr(editor, "_inspector", None)
        if getattr(editor, "_phone", False):
            sheet = getattr(editor, "_layout_sheet", None)
            return sheet is not None and sheet.open
        return (
            inspector is not None
            and inspector.visible
            and not inspector.collapsed
            and inspector._shown is None
        )

    # ------------------------------------------------------------------
    # Screen sizes
    # ------------------------------------------------------------------

    @pn.io.hold()
    def sync_bands(self):
        """Show the bands of the grid's breakpoints, the one arranged for and how each is arranged."""
        grid = self.editor._tile_grid
        names = band_names(grid.breakpoints)
        sources = band_sources(grid.breakpoints, grid.reference_width, grid.responsive_layouts)
        band = (
            self.band if self.band in names else base_band(grid.breakpoints, grid.reference_width)
        )
        self._syncing = True
        try:
            self.band_select.param.update(
                options={name: label for label, name in names.items()}, value=band
            )
        finally:
            self._syncing = False
        self._bands.visible = len(names) > 1
        self.band_summary.object = band_summary(names, sources)
        self.reset_band_button.visible = sources.get(band) == CUSTOM

    def band_hint(self) -> str:
        """Say which band's layout a tile's width and height apply to, if not the one shown."""
        grid = self.editor._tile_grid
        names = band_names(grid.breakpoints)
        sources = band_sources(grid.breakpoints, grid.reference_width, grid.responsive_layouts)
        band = self.band_select.value
        base = next((names[label] for label, source in sources.items() if source == BASE), None)
        if band is not None and sources.get(band) != BASE and base is not None:
            return f"Width and height set here apply to the {base} layout."
        return ""

    def _on_band_selected(self, event):
        if self._syncing or event.new is None:
            return
        self.band = event.new
        self.editor._sync_preview_band()

    def _on_reset_band(self, _event):
        grid = self.editor._tile_grid
        band = self.band_select.value
        if band in grid.responsive_layouts:
            grid.reset_responsive_layout(band)
            self.editor._record_edit("Changed the tile layout", op="layout")

    @pn.io.hold()
    def refresh(self):
        """Re-read the components off the grid, listing the first :data:`MAX_OFF_GRID`."""
        listed = off_grid(self.editor)
        if listed == self._listed and self._off_grid.objects:
            return
        self._listed = listed
        rows: list[Viewable] = [self._off_grid_row(entry) for entry in listed[:MAX_OFF_GRID]]
        if len(listed) > MAX_OFF_GRID:
            rows.append(
                _caption(
                    f"and {len(listed) - MAX_OFF_GRID} more; select one on the canvas to "
                    "show its tile from its Tile tab.",
                    margin=(0, 0, 8, 0),
                )
            )
        self._off_grid[:] = rows or [_caption("Every placed component has a tile.")]

    def _off_grid_row(self, entry: OffGrid) -> Viewable:
        icon = pn.pane.HTML(
            f'<span aria-hidden="true">{"visibility_off" if entry.hidden else "tune"}</span>',
            width=20,
            margin=m(t=1, r=4),
            stylesheets=[_ICON_CSS],
        )
        objects: list[Viewable] = [
            icon,
            pn.Column(
                text_typography(entry.title, variant="body2", margin=0),
                _caption(entry.reason, margin=0),
                margin=0,
                sizing_mode="stretch_width",
            ),
        ]
        if entry.restorable:
            show = pmui.Button(
                label="Show",
                icon="visibility",
                variant="text",
                size="small",
                margin=0,
                description=f"Show {entry.title} on the dashboard",
                sx={"textTransform": "none"},
            )
            show.on_click(lambda _event, iid=entry.instance_id: self.show_tile(iid))
            objects.append(show)
        elif entry.area != GRID:
            item = next(
                i for i in self.editor._tile_items if i["instance_id"] == entry.instance_id
            )
            objects += move_buttons(self.editor, item, areas=[GRID], margin=0)
        return pmui.Paper(
            pn.Row(*objects, margin=0, sizing_mode="stretch_width", align="center"),
            variant="outlined",
            margin=(0, 0, 8, 0),
            sizing_mode="stretch_width",
            sx={"px": 1.5, "py": 1, "bgcolor": SURFACE_CARD},
        )

    def show_tile(self, instance_id: str):
        """Put a hidden tile back on the dashboard."""
        self._syncing = True
        try:
            update_tile(self.editor, instance_id, visible=True)
        finally:
            self._syncing = False
        self.refresh()

    def __panel__(self):
        """Render the sections, as the sidecar does while nothing is selected."""
        return pn.Column(
            self._bands, self.off_grid_section, margin=(0, 16, 16, 16), sizing_mode="stretch_width"
        )
