import pandas as pd
import param
from panel.viewable import Viewer

from panel_flowdash import register

TURBINES = pd.DataFrame(
    {
        "state": ["TX", "TX", "CA", "IA"],
        "p_year": [2001, 2008, 2012, 2019],
        "t_cap": [1500, 2300, 3000, 2500],
    }
)


@register(
    page=False,
    component=True,
    title="Turbines",
    provides=[{"key": "turbines", "type": "DataFrame"}],
)
class Turbines(Viewer):
    frame = param.DataFrame(default=TURBINES)

    @param.output(param.DataFrame)
    @param.depends("frame")
    def turbines(self):
        return self.frame

    def __panel__(self):
        return "turbines"


@register(page=False, component=True, title="Chart")
class Chart(Viewer):
    rows = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return "chart"


@register(page=False, component=True, title="Total")
class Total(Viewer):
    total = param.Number(default=0)

    def __panel__(self):
        return "total"


COMPONENTS = {"Test/turbines": Turbines, "Test/chart": Chart, "Test/total": Total}
