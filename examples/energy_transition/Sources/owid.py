"""Our World in Data's country CO2 and energy figures, bundled as a compressed CSV."""

import panel as pn
import panel_material_ui as pmui
import param
from _energy import FIRST_YEAR, LAST_YEAR, SOURCE_DETAIL, SOURCE_LABEL, load_countries

from panel_flowdash import Provenance, register


@register(
    component=True,
    page=False,
    title="Country Energy & CO₂",
    icon="public",
    description=(
        "Emissions, energy use and the electricity mix of 223 countries per year, "
        "1990 to 2024 (Our World in Data)."
    ),
    tags=["source", "OWID", "energy", "emissions"],
    config=["first_year", "continents"],
    provides=[{"key": "countries", "type": "CountryYears", "label": "Countries"}],
    default_size={"width": 360, "height": 150},
    min_size={"width": 260, "height": 120},
)
class app(pn.viewable.Viewer):
    first_year = param.Integer(
        default=FIRST_YEAR,
        bounds=(FIRST_YEAR, LAST_YEAR),
        doc="Leave out the years before this one.",
    )

    continents = param.ListSelector(
        default=[],
        objects=["Africa", "Asia", "Europe", "North America", "Oceania", "South America"],
        doc="Only these continents; empty for all.",
    )

    @param.output(param.DataFrame)
    @param.depends("first_year", "continents")
    def countries(self):
        df = load_countries()
        df = df[df["year"] >= self.first_year]
        if self.continents:
            df = df[df["continent"].isin(self.continents)]
        return df.reset_index(drop=True)

    def __flowdash_provenance__(self, via=()):
        return Provenance(SOURCE_LABEL, SOURCE_DETAIL, kind="source", icon="public")

    def _summary(self, first_year, continents):
        df = self.countries()
        where = ", ".join(continents) if continents else "every continent"
        return (
            f"**{df['iso_code'].nunique():,}** countries in {where}, "
            f"**{df['year'].min()}** to **{df['year'].max()}**."
        )

    def __panel__(self):
        return pn.Column(
            pmui.Typography("Country Energy & CO₂", variant="subtitle2", margin=(4, 10, 0, 10)),
            pn.pane.Markdown(
                pn.bind(self._summary, self.param.first_year, self.param.continents),
                margin=(0, 10),
            ),
            sizing_mode="stretch_width",
        )
