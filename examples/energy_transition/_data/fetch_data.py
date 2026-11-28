"""Rebuild the bundled data from Our World in Data and Natural Earth.

    python examples/energy_transition/_data/fetch_data.py [--raw DIR]

Downloads the OWID CO2 and energy datasets, OWID's continent of each country
and Natural Earth's 1:110m country outlines, then writes ``countries.csv.gz``
(one row per country and year) and ``world.geojson.gz`` (outlines keyed by ISO
code) next to this script. With ``--raw DIR`` the four files are read from DIR
instead, under the names in ``SOURCES``.

The bundled files were retrieved on 2026-11-28 (owid/co2-data at 22d9a01321,
owid/energy-data at f8de88a4f6). The URLs follow ``master``, so a rerun picks
up newer figures and the values the tests check change with them.
"""

import argparse
import gzip
import json
import urllib.request
from pathlib import Path

import pandas as pd

HERE = Path(__file__).parent

SOURCES = {
    "owid-co2-data.csv": "https://raw.githubusercontent.com/owid/co2-data/master/owid-co2-data.csv",
    "owid-energy-data.csv": "https://raw.githubusercontent.com/owid/energy-data/master/owid-energy-data.csv",
    "continents.csv": (
        "https://ourworldindata.org/grapher/continents-according-to-our-world-in-data.csv"
        "?v=1&csvType=full&useColumnShortNames=true"
    ),
    "ne_110m.geojson": (
        "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/"
        "geojson/ne_110m_admin_0_countries.geojson"
    ),
}

FIRST_YEAR, LAST_YEAR = 1990, 2024

CO2_COLUMNS = [
    "population",
    "gdp",
    "co2",
    "co2_per_capita",
    "coal_co2",
    "oil_co2",
    "gas_co2",
    "cement_co2",
]

ENERGY_COLUMNS = [
    "primary_energy_consumption",
    "energy_per_capita",
    "electricity_generation",
    "coal_electricity",
    "gas_electricity",
    "oil_electricity",
    "nuclear_electricity",
    "hydro_electricity",
    "wind_electricity",
    "solar_electricity",
    "other_renewable_electricity",
    "low_carbon_share_elec",
    "renewables_share_elec",
    "carbon_intensity_elec",
]


def _open(raw: Path | None, name: str) -> Path:
    if raw is not None:
        return raw / name
    target = HERE / ".download" / name
    if not target.exists():
        target.parent.mkdir(exist_ok=True)
        print(f"Downloading {SOURCES[name]}")  # noqa: T201
        urllib.request.urlretrieve(SOURCES[name], target)
    return target


def build_countries(raw: Path | None) -> pd.DataFrame:
    co2 = pd.read_csv(_open(raw, "owid-co2-data.csv"))
    energy = pd.read_csv(_open(raw, "owid-energy-data.csv"))
    continents = pd.read_csv(_open(raw, "continents.csv"))
    # Countries have ISO codes; aggregates such as "World" or "Europe" do not,
    # and OWID's own codes (OWID_KOS) start with OWID_.
    co2 = co2[co2.iso_code.str.len().eq(3) & co2.year.between(FIRST_YEAR, LAST_YEAR)]
    energy = energy[energy.iso_code.str.len().eq(3)]
    table = co2[["country", "iso_code", "year", *CO2_COLUMNS]].merge(
        energy[["iso_code", "year", *ENERGY_COLUMNS]], on=["iso_code", "year"], how="left"
    )
    region = continents.set_index("code")["owid_region"]
    table.insert(2, "continent", table.iso_code.map(region).fillna("Other"))
    table["co2"] = table["co2"].round(3)
    table["gdp"] = (table["gdp"] / 1e9).round(2)  # billions of 2011 international $
    table = table.rename(columns={"gdp": "gdp_bn"})
    for column in table.columns:
        if table[column].dtype.kind == "f" and column not in ("co2", "gdp_bn"):
            table[column] = table[column].round(3)
    table["population"] = table["population"].round().astype("Int64")
    return table.sort_values(["country", "year"]).reset_index(drop=True)


def _round(coords):
    if isinstance(coords[0], (int, float)):
        return [round(coords[0], 2), round(coords[1], 2)]
    return [_round(c) for c in coords]


def build_world(raw: Path | None) -> dict:
    shapes = json.loads(_open(raw, "ne_110m.geojson").read_text(encoding="utf-8"))
    features = []
    for feature in shapes["features"]:
        props = feature["properties"]
        if props["ADM0_A3"] == "ATA":
            continue
        geometry = feature["geometry"]
        features.append(
            {
                "type": "Feature",
                # ISO_A3 is -99 for France and Norway; ADM0_A3 always has a code.
                "properties": {"iso_code": props["ADM0_A3"], "name": props["NAME"]},
                "geometry": {
                    "type": geometry["type"],
                    "coordinates": _round(geometry["coordinates"]),
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--raw", type=Path, help="Read the source files from this folder.")
    args = parser.parse_args()
    countries = build_countries(args.raw)
    countries.to_csv(HERE / "countries.csv.gz", index=False)
    world = build_world(args.raw)
    with gzip.open(HERE / "world.geojson.gz", "wt", encoding="utf-8") as f:
        json.dump(world, f, separators=(",", ":"))
    print(  # noqa: T201
        f"{len(countries):,} rows for {countries.iso_code.nunique()} countries, "
        f"{len(world['features'])} outlines"
    )


if __name__ == "__main__":
    main()
