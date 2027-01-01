"""The US Wind Turbine Database, bundled as a compressed CSV."""

import datetime as dt

import panel as pn
import param

from panel_flowdash import current_dashboard, register

from ._data import load_turbines


@register(
    component=True,
    page=False,
    title="US Wind Turbines",
    icon="wind_power",
    description="Every utility-scale wind turbine in the US with its project, model and location (USWTDB).",
    tags=["source", "wind", "USWTDB"],
    config=["complete_only"],
    provides=[{"key": "turbines", "type": "Turbines", "label": "Turbines"}],
    default_size={"width": 360, "height": 150},
    min_size={"width": 260, "height": 120},
)
class app(pn.viewable.Viewer):
    complete_only = param.Boolean(
        default=False,
        label="Complete records only",
        doc="Drop turbines without a commissioning year, capacity or manufacturer.",
    )

    turbines = param.DataFrame(default=None, metadata={"flowdash": {"output": True}})

    def __init__(self, **params):
        super().__init__(**params)
        dashboard = current_dashboard()
        if dashboard is not None:
            dashboard.param.watch(lambda _: self._reload(), "refresh")

    @param.depends("complete_only", watch=True, on_init=True)
    def _reload(self):
        self._loaded_at = dt.datetime.now().strftime("%H:%M:%S")
        self.turbines = load_turbines(self.complete_only)

    def _summary(self, df):
        return (
            f"**{len(df):,}** turbines in **{df['p_name'].nunique():,}** projects across "
            f"**{df['t_state'].nunique()}** states and territories. Loaded {self._loaded_at}."
        )

    def __panel__(self):
        return pn.ui.Column(
            pn.ui.Typography(
                "US Wind Turbine Database", variant="subtitle2", margin=(4, 10, 0, 10)
            ),
            pn.ui.Markdown(pn.bind(self._summary, self.param.turbines), margin=(0, 10)),
            sizing_mode="stretch_width",
        )
