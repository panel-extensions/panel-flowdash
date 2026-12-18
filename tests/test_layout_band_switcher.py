"""Tests for the "Arrange for" band switcher of the Layout tab."""

import pytest
from panel_tiles import TileGrid

from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.layout_panel import BAND_EDGES_MARKER, band_edges_css
from panel_flowdash.ui.tile_bands import (
    AUTOMATIC,
    BASE,
    CUSTOM,
    band_for_width,
    band_labels,
    band_max_width,
    band_names,
    band_sources,
    band_summary,
    base_band,
)
from tests.test_ui_layout_tab import CHART, MAP, ChartView, MapView


@pytest.fixture
def editor():
    return FlowDash({MAP: MapView, CHART: ChartView}, notifications=False)


def _layout_tab(editor):
    editor.mode = "wiring"
    ids = [editor.add_component(MAP), editor.add_component(CHART)]
    editor.mode = "dashboard"
    editor.dirty = False
    return ids


def _custom_layout(n):
    return [{"index": i, "width": 100, "height": 200, "visible": True} for i in range(n)]


class TestBandMapping:
    def test_band_max_width(self):
        assert band_max_width([1200, 768], "xs") == 768
        assert band_max_width([1200, 768], "sm") == 1200
        assert band_max_width([1200, 768], "md") is None
        assert band_max_width([1200, 768], None) is None
        assert band_max_width([], "xs") is None

    @pytest.mark.parametrize(
        "breakpoints", [[], [768], [768, 1200], [600, 900, 1400], [1, 2, 3, 4, 5, 6]]
    )
    def test_labels_match_tile_grid(self, breakpoints):
        grid = TileGrid(breakpoints=breakpoints)
        assert band_labels(breakpoints) == grid.param.preview_band.objects[1:]

    @pytest.mark.parametrize(
        ("width", "band"),
        [(0, "xs"), (767, "xs"), (768, "sm"), (1199, "sm"), (1200, "md"), (3000, "md")],
    )
    def test_band_for_width(self, width, band):
        assert band_for_width([1200, 768], width) == band

    def test_no_breakpoints_have_no_bands(self):
        assert band_for_width([], 1000) is None
        assert band_names([]) == {}

    def test_base_band_holds_the_reference_width(self):
        assert base_band([768, 1200], None) == "md"
        assert base_band([768, 1200], 1000) == "sm"
        assert base_band([600, 900], None) == "md"

    @pytest.mark.parametrize(
        ("breakpoints", "names"),
        [
            ([768], ["Desktop", "Phone"]),
            ([768, 1200], ["Desktop", "Tablet", "Phone"]),
            ([600, 900, 1400], ["Desktop", "Laptop", "Tablet", "Phone"]),
            (
                [400, 600, 900, 1400],
                ["Desktop", "900-1399 px", "600-899 px", "400-599 px", "Phone"],
            ),
        ],
    )
    def test_names_widest_first(self, breakpoints, names):
        assert list(band_names(breakpoints).values()) == names
        assert list(band_names(breakpoints)) == band_labels(breakpoints)[::-1]

    def test_sources(self):
        sources = band_sources([768, 1200], None, {"sm": [{"x": 0}], "xs": []})
        assert sources == {"xs": AUTOMATIC, "sm": CUSTOM, "md": BASE}
        # A custom layout for the base band is ignored, as TileGrid does.
        assert band_sources([768, 1200], 1000, {"sm": [{"x": 0}]})["sm"] == BASE

    def test_summary(self):
        names = band_names([768, 1200])
        assert band_summary(names, {"md": BASE, "sm": AUTOMATIC, "xs": AUTOMATIC}) == (
            "Tablet and Phone follow the Desktop layout automatically."
        )
        assert band_summary(names, {"md": BASE, "sm": CUSTOM, "xs": AUTOMATIC}) == (
            "Tablet is arranged separately. Phone follows the Desktop layout automatically."
        )


