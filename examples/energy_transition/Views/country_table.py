"""The rows it is given as a sortable table with readable column names."""

import panel as pn
import param
from _energy import METRICS, heading, is_empty, message

from panel_flowdash import register

DEFAULT_COLUMNS = [
    "country",
    "continent",
    "year",
    "co2",
    "co2_per_capita",
    "low_carbon_share_elec",
    "carbon_intensity_elec",
]
NAMES = {
    "country": "Country",
    "continent": "Continent",
    "year": "Year",
    "population": "Population",
    "gdp_bn": "GDP (bn $)",
}
NAMES.update(
    {"before": "Before", "after": "After", "change": "Change", "change_pct": "Change (%)"}
)
NAMES.update({key: f"{m.label} ({m.unit})" for key, m in METRICS.items()})


@register(
    component=True,
    page=False,
    title="Country Table",
    icon="table_rows",
    description="The countries it is given as a sortable, paginated table of the chosen columns.",
    tags=["view", "table"],
    config=["columns", "title"],
    requires=[{"key": "rows", "type": "DataFrame", "label": "Rows", "required": True}],
    extensions=["tabulator"],
    default_size={"width": 760, "height": 380},
    min_size={"width": 320, "height": 220},
)
class app(pn.viewable.Viewer):
    rows = param.DataFrame(default=None, allow_None=True)

    columns = param.List(
        default=DEFAULT_COLUMNS, item_type=str, doc="The columns to show, in order."
    )

    title = param.String(default="Countries", doc="Heading.")

    def __init__(self, **params):
        super().__init__(**params)
        self._table = pn.widgets.Tabulator(
            pn.bind(self._frame, self.param.rows, self.param.columns),
            disabled=True,
            show_index=False,
            pagination="local",
            page_size=12,
            sizing_mode="stretch_both",
            min_height=160,
            margin=(0, 10, 10, 10),
            layout="fit_data_stretch",
            visible=pn.bind(lambda df: not is_empty(df), self.param.rows),
        )

    def _frame(self, df, columns):
        if is_empty(df):
            return None
        keep = [c for c in columns if c in df] or list(df.columns)
        return df[keep].rename(columns=NAMES)

    def _caption(self, df):
        return "" if df is None else f"{len(df):,} rows"

    def __export__(self, ctx):
        frame = self._frame(self.rows, self.columns)
        return None if frame is None else ctx.table(frame, caption=self.title)

    def __panel__(self):
        return pn.Column(
            heading(self.param.title, pn.bind(self._caption, self.param.rows)),
            self._table,
            message("No rows yet.", visible=pn.bind(is_empty, self.param.rows)),
            sizing_mode="stretch_both",
        )
