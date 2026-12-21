"""Playwright UI tests for built-in views: missing numbers, column labels, filters on aggregated columns."""

from __future__ import annotations

import math
import re

import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.editor import FlowDash
from panel_flowdash.registry import register
from panel_flowdash.views.table import TABLE_ID
from tests._helpers.views import ROWS, Aggregated

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

HOURS = pd.DataFrame({"site": ["A", "B", "C"], "hours": [math.nan, 1234.56, 0.0]})


def _serve(page, frame, spec, **params):
    @register(
        page=False,
        component=True,
        title="Hook Source",
        provides=[{"key": "data", "type": "Queryable"}],
    )
    class HookSource(Viewer):
        @param.output("data", param.Parameter)
        def data_out(self):
            return frame

        def __panel__(self):
            return pn.pane.Str("source")

    editor = FlowDash({"Test/HookSource": HookSource}, notifications=False, **params)
    ops = DashboardOps(editor)
    ops.add_node("Test/HookSource", {}, name="src")
    ops.add_node(TABLE_ID, {"spec": spec}, name="table")
    ops.connect("src.data", "table.data")
    return editor


def _hours_cells(page, formatter):
    editor = _serve(page, HOURS, {"formatters": {"hours": formatter}})
    editor.mode = "dashboard"
    serve_component(page, editor)
    cells = page.locator(".tabulator-cell[tabulator-field='hours']")
    expect(cells).to_have_count(3, timeout=20000)
    return cells


def test_a_number_formatter_leaves_a_missing_cell_empty(page):
    cells = _hours_cells(page, {"type": "number", "decimals": 1})
    expect(cells).to_have_text(["", "1,234.6", "0.0"])


@pytest.mark.parametrize(
    "formatter, drawn", [("progress", "div"), ("star", "svg"), ("traffic", "span")]
)
def test_a_drawing_formatter_leaves_a_missing_cell_empty(page, formatter, drawn):
    cells = _hours_cells(page, formatter)
    expect(cells.nth(1).locator(drawn)).not_to_have_count(0)
    expect(cells.nth(2).locator(drawn)).not_to_have_count(0)
    expect(cells.nth(0).locator(drawn)).to_have_count(0)


def test_a_table_heads_its_columns_by_the_editors_labels(page):
    labels = {"site": "Wind farm", "hours": "Hours run"}
    editor = _serve(page, HOURS, {"titles": {"hours": "Uptime"}}, column_labels=labels.get)
    editor.mode = "dashboard"
    serve_component(page, editor)
    titles = page.locator(".tabulator-col-title")
    expect(titles.filter(has_text="Wind farm")).to_be_visible(timeout=20000)
    expect(titles.filter(has_text="Uptime")).to_be_visible()
    expect(titles.filter(has_text="Hours run")).to_have_count(0)


def test_a_filter_on_a_column_an_aggregate_sums_over_reaches_its_table(page):
    editor = _serve(page, Aggregated(ROWS, by=["state"]), {})
    editor.set_filters([{"column": "year", "label": "Year", "value": [2010, 2015]}])
    editor.mode = "dashboard"
    serve_component(page, editor)
    cells = page.locator(".tabulator-cell[tabulator-field='capacity']")
    expect(cells).to_have_text([re.compile(r"^1(\.0+)?$"), re.compile(r"^4\.50*$")], timeout=20000)
    expect(page.locator(".tabulator-cell[tabulator-field='state']")).to_have_text(["IA", "TX"])
