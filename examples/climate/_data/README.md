# City Climate data

Retrieved **18 December 2026**. The tables cover 1961 through 2025. The snapshot excludes 2026 because the year wasn't over.

## Sources and licences

- **NOAA National Centers for Environmental Information**, [Global Historical Climatology Network Daily](https://registry.opendata.aws/noaa-ghcn/), CC0 1.0 as listed in the AWS Open Data registry. Menne, M. J., I. Durre, B. Korzeniewski et al. (2012), *Global Historical Climatology Network - Daily (GHCN-Daily), Version 3*, [doi:10.7289/V5D21VHZ](https://doi.org/10.7289/V5D21VHZ). Subset: TMAX, TMIN and PRCP from `s3://noaa-ghcn-pds/parquet/by_station/`. Station identifiers, names and coordinates come from [ghcnd-stations.txt](https://noaa-ghcn-pds.s3.amazonaws.com/ghcnd-stations.txt). See NOAA's [format and flags](https://www.ncei.noaa.gov/pub/data/ghcn/daily/readme.txt).
- **[GeoNames](https://www.geonames.org/)**, [cities15000](https://download.geonames.org/export/dump/cities15000.zip), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). `stations.csv` pairs a selection of city names, country codes and GeoNames IDs with NOAA stations. Some names use their English forms. To look up a city, append its `geoname_id` to `https://www.geonames.org/`.

Each city has one station within 30 km. I chose stations with long records for all three measurements, not a population or area sample. The map shows station coordinates, often at an airport. The 22 European and 38 US stations don't represent their continents. The daily observations are unadjusted: station moves, instrument changes and local urban growth can affect the trends.

## From days to years

`fetch_data.py` drops NOAA quality-flagged and missing readings and converts tenths of degrees and tenths of millimetres to °C and mm.

- A day's temperature is the midpoint of its high and low. Both must be present. Each month may lack at most three paired days. A year needs all twelve months and at least 350 paired days. Each station has at least 63 qualifying years.
- `monthly.parquet` gives each month's mean temperature minus the station's mean for that calendar month in 1961–1990, using qualifying years. `annual.parquet` includes the station metadata and averages the twelve anomalies with equal weight. Both tables round to four decimal places.
- `days` counts paired observations. `hot_days` counts highs ≥ 30 °C, `warm_nights` lows ≥ 20 °C and `frost_days` lows < 0 °C on those days. `wet_days` counts precipitation ≥ 1 mm independently and is missing when fewer than 350 days have precipitation readings. Counts are observed, not scaled to fill gaps.

## Rebuild

From the repository root, with pandas, PyArrow and requests installed:

```bash
python examples/climate/_data/fetch_data.py
```

The script uses the fixed station list and cuts off at the start of the retrieval year. NOAA replaces its Parquet files and can revise earlier observations. Use the committed tables to reproduce the example exactly. For a new snapshot, update the retrieval date, period labels and tests together.
