"""One metric over the years for the largest countries, with a brush on the years."""

import panel as pn
import param

from panel_flowdash import SELECTION_TYPE, Selection, link_selection, register
from panel_flowdash.selection import EMPTY

from .._energy import export_spec, has_rows, heading, is_empty, message, metric, vega


@register(
    component=True,
    page=False,
    title="Trend",
    icon="show_chart",
    description=(
        "A line per country of the metric over the years, for the countries largest in the "
        "latest year. Drag across the chart to select a range of years."
    ),
    tags=["view", "chart", "time"],
    config=["top", "min_population", "title"],
    requires=[
        {"key": "countries", "type": "DataFrame", "label": "Countries", "required": True},
        {"key": "metric", "type": "str", "label": "Metric", "required": False},
    ],
    provides=[{"key": "selection", "type": SELECTION_TYPE, "label": "Selected years"}],
    extensions=["vega"],
    default_size={"width": 620, "height": 360},
    min_size={"width": 320, "height": 240},
)
class app(pn.viewable.Viewer):
    countries = param.DataFrame(default=None, allow_None=True)

    metric = param.String(default="co2")

    top = param.Integer(default=8, bounds=(1, 20), doc="How many countries to draw.")

    title = param.String(default="", doc="Heading; the metric's name when empty.")

    min_population = param.Integer(
        default=1_000_000,
        bounds=(0, None),
        doc="Leave out countries with fewer people, whose per-person figures swing widely.",
    )

    selection = param.ClassSelector(class_=Selection, default=EMPTY)

    def __init__(self, **params):
        super().__init__(**params)
        self._pane = vega(
            pn.bind(
                self._spec,
                self.param.countries,
                self.param.metric,
                self.param.top,
                self.param.min_population,
            ),
            visible=pn.bind(has_rows, self.param.countries),
            show_actions=False,
        )
        self._link = link_selection(self, self._pane)

    def _rows(self, df, key, top, min_population):
        if is_empty(df) or key not in df:
            return None
        big = df["population"].astype(float).fillna(0) >= min_population
        rows = df[big].dropna(subset=[key])
        if rows.empty:
            return None
        latest = rows[rows["year"] == rows["year"].max()]
        keep = latest.nlargest(top, key)["iso_code"]
        return rows[rows["iso_code"].isin(keep)][["year", "country", key]].rename(
            columns={key: "value"}
        )

    def _spec(self, df, key, top, min_population):
        rows = self._rows(df, key, top, min_population)
        if rows is None:
            return None
        info = metric(key)
        return {
            "data": {"values": rows.to_dict(orient="records")},
            "params": [{"name": "years", "select": {"type": "interval", "encodings": ["x"]}}],
            "mark": {"type": "line", "strokeWidth": 2, "interpolate": "monotone"},
            "encoding": {
                "x": {
                    "field": "year",
                    "type": "quantitative",
                    "title": None,
                    "axis": {"format": "d"},
                },
                "y": {
                    "field": "value",
                    "type": "quantitative",
                    "title": f"{info.label} ({info.unit})",
                },
                "color": {
                    "field": "country",
                    "type": "nominal",
                    "title": None,
                    "sort": "-y",
                    "legend": {"orient": "bottom", "columns": 4, "labelLimit": 140},
                },
                "tooltip": [
                    {"field": "country", "title": "Country"},
                    {"field": "year", "title": "Year"},
                    {"field": "value", "title": info.label, "format": info.fmt},
                ],
            },
        }

    def _heading(self, key, title):
        return title or f"{metric(key).label} over time"

    def _caption(self, df, key, top, min_population):
        rows = self._rows(df, key, top, min_population)
        if rows is None:
            return ""
        n = rows["country"].nunique()
        return f"The {n} largest in {int(rows['year'].max())}. Drag to select years."

    def __export__(self, ctx):
        spec = export_spec(self._spec(self.countries, self.metric, self.top, self.min_population))
        if spec is None:
            return None
        return ctx.chart(spec, title=self._heading(self.metric, self.title))

    def __panel__(self):
        return pn.ui.Column(
            heading(
                pn.bind(self._heading, self.param.metric, self.param.title),
                pn.bind(
                    self._caption,
                    self.param.countries,
                    self.param.metric,
                    self.param.top,
                    self.param.min_population,
                ),
            ),
            self._pane,
            message("No rows to chart.", visible=pn.bind(is_empty, self.param.countries)),
            sizing_mode="stretch_both",
        )
