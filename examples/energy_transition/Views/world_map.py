"""A choropleth of one metric per country; clicking countries selects them."""

import panel as pn
import param

from panel_flowdash import SELECTION_TYPE, Selection, link_selection, register
from panel_flowdash.selection import EMPTY

from .._energy import (
    export_spec,
    has_rows,
    heading,
    is_empty,
    message,
    metric,
    vega,
    world_features,
)

SCHEMES = {
    "auto": None,
    "reds": "reds",
    "greens": "greens",
    "viridis": "viridis",
    "blues": "blues",
}


@register(
    component=True,
    page=False,
    title="World Map",
    icon="map",
    description=(
        "Colours each country by the metric for one year. Click countries (shift-click for "
        "several) to select them; the selection output filters other views."
    ),
    tags=["view", "map", "chart"],
    config=["scheme", "projection"],
    requires=[
        {"key": "snapshot", "type": "DataFrame", "label": "Snapshot", "required": True},
        {"key": "metric", "type": "str", "label": "Metric", "required": False},
    ],
    provides=[{"key": "selection", "type": SELECTION_TYPE, "label": "Selected countries"}],
    extensions=["vega"],
    default_size={"width": 760, "height": 440},
    min_size={"width": 320, "height": 260},
)
class app(pn.viewable.Viewer):
    snapshot = param.DataFrame(default=None, allow_None=True)

    metric = param.String(default="co2_per_capita")

    scheme = param.Selector(
        default="auto",
        objects=list(SCHEMES),
        doc="Colour scheme; auto picks red for bad, green for good.",
    )

    projection = param.Selector(
        default="equalEarth",
        objects=["equalEarth", "naturalEarth1", "mercator"],
        doc="Map projection.",
    )

    selection = param.ClassSelector(class_=Selection, default=EMPTY)

    def __init__(self, **params):
        super().__init__(**params)
        self._pane = vega(
            pn.bind(
                self._spec,
                self.param.snapshot,
                self.param.metric,
                self.param.scheme,
                self.param.projection,
            ),
            visible=pn.bind(has_rows, self.param.snapshot),
            show_actions=False,
        )
        self._link = link_selection(self, self._pane)

    def _values(self, df, key):
        if key not in df:
            return []
        rows = df[["iso_code", "country", key]].dropna()
        return rows.rename(columns={key: "value"}).to_dict(orient="records")

    def _spec(self, df, key, scheme, projection):
        if is_empty(df):
            return None
        info = metric(key)
        scheme = SCHEMES[scheme] or ("greens" if info.higher_is_better else "orangered")
        shapes = {"values": list(world_features())}
        return {
            "projection": {"type": projection},
            "layer": [
                {
                    "data": shapes,
                    "mark": {
                        "type": "geoshape",
                        "fill": "#8a8f98",
                        "fillOpacity": 0.2,
                        "stroke": "#8a8f98",
                        "strokeWidth": 0.3,
                    },
                },
                {
                    "data": {"values": self._values(df, key)},
                    "transform": [
                        {
                            "lookup": "iso_code",
                            "from": {"data": shapes, "key": "properties.iso_code"},
                            "as": "geo",
                        },
                        {"filter": "datum.geo != null"},
                    ],
                    "params": [
                        {"name": "pick", "select": {"type": "point", "fields": ["iso_code"]}}
                    ],
                    "mark": {
                        "type": "geoshape",
                        "stroke": "white",
                        "strokeWidth": 0.3,
                        "cursor": "pointer",
                    },
                    "encoding": {
                        "shape": {"field": "geo", "type": "geojson"},
                        "color": {
                            "field": "value",
                            "type": "quantitative",
                            "title": f"{info.label} ({info.unit})",
                            "scale": {
                                "scheme": scheme,
                                "type": "linear" if info.unit == "%" else "sqrt",
                            },
                            "legend": {
                                "orient": "bottom-left",
                                "direction": "horizontal",
                                "gradientLength": 180,
                                "format": info.fmt,
                            },
                        },
                        "opacity": {"condition": {"param": "pick", "value": 1}, "value": 0.35},
                        "tooltip": [
                            {"field": "country", "title": "Country"},
                            {
                                "field": "value",
                                "title": f"{info.label} ({info.unit})",
                                "format": info.fmt,
                            },
                        ],
                    },
                },
            ],
        }

    def _data_caption(self, df, key):
        if is_empty(df):
            return ""
        year = int(df["year"].iat[0]) if "year" in df else ""
        return f"{metric(key).label} by country, {year}."

    def _caption(self, df, key):
        caption = self._data_caption(df, key)
        return f"{caption} Click a country to select it, shift-click for more." if caption else ""

    def __export__(self, ctx):
        spec = export_spec(
            self._spec(self.snapshot, self.metric, self.scheme, self.projection), height=340
        )
        if spec is None:
            return None
        return ctx.chart(
            spec,
            title=f"{metric(self.metric).label} by country",
            caption=self._data_caption(self.snapshot, self.metric),
        )

    def __panel__(self):
        return pn.ui.Column(
            heading("Map", pn.bind(self._caption, self.param.snapshot, self.param.metric)),
            self._pane,
            message(
                "Waiting for a snapshot of the countries.",
                visible=pn.bind(is_empty, self.param.snapshot),
            ),
            sizing_mode="stretch_both",
        )
