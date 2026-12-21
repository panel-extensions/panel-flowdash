# Energy Transition Tracker

A FlowDash project for following the energy transition country by country: who
emits the most CO₂, who is cutting it, and how clean each country's electricity
is. It is built on Our World in Data's CO₂ and energy datasets, 223 countries
from 1990 to 2024, and runs offline: the data ships with the example.

The story: a climate desk or a sustainability team opens **Global Overview** to
see this year's headline numbers, the map and the ranking, and clicks countries
to compare their trends and electricity mix. They read the same numbers as a
document in the **Report** view and export it to HTML or Word for a briefing.
For one country they open **Country Profile**, made from the project's own
dashboard template. **Clean Electricity** was built by the assistant from one
request, and anyone can ask a question in **Ask** and add the answer to the
dashboard.

## Run it

```bash
flowdash serve examples/energy_transition
```

On first start the dashboards in `_dashboards/` are imported into the
project's store, owned by the account running the server; a dashboard already
in the store is left alone, so your edits survive restarts. Set `ENERGY_DB`
to keep the database elsewhere, and delete it to start over.

The assistant and Ask use OpenRouter, as `flowdash.yaml` configures. Install
the agent extra and set the key before serving:

```bash
pip install "panel-flowdash[agent]" "pydantic-ai-slim[openrouter]"
export OPENROUTER_API_KEY=...
```

Report exports need `pip install 'panel-flowdash[export]'` (charts through
vl-convert, Word through python-docx).

## The dashboards

**Global Overview** opens on 2023. The Year and Metric controls in the bar above
the tiles drive everything: four KPIs with the change from the year before, a world map
and a ranking coloured and sorted by the metric, and a table of the largest
CO₂ cuts since 2010. Click countries on the map (shift-click for several) and
the trend chart narrows to them; click bars in the ranking and the electricity
mix narrows to those countries. The Continent filter in the same bar filters
every view whose data has a continent. The dashboard has two parameters,
`first_year` and `year`, and an authored report whose prose is filled from
the tables, including a `#each` list of the five largest cuts.

**Country Profile** picks one country in the bar above the tiles and shows its CO₂ per
person, low-carbon share and carbon intensity, its electricity generation by
source, the trend and its rows. It was created from the *Country profile*
template in `templates/` through **New dashboard**, binding the data to
*Country Energy & CO₂* and the headline metric to `co2_per_capita`. Create
another one for a different metric the same way.

**Clean Electricity** was built live by the assistant from this request:
"Build a new dashboard called Clean Electricity: a year slider, a world map
coloured by the low-carbon share of electricity in that year, a ranking of
the countries with the lowest carbon intensity of electricity, and the
electricity mix of the whole world over time as shares. Group the nodes on
the canvas." Its turn, with the question and the changes, is kept in the
dashboard file.

## What to look at

| Feature | Where |
| --- | --- |
| Seeded dashboards in the YAML format | `_dashboards/*.yaml`, imported by `seed_dashboards` in `__init__.py` |
| A project dashboard template | `templates/country-profile.yaml`, offered under **New dashboard** beside the package's templates |
| Project file with admin settings | `flowdash.yaml`: general, theme (colour, font, title, logo), ai (OpenRouter model and monthly limit), permissions and components |
| Global filter bar | *Continent* on Global Overview |
| Filter nodes | *Filter by selection* (twice) on Global Overview, *Pick Country* on Country Profile |
| Selection linking | Map clicks narrow the trend; ranking clicks narrow the electricity mix |
| Parameters | `first_year` and `year` on Global Overview |
| Report with live prose | Global Overview's **Report** view: `{{ totals_now.totals.co2:,.0f }}` and a `{{#each changes.changes limit=5}}` list |
| Report export | **Report**, **Export...**, then HTML or Word |
| KPIs through edge transforms | Each KPI reads a column of a table and its last value; the reference is the year before |
| Map | *World Map*, a Vega-Lite choropleth of Natural Earth outlines |
| Groups on the canvas | Four groups on Global Overview, two on Country Profile, one made by the assistant |
| Custom components with `__export__` | *World Map*, *Trend*, *Ranking*, *Electricity Mix* and *Country Table* export themselves as static charts and tables |
| `__flowdash_provenance__` | *Country Energy & CO₂* labels the views downstream "Our World in Data"; *Change Between Years* names the metric and years |
| Custom port type | `CountryYears`, registered in `__init__.py` |
| Component permissions | Only the `analysts` group may place *Country Table*. Locally you are in it; set `ENERGY_ANALYSTS` to a comma-separated list of users (empty for nobody) to see it locked |
| Ask and the assistant | **Ask** on any dashboard, the **Assistant** on the launcher and in edit mode |
| A page | *About the Data* in `Explore/` |
| Phone layout | Each dashboard has a layout for screens under 768 px |

## Layout

```
energy_transition/
    __init__.py         port type, dashboard seeding, analysts group
    flowdash.yaml       project file
    logo.svg
    _energy/            shared data loading, metric definitions and chart helpers
    Sources/            Country Energy & CO₂
    Controls/           Year, Metric, Country (controls in the bar above the tiles)
    Transforms/         Year Snapshot, Totals per Year, Change Between Years, Pick Country
    Views/              World Map, Ranking, Trend, Electricity Mix, Country Table
    Explore/            About the Data (page)
    templates/          the Country profile dashboard template
    _dashboards/        dashboards imported on first start
    _data/              the bundled data and fetch_data.py
```

## Data

`_data/countries.csv.gz` (350 KB) has one row per country and year, 1990 to
2024, with 26 columns. `_data/world.geojson.gz` (50 KB) has the country
outlines. `python examples/energy_transition/_data/fetch_data.py` downloads
the sources and rebuilds both.

The bundled files were retrieved on 28 November 2026, when the `master`
branches of owid/co2-data and owid/energy-data were at `22d9a01321` and
`f8de88a4f6`. The script downloads the latest data, so a rerun changes the
figures, and the tests, which check values from this snapshot, need updating
with it.

**Our World in Data, CO₂ and greenhouse gas emissions.**
<https://github.com/owid/co2-data>. Emissions by country and fuel, population
and GDP, from the Global Carbon Budget and other sources. CC BY 4.0.

**Our World in Data, energy.** <https://github.com/owid/energy-data>. Primary
energy, electricity generation by source and the carbon intensity of
electricity, from the Energy Institute's Statistical Review of World Energy and
Ember. CC BY 4.0.

**Our World in Data, continents.**
<https://ourworldindata.org/grapher/continents-according-to-our-world-in-data>.
CC BY 4.0.

**Natural Earth, 1:110m admin-0 countries.**
<https://www.naturalearthdata.com>. Public domain. Antarctica is left out and
coordinates are rounded to two decimals.

Country totals leave out international aviation and shipping, which no
country reports, so they add up to a little less than OWID's world figure. GDP
ends in 2022.
