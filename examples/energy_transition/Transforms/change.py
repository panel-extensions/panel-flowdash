"""How each country's metric changed between a base year and the chosen year."""

import panel as pn
import panel_material_ui as pmui
import param
from _energy import FIRST_YEAR, LAST_YEAR, metric

from panel_flowdash import Provenance, register


@register(
    component=True,
    page=False,
    title="Change Between Years",
    icon="trending_down",
    description=(
        "Per country, the metric in a base year and in the chosen year, the change and "
        "the change in percent; sorted by the change, largest cut first."
    ),
    tags=["transform", "aggregate"],
    config=["base_year", "min_value"],
    provides=[{"key": "changes", "type": "DataFrame", "label": "Changes"}],
    default_size={"width": 320, "height": 120},
)
class app(pn.viewable.Viewer):
    countries = param.DataFrame(
        default=None, allow_None=True, doc="Country rows over several years."
    )

    year = param.Integer(default=2023, bounds=(FIRST_YEAR, LAST_YEAR), doc="The later year.")

    metric = param.String(default="co2", doc="The column to compare.")

    base_year = param.Integer(
        default=2010, bounds=(FIRST_YEAR, LAST_YEAR), doc="The earlier year."
    )

    min_value = param.Number(
        default=10.0,
        bounds=(0, None),
        doc="Leave out countries whose base-year value is below this, so tiny emitters do not top the percentages.",
    )

    @param.output(param.DataFrame)
    @param.depends("countries", "year", "metric", "base_year", "min_value")
    def changes(self):
        df = self.countries
        if df is None or self.metric not in df:
            return None
        rows = df[df["year"].isin([self.base_year, self.year])]
        wide = rows.pivot_table(
            index=["country", "iso_code", "continent"], columns="year", values=self.metric
        )
        if self.year <= self.base_year or self.base_year not in wide or self.year not in wide:
            return df.iloc[0:0][["country", "iso_code", "continent"]]
        wide = wide.dropna()
        wide = wide[wide[self.base_year] >= self.min_value]
        out = wide.reset_index().rename(columns={self.base_year: "before", self.year: "after"})
        out.columns.name = None
        out["change"] = out["after"] - out["before"]
        out["change_pct"] = out["change"] / out["before"] * 100
        return out.sort_values("change").round(2).reset_index(drop=True)

    def __flowdash_provenance__(self, via=()):
        label = metric(self.metric).label
        return Provenance(
            f"{label}, {self.base_year} to {self.year}",
            f"Change in {label.lower()} per country between {self.base_year} and {self.year}, "
            f"countries below {self.min_value:g} in {self.base_year} left out.",
            kind="derived",
            icon="trending_down",
        )

    def __panel__(self):
        return pn.Column(
            pmui.Typography("Change between years", variant="subtitle2", margin=(4, 10, 0, 10)),
            pn.pane.Markdown(
                pn.bind(
                    lambda df, year, metric, base: (
                        "Waiting for countries"
                        if df is None
                        else f"**{metric}**, {base} to {year}"
                    ),
                    self.param.countries,
                    self.param.year,
                    self.param.metric,
                    self.param.base_year,
                ),
                margin=(0, 10),
            ),
            sizing_mode="stretch_width",
        )
