"""One row per country for the chosen year, plus the year before for comparisons."""

import panel as pn
import panel_material_ui as pmui
import param
from _energy import FIRST_YEAR, LAST_YEAR

from panel_flowdash import register


@register(
    component=True,
    page=False,
    title="Year Snapshot",
    icon="calendar_month",
    description="Keeps the rows of one year: one row per country. Also gives the year before, to compare against.",
    tags=["transform"],
    provides=[
        {"key": "snapshot", "type": "CountryYears", "label": "Snapshot"},
        {"key": "previous", "type": "CountryYears", "label": "Year before"},
    ],
    default_size={"width": 320, "height": 120},
)
class app(pn.viewable.Viewer):
    countries = param.DataFrame(
        default=None, allow_None=True, doc="Country rows over several years."
    )

    year = param.Integer(default=2023, bounds=(FIRST_YEAR, LAST_YEAR), doc="The year to keep.")

    def _rows(self, year):
        df = self.countries
        if df is None:
            return None
        return df[df["year"] == year].reset_index(drop=True)

    @param.output(param.DataFrame)
    @param.depends("countries", "year")
    def snapshot(self):
        return self._rows(self.year)

    @param.output(param.DataFrame)
    @param.depends("countries", "year")
    def previous(self):
        return self._rows(self.year - 1)

    def __panel__(self):
        return pn.Column(
            pmui.Typography("Year snapshot", variant="subtitle2", margin=(4, 10, 0, 10)),
            pn.pane.Markdown(
                pn.bind(
                    lambda df, year: (
                        "Waiting for countries"
                        if df is None
                        else f"**{(df['year'] == year).sum():,}** countries in **{year}**"
                    ),
                    self.param.countries,
                    self.param.year,
                ),
                margin=(0, 10),
            ),
            sizing_mode="stretch_width",
        )
