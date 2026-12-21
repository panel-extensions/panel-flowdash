"""Rebuild the city tables from NOAA GHCN-Daily. See README.md for coverage rules."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree

import pandas as pd
import requests

DATA = Path(__file__).parent
BUCKET = "https://noaa-ghcn-pds.s3.amazonaws.com/"
RETRIEVED = date(2026, 12, 18)


def observations(station):
    """Find the current Parquet objects. Their filenames change with each release."""
    prefix = f"parquet/by_station/STATION={station}/"
    with requests.Session() as session:
        listing = session.get(BUCKET, params={"list-type": 2, "prefix": prefix}, timeout=30)
        listing.raise_for_status()
        keys = [key.text for key in ElementTree.fromstring(listing.content).findall(".//{*}Key")]
        frames = {}
        for element in ("TMAX", "TMIN", "PRCP"):
            (key,) = [k for k in keys if k.startswith(f"{prefix}ELEMENT={element}/")]
            response = session.get(BUCKET + key, timeout=60)
            response.raise_for_status()
            frames[element] = pd.read_parquet(BytesIO(response.content))
    return frames


def clean(frame):
    good = frame.loc[frame.Q_FLAG.isna() & (frame.DATA_VALUE != -9999)]
    dates = pd.to_datetime(good.DATE, format="%Y%m%d")
    readings = good.set_index(dates).DATA_VALUE / 10
    return readings[dates.dt.year.between(1961, RETRIEVED.year - 1).to_numpy()]


def summarize(frames):
    daily = pd.DataFrame({key: clean(frame) for key, frame in frames.items()})
    paired = daily.dropna(subset=["TMAX", "TMIN"])
    temperature = (paired.TMAX + paired.TMIN) / 2
    months = temperature.groupby(temperature.index.to_period("M")).agg(["mean", "count"])
    months = months[months["count"] >= months.index.days_in_month - 3]
    coverage = months["count"].groupby(months.index.year).agg(["count", "sum"])
    years = coverage.index[(coverage["count"] == 12) & (coverage["sum"] >= 350)]
    if len(years) < 63:
        raise ValueError("Too few complete temperature years. Check the station list.")

    # Use the same years for all twelve normals and the annual mean.
    means = months.loc[months.index.year.isin(years), "mean"]
    baseline = means[means.index.year <= 1990]
    normals = baseline.groupby(baseline.index.month).mean()
    monthly = pd.DataFrame({"year": means.index.year, "month": means.index.month})
    monthly["anomaly"] = means.to_numpy() - monthly.month.map(normals)
    annual = monthly.groupby("year").anomaly.mean().to_frame()
    annual["hot_days"] = (paired.TMAX >= 30).groupby(paired.index.year).sum()
    annual["warm_nights"] = (paired.TMIN >= 20).groupby(paired.index.year).sum()
    annual["frost_days"] = (paired.TMIN < 0).groupby(paired.index.year).sum()
    annual["days"] = coverage["sum"]
    rain = daily.PRCP.dropna()
    wet = (rain >= 1).groupby(rain.index.year).sum()
    annual["wet_days"] = wet.where(rain.groupby(rain.index.year).size() >= 350).astype("Int64")
    return annual.reset_index(), monthly


def city_tables(row):
    annual, monthly = summarize(observations(row.station))
    region = "North America" if row.country == "US" else "Europe"
    return [table.assign(city=row.city, region=region) for table in (annual, monthly)]


if __name__ == "__main__":
    stations = pd.read_csv(DATA / "stations.csv")
    response = requests.get(BUCKET + "ghcnd-stations.txt", timeout=60)
    response.raise_for_status()
    locations = pd.read_fwf(
        BytesIO(response.content),
        colspecs=[(0, 11), (12, 20), (21, 30), (41, 71)],
        names=["station", "lat", "lon", "name"],
    )
    stations = stations.merge(locations, on="station", how="left", validate="one_to_one")
    if stations.isna().any().any():
        raise ValueError(
            "Missing station metadata. Check stations.csv against ghcnd-stations.txt."
        )
    with ThreadPoolExecutor(max_workers=4) as pool:
        years, months = zip(*pool.map(city_tables, stations.itertuples()), strict=True)
    annual = pd.concat(years, ignore_index=True).merge(stations, on="city", validate="many_to_one")
    monthly = pd.concat(months, ignore_index=True)
    for name, data in (("annual", annual), ("monthly", monthly)):
        data.round(4).to_parquet(DATA / f"{name}.parquet", compression="zstd", index=False)
