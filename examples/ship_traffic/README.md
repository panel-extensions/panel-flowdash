# Ship Traffic

Where were the ships in US waters in March 2024, and what changed when the Francis Scott Key Bridge fell into Baltimore's shipping channel on 26 March? This project maps every AIS position NOAA's Marine Cadastre published for the 30 days around the collapse, about 232 million of them, and follows the cargo ships and tankers that stopped calling at Baltimore.

## Run it

From the repository root, with FlowDash installed:

```bash
pip install "panel-flowdash[points]" duckdb pyarrow
export FLOWDASH_DATASHADER_BUNDLE=/path/to/datashader-deckgl-wasm.min.mjs
flowdash serve examples/ship_traffic
```

The maps use a `DatashaderLayer`, so they need the datashader-js bundle described in [Brush a large point map](../../docs/how-to/link-selections.md#brush-a-large-point-map). The committed tables (about 5 MB) are enough to run every page offline: the national map shows one position per ship an hour over 25 to 27 March, and the Baltimore map the harbour every 10 minutes for the whole month. The basemap needs an internet connection and WebGL. Neither the dashboards nor the report need a model or API key.

For the full month, download it first, then raise the point map's memory cap, since the server holds about 10 GB for 232 million positions:

```bash
python examples/ship_traffic/_data/fetch_data.py   # about 1.3 GB, see _data/README.md
export FLOWDASH_DATASHADER_MAX_BYTES=10e9
flowdash serve examples/ship_traffic
```

## What to try

Open **Every ship in US waters**. Choose **Box** above the map and drag over the Chesapeake Bay. The cards, the vessel types, the speed histogram and the daily counts all switch to the positions inside the box. Brush the speed histogram above 15 knots to light up the shipping lanes, or click **Tanker** in the legend.

**Baltimore after the Key Bridge** compares the 15 days before the collapse with the 15 days after. About 25 cargo ships and tankers were in Baltimore's port window on an average day before, 15 after. Click **After** on the map to see where the remaining ships sat, then drag across a few days in **Positions in the harbour**. Under **More actions**, **Report** opens **US port traffic around the Key Bridge collapse**, with the numbers read from the data.

**Port windows** counts stays of at least two hours in eight port windows, and **Vessel types** compares the fleet's daily size, speed and time in port. **Ask** starts with questions about these pages.

## How it works

- `__init__.py` imports the four dashboards in `_dashboards/` on first start. Later starts keep your edits in `assets.db`. Set `SHIP_TRAFFIC_DB` to a different path for a fresh copy.
- `Sources/ais.py` opens the positions as a DuckDB relation over every downloaded day, or over the committed sample. Cards and charts query it lazily, so the full month is never loaded into pandas. The map reads it once and aggregates on the server.
- [Data and licences](_data/README.md) describes the NOAA and US Coast Guard sources, how MMSI numbers are replaced, and how the tables are derived.
