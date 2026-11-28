"""A page describing the bundled data, its sources and licences."""

import panel as pn
import panel_material_ui as pmui
from _energy import METRICS, load_countries

from panel_flowdash import register

TEXT = """
Every dashboard in this project reads one table: a row per country and year from
1990 to 2024, {rows:,} rows for {countries} countries. It ships with the example,
so the project runs offline; `_data/fetch_data.py` rebuilds it from the sources.

**Our World in Data, CO₂ and greenhouse gas emissions.** Emissions per country and
fuel, population and GDP, compiled by Our World in Data from the Global Carbon
Budget and other sources. CC BY 4.0.
[github.com/owid/co2-data](https://github.com/owid/co2-data)

**Our World in Data, energy.** Primary energy, electricity generation by source and
the carbon intensity of electricity, from the Energy Institute's Statistical Review
of World Energy and Ember. CC BY 4.0.
[github.com/owid/energy-data](https://github.com/owid/energy-data)

**Continents** from Our World in Data's regions (CC BY 4.0) and **country outlines**
from Natural Earth's 1:110m admin-0 countries (public domain,
[naturalearthdata.com](https://www.naturalearthdata.com)).

Country totals leave out international aviation and shipping, which no country
reports, so they add up to a little less than OWID's world figure. GDP ends in 2022.
"""


@register(
    page=True,
    title="About the Data",
    icon="info",
    description="Sources, licences and the metrics.",
)
def app():
    df = load_countries()
    glossary = "| Column | Metric | Unit |\n| --- | --- | --- |\n" + "\n".join(
        f"| `{key}` | {m.label} | {m.unit} |" for key, m in METRICS.items()
    )
    return pmui.Container(
        pmui.Typography("About the data", variant="h4", margin=(16, 0, 8, 0)),
        pn.pane.Markdown(
            TEXT.format(rows=len(df), countries=df["iso_code"].nunique()),
            sizing_mode="stretch_width",
        ),
        pmui.Typography("Metrics", variant="h6", margin=(16, 0, 4, 0)),
        pn.pane.Markdown(glossary, sizing_mode="stretch_width"),
        width_option="md",
    )
