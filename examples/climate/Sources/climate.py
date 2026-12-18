"""Local GHCN-Daily tables and station comparisons for the map and report."""

from pathlib import Path

import numpy as np
import pandas as pd
import panel as pn

from panel_flowdash import register

DATA = Path(__file__).parents[1] / "_data"


def compare(annual):
    fields = ["anomaly", "hot_days", "warm_nights", "frost_days"]
    baseline = annual[annual.year <= 1990].groupby("city")[fields].mean()
    recent = annual[annual.year >= 2011].groupby("city")[fields].mean()
    change = recent - baseline
    # A trend uses all available years, not just the two comparison periods.
    change["trend"] = {
        city: round(10 * np.polyfit(rows.year, rows.anomaly, 1)[0], 2)
        for city, rows in annual.groupby("city")
    }
    metadata = ["region", "country", "station", "name", "lat", "lon"]
    stations = annual.groupby("city")[metadata].first()
    return stations.join(change).sort_values("anomaly", ascending=False).reset_index()


@register(
    component=True,
    page=False,
    title="City temperatures",
    icon="thermostat",
    description="NOAA station records for Europe and North America with a 1961-1990 baseline.",
    tags=["source", "climate", "NOAA"],
    provides=[
        {"key": "annual", "type": "DataFrame", "label": "City years"},
        {"key": "monthly", "type": "DataFrame", "label": "City months"},
        {"key": "stations", "type": "DataFrame", "label": "Station trends and changes"},
        {"key": "summary", "type": "dict", "label": "All cities, 2011-2025 vs 1961-1990"},
    ],
)
def app(config):
    annual = pd.read_parquet(DATA / "annual.parquet")
    stations = compare(annual)
    config.annual = annual
    config.monthly = pd.read_parquet(DATA / "monthly.parquet")
    config.stations = stations
    config.summary = {
        "cities": len(stations),
        "anomaly": stations.anomaly.mean(),
        "hot_days": stations.hot_days.mean(),
        "warm_nights": stations.warm_nights.mean(),
        "fewer_frost_days": -stations.frost_days.mean(),
    }
    return pn.pane.Markdown(f"**NOAA GHCN-Daily**  \n{len(stations)} stations, 1961 to 2025")
