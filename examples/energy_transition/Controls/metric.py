"""Which figure the map, ranking and trend show."""

import panel_material_ui as pmui
import param
from _energy import METRIC_OPTIONS
from panel.viewable import Viewer

from panel_flowdash import register


@register(
    component=True,
    page=False,
    sidebar=True,
    title="Metric",
    icon="tune",
    description="Pick the figure the views colour, rank and chart by: emissions, per-person values or electricity shares.",
    tags=["widget"],
    config=["initial_metric"],
    default_size={"width": 300, "height": 90},
)
class app(Viewer):
    initial_metric = param.Selector(
        default="co2_per_capita",
        objects=list(METRIC_OPTIONS.values()),
        doc="The metric shown when the dashboard opens.",
    )

    metric = param.Selector(
        default="co2_per_capita",
        objects=METRIC_OPTIONS,
        metadata={"flowdash": {"output": True, "label": "Metric"}},
    )

    def __init__(self, **params):
        super().__init__(**params)
        self.metric = self.initial_metric

    @param.depends("initial_metric", watch=True)
    def _reset(self):
        self.metric = self.initial_metric

    def __panel__(self):
        return pmui.Select.from_param(
            self.param.metric, label="Metric", sizing_mode="stretch_width"
        )
