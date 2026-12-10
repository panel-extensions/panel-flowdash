"""Has Panel's Vega charts redraw whenever their box changes size."""

from __future__ import annotations

from panel.custom import JSComponent


class VegaResize(JSComponent):
    """Makes a container-sized Vega chart redraw on every resize of its box.

    Panel's Vega view redraws its chart only when Bokeh reports that the
    view's box changed. A parent layout resized in the same frame updates its
    children's boxes first, so when the chart's own resize observer runs,
    Bokeh sees no change: a caption arriving above a chart in a tile leaves
    the chart drawn past the tile. Rendering this patches the view to redraw
    on every resize, as holoviz/panel#9283 does, unless the installed
    Panel's view already handles it. It renders nothing itself.
    """

    _esm = "vega_resize.js"
