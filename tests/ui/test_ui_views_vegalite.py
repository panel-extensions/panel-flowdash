"""Playwright UI tests for built-in Views/VegaLite, KPI, and Markdown over a shared Queryable."""

from __future__ import annotations

import panel as pn
import polars as pl
import pytest

from panel_flowdash import VegaLite
from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.editor import FlowDash
from panel_flowdash.views.vegalite import VEGALITE_ID
from tests._helpers.view_sources import source_of

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_vegalite_receives_compact_integer_columns(page):
    view = VegaLite(
        data=pl.DataFrame({"year": [2020, 2021], "count": [0, 255]}),
        spec={
            "mark": "bar",
            "encoding": {
                "x": {"field": "year", "type": "ordinal"},
                "y": {"field": "count", "type": "quantitative"},
            },
        },
    )
    serve_component(page, pn.ui.Column(view, height=400, width=600))
    expect(page.locator(".vega-embed svg.marks")).to_be_visible(timeout=20000)
    model, _ = next(iter(view._pane._models.values()))
    columns = page.evaluate(
        """id => {
            const source = Bokeh.documents[0].get_model_by_id(id)
            return ["year", "count"].map(name => {
                const values = source.get_column(name)
                return [values.BYTES_PER_ELEMENT, ...values]
            })
        }""",
        model.data_sources["data"].id,
    )
    assert columns == [[2, 2020, 2021], [1, 0, 255]]


def test_vegalite_kpi_markdown_shared_lazyframe_and_global_filter_opt_out(page):
    lazy_data = pl.DataFrame(
        {
            "state": ["TX", "TX", "CA", "CA", "NY"],
            "capacity": [100.0, 150.0, 80.0, 120.0, 50.0],
        }
    ).lazy()

    FleetSource = source_of(lazy_data, "Fleet Lazy Source", label="fleet")

    editor = FlowDash({"Test/Fleet": FleetSource}, notifications=False)
    ops = DashboardOps(editor)
    spec = {
        "mark": "bar",
        "title": "Capacity by State",
        "encoding": {
            "x": {"field": "state", "type": "nominal"},
            "y": {"field": "capacity", "aggregate": "sum", "type": "quantitative"},
        },
    }
    ops.add_node("Test/Fleet", {}, name="src")
    ops.add_node(VEGALITE_ID, {"spec": spec}, name="filtered_chart")
    ops.add_node(VEGALITE_ID, {"spec": spec}, name="all_states_chart")
    ops.add_node(
        "Widgets/KPI",
        {"label": "Total Capacity", "column": "capacity", "aggregation": "sum", "suffix": " MW"},
        name="total_kpi",
    )
    ops.add_node(
        "Text/Markdown",
        {"text": "Top state: **{{ table.state }}**"},
        name="summary_md",
    )
    ops.connect("src.data", "filtered_chart.data")
    ops.connect("src.data", "all_states_chart.data")
    ops.connect("src.data", "total_kpi.data")
    ops.connect("src.data", "summary_md.table")

    editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
    editor.exclude_from_filter("state", ops._instance("all_states_chart"))
    editor.mode = "dashboard"
    serve_component(page, editor)

    # Filtered KPI sums only TX rows (100 + 150 = 250 MW)
    expect(page.get_by_text("250 MW")).to_be_visible(timeout=20000)
    # Markdown renders placeholder from lazy Queryable
    expect(page.get_by_text("Top state:")).to_be_visible(timeout=20000)
    expect(page.get_by_text("TX", exact=True).first).to_be_visible(timeout=20000)
    # Vega-Lite charts render inside their tiles
    expect(page.locator(".vega-embed").first).to_be_visible(timeout=20000)
    assert page.locator(".vega-embed").count() == 2
    # Opted-out chart displays the "Not filtered by State" hint
    expect(page.get_by_text("Not filtered by State")).to_be_visible(timeout=20000)


def test_vegalite_tile_warns_when_the_row_limit_truncates_the_data(page):
    data = pl.DataFrame({"k": [f"k{i}" for i in range(50)], "v": list(range(50))})

    BigSource = source_of(data, "Big Source", label="big")

    editor = FlowDash({"Test/Big": BigSource}, notifications=False)
    ops = DashboardOps(editor)
    spec = {
        "mark": "point",
        "encoding": {
            "x": {"field": "k", "type": "nominal"},
            "y": {"field": "v", "type": "quantitative"},
        },
    }
    ops.add_node("Test/Big", {}, name="src")
    ops.add_node(VEGALITE_ID, {"spec": spec, "row_limit": 10}, name="chart")
    ops.connect("src.data", "chart.data")
    editor.mode = "dashboard"
    serve_component(page, editor)

    expect(page.get_by_text("Showing the first 10 rows")).to_be_visible(timeout=20000)
    expect(page.locator(".vega-embed").first).to_be_visible(timeout=20000)
