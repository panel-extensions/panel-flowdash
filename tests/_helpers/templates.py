import pandas as pd
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import register

FRAME = pd.DataFrame(
    {
        "day": pd.date_range("2026-01-01", periods=4),
        "region": ["north", "south", "north", "east"],
        "revenue": [10.0, 20.0, 30.0, 40.0],
    }
)


@register(
    page=False,
    component=True,
    title="Sales",
    tags=["source"],
    provides=[{"key": "sales", "type": "DataFrame"}],
    palette_presets=lambda context: [{"title": "Sales (EU)", "config": {"market": "eu"}}],
)
class Sales(Viewer):
    market = param.String(default="all")

    @param.output(param.DataFrame)
    def sales(self):
        return FRAME

    def __panel__(self):
        return pn.ui.Markdown("sales")


@register(page=False, component=True, title="Rows", tags=["view"])
class Rows(Viewer):
    table = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return pn.ui.Markdown("rows")


@register(page=False, component=True, title="Secret", tags=["source"])
class Secret(Viewer):
    @param.output(param.DataFrame)
    def secret(self):
        return FRAME

    def __panel__(self):
        return pn.ui.Markdown("secret")


@register(page=False, component=True, title="Fleet", tags=["source"])
class Fleet(Viewer):
    """A source whose first output is a list, not a table."""

    @param.output(param.List)
    def region_names(self):
        return ["north"]

    @param.output(param.DataFrame)
    def telemetry(self):
        return FRAME

    def __panel__(self):
        return pn.ui.Markdown("fleet")


@register(page=False, component=True, title="Indicator", tags=["view", "kpi"])
class Indicator(Viewer):
    table = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return pn.ui.Markdown("kpi")


@register(page=False, component=True, title="Status", tags=["view"])
class Status(Viewer):
    checked = param.Parameter(default=None)

    def __panel__(self):
        return pn.ui.Markdown("status")


COMPONENTS = {
    "Data/sales": Sales,
    "Data/secret": Secret,
    "Data/fleet": Fleet,
    "Views/rows": Rows,
    "Views/indicator": Indicator,
    "Views/status": Status,
}
