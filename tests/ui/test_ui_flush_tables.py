"""UI tests of tables drawn flush in their tile, its expanded view and a report block."""

import pandas as pd
import panel as pn
import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import FlowDash, register

from .util import DASHBOARD_LOAD_TIMEOUT, in_session, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(component=True, page=False, title="Rows", tags=["view", "table"], config=["count"])
class FTRows(Viewer):
    count = param.Integer(default=2)

    @param.depends("count")
    def _table(self):
        # A new table on every change, nested in a layout, as Lumen's table node draws it.
        rows = pd.DataFrame(
            {"region": [f"R{i}" for i in range(self.count)], "mw": range(self.count)}
        )
        return pn.widgets.Tabulator(rows, show_index=False, sizing_mode="stretch_both")

    def __panel__(self):
        return pn.Column(self._table, sizing_mode="stretch_both")


DOC = """\
flowdash: 1
title: Fleet
settings: {tile_titles: true}
nodes:
  rows: {component: T/Rows, position: [0, 0]}
layout:
  tiles:
  - {node: rows, width: 50, height: 300}
"""

# The table's outline, its host's margin and its header divider, as drawn.
_FRAME = """
table => {
  const host = table.getRootNode().host;
  const style = getComputedStyle(table);
  const header = getComputedStyle(table.querySelector('.tabulator-header'));
  return {
    margin: getComputedStyle(host).margin,
    border: style.borderTopWidth + ' ' + style.borderLeftWidth,
    radius: style.borderTopLeftRadius,
    background: style.backgroundColor,
    header: header.borderBottomWidth,
  };
}
"""

FLUSH = {
    "margin": "0px",
    "border": "0px 0px",
    "radius": "0px",
    "background": "rgba(0, 0, 0, 0)",
    "header": "1px",
}


def _serve(page):
    editor = FlowDash({"T/Rows": FTRows}, notifications=False, editable=False)
    editor.import_dashboard(DOC)
    serve_component(page, editor)
    return editor


def _expect_flush(table):
    expect(table).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    wait_until(lambda: table.evaluate(_FRAME) == FLUSH, page=table.page)


def test_a_table_in_a_tile_is_flush_and_stays_flush_when_drawn_anew(page):
    editor = _serve(page)
    tile = page.locator(".flowdash-tile").filter(has=page.locator(".tabulator"))
    _expect_flush(tile.locator(".tabulator"))

    in_session(page, editor, lambda: setattr(editor._component_instances["rows"], "count", 4))

    expect(tile.locator(".tabulator-row")).to_have_count(4)
    _expect_flush(tile.locator(".tabulator"))


def test_an_expanded_tile_keeps_its_table_flush(page):
    _serve(page)
    tile = page.locator(".flowdash-tile").filter(has=page.locator(".tabulator"))
    expect(tile).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    tile.hover()
    page.get_by_role("button", name="Expand Rows").click()

    dialog = page.get_by_role("dialog")
    _expect_flush(dialog.locator(".tabulator"))


def test_a_table_in_a_report_block_is_flush(page):
    _serve(page)
    expect(page.locator(".tabulator")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    page.get_by_role("button", name="Report", exact=True).click()

    _expect_flush(page.locator(".flowdash-report .fd-report-node .tabulator"))


@register(component=True, page=False, title="Frozen", tags=["view", "table"])
class FTFrozen(Viewer):
    def __panel__(self):
        rows = pd.DataFrame({"region": [f"R{i}" for i in range(3)], "mw": range(3)})
        return pn.widgets.Tabulator(rows, show_index=False, frozen_columns=["region"])


FROZEN_DOC = """\
flowdash: 1
title: Fleet
nodes:
  rows: {component: T/Frozen, position: [0, 0]}
layout:
  tiles:
  - {node: rows, width: 50, height: 300, framed: true}
"""


def test_frozen_columns_in_a_framed_tile_take_the_tiles_surface_in_dark_mode(page):
    import panel_material_ui as pmui

    from panel_flowdash.ui.tokens import TOKEN_CSS

    editor = FlowDash({"T/Frozen": FTFrozen}, notifications=False, editable=False)
    editor.import_dashboard(FROZEN_DOC)
    serve_component(page, pmui.Page(main=[editor], dark_theme=True, raw_css=[TOKEN_CSS]))

    tile = page.locator(".flowdash-tile-framed")
    cell = tile.locator('.tabulator-row .tabulator-frozen[tabulator-field="region"]').first
    expect(cell).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    tile_bg = tile.evaluate("el => getComputedStyle(el).backgroundColor")
    page_bg = page.evaluate("() => getComputedStyle(document.body).backgroundColor")
    assert tile_bg != page_bg
    # Not a darker strip of MUI's paper down the card.
    wait_until(
        lambda: cell.evaluate("el => getComputedStyle(el).backgroundColor") == tile_bg, page=page
    )
