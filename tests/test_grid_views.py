"""A gridded HoloViews view, an image or a rasterized mesh, in tiles, previews, the inspector, the report and exports."""

import sys

import numpy as np
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import FlowDash, register
from panel_flowdash.editor import _fills_tile
from panel_flowdash.export import Chart, Placeholder, Table, build_document, write
from panel_flowdash.export.build import (
    NO_MATPLOTLIB_TEXT,
    REMOTE_DATA_TEXT,
    UNDRAWN_TEXT,
    _ViewReader,
)
from panel_flowdash.ui.inspector import value_preview
from panel_flowdash.ui.node_preview import (
    build_preview,
    describe_object,
    holoviews_pane,
    summarize_value,
)
from panel_flowdash.ui.report_view import ReportView

hv = pytest.importorskip("holoviews")
# Drawn with Bokeh, as with hvPlot, without hv.extension's notebook setup.
import holoviews.plotting.bokeh  # noqa: F401

XS, YS = np.linspace(-180, 180, 24), np.linspace(-90, 90, 12)
GRID = np.sin(XS[None, :] / 40) * np.cos(YS[:, None] / 30)


def _image():
    return hv.Image((XS, YS, GRID), ["lon", "lat"], "temp")


def _rasterized_mesh():
    # What rasterize(QuadMesh) returns: a DynamicMap drawing an Image of the mesh at the plot's ranges.
    mesh = hv.QuadMesh((XS, YS, GRID), ["lon", "lat"], "temp")
    return hv.DynamicMap(
        lambda x_range, y_range: hv.Image(mesh.data, ["lon", "lat"], "temp"),
        streams=[hv.streams.RangeXY()],
    )


@register(page=False, component=True, title="Grid image")
class GridImage(Viewer):
    def __panel__(self):
        return pn.pane.HoloViews(_image().opts(responsive=True))


@register(page=False, component=True, title="Grid mesh")
class GridMesh(Viewer):
    def __panel__(self):
        return pn.pane.HoloViews(_rasterized_mesh().opts(responsive=True))


@register(page=False, component=True, title="Grid plot")
class GridPlot(Viewer):
    """Publishes its chart on an untyped output, as well as showing it."""

    @param.output(param.Parameter)
    def plot(self):
        return _image()

    def __panel__(self):
        return pn.pane.HoloViews(_image())


COMPONENTS = {"T/image": GridImage, "T/mesh": GridMesh, "T/plot": GridPlot}


@pytest.fixture
def editor():
    editor = FlowDash(COMPONENTS, include_builtin_components=False, notifications=False)
    editor.new_dashboard("Grids")
    for name in ("image", "mesh", "plot"):
        editor.add_component(f"T/{name}", instance_id=name)
    yield editor
    editor.dispose()


def _all_blocks(blocks):
    for block in blocks:
        yield block
        if hasattr(block, "blocks"):
            yield from _all_blocks(block.blocks)


class TestDescribe:
    def test_an_image_is_named_by_its_value_and_axes(self):
        assert describe_object(_image()) == "HoloViews Image of temp over lon, lat"

    def test_a_rasterized_mesh_is_named_after_what_it_drew(self):
        mesh = _rasterized_mesh()
        assert describe_object(mesh) == "HoloViews DynamicMap"
        mesh[()]
        assert describe_object(mesh) == "HoloViews Image of temp over lon, lat"

    def test_a_container_counts_its_items(self):
        overlay = _image() * hv.Points([(0, 0)])
        assert describe_object(overlay) == "HoloViews Overlay of 2 items"
        assert describe_object(hv.Layout([_image()])) == "HoloViews Layout of 1 item"

    def test_a_node_card_names_a_chart_rather_than_tabulating_it(self):
        preview = build_preview(_image(), "plot")
        assert preview.kind == "value"
        assert "HoloViews Image of temp over lon, lat" in preview.html
        assert "<table" not in preview.html
        assert summarize_value(_image()) == "HoloViews Image of temp over lon, lat"


