"""The countries ranked by one metric for one year; clicking bars selects countries."""

import panel as pn
import param

from panel_flowdash import SELECTION_TYPE, Selection, link_selection, register
from panel_flowdash.selection import EMPTY

from .._energy import CONTINENTS, export_spec, has_rows, heading, is_empty, message, metric, vega


@register(
    component=True,
    page=False,
    title="Ranking",
    icon="leaderboard",
    description="A bar per country, the largest values of the metric first. Click bars to select countries.",
    tags=["view", "chart"],
    config=["top", "min_population", "ascending"],
    requires=[
        {"key": "snapshot", "type": "DataFrame", "label": "Snapshot", "required": True},
        {"key": "metric", "type": "str", "label": "Metric", "required": False},
    ],
    provides=[{"key": "selection", "type": SELECTION_TYPE, "label": "Selected countries"}],
    extensions=["vega"],
    default_size={"width": 420, "height": 440},
    min_size={"width": 280, "height": 240},
)
class app(pn.viewable.Viewer):
    snapshot = param.DataFrame(default=None, allow_None=True)

    metric = param.String(default="co2")

    top = param.Integer(default=15, bounds=(3, 40), doc="How many countries to rank.")

    ascending = param.Boolean(default=False, doc="Rank the smallest values first.")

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
                self.param.snapshot,
                self.param.metric,
                self.param.top,
                self.param.ascending,
                self.param.min_population,
            ),
            visible=pn.bind(has_rows, self.param.snapshot),
            show_actions=False,
        )
        self._link = link_selection(self, self._pane)

    def _rows(self, df, key, top, ascending, min_population):
        if is_empty(df) or key not in df:
            return None
        big = df["population"].astype(float).fillna(0) >= min_population
        rows = df[big].dropna(subset=[key])
        rows = rows.nsmallest(top, key) if ascending else rows.nlargest(top, key)
        return rows[["iso_code", "country", "continent", key]].rename(columns={key: "value"})

    def _spec(self, df, key, top, ascending, min_population):
        rows = self._rows(df, key, top, ascending, min_population)
        if rows is None or rows.empty:
            return None
        info = metric(key)
        return {
            "data": {"values": rows.to_dict(orient="records")},
            "params": [{"name": "pick", "select": {"type": "point", "fields": ["iso_code"]}}],
            "mark": {"type": "bar", "cornerRadiusEnd": 2, "cursor": "pointer"},
            "encoding": {
                "y": {
                    "field": "country",
                    "type": "nominal",
                    "sort": "x" if ascending else "-x",
                    "title": None,
                },
                "x": {
                    "field": "value",
                    "type": "quantitative",
                    "title": f"{info.label} ({info.unit})",
                },
                "color": {
                    "field": "continent",
                    "type": "nominal",
                    "title": None,
                    "legend": {
                        "orient": "bottom",
                        "columns": 2,
                        "labelLimit": 120,
                        "values": [c for c in CONTINENTS if c in set(rows["continent"])],
                    },
                    "scale": {"domain": list(CONTINENTS), "range": list(CONTINENTS.values())},
                },
                "opacity": {"condition": {"param": "pick", "value": 1}, "value": 0.35},
                "tooltip": [
                    {"field": "country", "title": "Country"},
                    {"field": "value", "title": info.label, "format": info.fmt},
                ],
            },
        }

    def _heading(self, df, key, ascending):
        info = metric(key)
        year = f", {int(df['year'].iat[0])}" if has_rows(df) and "year" in df else ""
        return f"{info.label}{year}, {'lowest' if ascending else 'highest'} first"

    def __export__(self, ctx):
        spec = export_spec(
            self._spec(self.snapshot, self.metric, self.top, self.ascending, self.min_population),
            height=360,
        )
        if spec is None:
            return None
        return ctx.chart(spec, title=self._heading(self.snapshot, self.metric, self.ascending))

    def __panel__(self):
        return pn.ui.Column(
            heading(
                pn.bind(
                    self._heading, self.param.snapshot, self.param.metric, self.param.ascending
                )
            ),
            self._pane,
            message("No countries to rank.", visible=pn.bind(is_empty, self.param.snapshot)),
            sizing_mode="stretch_both",
        )