class TestSwitcher:
    async def test_offers_the_bands_and_defaults_to_the_base_band(self, editor):
        _layout_tab(editor)
        panel = editor._layout_panel
        assert panel.band_select.options == {"Desktop": "md", "Tablet": "sm", "Phone": "xs"}
        assert panel.band_select.value == "md"
        assert editor._tile_grid.preview_band == "md"
        assert not editor._tile_grid.show_breakpoint_toolbar

    async def test_picking_a_band_previews_it(self, editor):
        _layout_tab(editor)
        panel = editor._layout_panel
        panel.band_select.value = "xs"
        assert panel.band == "xs"
        assert editor._tile_grid.preview_band == "xs"
        assert not editor.dirty

    async def test_split_follows_the_width_and_layout_tab_keeps_its_band(self, editor):
        _layout_tab(editor)
        editor._layout_panel.band_select.value = "sm"
        editor.param.update(mode="dashboard", split=True)
        assert editor._tile_grid.preview_band is None
        assert "fd-split-preview" in editor._tile_grid.css_classes
        editor.split = False
        assert editor._tile_grid.preview_band == "sm"
        assert "fd-split-preview" not in editor._tile_grid.css_classes
        assert editor._layout_panel.band_select.value == "sm"

    async def test_base_band_follows_the_reference_width(self, editor):
        _layout_tab(editor)
        editor._tile_grid.reference_width = 1000
        assert editor._tile_grid.preview_band == "sm"
        assert editor._layout_panel.band_select.value == "sm"

    async def test_changed_breakpoints_fall_back_to_the_base_band(self, editor):
        _layout_tab(editor)
        editor._layout_panel.band_select.value = "sm"
        editor._tile_grid.breakpoints = [900]
        assert editor._tile_grid.preview_band == "sm"
        assert editor._layout_panel.band_select.options == {"Desktop": "sm", "Phone": "xs"}
        editor._tile_grid.breakpoints = [768, 1200]
        assert editor._tile_grid.preview_band == "sm"

    async def test_hidden_without_breakpoints(self):
        editor = FlowDash({MAP: MapView}, notifications=False, breakpoints=[])
        editor.add_component(MAP)
        editor.mode = "dashboard"
        assert editor._layout_panel.arrange_section not in editor._view_controls.__panel__()
        assert editor._tile_grid.preview_band is None

    async def test_loading_a_dashboard_returns_to_the_base_band(self, editor):
        _layout_tab(editor)
        editor._layout_panel.band_select.value = "xs"
        editor.load_model(editor.to_model())
        assert editor._tile_grid.preview_band == "md"
        assert editor._layout_panel.band_select.value == "md"

    async def test_view_mode_follows_the_width(self, editor):
        _layout_tab(editor)
        editor._layout_panel.band_select.value = "xs"
        editor.editable = False
        assert editor._tile_grid.preview_band is None
        editor.editable = True
        assert editor._tile_grid.preview_band == "xs"

    async def test_only_narrower_bands_mark_their_edges(self, editor):
        def edges():
            return [
                s
                for s in editor._tile_grid.stylesheets
                if isinstance(s, str) and s.startswith(BAND_EDGES_MARKER)
            ]

        _layout_tab(editor)
        assert edges() == []
        editor._layout_panel.band_select.value = "sm"
        assert len(edges()) == 1
        assert "(width > 1200px)" in edges()[0]
        editor._layout_panel.band_select.value = "xs"
        assert len(edges()) == 1
        assert "(width > 768px)" in edges()[0]
        # The Split tab previews no band, so it has no edges to mark.
        editor.param.update(mode="dashboard", split=True)
        assert editor._tile_grid.preview_band is None
        assert edges() == []

    def test_band_edges_take_only_a_positive_number(self):
        assert "(width > 768px)" in band_edges_css(768)
        assert "(width > 767.5px)" in band_edges_css(767.5)
        for width in (
            None,
            "768px) {} :host { background: red; } @container (width > 1",
            "768",
            True,
            0,
            -10,
            float("nan"),
            float("inf"),
        ):
            assert band_edges_css(width) == ""


class TestCustomArrangements:
    async def test_status_and_reset(self, editor):
        _layout_tab(editor)
        panel = editor._layout_panel
        panel.band_select.value = "sm"
        assert not panel.reset_band_button.visible
        assert "Tablet and Phone follow the Desktop layout" in panel.band_summary.title
        assert panel.band_hint() == "Width and height set here apply to the Desktop layout."

        editor._tile_grid.responsive_layouts = {"sm": _custom_layout(2)}
        assert panel.reset_band_button.visible
        assert panel.band_summary.title.startswith("Tablet is arranged separately.")

        editor.dirty = False
        panel._on_reset_band(None)
        assert editor._tile_grid.responsive_layouts == {}
        assert not panel.reset_band_button.visible
        assert editor.dirty

    async def test_base_band_has_no_reset_or_hint(self, editor):
        _layout_tab(editor)
        panel = editor._layout_panel
        assert not panel.reset_band_button.visible
        assert panel.band_hint() == ""

    async def test_custom_arrangement_is_saved(self, editor):
        map_id, _chart_id = _layout_tab(editor)
        editor._tile_grid.responsive_layouts = {"xs": _custom_layout(2)}
        model = editor.to_model()
        assert set(model.responsive_layouts) == {"xs"}
        assert map_id in {entry.get("instance_id") for entry in model.responsive_layouts["xs"]}
