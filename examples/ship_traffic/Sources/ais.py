"""NOAA Marine Cadastre AIS positions, port windows and port calls around the Key Bridge collapse."""

import os
from pathlib import Path

import duckdb
import pandas as pd
import panel as pn

from panel_flowdash import register, share_data

DATA = Path(__file__).parents[1] / "_data"
COLLAPSE = pd.Timestamp("2024-03-26")
BALTIMORE = {"west": -76.65, "south": 39.05, "east": -76.25, "north": 39.32}
# The Key Bridge crossed the Patapsco here: berths lie to the west, anchorages to the east.
BRIDGE_LON = -76.528
COMMERCIAL = ("Cargo", "Tanker")
GROUPS = ("Cargo", "Tanker", "Passenger", "Tug and tow", "Fishing", "Pleasure", "Other", "Unknown")
# An ENUM arrives as one byte a row and fixes the legend's order and colours.
VESSEL = f"vessel::ENUM{GROUPS!r} AS vessel"
# The scale demo reads every downloaded day; without them the committed three-day sample.
FULL = Path(os.environ.get("SHIP_TRAFFIC_DATA") or DATA / "full")

_COLUMNS = f"""
    lon, lat, date, {VESSEL}, vessel_id, sog,
    CASE WHEN sog >= 1 AND sog <= 40 THEN sog END AS speed,
    (sog >= 1)::TINYINT AS under_way
"""


def position_files():
    """Every downloaded day, or the committed sample when nothing has been downloaded."""
    files = sorted(FULL.glob("positions-*.parquet"))
    return files or [DATA / "positions.parquet"]


def relations(connection):
    files = [str(path) for path in position_files()]
    full = files[0] != str(DATA / "positions.parquet")
    # Views keep file paths out of the SQL text. Keep the source order: it groups points
    # into one-degree cells, so a brushed region reads only the row groups it touches.
    connection.read_parquet(files).to_view("ais_positions")
    positions = connection.sql(f"SELECT {_COLUMNS} FROM ais_positions")
    if full:
        box = BALTIMORE
        harbour = connection.sql(
            f"""SELECT lon, lat, date, {VESSEL}, vessel_id, sog,
                (CASE WHEN date < DATE '{COLLAPSE.date()}' THEN 'Before' ELSE 'After' END)
                    ::ENUM('Before', 'After') AS period
                FROM ais_positions
                WHERE lon BETWEEN {box["west"]} AND {box["east"]}
                AND lat BETWEEN {box["south"]} AND {box["north"]}"""
        )
    else:
        connection.read_parquet(str(DATA / "baltimore.parquet")).to_view("ais_harbour")
        harbour = connection.sql(
            f"""SELECT lon, lat, date, {VESSEL}, vessel_id, sog,
                period::ENUM('Before', 'After') AS period
                FROM ais_harbour"""
        )
        files.append(str(DATA / "baltimore.parquet"))
    # Every visitor sees the same rows, so their maps share one copy, rebuilt when a file changes.
    stats = {f: Path(f).stat() for f in files}
    version = tuple((f, s.st_mtime_ns, s.st_size) for f, s in stats.items())
    share_data(positions, ("ship_traffic.positions", version))
    share_data(harbour, ("ship_traffic.harbour", version))
    return positions, harbour, full


def port_summary(daily, calls):
    """Mean commercial vessels a day before and after the collapse, and each port's change."""
    commercial = daily[daily.vessel.isin(COMMERCIAL)]
    per_day = commercial.groupby(["port", "period", "date"]).vessels.sum()
    means = per_day.groupby(["port", "period"]).mean().unstack()[["Before", "After"]]
    means["change"] = means.After - means.Before
    means["percent"] = 100 * means.change / means.Before
    stays = calls[calls.vessel.isin(COMMERCIAL)].groupby("port")
    means["calls"] = stays.size()
    means["median_hours"] = stays.hours.median()
    return means.round(1).reset_index().sort_values("change", ascending=False)


def above_bridge(harbour):
    """Share of commercial reports after the collapse from above the bridge, at 76.528 W."""
    after = harbour[(harbour.period == "After") & harbour.vessel.isin(COMMERCIAL)]
    return float((after.lon < BRIDGE_LON).mean())


def headline(daily, ports, full_positions, upstream):
    national = daily[daily.port == "All US waters"]
    baltimore = ports.set_index("port").loc["Baltimore"]
    gained = ports[ports.port != "Baltimore"].iloc[0]
    return {
        "days": national.date.nunique(),
        "positions": int(national.positions.sum()),
        "vessels_per_day": national.groupby("date").vessels.sum().mean(),
        "baltimore_before": baltimore.Before,
        "baltimore_after": baltimore.After,
        "baltimore_percent": baltimore.percent,
        "gained_port": gained.port,
        "gained": gained.change,
        "full_positions": full_positions,
        "baltimore_upstream": upstream,
    }


@register(
    component=True,
    page=False,
    title="US ship traffic",
    icon="directions_boat",
    description="AIS positions in US waters from NOAA Marine Cadastre, 11 March to 9 April 2024.",
    tags=["source", "AIS", "NOAA", "ships"],
    provides=[
        {"key": "positions", "type": "DataFrame", "label": "Ship positions"},
        {"key": "baltimore", "type": "DataFrame", "label": "Baltimore harbour positions"},
        {"key": "daily", "type": "DataFrame", "label": "Vessels per day and port"},
        {"key": "calls", "type": "DataFrame", "label": "Port calls"},
        {"key": "ports", "type": "DataFrame", "label": "Ports before and after the collapse"},
        {"key": "summary", "type": "dict", "label": "Key numbers for the report"},
    ],
)
def app(config):
    connection = duckdb.connect()
    positions, harbour, full = relations(connection)
    daily = pd.read_parquet(DATA / "daily.parquet")
    calls = pd.read_parquet(DATA / "visits.parquet")
    ports = port_summary(daily[daily.port != "All US waters"], calls).merge(
        pd.read_csv(DATA / "ports.csv"), on="port", how="left"
    )
    ports["lon"] = (ports.west + ports.east) / 2
    ports["lat"] = (ports.south + ports.north) / 2
    # deck.gl expressions cannot call Math.sqrt: size the markers by area here.
    ports["radius"] = (6 + ports.calls.fillna(0) ** 0.5 * 0.8).round(1)
    config.positions = positions
    config.baltimore = harbour
    config.daily = daily
    config.calls = calls
    config.ports = ports.drop(columns=["west", "south", "east", "north"])
    # The committed harbour table is the full month at 10-minute steps, enough for a share.
    upstream = above_bridge(pd.read_parquet(DATA / "baltimore.parquet"))
    config.summary = headline(daily, ports, full, upstream)
    scope = "every downloaded day" if full else "the three-day sample"
    return pn.ui.Markdown(f"**NOAA Marine Cadastre AIS**  \nPositions from {scope}")
