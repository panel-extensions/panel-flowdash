"""Map detection and frame changes when a view replaces its contents."""

import panel as pn
import pytest
from bokeh.models import MercatorTicker

from panel_flowdash.ui.flush_maps import FLUSH_MAP_CLASS, is_map
from panel_flowdash.ui.tile import Tile

hv = pytest.importorskip("holoviews")
hv.extension("bokeh")


@pytest.mark.parametrize(
    ("element", "expected"),
    [
        (hv.element.tiles.OSM(), True),
        (hv.element.tiles.OSM() * hv.Points([]), True),
        (hv.Points([], ["Longitude", "Latitude"]), True),
        (hv.Image([], ["lon", "lat"]), True),
        (hv.Points([], [("x", "Easting"), ("y", "Northing")]), True),
        (hv.Points([], ["mercator_x", "mercator_y"]), True),
        (hv.Curve([], "lon", "sales"), False),
        (hv.Image([]), False),
        (hv.Points([]) * hv.Curve([]), False),
    ],
)
def test_geographic_elements(element, expected):
    assert is_map(element) is expected


def test_dynamic_map_uses_only_the_rendered_frame():
    dmap = hv.DynamicMap(lambda: hv.Points([], ["lng", "lat"]))
    assert not is_map(dmap)
    assert dmap.last is None
    dmap[()]
    assert is_map(dmap)


def test_geoviews_element():
    gv = pytest.importorskip("geoviews")
    assert is_map(gv.Points([], kdims=["x", "y"]))


def test_tile_follows_map_replacements():
    view = pn.Column(pn.pane.Markdown("Waiting"))
    tile = Tile(view, title="", label="Map")
    root = tile.get_root()
    assert FLUSH_MAP_CLASS not in tile.css_classes
    view.objects = [pn.pane.DeckGL({"layers": []})]
    assert FLUSH_MAP_CLASS in tile.css_classes
    assert FLUSH_MAP_CLASS in root.css_classes
    tile.set_style(framed=True, titled=True)
    tile.set_filters([("f", "Region")])
    assert FLUSH_MAP_CLASS in tile.css_classes
    view.objects = [pn.pane.HoloViews(hv.Curve([1, 2]))]
    assert FLUSH_MAP_CLASS not in tile.css_classes
    assert FLUSH_MAP_CLASS not in root.css_classes


def test_mercator_axes_identify_projected_points():
    def project(plot, element):
        plot.state.xaxis.ticker = MercatorTicker(dimension="lon")
        plot.state.yaxis.ticker = MercatorTicker(dimension="lat")

    pane = pn.pane.HoloViews(hv.Points([(1, 2)]).opts(hooks=[project]))
    tile = Tile(pane, title="", label="Map")
    tile.get_root()
    assert FLUSH_MAP_CLASS in tile.css_classes
    assert pane.sizing_mode == "stretch_both"


def test_map_only_loses_its_inset_inside_a_frame():
    overlay = (
        hv.element.tiles.OSM()
        * hv.Points([(1, 2)], label="Port")
        * hv.Points([(3, 4)], label="Stop")
    )
    inside = pn.pane.HoloViews(overlay)
    outside = pn.pane.HoloViews(overlay)
    tile = Tile(inside, title="Map", label="Map")
    root = pn.Row(tile, outside).get_root()
    plot = inside._models[root.id][0]
    assert FLUSH_MAP_CLASS in tile.css_classes
    assert plot.margin == 0
    assert plot.sizing_mode == "stretch_both"
    assert plot.toolbar_inner
    assert plot.legend[0].location == "center_right"
    assert outside._models[root.id][0].margin != 0
