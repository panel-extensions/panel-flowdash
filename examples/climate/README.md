# City Climate

How did summers change in Berlin? Do warmer years in Phoenix also bring more nights above 20 °C? This project compares 60 stations in Europe and the US using NOAA GHCN-Daily observations from 1961 through 2025.

## Run it

From the repository root, with FlowDash installed:

```bash
pip install pyarrow
flowdash serve examples/climate
```

The data ships with the example. The deck.gl basemap needs an internet connection and WebGL. Neither the dashboard nor the report needs a model or API key.

Open **Is my city warming?** under **Dashboards**. Choose **Berlin** in **City**, then narrow **Period** to 2024. The temperature card reads **+2.86 °C** relative to Berlin's 1961–1990 mean. There were 20 days with highs of at least 30 °C and four nights when the temperature stayed at or above 20 °C.

Clear **City** and try **Region**. The four cards average the selected station-years. Each annual bar, point on a line and square in the monthly chart averages stations with readings for that date. A missing year isn't a zero. The map follows the city and region filters but always shows the linear trend over the full record in °C per decade. Zoom in and hover over a dot to see the station.

Under **More actions**, choose **Report** to open **How much warmer have our cities got?**. The text compares 2011–2025 with 1961–1990, weighting each station equally. The charts follow the report's filters so you can compare a city with the full sample.

## How it works

- `__init__.py` imports `_dashboards/city-climate.yaml` on first start. Later starts keep your edits in `assets.db`. Set `CLIMATE_DB` to a different path for a fresh copy. It also offers starter questions for Ask.
- `Sources/climate.py` reads the two local Parquet tables and computes station trends and the report comparisons. The trend is the least-squares slope against year, multiplied by ten.
- The YAML connects that source to built-in KPI, Heading, DeckGL and VegaLite components. It also defines the phone layout, global filters and report. The text reads numbers from `{{ climate.summary.anomaly:.2f }}` and lists the three largest changes with `{{#each climate.stations limit=3}}`.
- [Data and licences](_data/README.md) describes the NOAA and GeoNames sources, missing days and how to rebuild the snapshot. These are unadjusted station readings, not estimates of citywide or continental warming.
