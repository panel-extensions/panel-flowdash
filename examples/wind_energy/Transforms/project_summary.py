"""Collapse turbines into one row per wind project."""

import pandas as pd
import panel as pn
import param

from panel_flowdash import register
from panel_flowdash._output_cache import cached_output

_PROJECT_KEYS = ["p_name", "t_state"]


def _project_mode(df: pd.DataFrame, column: str) -> pd.Series:
    counts = df.groupby([*_PROJECT_KEYS, column], sort=False, observed=True).size()
    if counts.empty:
        # Let pandas infer the same null dtype as a reduction returning only NA.
        return df.groupby(_PROJECT_KEYS, sort=False, observed=True)[column].agg(lambda _: pd.NA)
    # Match Series.mode().iat[0]: ignore nulls and break ties alphabetically.
    ranked = counts.reset_index(name="count").sort_values(
        ["count", column], ascending=[False, True]
    )
    return ranked.drop_duplicates(_PROJECT_KEYS).set_index(_PROJECT_KEYS)[column]


def _capacity_mw(kw: pd.Series) -> pd.Series:
    return (kw.astype(float) / 1000).round(1)


@cached_output
def summarize_projects(df: pd.DataFrame) -> pd.DataFrame:
    """Return one row per project, largest first."""
    if df is None or df.empty:
        return pd.DataFrame(
            columns=[
                "project",
                "state",
                "county",
                "year",
                "turbines",
                "capacity_mw",
                "manufacturer",
                "model",
            ]
        )
    grouped = df.groupby(_PROJECT_KEYS, sort=False, observed=True)
    projects = grouped.agg(
        county=("t_county", "first"),
        year=("p_year", "min"),
        turbines=("case_id", "size"),
        capacity_kw=("t_cap", "sum"),
    )
    projects["manufacturer"] = _project_mode(df, "t_manu")
    projects["model"] = _project_mode(df, "t_model")
    projects["capacity_mw"] = _capacity_mw(projects.pop("capacity_kw"))
    projects = projects.reset_index().rename(columns={"p_name": "project", "t_state": "state"})
    columns = [
        "project",
        "state",
        "county",
        "year",
        "turbines",
        "capacity_mw",
        "manufacturer",
        "model",
    ]
    return projects[columns].sort_values("capacity_mw", ascending=False, ignore_index=True)


@register(
    component=True,
    page=False,
    title="Project Summary",
    icon="table_rows",
    description="One row per wind project: location, first year, turbine count, capacity and main model.",
    tags=["transform", "aggregate"],
    default_size={"width": 360, "height": 120},
)
class app(pn.viewable.Viewer):
    turbines = param.DataFrame(default=None, allow_None=True)

    @param.output(param.DataFrame)
    @param.depends("turbines")
    def projects(self):
        return None if self.turbines is None else summarize_projects(self.turbines)

    def _summary(self, turbines):
        if turbines is None:
            return "Waiting for turbines"
        if turbines.empty:
            return "**0** projects, **0 MW**"
        kw = turbines.groupby(_PROJECT_KEYS, sort=False, observed=True)["t_cap"].sum()
        capacities = _capacity_mw(kw).sort_values(ascending=False)
        return f"**{len(capacities):,}** projects, **{capacities.sum():,.0f} MW**"

    def __panel__(self):
        return pn.Column(
            pn.ui.Typography("Projects", variant="subtitle2", margin=(4, 10, 0, 10)),
            pn.pane.Markdown(pn.bind(self._summary, self.param.turbines), margin=(0, 10)),
        )
