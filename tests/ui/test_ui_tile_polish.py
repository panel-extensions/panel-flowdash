"""UI tests of tile polish: titles, notes kept clear of the view, and notes beside the grid."""

import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import FlowDash, register

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

FLEET = pd.DataFrame({"state": ["TX", "OK", "TX"], "mw": [1.0, 2, 3]})
REGIONS = pd.DataFrame({"region": ["South", "West"], "mw": [6.0, 4.0]})


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class TPFleet(Viewer):
    data = param.DataFrame(default=FLEET)

    def __panel__(self):
        return pn.pane.Str("fleet")


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class TPRegions(Viewer):
    data = param.DataFrame(default=REGIONS)

    def __panel__(self):
        return pn.pane.Str("regions")


@register(
    component=True,
    page=False,
    tags=["view", "table"],
    requires=[{"key": "table", "type": "DataFrame"}],
)
class TPTable(Viewer):
    table = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return pn.widgets.Tabulator(self.param.table, sizing_mode="stretch_both")


@register(component=True, page=False, provides=[{"key": "total", "type": "Number"}])
class TPTotal(Viewer):
    total = param.Number(default=15.0, allow_None=True)

    def __panel__(self):
        return pn.pane.Str("total")


@register(component=True, page=False, title="Generic chart", config=["spec"], tags=["view"])
class TPChart(Viewer):
    spec = param.Dict(default={})

    def __panel__(self):
        return pn.pane.Str("chart")


COMPONENTS = {
    "T/Fleet": TPFleet,
    "T/Regions": TPRegions,
    "T/Table": TPTable,
    "T/Total": TPTotal,
    "T/Chart": TPChart,
}

DOC = """\
flowdash: 1
title: Fleet
settings: {{tile_titles: {titles}}}
filters:
- {{column: state, label: State, value: [TX]}}
nodes:
  fleet: {{component: T/Fleet, position: [0, 0]}}
  regions: {{component: T/Regions, position: [0, 300]}}
  regional: {{component: T/Table, position: [400, 300]}}
  total: {{component: T/Total, position: [0, 600]}}
  capacity: {{component: Widgets/KPI, config: {{label: Capacity}}, position: [400, 600]}}
  delays: {{component: T/Chart, config: {{spec: {{title: Delays by month}}}}, position: [400, 0]}}
edges:
- {{from: regions.data, to: regional.table}}
- {{from: total.total, to: capacity.value}}
layout:
  tiles:
  - {{node: capacity, {capacity}}}
  - {{node: regional, width: 25, height: 300}}
  - {{node: delays, width: 50, height: 300}}
  - {{node: fleet, visible: false}}
  - {{node: regions, visible: false}}
  - {{node: total, visible: false}}
"""


def _serve(page, titles=False, capacity="area: top"):
    editor = FlowDash(COMPONENTS, notifications=False, editable=False)
    editor.import_dashboard(DOC.format(titles=str(titles).lower(), capacity=capacity))
    serve_component(page, editor)
    return editor


def _tile(page, text):
    return page.locator(".flowdash-tile").filter(has_text=text).last


def test_a_narrow_tables_note_sits_above_its_header(page):
    _serve(page)
    tile = page.locator(".flowdash-tile").filter(has=page.locator(".tabulator")).last
    hint = tile.locator(".flowdash-tile-filter-hint")
    expect(hint).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    header = tile.locator(".tabulator-header")
    expect(header).to_be_visible()
    assert hint.bounding_box()["y"] + hint.bounding_box()["height"] <= header.bounding_box()["y"]


def test_a_kpi_in_the_top_bar_says_the_filter_does_not_reach_it(page):
    _serve(page)
    bar = page.locator(".fd-controls-bar")
    expect(bar.get_by_text("Capacity")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    hint = bar.locator(".flowdash-tile-filter-hint")
    expect(hint).to_be_visible()
    expect(hint).to_contain_text("Not filtered by State")


def test_titled_tiles_read_the_charts_title_and_kpis_stay_unclipped(page):
    _serve(page, titles=True, capacity="width: 25, height: 130")
    chart = _tile(page, "Delays by month")
    expect(chart.get_by_text("Delays by month")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(chart.locator(".flowdash-tile-header").get_by_text("Generic chart")).to_have_count(0)

    kpi = _tile(page, "Capacity")
    value = kpi.locator(".fd-kpi-value")
    expect(value).to_have_text("15")
    box, inner = kpi.bounding_box(), value.bounding_box()
    assert inner["y"] + inner["height"] <= box["y"] + box["height"]
