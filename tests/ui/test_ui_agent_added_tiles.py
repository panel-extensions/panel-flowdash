"""UI test: tiles the assistant adds and wires in one turn draw on the edit canvas."""

import asyncio

import pandas as pd
import panel as pn
import param
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import FlowDash, register
from panel_flowdash.agent import DashboardOps

from .util import DASHBOARD_LOAD_TIMEOUT, in_session, serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TURBINES = pd.DataFrame(
    {
        "state": ["CA", "CA", "IA", "IA"],
        "year": [2001, 2002, 2001, 2003],
        "capacity": [1.5, 2.0, 3.0, 2.5],
    }
)


@register(component=True, page=False, title="Turbines")
class Turbines(pn.viewable.Viewer):
    @param.output(param.DataFrame)
    def dataset(self):
        return TURBINES

    def __panel__(self):
        return pn.ui.Markdown("Turbines")


@register(component=True, page=False, title="State filter")
class StateFilter(pn.viewable.Viewer):
    dataset = param.DataFrame()

    @param.output(param.DataFrame)
    @param.depends("dataset")
    def filtered(self):
        return self.dataset

    def __panel__(self):
        return pn.ui.Markdown("State filter")


@register(component=True, page=False, title="Turbine table")
class TurbineTable(pn.viewable.Viewer):
    filtered = param.DataFrame()

    def __panel__(self):
        rows = self.param.filtered.rx.pipe(lambda df: 0 if df is None else len(df))
        return pn.ui.Markdown(pn.rx("{} turbines").format(rows), css_classes=["turbine-table"])


@register(component=True, page=False, title="Capacity by year", extensions=["vega"])
class CapacityChart(pn.viewable.Viewer):
    """A chart a Viewer builds in a function, as the complex_dataflow example's capacity_plot does."""

    filtered = param.DataFrame()

    @param.depends("filtered")
    def _chart(self):
        if self.filtered is None:
            return pn.ui.Markdown("No data")
        spec = {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "data": {"values": self.filtered.to_dict(orient="records")},
            "mark": "bar",
            "encoding": {
                "x": {"field": "year", "type": "ordinal"},
                "y": {"aggregate": "sum", "field": "capacity", "type": "quantitative"},
            },
            "width": "container",
            "height": "container",
        }
        return pn.ui.Vega(spec, sizing_mode="stretch_both", min_height=200)

    def __panel__(self):
        return pn.panel(self._chart)


def test_tiles_the_assistant_adds_and_wires_in_one_turn_draw(page):
    editor = FlowDash(
        components={
            "C/turbines": Turbines,
            "C/state_filter": StateFilter,
            "C/table": TurbineTable,
            "C/chart": CapacityChart,
        },
        include_builtin_components=False,
        notifications=False,
    )
    ops = DashboardOps(editor)
    serve_component(page, editor)
    page.get_by_role("button", name="Layout").click()
    expect(page.locator(".muuri-grid")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    done = []

    # The assistant's tools run in a task on the session's event loop, outside the
    # document lock, and run the calls of one model response concurrently.
    async def turn():
        try:
            await asyncio.gather(
                ops.add_node_async("C/turbines", name="source"),
                ops.add_node_async("C/state_filter", name="state"),
                ops.add_node_async("C/table", name="table"),
                ops.add_node_async("C/chart", name="chart"),
            )
            await asyncio.gather(
                ops.connect_async("source.dataset", "state.dataset"),
                ops.connect_async("state.filtered", "table.filtered"),
                ops.connect_async("state.filtered", "chart.filtered"),
            )
        except Exception as exc:
            done.append(exc)
        else:
            done.append(None)

    in_session(page, editor, lambda: pn.state.execute(turn))
    wait_until(lambda: bool(done), page, timeout=30000)
    if done[0] is not None:
        raise done[0]
    shown = [entry["instance_id"] for entry in editor.layout if entry.get("visible") is not False]
    assert sorted(shown) == ["chart", "table"]

    expect(page.locator(".muuri-grid-item:visible")).to_have_count(
        2, timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(page.locator(".turbine-table")).to_contain_text(
        "4 turbines", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(page.locator(".vega-embed").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
