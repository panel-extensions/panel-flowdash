"""UI test: a chart without highlight layers draws the same pixels as one with them."""

import numpy as np
import pandas as pd
import pytest
from panel.ui import Column, Row

pytest.importorskip("playwright")

from panel_flowdash import VegaLite

pytestmark = pytest.mark.ui

_YEAR_AXIS = {"title": None, "labelAngle": 0, "labelOverlap": "greedy", "ticks": False}

# The City Climate example's charts, which aggregate in the browser.
SPECS = {
    "bars": {
        "title": "Annual temperature",
        "mark": {"type": "bar", "tooltip": True},
        "encoding": {
            "x": {"field": "year", "type": "ordinal", "axis": _YEAR_AXIS},
            "y": {"field": "anomaly", "aggregate": "mean", "type": "quantitative"},
            "color": {
                "field": "anomaly",
                "aggregate": "mean",
                "type": "quantitative",
                "scale": {"domain": [-2, 0, 2], "range": ["#22649D", "#B4C7CC", "#D43C4F"]},
                "legend": None,
            },
        },
    },
    "lines": {
        "title": "Hot days and warm nights",
        "transform": [{"fold": ["hot_days", "warm_nights"], "as": ["measure", "days"]}],
        "mark": {"type": "line", "point": {"size": 12, "filled": True}},
        "encoding": {
            "x": {"field": "year", "type": "quantitative", "scale": {"zero": False}},
            "y": {"field": "days", "aggregate": "mean", "type": "quantitative"},
            "color": {"field": "measure", "type": "nominal"},
        },
    },
    "heatmap": {
        "title": "Which months stand out?",
        "mark": "rect",
        "encoding": {
            "x": {"field": "year", "type": "ordinal", "axis": _YEAR_AXIS},
            "y": {"field": "month", "type": "ordinal"},
            "color": {"field": "anomaly", "aggregate": "mean", "type": "quantitative"},
        },
    },
    "points": {
        "mark": "point",
        "encoding": {
            "x": {"field": "year", "type": "quantitative", "scale": {"zero": False}},
            "y": {"field": "anomaly", "type": "quantitative"},
        },
    },
}

_SAME_PIXELS = """async () => {
  const views = []
  for (const model of Bokeh.documents[0].all_models) {
    if (!model.type.endsWith("VegaPlot")) continue
    const view = Bokeh.index.find_one_by_id(model.id)?.vega_view
    if (!view) return null
    const sources = model.data_sources
    const names = sources instanceof Map ? [...sources.keys()] : Object.keys(sources)
    views.push([names.includes("__flowdash_brushes"), view])
  }
  if (views.length !== 2) return null
  const pixels = []
  for (const [, view] of views) {
    const canvas = await view.toCanvas()
    pixels.push(canvas.toDataURL())
  }
  return {layered: views.map(([layered]) => layered), same: pixels[0] === pixels[1]}
}"""


def _frame():
    rng = np.random.default_rng(0)
    years = np.repeat(np.arange(1990, 2024), 12 * 3)
    return pd.DataFrame(
        {
            "year": years,
            "month": np.tile(np.repeat(np.arange(1, 13), 3), 34),
            "anomaly": rng.normal(0.4, 1, years.size).round(3),
            "hot_days": rng.integers(0, 40, years.size),
            "warm_nights": rng.integers(0, 30, years.size),
        }
    )


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
@pytest.mark.parametrize("kind", list(SPECS))
def test_a_chart_without_highlight_layers_looks_the_same(page, mount_component, kind, dark):
    frame = _frame()

    def app():
        layered = VegaLite(data=frame, spec=SPECS[kind])
        lean = VegaLite(spec=SPECS[kind])
        lean._selectable = lambda spec: False
        lean.data = frame
        assert layered._layered and not lean._layered
        return Row(Column(layered, width=420, height=320), Column(lean, width=420, height=320))

    mount_component(app, width=900, height=400, dark=dark)
    page.wait_for_function(f"({_SAME_PIXELS})()", timeout=20000)
    result = page.evaluate(f"({_SAME_PIXELS})()")
    assert sorted(result["layered"]) == [False, True]
    assert result["same"]
