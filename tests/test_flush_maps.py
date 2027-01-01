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
    assert "fd-css-tile" in root.css_classes
    tile.set_style(framed=True, titled=True)
    tile.set_filters([("f", "Region")])
    assert FLUSH_MAP_CLASS in tile.css_classes
    view.objects = [pn.pane.HoloViews(hv.Curve([1, 2]))]
    assert FLUSH_MAP_CLASS not in tile.css_classes
    assert FLUSH_MAP_CLASS not in root.css_classes
    assert "fd-css-tile" in root.css_classes


def test_point_map_pane_is_drawn_flush():
    panel_deckgl = pytest.importorskip("panel_deckgl")
    pane = panel_deckgl.DeckGL({"layers": []}, margin=10)
    view = pn.ui.Column(pn.ui.Markdown("Waiting"))
    tile = Tile(view, title="", label="Points")
    root = tile.get_root()
    view.objects = [pn.ui.Column(pn.ui.Markdown("Toolbar"), pane)]
    assert FLUSH_MAP_CLASS in tile.css_classes
    assert FLUSH_MAP_CLASS in root.css_classes
    assert pane._models[root.ref["id"]][0].margin == 0


def test_mercator_axes_identify_projected_points():
    def project(plot, element):
        plot.state.xaxis.ticker = MercatorTicker(dimension="lon")
        plot.state.yaxis.ticker = MercatorTicker(dimension="lat")

    pane = pn.pane.HoloViews(hv.Points([(1, 2)]).opts(hooks=[project]))
    tile = Tile(pane, title="", label="Map")
    root = tile.get_root()
    assert FLUSH_MAP_CLASS in tile.css_classes
    assert "fd-css-tile" in root.css_classes
    assert pane.sizing_mode == "stretch_both"


def test_fixed_size_points_keep_tile_padding():
    points = hv.Points([(1, 2)], ["lon", "lat"]).opts(width=400, height=300)
    pane = pn.pane.HoloViews(points)
    tile = Tile(pane, title="", label="Map")
    root = tile.get_root()
    plot = pane._models[root.id][0]
    assert (plot.width, plot.height) == (400, 300)
    assert plot.margin != 0
    assert FLUSH_MAP_CLASS not in tile.css_classes


@pytest.mark.parametrize("dynamic_overlay", [False, True])
def test_widget_update_keeps_map_flush(dynamic_overlay):
    slider = pn.widgets.IntSlider()
    tiles = hv.element.tiles.OSM()

    def ships(n):
        points = hv.Points([(n * 1e5, n * 1e5)], label="Ships")
        return tiles * points if dynamic_overlay else points

    def label_map(plot, element):
        plot.state.title.text = f"Ships: {slider.value}"

    dmap = hv.DynamicMap(pn.bind(ships, slider))
    overlay = dmap if dynamic_overlay else (tiles * dmap).opts(hooks=[label_map])
    pane = pn.pane.HoloViews(overlay)
    tile = Tile(pane, title="", label="Map")
    root = tile.get_root()
    plot = pane._models[root.id][0]
    for value in (0, 1, 2):
        slider.value = value
        if not dynamic_overlay:
            assert plot.title.text == f"Ships: {value}"
        assert plot.margin == 0
        assert plot.min_border_left == 0
        assert plot.sizing_mode == "stretch_both"
        assert plot.legend[0].location == "center_right"
        assert plot.toolbar_location == "left"
        assert not any(axis.visible for axis in plot.axis)


def test_replacing_one_tile_does_not_restyle_another():
    pane = pn.pane.HoloViews(hv.element.tiles.OSM())
    tile = Tile(pane, title="", label="Map")
    other = pn.Column()
    root = pn.Row(tile, Tile(other, title="", label="Other")).get_root()
    plot = pane._models[root.id][0]
    plot.toolbar_location = "below"
    other.objects = [pn.pane.DeckGL({"layers": []})]
    assert plot.toolbar_location == "below"
    other.clear()
    assert plot.toolbar_location == "below"


def test_expanded_tile_follows_map_replacements():
    view = pn.Column(pn.pane.DeckGL({"layers": []}))
    tile = Tile(view, title="", label="Map")
    tile.get_root()
    tile.expand()
    assert tile.dialog.sx["& .MuiDialogContent-root"]["p"] == 0
    view.objects = [pn.pane.Markdown("No data")]
    assert not tile.dialog.sx
    view.objects = [pn.pane.HoloViews(hv.element.tiles.OSM())]
    assert tile.dialog.sx["& .MuiDialogContent-root"]["p"] == 0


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
