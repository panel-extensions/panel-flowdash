"""UI tests that a gridded HoloViews view, an image or a rasterized mesh, shows wherever a view does."""

import numpy as np
import panel as pn
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.tile_layout import update_tile
from tests._helpers.ui.tile_fill import SLACK

from .util import serve_component

expect = pytest.importorskip("playwright.sync_api").expect
hv = pytest.importorskip("holoviews")
# Drawn with Bokeh, as hvPlot sets up on import.
hv.extension("bokeh")

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

XS, YS = np.linspace(-180, 180, 48), np.linspace(-90, 90, 24)
GRID = np.sin(XS[None, :] / 40) * np.cos(YS[:, None] / 30)


def _image():
    return hv.Image((XS, YS, GRID), ["lon", "lat"], "temp")


def _rasterized_mesh():
    # What rasterize(QuadMesh) returns: a DynamicMap drawing an Image of the mesh.
    mesh = hv.QuadMesh((XS, YS, GRID), ["lon", "lat"], "temp")
    return hv.DynamicMap(
        lambda x_range, y_range: hv.Image(mesh.data, ["lon", "lat"], "temp"),
        streams=[hv.streams.RangeXY()],
    )


@register(component=True, page=False, title="Grid image")
class GridImage(Viewer):
    def __panel__(self):
        return pn.pane.HoloViews(_image().opts(responsive=True, colorbar=True))


@register(component=True, page=False, title="Grid mesh")
class GridMesh(Viewer):
    def __panel__(self):
        return pn.pane.HoloViews(_rasterized_mesh().opts(responsive=True))


@register(component=True, page=False, title="Fixed grid")
class FixedGrid(Viewer):
    def __panel__(self):
        return pn.pane.HoloViews(_image().opts(width=360, height=260))


IMAGE, MESH, FIXED = "Demo/grid_image", "Demo/grid_mesh", "Demo/fixed_grid"


def _editor(editable=False, sized=True):
    editor = FlowDash(
        {IMAGE: GridImage, MESH: GridMesh, FIXED: FixedGrid},
        include_builtin_components=False,
        notifications=False,
        editable=editable,
    )
    ids = [editor.add_component(c) for c in (IMAGE, MESH, FIXED)]
    if sized:
        for instance_id in ids:
            update_tile(editor, instance_id, width=33.0, height=360)
    editor.dirty = False
    if editable:
        editor.mode = "dashboard"
    return editor, ids


def _tile_and_canvas(page, editor, instance_id):
    key = next(c for c in editor._inspect_tiles[instance_id].css_classes if "-key-" in c)
    tile = page.locator(f".{key}")
    plot = tile.locator(".bk-Canvas").first
    plot.wait_for(state="visible", timeout=15000)
    return tile, plot


def _boxes(page, editor, instance_id):
    tile, plot = _tile_and_canvas(page, editor, instance_id)
    return tile.bounding_box(), plot.bounding_box()


def _fills(page, editor, instance_id):
    tile, plot = _boxes(page, editor, instance_id)
    return (
        tile["width"] - SLACK < plot["width"] <= tile["width"]
        and tile["height"] - SLACK < plot["height"] <= tile["height"]
    )


def _plots_drawn(scope, count, height):
    plots = scope.locator(".bk-Canvas")
    boxes = [plots.nth(i).bounding_box() for i in range(plots.count())]
    return len(boxes) >= count and all(b and b["height"] >= height for b in boxes)


@pytest.mark.parametrize("editable", [False, True], ids=["view", "edit"])
def test_a_responsive_grid_view_fills_a_new_tile(page, editable):
    editor, (image, mesh, fixed) = _editor(editable, sized=False)
    page.set_viewport_size({"width": 1400, "height": 900})
    serve_component(page, editor)
    # The rasterized mesh draws nothing until rendered, then takes the fill height too.
    wait_until(lambda: _fills(page, editor, image), page, timeout=15000)
    wait_until(lambda: _fills(page, editor, mesh), page, timeout=15000)
    assert _boxes(page, editor, mesh)[1]["height"] > 250
    tile, plot = _boxes(page, editor, fixed)
    # Layout and Split scale the grid to the emulated screen width, so compare unscaled sizes.
    _, canvas = _tile_and_canvas(page, editor, fixed)
    width, height = canvas.evaluate("el => [el.clientWidth, el.clientHeight]")
    assert width == pytest.approx(360, abs=1)
    assert height == pytest.approx(260, abs=1)
    assert plot["height"] <= tile["height"]


def test_a_grid_view_follows_its_tile(page):
    editor, (image, mesh, _) = _editor()
    page.set_viewport_size({"width": 1400, "height": 900})
    serve_component(page, editor)
    wait_until(lambda: _fills(page, editor, image), page, timeout=15000)
    wait_until(lambda: _fills(page, editor, mesh), page, timeout=15000)
    _, before = _boxes(page, editor, image)
    update_tile(editor, image, width=100.0, height=520)
    wait_until(lambda: _fills(page, editor, image), page, timeout=15000)
    _, wider = _boxes(page, editor, image)
    assert wider["width"] > before["width"] * 2
    assert wider["height"] > before["height"] + 100


def test_grid_views_are_drawn_in_the_report(page):
    editor, _ = _editor()
    page.set_viewport_size({"width": 1400, "height": 1200})
    serve_component(page, editor)
    editor.surface = "report"
    report = page.locator(".flowdash-report")
    expect(report).to_be_visible(timeout=15000)
    wait_until(lambda: _plots_drawn(report, 3, 200), page, timeout=15000)


def test_grid_views_are_drawn_in_explore(page):
    editor, _ = _editor()
    page.set_viewport_size({"width": 1400, "height": 1000})
    serve_component(page, editor)
    editor.explore = True
    feed = page.locator(".flowdash-explore")
    expect(feed).to_be_visible(timeout=15000)
    wait_until(lambda: _plots_drawn(feed, 3, 200), page, timeout=15000)
