"""The screen size picker above the grid and the list of components off it."""

from __future__ import annotations

import math
import typing as t

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.auto_layout import TILE_GUTTER
from panel_flowdash.ui.compiled import AssetHTML, AssetSheet, stylesheet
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


def _caption(text: str, **kwargs) -> pn.ui.Typography:
    return pn.ui.Typography(text, variant="caption", sx={"color": "text.secondary"}, **kwargs)


def _heading(text: str, margin=(16, 0, 8, 0)) -> pn.ui.Typography:
    return pn.ui.Typography(text, variant="subtitle2", margin=margin, sx=_SECTION_SX)


class LayoutPanel(Viewer):
    """The bands the tiles are arranged for, and the components off the grid."""

    band = param.String(
        default=None,
        allow_None=True,
        doc="Label of the breakpoint band the tiles are arranged for, or None for the base band.",
    )

    editor = param.Parameter(doc="The FlowDash editor whose tile grid is arranged.")

    visible = param.Boolean(default=True, doc="Whether tiles can be arranged in Layout or Split.")

    def __init__(self, **params):
        super().__init__(**params)
        self._syncing = False
        self._listed: list[OffGrid] | None = None
        self.band_select = pn.ui.RadioButtonGroup(
            options={},
            size="small",
            margin=0,
            sx={
                "flexWrap": "wrap",
                "& .MuiToggleButton-root": {
                    "width": "auto",
                    "textTransform": "none",
                    "px": 1.25,
                    "py": 0.5,
                },
            },
        )
        self.band_summary = pn.ui.Tooltip(
            self.band_select,
            title="",
            describe_child=True,
            enter_delay=500,
            margin=0,
            css_classes=["fd-passive"],
            stylesheets=[stylesheet("bar-actions")],
        )
        self._split_label = _heading("", margin=0)
        self._split_label.align = "center"
        self.split_preview = pn.ui.Toggle(
            label="Preview",
            icon="visibility",
            icon_size="18px",
            size="small",
            margin=0,
            description="Preview the dashboard at the pane's width",
            sx={"textTransform": "none", "gap": "4px", "py": "2px", "px": 1},
        )
        self.split_bar = pn.Row(
            self._split_label,
            pn.HSpacer(),
            self.split_preview,
            sizing_mode="stretch_width",
            margin=(4, 8),
        )
        self.reset_band_button = pn.ui.Button(
            label="Reset to automatic",
            icon="restart_alt",
            variant="text",
            size="small",
            margin=0,
            sx={"textTransform": "none"},
        )
        self.arrange_section = pn.FlexBox(
            _heading("Arrange for", margin=0),
            self.band_summary,
            self.reset_band_button,
            align_items="center",
            gap="8px",
            margin=(0, TILE_GUTTER),
            sizing_mode="stretch_width",
            css_classes=["fd-arrange-for"],
            stylesheets=[stylesheet("controls")],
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
        self._split_label.object = (
            "Pane width" if self.split_preview.value else f"Editing {names.get(band, 'layout')}"
        )
        self.band_summary.title = band_summary(names, sources)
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
        icon = AssetHTML(
            f'<span aria-hidden="true">{"visibility_off" if entry.hidden else "tune"}</span>',
            width=20,
            margin=m(t=1, r=4),
            stylesheets=[AssetSheet("layout-icon")],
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
            show = pn.ui.Button(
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
        return pn.ui.Paper(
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
        """Show the components off the grid in the phone's Layout sheet."""
        return pn.Column(
            self.off_grid_section, margin=(0, 16, 16, 16), sizing_mode="stretch_width"
        )
