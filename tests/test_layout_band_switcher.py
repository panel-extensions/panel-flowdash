"""Tests for the "Arrange for" band switcher of the Layout tab."""

import pytest
from panel_tiles import TileGrid

from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.tile_bands import (
    AUTOMATIC,
    BASE,
    CUSTOM,
    band_for_width,
    band_labels,
    band_names,
    band_sources,
    band_summary,
    base_band,
)
from tests._helpers.layout import CHART, MAP, MapView


def _layout_tab(editor):
    editor.mode = "wiring"
    ids = [editor.add_component(MAP), editor.add_component(CHART)]
    editor.mode = "dashboard"
    editor.dirty = False
    return ids


def _custom_layout(n):
    return [{"index": i, "width": 100, "height": 200, "visible": True} for i in range(n)]


class TestBandMapping:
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
    async def test_offers_the_bands_and_defaults_to_the_base_band(self, layout_editor):
        _layout_tab(layout_editor)
        panel = layout_editor._layout_panel
        assert panel.band_select.options == {"Desktop": "md", "Tablet": "sm", "Phone": "xs"}
        assert panel.band_select.value == "md"
        assert layout_editor._tile_grid.preview_band == "md"
        assert not layout_editor._tile_grid.show_breakpoint_toolbar

    async def test_picking_a_band_previews_it(self, layout_editor):
        _layout_tab(layout_editor)
        panel = layout_editor._layout_panel
        panel.band_select.value = "xs"
        assert panel.band == "xs"
        assert layout_editor._tile_grid.preview_band == "xs"
        assert not layout_editor.dirty

    async def test_layout_and_split_share_the_band_but_preview_follows_the_width(
        self, layout_editor
    ):
        _layout_tab(layout_editor)
        layout_editor._layout_panel.band_select.value = "sm"
        layout_editor.param.update(mode="dashboard", split=True)
        assert layout_editor._tile_grid.preview_band == "sm"
        layout_editor._layout_panel.split_preview.value = True
        assert layout_editor._tile_grid.preview_band is None
        layout_editor.split = False
        assert layout_editor._tile_grid.preview_band == "sm"
        assert layout_editor._layout_panel.band_select.value == "sm"

    async def test_base_band_follows_the_reference_width(self, layout_editor):
        _layout_tab(layout_editor)
        layout_editor._tile_grid.reference_width = 1000
        assert layout_editor._tile_grid.preview_band == "sm"
        assert layout_editor._layout_panel.band_select.value == "sm"

    async def test_changed_breakpoints_fall_back_to_the_base_band(self, layout_editor):
        _layout_tab(layout_editor)
        layout_editor._layout_panel.band_select.value = "sm"
        layout_editor._tile_grid.breakpoints = [900]
        assert layout_editor._tile_grid.preview_band == "sm"
        assert layout_editor._layout_panel.band_select.options == {"Desktop": "sm", "Phone": "xs"}
        layout_editor._tile_grid.breakpoints = [768, 1200]
        assert layout_editor._tile_grid.preview_band == "sm"

    async def test_hidden_without_breakpoints(self):
        editor = FlowDash({MAP: MapView}, notifications=False, breakpoints=[])
        editor.add_component(MAP)
        editor.mode = "dashboard"
        assert editor._layout_panel.arrange_section not in editor._view_controls.__panel__()
        assert editor._tile_grid.preview_band is None

    async def test_loading_a_dashboard_returns_to_the_base_band(self, layout_editor):
        _layout_tab(layout_editor)
        layout_editor._layout_panel.band_select.value = "xs"
        layout_editor.load_model(layout_editor.to_model())
        assert layout_editor._tile_grid.preview_band == "md"
        assert layout_editor._layout_panel.band_select.value == "md"

    async def test_view_mode_follows_the_width(self, layout_editor):
        _layout_tab(layout_editor)
        layout_editor._layout_panel.band_select.value = "xs"
        layout_editor.editable = False
        assert layout_editor._tile_grid.preview_band is None
        layout_editor.editable = True
        assert layout_editor._tile_grid.preview_band == "xs"

    async def test_screen_width_follows_the_selected_band_and_dashboard(self, layout_editor):
        _layout_tab(layout_editor)
        panel = layout_editor._layout_panel
        assert panel.scale.screen_width == 1200
        layout_editor._tile_grid.breakpoints = [1360, 820]
        assert panel.scale.screen_width == 1360
        panel.band_select.value = "sm"
        assert panel.scale.screen_width == 820
        layout_editor.split = True
        assert panel.scale.screen_width == 820
        panel.band_select.value = "xs"
        assert panel.scale.screen_width == 360
        layout_editor.preview = True
        assert panel.scale.screen_width is None


class TestCustomArrangements:
    async def test_status_and_reset(self, layout_editor):
        _layout_tab(layout_editor)
        panel = layout_editor._layout_panel
        panel.band_select.value = "sm"
        assert not panel.reset_band_button.visible
        assert "Tablet and Phone follow the Desktop layout" in panel.band_summary.title
        assert panel.band_hint() == "Width and height set here apply to the Desktop layout."

        layout_editor._tile_grid.responsive_layouts = {"sm": _custom_layout(2)}
        assert panel.reset_band_button.visible
        assert panel.band_summary.title.startswith("Tablet is arranged separately.")

        layout_editor.dirty = False
        panel._on_reset_band(None)
        assert layout_editor._tile_grid.responsive_layouts == {}
        assert not panel.reset_band_button.visible
        assert layout_editor.dirty

    async def test_base_band_has_no_reset_or_hint(self, layout_editor):
        _layout_tab(layout_editor)
        panel = layout_editor._layout_panel
        assert not panel.reset_band_button.visible
        assert panel.band_hint() == ""

    async def test_custom_arrangement_is_saved(self, layout_editor):
        map_id, _chart_id = _layout_tab(layout_editor)
        layout_editor._tile_grid.responsive_layouts = {"xs": _custom_layout(2)}
        model = layout_editor.to_model()
        assert set(model.responsive_layouts) == {"xs"}
        assert map_id in {entry.get("instance_id") for entry in model.responsive_layouts["xs"]}
