# Energy Transition Tracker

A project for following the energy transition country by country: who emits the
most CO₂, who is cutting it, and how clean each country's electricity is. It is
built on Our World in Data's CO₂ and energy datasets, 223 countries from 1990 to
2024, lives in
[`examples/energy_transition`](https://github.com/panel-extensions/panel-flowdash/tree/main/examples/energy_transition)
and includes the data. From the [repository root](index.md):

```bash
flowdash serve examples/energy_transition --address 127.0.0.1
```

The dashboards need no model. The assistant and Ask use OpenRouter, as the
project's `flowdash.yaml` configures, so for them install
`pip install "panel-flowdash[agent]" "pydantic-ai-slim[openrouter]"` and set
`OPENROUTER_API_KEY` before serving.

![Global Overview with a world map and country ranking](../assets/images/landing/hero-light.webp#only-light)
![Global Overview with a world map and country ranking](../assets/images/landing/hero-dark.webp#only-dark)

The launcher lists three dashboards, imported into the project's store on first
start:

- **Global Overview**: four KPIs with the change from the year before, a world map
  and a ranking for the year and metric picked in the bar above the tiles, and the largest CO₂
  cuts since 2010. Clicking countries on the map narrows the trend chart, clicking
  bars in the ranking narrows the electricity mix, and a Continent filter above the
  tiles filters every view. Its report fills its prose from the tables.
- **Country Profile**: one country's CO₂ per person, low-carbon share, carbon
  intensity, electricity mix and trend, created from the project's own
  *Country profile* dashboard template.
- **Clean Electricity**: built by the assistant from one request, with the turn
  that built it kept in the dashboard file.

A page, *About the Data*, sits next to them.

On **Global Overview**, open **More actions** and choose **Create report from this dashboard**. Confirm with **Create report**, then choose **Done**. Change the year to update the figures in the opening paragraph.

![Global Overview report with live figures](../assets/images/landing/report-light.webp#only-light)
![Global Overview report with live figures](../assets/images/landing/report-dark.webp#only-dark)

## What it shows

| Feature | Where in the example | How-to |
| --- | --- | --- |
| Seeded dashboards | `_dashboards/*.yaml`, imported with `dashboard_from_yaml` in `__init__.py` | [Dashboard YAML](../reference/dashboard-yaml.md#loading-a-file) |
| Project file | `flowdash.yaml`: general, theme, ai, permissions and components | [Project file](../reference/project-file.md) |
| A dashboard template | `templates/country-profile.yaml`, offered under **New dashboard** | [Enable the agent](../how-to/enable-the-agent.md#start-a-new-dashboard) |
| Global filters and Filter nodes | *Continent* on Global Overview; *Filter by selection* and *Pick Country* | [Filter dashboards](../how-to/filter-dashboards.md#global-filters) |
| Selection linking | *World Map* and *Ranking* give selection outputs | [Link selections](../how-to/link-selections.md#give-a-component-a-selection-output) |
| Parameters and groups | `first_year` and `year`; four groups on Global Overview's canvas | [Dashboard YAML](../reference/dashboard-yaml.md#parameters) |
| Report with live prose | `{{ totals_now.totals.co2:,.0f }}` and a `{{#each changes.changes limit=5}}` list, exported to HTML or Word | [Enable the agent](../how-to/enable-the-agent.md#report) |
| `__export__` | *World Map*, *Trend*, *Ranking*, *Electricity Mix* and *Country Table* | [Register components](../how-to/register-components.md#exporting-a-component-in-a-report) |
| `__flowdash_provenance__` | *Country Energy & CO₂* and *Change Between Years* | [Node actions and provenance](../how-to/node-actions.md#3-report-provenance) |
| Port types | `CountryYears` registered as a DataFrame subtype | [Define ports](../how-to/define-ports.md#registering-your-own-types) |
| Component permissions | *Country Table* is limited to the `analysts` group | [Manage permissions](../how-to/manage-permissions.md#restricting-components) |
| Ask and the assistant | **Ask** in **Explore** mode for questions or **Edit** mode for changes | [Enable the agent](../how-to/enable-the-agent.md#ask-and-explore) |

The example's README tells the story behind each dashboard, lists the files
behind each feature and the sources, licenses and retrieval date of the data.
