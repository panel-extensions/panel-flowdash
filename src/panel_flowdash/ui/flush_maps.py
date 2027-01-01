"""Draw maps to the edges of dashboard tiles and report blocks."""

from __future__ import annotations

import sys
import typing as t
from weakref import WeakKeyDictionary, WeakSet

from bokeh.models import MercatorTicker, Plot, TileRenderer
from panel.io.resources import imported_stylesheet
from panel.io.state import state
from panel.pane import DeckGL, HoloViews
from panel.viewable import Viewable

from panel_flowdash.ui.compiled import AssetSheet
from panel_flowdash.ui.flush_tables import _is_frame
from panel_flowdash.views._geo import LATITUDE_NAMES, LONGITUDE_NAMES

if t.TYPE_CHECKING:
    from bokeh.model import Model

FLUSH_MAP_CLASS = "fd-flush-map"

_ATTRIBUTION = AssetSheet("map-attribution")
_TOOLBAR = AssetSheet("map-toolbar")

_map_frames: WeakKeyDictionary[Model, WeakSet[Viewable]] = WeakKeyDictionary()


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


def _has_basemap(model: Plot) -> bool:
    return any(isinstance(renderer, TileRenderer) for renderer in model.renderers)


def _flush_map(pane: Viewable, ref: str) -> bool:
    model, _ = pane._models.get(ref, (None, None))
    if model is None:
        return False
    if isinstance(pane, _deck_types()):
        if pane.sizing_mode != "stretch_both":
            pane.sizing_mode = "stretch_both"
        model.update(margin=0, sizing_mode="stretch_both")
        return True
    if not isinstance(model, Plot):
        return False
    if not _has_basemap(model):
        if not is_map(pane.object, model):
            return False
        # Respect an explicitly sized scientific grid without a basemap.
        if model.sizing_mode == "fixed":
            opts = pane.object.opts.get("plot", backend="bokeh", defaults=False)
            if opts.kwargs.get("height"):
                return False
    if model.sizing_mode != "stretch_both":
        pane.param.update(width=None, height=None, sizing_mode="stretch_both")
    # HoloViews reapplies plot options on each frame. Only hook this render,
    # since the same element may also be displayed outside a tile.
    plot, _ = pane._plots[ref]
    if _style_map not in plot.hooks:
        plot.hooks = [*plot.hooks, _style_map]
        plot.param.watch(_restore_map_hook, "hooks")
    _style_map(plot, pane.object)
    return True


def _restore_map_hook(event) -> None:
    # A frame with its own .opts(hooks=...) replaces the plot's hook list.
    if _style_map not in event.new:
        event.obj.hooks = [*event.new, _style_map]


def _style_map(plot: t.Any, element: t.Any) -> None:
    model = plot.state
    model.update(margin=0, width=None, height=None, sizing_mode="stretch_both")
    # Floating tile actions occupy the top right.
    if model.toolbar_location:
        model.toolbar_location = "left"
    if _has_basemap(model):
        model.update(
            min_border_top=0,
            min_border_left=0,
            min_border_bottom=0,
            min_border_right=0,
            toolbar_inner=True,
            outline_line_color=None,
        )
        model.axis.visible = False
        for target, sheet in ((model, _ATTRIBUTION), (model.toolbar, _TOOLBAR)):
            url = sheet.url(model.document or state.curdoc)
            source = url or sheet.text()
            if not any(getattr(s, "url", s) == source for s in target.stylesheets):
                style = imported_stylesheet(url) if url else source
                target.stylesheets = [*target.stylesheets, style]
    for legend in model.legend:
        if legend.location in ("top_left", "top_right"):
            legend.location = "center_right"


def _deck_types() -> tuple[type, ...]:
    # Point maps draw with panel-deckgl's pane, an optional dependency that
    # can only have made a pane once it was imported.
    extra = sys.modules.get("panel_deckgl")
    return (DeckGL, *((extra.DeckGL,) if extra is not None else ()))


def _map_pane(view: Viewable) -> bool:
    return isinstance(view, (*_deck_types(), HoloViews))


def flush_framed_maps(view: Viewable, root: Model, changed: Viewable, old_models: t.Any) -> None:
    """Follow the rendered pane, including lazy report blocks and replaced views."""
    panes = set(changed.select(_map_pane))
    # A replacement with no plots can still remove a map. Only frames that
    # already have one need checking in that case.
    frames = view.select(_is_frame) if panes else list(_map_frames.get(root, ()))
    ref = root.ref["id"]
    for frame in frames:
        model, _ = frame._models.get(ref, (None, None))
        if model is None:
            continue
        children = frame.select(lambda child: child is changed or _map_pane(child))
        if changed not in children and panes.isdisjoint(children):
            continue
        maps = [_flush_map(pane, ref) for pane in children if _map_pane(pane)]

        flush = any(maps)
        if flush:
            _map_frames.setdefault(root, WeakSet()).add(frame)
        elif root in _map_frames:
            _map_frames[root].discard(frame)
        # On the initial render Panel hasn't registered the root yet. Update the
        # model too, without overwriting classes added when resolving its sheets.
        for target in (frame, model):
            classes = target.css_classes
            if flush != (FLUSH_MAP_CLASS in classes):
                target.css_classes = (
                    [*classes, FLUSH_MAP_CLASS]
                    if flush
                    else [c for c in classes if c != FLUSH_MAP_CLASS]
                )


if flush_framed_maps not in Viewable._preprocessing_hooks:
    Viewable._preprocessing_hooks.append(flush_framed_maps)
