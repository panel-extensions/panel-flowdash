"""Narrow the turbine table to a state and a range of commissioning years."""

import panel as pn
import param

from panel_flowdash import cached_output, register

from ..Controls.year_range import FIRST_YEAR, LAST_YEAR


def _mask(df, state, years):
    mask = None
    if state and state != "All":
        mask = df["t_state"] == state
    if years is not None:
        in_range = df["p_year"].between(*years).fillna(False)
        mask = in_range if mask is None else mask & in_range
    return mask


def _filter(df, state, years):
    return df[_mask(df, state, years)]


_cached_filter = cached_output(_filter)


@register(
    component=True,
    page=False,
    title="Filter Turbines",
    icon="filter_alt",
    description="Keeps the turbines in one state and commissioning-year range; unset inputs keep everything.",
    tags=["transform", "filter"],
    requires=[
        {"key": "turbines", "type": "Turbines", "label": "Turbines"},
        {"key": "state", "type": "str", "label": "State", "required": False},
        {"key": "years", "type": "tuple", "label": "Years", "required": False},
    ],
    provides=[{"key": "filtered", "type": "Turbines", "label": "Filtered"}],
    default_size={"width": 360, "height": 120},
)
class app(pn.viewable.Viewer):
    turbines = param.DataFrame(default=None, allow_None=True)
    state = param.String(default="All", allow_None=True)
    years = param.Range(default=None, allow_None=True)

    filtered = param.DataFrame(default=None, metadata={"flowdash": {"output": True}})

    @param.depends("turbines", "state", "years", watch=True, on_init=True)
    def _update_filtered(self):
        df = self.turbines
        if df is None or (self.years is None and (not self.state or self.state == "All")):
            self.filtered = df
        elif self.years is not None and self.years != (FIRST_YEAR, LAST_YEAR):
            self.filtered = _filter(df, self.state, self.years)
        else:
            # Reuse the opening selections, not a full snapshot for each slider position.
            self.filtered = _cached_filter(df, self.state, self.years)

    def _summary(self, filtered):
        if filtered is None:
            return "Waiting for turbines"
        state, years = self.state, self.years
        where = "all states" if not state or state == "All" else state
        span = f", {years[0]:.0f} to {years[1]:.0f}" if years else ""
        return f"**{len(filtered):,}** of {len(self.turbines):,} turbines ({where}{span})"

    def __panel__(self):
        return pn.ui.Column(
            pn.ui.Typography("Filter", variant="subtitle2", margin=(4, 10, 0, 10)),
            pn.ui.Markdown(pn.bind(self._summary, self.param.filtered), margin=(0, 10)),
        )
