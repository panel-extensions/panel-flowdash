# City Climate

Was last year warm for Berlin, or just warm compared with Helsinki? **Is my city warming?** compares each station with its own 1961–1990 average. The [example project](https://github.com/panel-extensions/panel-flowdash/tree/main/examples/climate) includes NOAA records for 60 cities in Europe and North America.

From the repository root, with FlowDash installed:

```bash
pip install pyarrow
flowdash serve examples/climate
```

Open **Is my city warming?** under **Dashboards**. Choose a **Region** or a **City** and drag the **Period** slider. The cards show the average temperature difference and the average annual counts of hot days, warm nights and frost days. The map keeps its 1961–2025 trend even when you narrow the period. Zoom in and hover over a station for its rate in °C per decade.

![City Climate with a station map, annual temperature differences, hot days and warm nights, and a month-by-year heatmap](../assets/images/climate-dashboard-light.webp#only-light)
![City Climate with a station map, annual temperature differences, hot days and warm nights, and a month-by-year heatmap](../assets/images/climate-dashboard-dark.webp#only-dark)

## Read the report

Choose **More actions**, **Report**. **How much warmer have our cities got?** compares 2011–2025 with 1961–1990. The prose reads the full-sample figures from the source. Pick a city to see how its charts compare.

![The report compares two periods and shows annual temperature differences against the same baseline](../assets/images/climate-report-light.webp#only-light)
![The report compares two periods and shows annual temperature differences against the same baseline](../assets/images/climate-report-dark.webp#only-dark)

## What it shows

The [dashboard YAML](https://github.com/panel-extensions/panel-flowdash/blob/main/examples/climate/_dashboards/city-climate.yaml) uses [global filters](../how-to/filter-dashboards.md), built-in views and a [report with live values](../reference/dashboard-yaml.md#report). Try changing the frost card to count wet days: replace `column: frost_days` with `column: wet_days` and update the label and caption. A wet day has at least 1 mm of precipitation.

The observations come from [NOAA GHCN-Daily](https://registry.opendata.aws/noaa-ghcn/) (CC0), the city list from [GeoNames](https://www.geonames.org/) (CC BY 4.0). Each city has one station, sometimes at an airport. Station moves, instruments and urban growth can affect the readings. See the [data notes](https://github.com/panel-extensions/panel-flowdash/blob/main/examples/climate/_data/README.md) for coverage and the calculation. The map loads its basemap online.
