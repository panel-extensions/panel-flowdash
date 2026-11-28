"""A year slider for the snapshot every map, ranking and KPI shows."""

import panel as pn
import panel_material_ui as pmui
import param
from _energy import DEFAULT_YEAR, FIRST_YEAR, LAST_YEAR

from panel_flowdash import register


@register(
    component=True,
    page=False,
    sidebar=True,
    title="Year",
    icon="event",
    description="Pick the year the snapshot views show.",
    tags=["widget", "time"],
    config=["initial_year"],
    default_size={"width": 300, "height": 90},
)
class app(pn.viewable.Viewer):
    initial_year = param.Integer(
        default=DEFAULT_YEAR,
        bounds=(FIRST_YEAR, LAST_YEAR),
        doc="The year shown when the dashboard opens.",
    )

    year = param.Integer(
        default=DEFAULT_YEAR,
        bounds=(FIRST_YEAR, LAST_YEAR),
        metadata={"flowdash": {"output": True, "label": "Year"}},
    )

    def __init__(self, **params):
        super().__init__(**params)
        self.year = self.initial_year

    @param.depends("initial_year", watch=True)
    def _reset(self):
        self.year = self.initial_year

    def __panel__(self):
        return pmui.IntSlider.from_param(
            self.param.year, label="Year", format="0", sizing_mode="stretch_width", margin=(10, 15)
        )
