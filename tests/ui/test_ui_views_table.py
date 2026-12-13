"""Playwright UI tests for built-in Views/Table with typed Tabulator formatters and Queryables."""

from __future__ import annotations

import panel as pn
import param
import polars as pl
import pytest
from panel.viewable import Viewer

from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.editor import FlowDash
from panel_flowdash.registry import register
from panel_flowdash.views.table import TABLE_ID

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_table_view_renders_typed_formatters_titles_and_filters_lazyframe(page):
    lazy_data = pl.DataFrame(
        {
            "state": ["TX", "CA", "NY"],
            "turbines": [1250, 840, 310],
            "capacity": [2500.5, 1680.25, 620.0],
            "internal_id": ["a1", "b2", "c3"],
        }
    ).lazy()

    @register(
        page=False,
        component=True,
        title="Fleet Lazy Source",
        provides=[{"key": "data", "type": "Queryable"}],
    )
    class FleetSource(Viewer):
        @param.output("data", param.Parameter)
        def data_out(self):
            return lazy_data

        def __panel__(self):
            return pn.pane.Str("fleet")

    editor = FlowDash({"Test/Fleet": FleetSource}, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("Test/Fleet", {}, name="src")
    ops.add_node(
        TABLE_ID,
        {
            "spec": {
                "page_size": 10,
                "hidden_columns": ["internal_id"],
                "sorters": [{"field": "turbines", "dir": "asc"}],
                "titles": {"capacity": "Capacity (MW)"},
                "formatters": {
                    "turbines": "number",
                    "capacity": {"type": "money", "symbol": "$", "decimals": 1},
                },
            }
        },
        name="fleet_table",
    )
    ops.connect("src.data", "fleet_table.data")
    editor.set_filters([{"column": "state", "label": "State", "value": ["TX", "CA"]}])
    editor.mode = "dashboard"
    serve_component(page, editor)

    # Tabulator renders with custom title and formatted cells, excluding hidden column and NY row
    expect(page.locator(".tabulator")).to_be_visible(timeout=20000)
    expect(page.get_by_text("Capacity (MW)")).to_be_visible(timeout=20000)
    expect(page.get_by_text("1,250")).to_be_visible(timeout=20000)
    expect(page.get_by_text("$2,500.5")).to_be_visible(timeout=20000)
    assert page.get_by_text("internal_id").count() == 0
    assert page.locator(".tabulator-cell", has_text="NY").count() == 0
    assert page.locator(".tabulator-row").first.inner_text().startswith("CA")
