# Ship Traffic

On 26 March 2024 the container ship *Dali* hit the Francis Scott Key Bridge and closed the Port of Baltimore's main channel. The [example project](https://github.com/panel-extensions/panel-flowdash/tree/main/examples/ship_traffic) maps every AIS position NOAA published for US waters in the 30 days around the collapse, 232 million of them, and asks where the cargo ships went.

From the repository root, with FlowDash installed:

```bash
pip install "panel-flowdash[points]" duckdb pyarrow
export FLOWDASH_DATASHADER_BUNDLE=/path/to/datashader-deckgl-wasm.min.mjs
flowdash serve examples/ship_traffic
```

The maps use a `DatashaderLayer` ([Brush a large point map](../how-to/link-selections.md#brush-a-large-point-map) explains the bundle). A 5 MB sample ships with the example. For the full month, run `python examples/ship_traffic/_data/fetch_data.py` (about 1.3 GB on disk) and set `FLOWDASH_DATASHADER_MAX_BYTES=10e9` before serving. The source declares its positions with `share_data`, so every visitor's map shares one copy, and the cap covers every shared map open on the server together: the national map holds about 8.4 GB (232M positions at 36 bytes) and the Baltimore harbour map, sampled every 10 minutes, adds little. A map over other columns or global filters is a copy of its own, so while those two are open it gets "Point columns of the maps already open fill the memory cap"; raise the cap if visitors need such variants at the same time.

## Every ship in US waters

Open **Every ship in US waters**. The map aggregates every position on the server and colours each pixel by the most common vessel type. Choose **Box** and drag over a coast: the cards, the vessel types, the speed histogram and the daily counts all switch to the positions inside. Brush the histogram above 15 knots, or click **Tanker** in the legend, and the map highlights the matching positions.

![Every ship in US waters: a national map of 232 million AIS positions coloured by vessel type, with cards, vessel types, speeds and positions per day](../assets/images/ship-traffic-dashboard-light.webp#only-light)
![Every ship in US waters: a national map of 232 million AIS positions coloured by vessel type, with cards, vessel types, speeds and positions per day](../assets/images/ship-traffic-dashboard-dark.webp#only-dark)

On a laptop, with the full month, the first render takes 9 to 16 seconds, mostly reading and projecting the positions. After that a pan or zoom aggregate takes 20 to 50 ms on the server, and a box selection updates every card and chart in about 2 seconds, most of it in the DuckDB queries behind the cards and charts.

## Baltimore after the Key Bridge

**Baltimore after the Key Bridge** compares the 15 days before the collapse with the 15 days after. About 25 cargo ships and tankers were in Baltimore's port window on an average day before, and 15 after. The harbour map colours positions by period, and the line chart puts Baltimore next to Norfolk, New York and New Jersey, and Philadelphia.

![Baltimore after the Key Bridge: cards with the daily counts before and after, a harbour map coloured by period, daily cargo ships in four ports and the change in each port](../assets/images/ship-traffic-baltimore-light.webp#only-light)
![Baltimore after the Key Bridge: cards with the daily counts before and after, a harbour map coloured by period, daily cargo ships in four ports and the change in each port](../assets/images/ship-traffic-baltimore-dark.webp#only-dark)

Choose **More actions**, **Report** for **US port traffic around the Key Bridge collapse**. The prose reads its numbers from the source, including the share of reports after the collapse that came from ships held above the bridge.

## What it shows

The [dashboard YAML](https://github.com/panel-extensions/panel-flowdash/tree/main/examples/ship_traffic/_dashboards) links a `DatashaderLayer` with Vega-Lite charts and KPIs through [linked selections](../how-to/link-selections.md). The source keeps the positions as a DuckDB relation, so cards and charts never load the month into memory. **Port windows** and **Vessel types** add global filters, a deck.gl `ScatterplotLayer` and a table of the longest stays.

The positions come from the [NOAA Office for Coastal Management and US Coast Guard Navigation Center](https://hub.marinecadastre.gov/pages/vesseltraffic) (CC0). Names, call signs and IMO numbers are dropped and MMSI numbers replaced with pseudonyms. See the [data notes](https://github.com/panel-extensions/panel-flowdash/blob/main/examples/ship_traffic/_data/README.md) for the port windows and how stays are counted. The maps load their basemap online.