class TestLiveViews:
    def test_a_responsive_grid_view_fills_its_tile(self):
        assert _fills_tile(GridImage().__panel__())
        assert not _fills_tile(pn.pane.HoloViews(_image()))
        assert not _fills_tile(pn.pane.HoloViews(_image().opts(responsive=True, height=300)))

    def test_a_mesh_that_has_drawn_nothing_is_sized_again_once_drawn(self):
        lazy = []
        assert not _fills_tile(GridMesh().__panel__(), lazy)
        assert len(lazy) == 1
        lazy[0].get_root()
        assert _fills_tile(lazy[0])

    def test_the_inspector_draws_a_chart_output(self, editor):
        objects = value_preview(editor, _image())
        assert isinstance(objects[-1], pn.pane.HoloViews)
        assert objects[-1].height and objects[-1].sizing_mode == "stretch_width"
        assert "HoloViews Image of temp over lon, lat" in objects[0].object

    def test_a_rasterized_mesh_is_drawn_again_as_a_static_frame(self, editor):
        mesh = _rasterized_mesh()
        (stream,) = mesh.streams
        for pane in (editor._value_preview(mesh), value_preview(editor, mesh)[-1]):
            assert isinstance(pane.object, hv.Image) and pane.object is mesh.last
            pane.get_root()
        # The copies share no streams with the tile's plot, so zooming one leaves the tile alone.
        assert not stream.subscribers

    def test_an_embedders_repr_comes_before_the_chart(self, editor):
        editor.value_repr = lambda value: "custom"
        objects = value_preview(editor, _image())
        assert not any(isinstance(o, pn.pane.HoloViews) for o in objects)

    def test_a_popped_out_chart_value_is_drawn_again(self, editor):
        chart = _image()
        pane = editor._value_preview(chart)
        assert isinstance(pane, pn.pane.HoloViews) and pane.object is chart
        assert holoviews_pane(np.zeros((2, 2))) is None

    def test_the_report_shows_a_chart_output_as_its_view(self, editor):
        view = ReportView(editor=editor)
        item = next(i for i in editor._tile_items if i["instance_id"] == "plot")
        assert not view._shows_table(item, {})
        assert view._shows_table(item, {"show": "table"})


class TestExport:
    def test_grid_views_are_drawn_as_images(self, editor):
        pytest.importorskip("matplotlib")
        document = build_document(editor, "html")
        charts = [b for b in _all_blocks(document.blocks) if isinstance(b, Chart)]
        assert len(charts) == 3
        assert all(c.png.startswith(b"\x89PNG") for c in charts)
        assert not any(isinstance(b, (Table, Placeholder)) for b in _all_blocks(document.blocks))
        assert write(document, "html").decode().count("data:image/png;base64,") == 3

    def test_markdown_embeds_the_images(self, editor):
        pytest.importorskip("matplotlib")
        markdown = write(build_document(editor, "md"), "md").decode()
        assert markdown.count("](data:image/png;base64,") == 3

    def test_without_matplotlib_a_named_placeholder_stands_in(self, editor, monkeypatch):
        monkeypatch.setitem(sys.modules, "holoviews.plotting.mpl", None)
        document = build_document(editor, "markdown")
        placeholders = [b for b in _all_blocks(document.blocks) if isinstance(b, Placeholder)]
        assert [p.reason for p in placeholders] == [NO_MATPLOTLIB_TEXT] * 3
        # The mesh, never drawn, has no frame to be named after.
        assert [p.title for p in placeholders] == [
            "HoloViews Image of temp over lon, lat",
            "HoloViews DynamicMap",
            "HoloViews Image of temp over lon, lat",
        ]

    def test_a_chart_that_fails_to_draw_is_named(self, editor, monkeypatch):
        pytest.importorskip("matplotlib")

        def fail(*args, **kwargs):
            raise RuntimeError("no datashader")

        monkeypatch.setattr(hv, "render", fail)
        document = build_document(editor, "html")
        placeholders = [b for b in _all_blocks(document.blocks) if isinstance(b, Placeholder)]
        assert [p.reason for p in placeholders] == [UNDRAWN_TEXT] * 3
        assert placeholders[0].title == "HoloViews Image of temp over lon, lat"

    def test_a_chart_output_asked_for_as_a_table_is_left_out_as_not_a_table(self, editor):
        editor.set_report({"title": "Grids", "blocks": [{"node": "plot", "show": "table"}]})
        document = build_document(editor, "markdown")
        blocks = list(_all_blocks(document.blocks))
        assert not any(isinstance(b, Chart) for b in blocks)
        reasons = [b.reason for b in blocks if isinstance(b, Placeholder)]
        assert reasons == ["An Image is not a table, so it is not included."]

    @pytest.mark.parametrize("dynamic", [False, True], ids=["overlay", "dynamic"])
    def test_a_chart_over_map_tiles_is_left_out(self, dynamic):
        pytest.importorskip("matplotlib")
        tiles = hv.Tiles("https://tiles.example/{Z}/{X}/{Y}.png")
        plot = tiles * _image()
        if dynamic:
            plot = hv.DynamicMap(lambda x_range: tiles * _image(), streams=[hv.streams.RangeX()])
        block = _ViewReader._holoviews(plot)
        assert isinstance(block, Placeholder) and block.reason == REMOTE_DATA_TEXT
