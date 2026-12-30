"""Process-local readers for the files bundled in ``_data/``."""

from io import BytesIO
from pathlib import Path

import pandas as pd
import panel as pn

from panel_flowdash._output_cache import cached_output

DATA_DIR = Path(__file__).parents[1] / "_data"
TURBINES_FILE = DATA_DIR / "turbines.csv.gz"
POPULATION_FILE = DATA_DIR / "state_population.csv.gz"

_TURBINE_DTYPES = {
    "t_state": "string",
    "t_county": "string",
    "p_name": "string",
    "p_year": "Int64",
    "t_manu": "string",
    "t_model": "string",
    "t_cap": "Int64",
}


@cached_output
def _read_turbines(data: bytes, complete_only: bool) -> pd.DataFrame:
    df = pd.read_csv(BytesIO(data), compression="gzip", dtype=_TURBINE_DTYPES)
    if complete_only:
        return df.dropna(subset=["p_year", "t_cap", "t_manu"])
    return df


def _read_population() -> pd.DataFrame:
    return pd.read_csv(POPULATION_FILE, dtype={"state": "string", "region": "string"})


def load_turbines(complete_only=False) -> pd.DataFrame:
    """Read the US Wind Turbine Database extract, optionally omitting incomplete rows."""
    return _read_turbines(TURBINES_FILE.read_bytes(), complete_only)


def load_population() -> pd.DataFrame:
    """Return a copy of the Census Bureau state population estimates."""
    return pn.state.as_cached("wind_energy_population", _read_population).copy()
