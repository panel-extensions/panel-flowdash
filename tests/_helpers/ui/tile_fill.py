import panel as pn
from panel.viewable import Viewer

from panel_flowdash import register

SPEC = {
    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
    "data": {"values": [{"x": "A", "y": 3}, {"x": "B", "y": 5}, {"x": "C", "y": 2}]},
    "mark": "bar",
    "encoding": {
        "x": {"field": "x", "type": "nominal"},
        "y": {"field": "y", "type": "quantitative"},
    },
}


@register(component=True, page=False, title="Container chart")
class ContainerChart(Viewer):
    def __panel__(self):
        return pn.ui.Vega({**SPEC, "width": "container", "height": "container"})


CHART, FIXED = "Demo/container_chart", "Demo/fixed_chart"
