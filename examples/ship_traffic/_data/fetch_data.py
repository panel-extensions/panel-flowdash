"""Download NOAA Marine Cadastre AIS days and derive the ship traffic tables. See README.md.

    python examples/ship_traffic/_data/fetch_data.py            # 30 days, about 230M positions
    python examples/ship_traffic/_data/fetch_data.py --days 4   # a quick look around the collapse

Each day is downloaded (about 240 MB), reduced to a compact positions file (about 45 MB) and the
download deleted, so the full month needs about 1.3 GB of disk at the end and 250 MB more while it
runs. Interrupted downloads resume, and days already reduced are skipped. With every day of the
default window present, the script also rewrites the small tables committed with the example.
"""

import argparse
import shutil
import sys
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

DATA = Path(__file__).parent
FULL = DATA / "full"
URL = "https://ocmgeodatastor1.blob.core.windows.net/marinecadastre/ais2024/ais-{day}.parquet"
COLLAPSE = date(2024, 3, 26)
DAYS = 30
GROUPS = [
    "Cargo",
    "Tanker",
    "Passenger",
    "Tug and tow",
    "Fishing",
    "Pleasure",
    "Other",
    "Unknown",
]
VESSEL = pd.CategoricalDtype(GROUPS)
# The committed national sample: one position per vessel an hour over three days.
SAMPLE_DAYS = [date(2024, 3, 25), date(2024, 3, 26), date(2024, 3, 27)]
SAMPLE_EVERY = "1h"
# The committed Baltimore sample: the harbour and its approaches every 10 minutes.
BALTIMORE = {"west": -76.65, "south": 39.05, "east": -76.25, "north": 39.32}
BALTIMORE_EVERY = "10min"
# A ship under 1 knot is moored, anchored or drifting.
UNDER_WAY = 1.0
# A port call is a stay of at least this long. Shorter stays are mostly passing traffic.
CALL_HOURS = 2.0
# Leaving the port window for longer than this ends a stay.
CALL_GAP = "3h"


