"""UI test: a chart with no rows shows a placeholder instead of drawing an empty Vega view."""

import pandas as pd
import panel as pn
import pytest

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import VegaLite

pytestmark = pytest.mark.ui

SPEC = {
    "mark": "line",
    "encoding": {
        "x": {"field": "t", "type": "quantitative"},
        "y": {"field": "value", "type": "quantitative"},
    },
}


def test_a_chart_without_rows_logs_no_errors_and_draws_once_rows_arrive(page, mount_component):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: msg.type == "error" and errors.append(msg.text))

    def app():
        view = VegaLite(data=pd.DataFrame({"t": [], "value": []}, dtype="float64"), spec=SPEC)
        fill = pn.ui.Button(label="Fill")
        fill.on_click(
            lambda _: setattr(view, "data", pd.DataFrame({"t": [1.0, 2.0], "value": [3.0, 4.0]}))
        )
        return pn.ui.Column(fill, view, height=400, width=600)

    mount_component(app, width=800, height=600)
    expect(page.get_by_text("No rows to chart")).to_be_visible()
    page.get_by_role("button", name="Fill").click()
    expect(page.locator(".vega-embed")).to_be_visible()
    expect(page.get_by_text("No rows to chart")).to_have_count(0)
    assert errors == []
