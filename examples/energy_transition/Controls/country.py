"""Pick one country; the options are the countries of the data it is given."""

import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash import register


@register(
    component=True,
    page=False,
    sidebar=True,
    title="Country",
    icon="flag",
    description="Pick one country by name. Publishes its ISO code.",
    tags=["widget", "filter"],
    config=["initial_country"],
    default_size={"width": 300, "height": 90},
)
class app(Viewer):
    countries = param.DataFrame(default=None, allow_None=True, doc="Countries to offer.")

    initial_country = param.String(
        default="DEU", doc="ISO code of the country picked when the dashboard opens."
    )

    country = param.Selector(
        default=None,
        objects=[],
        allow_None=True,
        metadata={"flowdash": {"output": True, "label": "Country"}},
    )

    def __init__(self, **params):
        super().__init__(**params)
        self._update_options()

    @param.depends("countries", watch=True)
    def _update_options(self):
        df = self.countries
        if df is None or "iso_code" not in df:
            options = {}
        else:
            pairs = df[["country", "iso_code"]].drop_duplicates().sort_values("country")
            options = dict(zip(pairs["country"], pairs["iso_code"], strict=True))
        self._options = options
        self.param.country.objects = options
        if self.country not in options.values():
            self.country = (
                self.initial_country if self.initial_country in options.values() else None
            )

    @param.depends("initial_country", watch=True)
    def _apply_initial(self):
        if self.initial_country in self._options.values():
            self.country = self.initial_country

    def __panel__(self):
        return pmui.Select.from_param(
            self.param.country, label="Country", searchable=True, sizing_mode="stretch_width"
        )
