"""Draw maps to the edges of dashboard tiles and report blocks."""

from __future__ import annotations

import typing as t
from weakref import WeakSet

from bokeh.models import MercatorTicker, Plot, TileRenderer
from panel.pane import DeckGL, HoloViews
from panel.viewable import Viewable

from panel_flowdash.ui.flush_tables import _is_frame
from panel_flowdash.views.deckgl import LATITUDE_NAMES, LONGITUDE_NAMES

if t.TYPE_CHECKING:
    from bokeh.model import Model

FLUSH_MAP_CLASS = "fd-flush-map"

# Keep the credit and toolbar clear of the card's rounded corners.
_ATTRIBUTION = ".bk-Panel { translate: -6px -4px; }"
_TOOLBAR = """
:host(.bk-inner) {
  background: var(--mui-palette-background-paper, white);
  border-radius: 6px;
  translate: 6px 6px;
  height: calc(100% - 12px) !important;
}
"""

_map_roots: WeakSet[Model] = WeakSet()


def is_map(element: t.Any, plot: Plot | None = None) -> bool:
    """Recognize geographic HoloViews elements without evaluating a DynamicMap."""
    import holoviews as hv

    if plot is not None and any(isinstance(axis.ticker, MercatorTicker) for axis in plot.axis):
        return True
    if isinstance(element, hv.Tiles):
        return True
    if isinstance(element, (hv.Overlay, hv.NdOverlay)):
        return any(is_map(layer) for layer in element.values())
    if isinstance(element, hv.HoloMap):
        return is_map(element.last)
    if not isinstance(element, hv.Element):
        return False
    if getattr(element, "crs", None) is not None:
        return True
    dims = element.dimensions()[:2]
    if len(dims) != 2:
        return False
    xdim, ydim = dims
    for x, y in ((xdim.name.lower(), ydim.name.lower()), (xdim.label.lower(), ydim.label.lower())):
        if x in LONGITUDE_NAMES and y in LATITUDE_NAMES:
            return True
        if (x, y) in (("easting", "northing"), ("mercator_x", "mercator_y"), ("x_3857", "y_3857")):
            return True
    return False


def _flush_map(pane: Viewable, ref: str) -> bool:
    model, _ = pane._models.get(ref, (None, None))
    if model is None:
        return False
    if isinstance(pane, DeckGL):
        if pane.sizing_mode != "stretch_both":
            pane.sizing_mode = "stretch_both"
        model.update(margin=0, sizing_mode="stretch_both")
        return True
    if not isinstance(model, Plot):
        return False
    basemap = any(isinstance(renderer, TileRenderer) for renderer in model.renderers)
    if not basemap and not is_map(pane.object, model):
        return False
    model.margin = 0
    # TileGrid measures fixed panes by content. Stretch the pane too, unless
    # the author explicitly sized a scientific grid without a basemap.
    if model.sizing_mode != "stretch_both" and (
        basemap
        or model.sizing_mode != "fixed"
        or not pane.object.opts.get("plot", backend="bokeh", defaults=False).kwargs.get("height")
    ):
        pane.param.update(width=None, height=None, sizing_mode="stretch_both")
        model.update(width=None, height=None, sizing_mode="stretch_both")
    # Floating tile actions occupy the top right.
    if model.toolbar_location:
        model.toolbar_location = "left"
    if basemap:
        model.update(
            min_border_top=0,
            min_border_left=0,
            min_border_bottom=0,
            min_border_right=0,
            toolbar_inner=True,
            outline_line_color=None,
        )
        model.axis.visible = False
        if _ATTRIBUTION not in model.stylesheets:
            model.stylesheets = [*model.stylesheets, _ATTRIBUTION]
        if _TOOLBAR not in model.toolbar.stylesheets:
            model.toolbar.stylesheets = [*model.toolbar.stylesheets, _TOOLBAR]
    for legend in model.legend:
        if legend.location in ("top_left", "top_right"):
            legend.location = "center_right"
    return True


def _map_pane(view: Viewable) -> bool:
    return isinstance(view, (DeckGL, HoloViews))


def flush_framed_maps(view: Viewable, root: Model, changed: Viewable, old_models: t.Any) -> None:
    """Follow the rendered pane, including lazy report blocks and replaced views."""
    # A replacement can also remove the last map. Skip unrelated updates on
    # pages without maps instead of walking the whole app on each change.
    if root not in _map_roots and not changed.select(_map_pane):
        return
    ref = root.ref["id"]
    for frame in view.select(_is_frame):
        model, _ = frame._models.get(ref, (None, None))
        if model is None:
            continue
        maps = [_flush_map(pane, ref) for pane in frame.select(_map_pane)]
        classes = frame.css_classes
        flush = any(maps)
        if flush:
            _map_roots.add(root)
        if flush == (FLUSH_MAP_CLASS in classes):
            continue
        frame.css_classes = (
            [*classes, FLUSH_MAP_CLASS] if flush else [c for c in classes if c != FLUSH_MAP_CLASS]
        )
        # Panel has not registered the root yet on the initial render.
        model.css_classes = frame.css_classes


if flush_framed_maps not in Viewable._preprocessing_hooks:
    Viewable._preprocessing_hooks.append(flush_framed_maps)
