"""Keeps the rows of one country: a Filter node driven by a picker."""

import panel as pn
import panel_material_ui as pmui
import param

from panel_flowdash import register


@register(
    component=True,
    page=False,
    title="Pick Country",
    icon="filter_alt",
    description="Keeps the rows of the country given by ISO code, e.g. from the Country picker.",
    tags=["transform", "filter"],
    provides=[{"key": "rows", "type": "CountryYears", "label": "Rows"}],
    default_size={"width": 320, "height": 120},
)
class app(pn.viewable.Viewer):
    countries = param.DataFrame(default=None, allow_None=True, doc="Country rows.")

    country = param.String(default=None, allow_None=True, doc="ISO code of the country to keep.")

    @param.output(param.DataFrame)
    @param.depends("countries", "country")
    def rows(self):
        if self.countries is None:
            return None
        if not self.country:
            return self.countries.iloc[0:0]
        return self.countries[self.countries["iso_code"] == self.country].reset_index(drop=True)

    def __panel__(self):
        return pn.Column(
            pmui.Typography("Pick country", variant="subtitle2", margin=(4, 10, 0, 10)),
            pn.pane.Markdown(
                pn.bind(
                    lambda df, country: (
                        "Waiting for countries"
                        if df is None
                        else f"Keeps **{country or 'no country'}**"
                    ),
                    self.param.countries,
                    self.param.country,
                ),
                margin=(0, 10),
            ),
            sizing_mode="stretch_width",
        )
