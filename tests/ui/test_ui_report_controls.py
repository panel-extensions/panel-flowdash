"""UI tests of the row of filters and controls above the Report and the View."""

import itertools

import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import FlowDash, register

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, stable_box

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

FLIGHTS = pd.DataFrame({"origin": ["EWR", "JFK", "LGA"], "distance": [100, 200, 300]})


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class RCFlights(Viewer):
    data = param.DataFrame(default=FLIGHTS)

    def __panel__(self):
        return pn.pane.Str("flights")


@register(
    component=True, page=False, tags=["view"], requires=[{"key": "table", "type": "DataFrame"}]
)
class RCRows(Viewer):
    table = param.DataFrame(default=None, allow_None=True)

    def _text(self, table):
        return f"{0 if table is None else len(table)} rows"

    def __panel__(self):
        return pn.pane.Str(pn.bind(self._text, self.param.table))


DOC = """\
flowdash: 1
title: Airport operations
filters:
- {column: origin, label: Airport, widget: select}
nodes:
  flights: {component: T/Flights, position: [0, 0]}
  rows: {component: T/Rows, position: [400, 0]}
  distance:
    component: Widgets/Slider
    config: {label: Minimum distance (miles), default_start: 0, default_end: 3000}
    position: [0, 300]
  airports:
    component: Widgets/MultiChoice
    config: {label: From airports, default_options: [EWR, JFK, LGA]}
    position: [0, 500]
edges:
- {from: flights.data, to: rows.table}
layout:
  tiles:
  - {node: distance, area: top}
  - {node: airports, area: top}
  - {node: rows}
"""


def _serve(page, width, surface):
    page.set_viewport_size({"width": width, "height": 800})
    editor = FlowDash(
        {"T/Flights": RCFlights, "T/Rows": RCRows}, notifications=False, editable=False
    )
    editor.import_dashboard(DOC)
    serve_component(page, editor)
    expect(page.get_by_text("3 rows").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    editor.surface = surface
    row = page.locator(".fd-report-controls" if surface == "report" else ".fd-controls-bar")
    expect(row.locator(".MuiInputBase-root")).to_have_count(2)
    return row


def _widgets(page, row):
    """Return the boxes of the Airport filter, the slider's track and the From airports select."""
    inputs = row.locator(".MuiInputBase-root")
    airport, airports = (stable_box(inputs.nth(i), page) for i in range(2))
    slider = stable_box(row.locator(".MuiSlider-root"), page)
    return airport, slider, airports


def _bottom(box):
    return box["y"] + box["height"]


def _middle(box):
    return box["y"] + box["height"] / 2


def _overlap(a, b):
    return not (
        a["x"] + a["width"] <= b["x"]
        or b["x"] + b["width"] <= a["x"]
        or a["y"] + a["height"] <= b["y"]
        or b["y"] + b["height"] <= a["y"]
    )


@pytest.mark.parametrize("surface", ["report", "workspace"])
def test_filters_and_controls_share_one_row(page, surface):
    row = _serve(page, 1440, surface)
    airport, slider, airports = _widgets(page, row)

    # The filter, the slider and the select sit side by side, their inputs on one line
    # and the slider's track on its middle, rather than the filter on a row of its own.
    assert abs(_bottom(airport) - _bottom(airports)) <= 1
    assert abs(_middle(slider) - _middle(airport)) <= 3
    assert airport["x"] < slider["x"] < airports["x"]
    assert slider["x"] - (airport["x"] + airport["width"]) >= 16
    assert airports["x"] - (slider["x"] + slider["width"]) >= 16

    if surface == "report":
        hint = stable_box(row.get_by_text("Changing one updates the report"), page)
        assert abs(_middle(hint) - _middle(airport)) <= 3
        assert hint["x"] > airports["x"] + airports["width"]
        controls = stable_box(row, page)
        assert controls["height"] < 120


@pytest.mark.parametrize("width", [800, 700])
def test_the_report_controls_wrap_cleanly(page, width):
    row = _serve(page, width, "report")
    boxes = _widgets(page, row)
    expect(row.get_by_text("Changing one updates the report")).to_be_hidden()

    for a, b in itertools.combinations(boxes, 2):
        assert not _overlap(a, b)
    controls = stable_box(row, page)
    assert all(box["x"] + box["width"] <= controls["x"] + controls["width"] for box in boxes)
    airport, slider, airports = boxes
    assert abs(_middle(slider) - _middle(airport)) <= 3
    if width == 800:
        assert abs(_bottom(airports) - _bottom(airport)) <= 1
    else:
        # The select goes to a line of its own, starting where the first does.
        assert airports["y"] > _bottom(airport)
        assert abs(airports["x"] - airport["x"]) <= 1
    assert page.evaluate("document.documentElement.scrollWidth") <= width