def window(days=DAYS):
    """Days centred on the Francis Scott Key Bridge collapse, the earlier half before it."""
    start = COLLAPSE - timedelta(days=days // 2)
    return [start + timedelta(days=i) for i in range(days)]


def vessel_group(codes):
    """Map AIS ship type codes to the groups the dashboards colour by."""
    codes = pd.Series(codes, dtype="Float64").fillna(0).astype(int).to_numpy()
    group = np.full(len(codes), "Other", dtype=object)
    group[(codes >= 70) & (codes <= 79)] = "Cargo"
    group[(codes >= 80) & (codes <= 89)] = "Tanker"
    group[(codes >= 60) & (codes <= 69)] = "Passenger"
    group[np.isin(codes, [31, 32, 52])] = "Tug and tow"
    group[codes == 30] = "Fishing"
    group[np.isin(codes, [36, 37])] = "Pleasure"
    group[(codes == 0) | (codes > 99)] = "Unknown"
    return pd.Categorical(group, dtype=VESSEL)


def vessel_id(mmsi):
    """Replace MMSI numbers with a stable pseudonym, so names and registrations don't ship."""
    mixed = (np.asarray(mmsi, dtype=np.uint64) * np.uint64(0x9E3779B97F4A7C15)) >> np.uint64(33)
    return mixed.astype(np.int32)


def points(geometry):
    """Read longitude and latitude from little-endian WKB points without a geometry library."""
    geometry = geometry.combine_chunks()
    offsets = np.frombuffer(geometry.buffers()[1], dtype=np.int32)[
        geometry.offset : geometry.offset + len(geometry) + 1
    ]
    if not (np.diff(offsets) == 21).all():
        raise ValueError("Expected WKB points of 21 bytes.")
    raw = np.frombuffer(geometry.buffers()[2], dtype=np.uint8)[offsets[0] : offsets[-1]]
    rows = raw.reshape(-1, 21)
    if not ((rows[:, 0] == 1).all() and (rows[:, 1:5].view("<u4").ravel() == 1).all()):
        raise ValueError("Expected little-endian two-dimensional WKB points.")
    xy = rows[:, 5:].copy().view("<f8")
    return xy[:, 0], xy[:, 1]


def reduce_day(source):
    """Keep valid positions as float32 coordinates, knots, group and pseudonym."""
    table = pq.read_table(
        source, columns=["mmsi", "base_date_time", "sog", "vessel_type", "geometry"]
    )
    lon, lat = points(table.column("geometry"))
    mmsi = table.column("mmsi").to_numpy(zero_copy_only=False)
    sog = table.column("sog").to_pandas().astype("float32")
    keep = (
        (mmsi >= 100_000_000)
        & (mmsi <= 999_999_999)
        & (np.abs(lat) <= 90)
        & (np.abs(lon) <= 180)
        & ~((lon == 0) & (lat == 0))
    )
    time = table.column("base_date_time").to_pandas().astype("datetime64[s]")
    frame = pd.DataFrame(
        {
            "lon": lon.astype("float32"),
            "lat": lat.astype("float32"),
            "time": time,
            # 102.3 knots means "not available".
            "sog": sog.where(sog < 102.2).round(1),
            "vessel": vessel_group(table.column("vessel_type").to_numpy(zero_copy_only=False)),
            "vessel_id": vessel_id(mmsi),
        }
    )[keep]
    frame["date"] = frame.time.dt.normalize().astype("datetime64[s]")
    # Coarse spatial cells first lets DuckDB skip row groups outside a brushed region.
    cell = np.floor(frame.lon).astype(int) * 1000 + np.floor(frame.lat).astype(int)
    order = np.lexsort((frame.time.to_numpy(), frame.vessel_id.to_numpy(), cell.to_numpy()))
    return frame.iloc[order].reset_index(drop=True)


def write(frame, path, row_group_size=1 << 20):
    table = pa.Table.from_pandas(frame, preserve_index=False)
    tmp = path.with_suffix(".tmp")
    pq.write_table(
        table,
        tmp,
        compression="zstd",
        compression_level=9,
        row_group_size=row_group_size,
        use_dictionary=["vessel"],
    )
    tmp.replace(path)


def download(url, target):
    """Resume a partial download with an HTTP range request."""
    part = target.with_suffix(".part")
    have = part.stat().st_size if part.exists() else 0
    request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
    with urllib.request.urlopen(request, timeout=120) as response:
        mode = "ab" if have and response.status == 206 else "wb"
        with part.open(mode) as out:
            shutil.copyfileobj(response, out, 1 << 20)
    part.replace(target)


def fetch(days, keep_raw=False):
    (FULL / "raw").mkdir(parents=True, exist_ok=True)
    for i, day in enumerate(days, 1):
        target = FULL / f"positions-{day}.parquet"
        if target.exists():
            continue
        raw = FULL / "raw" / f"ais-{day}.parquet"
        if not raw.exists():
            sys.stderr.write(f"[{i}/{len(days)}] downloading {day}\n")
            download(URL.format(day=day), raw)
        sys.stderr.write(f"[{i}/{len(days)}] reducing {day}\n")
        write(reduce_day(raw), target)
        if not keep_raw:
            raw.unlink()


def visits(positions, ports):
    """Stays of each vessel in each port window, split where it leaves for more than CALL_GAP."""
    stays = []
    for port in ports.itertuples():
        inside = positions[
            positions.lon.between(port.west, port.east)
            & positions.lat.between(port.south, port.north)
        ].sort_values(["vessel_id", "time"])
        if inside.empty:
            continue
        gap = inside.time.diff() > pd.Timedelta(CALL_GAP)
        new = gap | (inside.vessel_id != inside.vessel_id.shift())
        inside = inside.assign(stay=new.cumsum(), stopped=inside.sog < UNDER_WAY)
        grouped = inside.groupby("stay")
        stay = grouped.agg(
            vessel_id=("vessel_id", "first"),
            vessel=("vessel", "first"),
            arrival=("time", "min"),
            departure=("time", "max"),
            stopped=("stopped", "mean"),
        )
        stay["port"] = port.port
        stays.append(stay)
    stays = pd.concat(stays, ignore_index=True)
    stays["hours"] = ((stays.departure - stays.arrival).dt.total_seconds() / 3600).round(2)
    stays = stays[stays.hours >= CALL_HOURS]
    stays["date"] = stays.arrival.dt.normalize()
    stays["period"] = np.where(stays.arrival < pd.Timestamp(COLLAPSE), "Before", "After")
    stays["stopped"] = (stays.stopped * 100).round(1)
    columns = [
        "port",
        "vessel",
        "vessel_id",
        "date",
        "arrival",
        "departure",
        "hours",
        "stopped",
        "period",
    ]
    return stays[columns].sort_values(["port", "arrival"]).reset_index(drop=True)


def daily(positions, ports):
    """Vessels seen per day and group, nationally and in each port window."""
    frames = [positions.assign(port="All US waters")]
    for port in ports.itertuples():
        inside = positions.lon.between(port.west, port.east) & positions.lat.between(
            port.south, port.north
        )
        frames.append(positions[inside].assign(port=port.port))
    rows = []
    for frame in frames:
        under_way = frame.sog >= UNDER_WAY
        grouped = frame.assign(moving=frame.vessel_id.where(under_way)).groupby(
            ["port", "date", "vessel"], observed=True
        )
        rows.append(
            grouped.agg(
                vessels=("vessel_id", "nunique"),
                under_way=("moving", "nunique"),
                positions=("vessel_id", "size"),
            ).reset_index()
        )
    table = pd.concat(rows, ignore_index=True)
    table["period"] = np.where(table.date < pd.Timestamp(COLLAPSE), "Before", "After")
    return table


def sample(positions, every=SAMPLE_EVERY):
    """One position per vessel and *every*: enough to see the lanes and ports offline."""
    slot = positions.time.dt.floor(every)
    first = ~pd.DataFrame({"v": positions.vessel_id, "s": slot}).duplicated()
    return positions[first.to_numpy()].reset_index(drop=True)


def inside(positions, box):
    return positions.lon.between(box.west, box.east) & positions.lat.between(box.south, box.north)


def committed(days):
    ports = pd.read_csv(DATA / "ports.csv")
    box = pd.Series(BALTIMORE)
    tables, stays, national, baltimore = [], [], [], []
    for day in days:
        positions = pd.read_parquet(FULL / f"positions-{day}.parquet")
        tables.append(daily(positions, ports))
        # Port windows keep every position so a stay ends where the ship leaves.
        stays.append(
            positions[np.logical_or.reduce([inside(positions, p) for p in ports.itertuples()])]
        )
        harbour = sample(positions[inside(positions, box)], BALTIMORE_EVERY)
        baltimore.append(harbour.drop(columns="time"))
        if day in SAMPLE_DAYS:
            national.append(sample(positions).drop(columns="time"))
    harbour = pd.concat(baltimore, ignore_index=True)
    harbour["period"] = pd.Categorical(
        np.where(harbour.date < pd.Timestamp(COLLAPSE), "Before", "After"), ["Before", "After"]
    )
    write(pd.concat(tables, ignore_index=True), DATA / "daily.parquet")
    write(visits(pd.concat(stays, ignore_index=True), ports), DATA / "visits.parquet")
    write(pd.concat(national, ignore_index=True), DATA / "positions.parquet")
    write(harbour, DATA / "baltimore.parquet")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=DAYS, help="days around 26 March 2024")
    parser.add_argument("--keep-raw", action="store_true", help="keep the downloaded files")
    args = parser.parse_args(argv)
    if not 1 <= args.days <= 366:
        parser.error("--days must be between 1 and 366")
    days = window(args.days)
    fetch(days, keep_raw=args.keep_raw)
    if args.days == DAYS:
        committed(days)
    else:
        sys.stderr.write("Kept the committed tables: they cover the default 30 days.\n")


if __name__ == "__main__":
    main()
