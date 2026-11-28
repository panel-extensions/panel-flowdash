"""Totals per year over the countries it is given."""

import pandas as pd
import panel as pn
import panel_material_ui as pmui
import param
from _energy import MIX

from panel_flowdash import register

SUMMED = [
    "population",
    "gdp_bn",
    "co2",
    "coal_co2",
    "oil_co2",
    "gas_co2",
    "electricity_generation",
    *MIX,
]
LOW_CARBON = [
    "nuclear_electricity",
    "hydro_electricity",
    "wind_electricity",
    "solar_electricity",
    "other_renewable_electricity",
]
RENEWABLE = [
    "hydro_electricity",
    "wind_electricity",
    "solar_electricity",
    "other_renewable_electricity",
]


def totals(df: pd.DataFrame) -> pd.DataFrame:
    by_year = df.groupby("year")[SUMMED].sum(min_count=1)
    by_year["countries"] = df.dropna(subset=["co2"]).groupby("year")["iso_code"].nunique()
    by_year["co2_per_capita"] = by_year["co2"] * 1e6 / by_year["population"].astype(float)
    generation = by_year[list(MIX)].sum(axis=1).replace(0, float("nan"))
    by_year["low_carbon_share_elec"] = by_year[LOW_CARBON].sum(axis=1) / generation * 100
    by_year["renewables_share_elec"] = by_year[RENEWABLE].sum(axis=1) / generation * 100
    return by_year.reset_index().round(3)


@register(
    component=True,
    page=False,
    title="Totals per Year",
    icon="functions",
    description=(
        "Adds up the countries it is given per year: emissions, population, electricity "
        "by source, and the shares and per-person values of the total."
    ),
    tags=["transform", "aggregate"],
    provides=[{"key": "totals", "type": "DataFrame", "label": "Totals"}],
    default_size={"width": 320, "height": 120},
)
class app(pn.viewable.Viewer):
    countries = param.DataFrame(
        default=None, allow_None=True, doc="Country rows over several years."
    )

    @param.output(param.DataFrame)
    @param.depends("countries")
    def totals(self):
        if self.countries is None:
            return None
        return totals(self.countries)

    def __panel__(self):
        return pn.Column(
            pmui.Typography("Totals per year", variant="subtitle2", margin=(4, 10, 0, 10)),
            pn.pane.Markdown(
                pn.bind(
                    lambda df: (
                        "Waiting for countries"
                        if df is None
                        else f"Totals of **{df['iso_code'].nunique():,}** countries over **{df['year'].nunique()}** years"
                    ),
                    self.param.countries,
                ),
                margin=(0, 10),
            ),
            sizing_mode="stretch_width",
        )
