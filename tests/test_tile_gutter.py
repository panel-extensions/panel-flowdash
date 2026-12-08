"""Unit tests for the tile grid's gutter and the width bounds tiles carry for it."""

import re

import panel as pn

from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.tile import Tile
from panel_flowdash.ui.tile_layout import GRID_GUTTER_CSS, TILE_GUTTER, grid_width_bounds
from panel_flowdash.ui.tokens import SPACE


def _px(rule: str, prop: str) -> int:
    block = re.search("^" + re.escape(rule) + r" \{(.*?)\}", GRID_GUTTER_CSS, re.S | re.M).group(1)
    return int(re.search(prop + r": (-?\d+)px", block).group(1))


def test_the_gutter_is_the_dense_surface_step():
    assert TILE_GUTTER == SPACE[4] == 12


def test_tiles_are_one_gutter_apart_and_from_the_grid_edge():
    # TileGrid puts a 10 px margin around every tile.
    reach = -_px(".muuri-grid-item > div:not(.muuri-handle) > *", "margin")
    between = 2 * 10 - 2 * reach
    edge = _px(".muuri-grid", "border") + 10 - reach
    assert between == edge == TILE_GUTTER


def test_width_bounds_count_the_gutter():
    assert grid_width_bounds({"width": 150, "height": 90}, {"width": 800}) == {
        "min_width": 150 + TILE_GUTTER,
        "max_width": 800 + TILE_GUTTER,
    }


def test_width_bounds_leave_out_what_the_component_does_not_bound():
    assert grid_width_bounds({"height": 90}, None) == {}
    assert grid_width_bounds(None, {"width": 600}) == {"max_width": 600 + TILE_GUTTER}


def test_two_kpis_share_a_phone_row():
    # On a 390 px phone the grid is 342 px wide and TileGrid lays its tiles out
    # inside the grid's transparent border: two KPIs to a row must fit that.
    border = _px(".muuri-grid", "border")
    spec = FlowDash(notifications=False)._component_specs["Widgets/KPI"]
    min_width = grid_width_bounds(spec.min_size, None)["min_width"]
    assert 2 * min_width <= 342 - 2 * border


def test_every_tile_kind_has_the_same_padding():
    titled = Tile(pn.pane.Markdown("chart"), title="Chart", label="Chart")
    titled.set_style(framed=True, titled=True)
    plain = Tile(pn.pane.Markdown("text"), title="Text", label="Text")
    compact = Tile(pn.pane.Markdown("12"), title="KPI", label="KPI", compact=True)
    pad = SPACE[4]
    assert titled.header_margin[:2] == [pad, pad] and titled.header_margin[3] == pad
    assert titled.body_margin == [0, pad, pad, pad]
    assert plain.body_margin == compact.body_margin == [pad] * 4
