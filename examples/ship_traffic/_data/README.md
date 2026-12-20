# Ship Traffic data

Retrieved in **December 2026**. The window covers the 30 days from 11 March to 9 April 2024, centred on the collapse of the Francis Scott Key Bridge in the early hours of 26 March.

## Sources and licences

- **NOAA Office for Coastal Management** and the **US Coast Guard Navigation Center**, [Marine Cadastre AIS vessel traffic data](https://hub.marinecadastre.gov/pages/vesseltraffic), 2024 daily GeoParquet files from `https://ocmgeodatastor1.blob.core.windows.net/marinecadastre/ais2024/`. Public domain (CC0). The files hold positions from US terrestrial AIS receivers, filtered by NOAA to one per vessel a minute.
- `ports.csv` lists eight port windows I drew around each harbour and its anchorages. They're rectangles, so some include nearby water that isn't part of the port.

The files carry vessel names, call signs and IMO numbers. None of those are kept. `fetch_data.py` replaces each MMSI with a stable 32-bit pseudonym (`vessel_id`) so ships can be followed and counted without naming them.

## From positions to tables

`fetch_data.py` keeps positions with a 9-digit MMSI, a valid longitude and latitude, and a speed under 102.2 knots (AIS's "not available"). Ship type codes become eight groups: Cargo (70 to 79), Tanker (80 to 89), Passenger (60 to 69), Tug and tow (31, 32, 52), Fishing (30), Pleasure (36, 37), Unknown (no code) and Other. A ship is under way at 1 knot or more.

- `full/positions-YYYY-MM-DD.parquet` (not committed) holds every kept position, with float32 coordinates, sorted by 1-degree cell, vessel and time.
- `daily.parquet` counts distinct vessels, vessels under way and positions per day, vessel group and port window, plus a row for all US waters.
- `visits.parquet` lists stays in a port window: consecutive positions of one vessel, split when it's away for more than 3 hours. Stays shorter than 2 hours are dropped. `stopped` is the share of a stay's positions below 1 knot.
- `positions.parquet` is the offline national map: one position per vessel an hour on 25, 26 and 27 March (885,000 rows).
- `baltimore.parquet` is the offline harbour map: one position per vessel every 10 minutes inside the Baltimore window for the whole month.

Before and after split at midnight on 26 March, 15 days each. A vessel counts in a port on every day it reports inside the window, so a ship at anchor counts as much as one at a berth.

## Rebuild

From the repository root, with pandas, NumPy and PyArrow installed:

```bash
python examples/ship_traffic/_data/fetch_data.py            # the full month
python examples/ship_traffic/_data/fetch_data.py --days 4   # four days around the collapse
```

Each day is about 240 MB to download and 45 MB once reduced. The raw file is deleted after each day unless you pass `--keep-raw`, so the month needs about 1.3 GB at the end and 250 MB more while it runs. Interrupted downloads resume and finished days are skipped. Only a full 30-day run rewrites the committed tables. Set `SHIP_TRAFFIC_DATA` to read the downloaded days from another directory.
