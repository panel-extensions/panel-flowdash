"""Data, metric definitions and chart helpers shared by the components.

The views build their panes once and bind what changes to them, so a new
year or metric updates the chart in place rather than replacing the tile.
"""

import functools
import gzip
import json
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import panel as pn
import panel_material_ui as pmui

DATA_DIR = Path(__file__).parent.parent / "_data"

FIRST_YEAR, LAST_YEAR = 1990, 2024
# The latest year with electricity data for nearly every country.
DEFAULT_YEAR = 2023

SOURCE_LABEL = "Our World in Data"
SOURCE_DETAIL = (
    "OWID CO2 and energy datasets (Global Carbon Budget, Energy Institute, Ember), "
    "CC BY 4.0. Country outlines: Natural Earth, public domain."
)


@dataclass(frozen=True)
class Metric:
    label: str
    unit: str
    fmt: str
    # Whether a larger value is better, for colour scales and KPI deltas.
    higher_is_better: bool = False
    # Whether the values of several countries add up to a meaningful total.
    additive: bool = False

    def format(self, value) -> str:
        if value is None or pd.isna(value):
            return "n/a"
        text = format(value, self.fmt)
        return f"{text}%" if self.unit == "%" else f"{text} {self.unit}"


METRICS = {
    "co2": Metric("CO₂ emissions", "Mt", ",.0f", additive=True),
    "co2_per_capita": Metric("CO₂ per person", "t", ",.2f"),
    "coal_co2": Metric("CO₂ from coal", "Mt", ",.0f", additive=True),
    "energy_per_capita": Metric("Energy use per person", "kWh", ",.0f"),
    "low_carbon_share_elec": Metric("Low-carbon electricity", "%", ".1f", higher_is_better=True),
    "renewables_share_elec": Metric("Renewable electricity", "%", ".1f", higher_is_better=True),
    "carbon_intensity_elec": Metric("Carbon intensity of electricity", "gCO₂/kWh", ",.0f"),
    "solar_electricity": Metric("Solar generation", "TWh", ",.1f", True, True),
    "wind_electricity": Metric("Wind generation", "TWh", ",.1f", True, True),
    "electricity_generation": Metric("Electricity generation", "TWh", ",.0f", additive=True),
}

METRIC_OPTIONS = {metric.label: key for key, metric in METRICS.items()}

# Electricity sources in stacking order, with their colours.
MIX = {
    "coal_electricity": ("Coal", "#5b5b5b"),
    "oil_electricity": ("Oil", "#8c6d4f"),
    "gas_electricity": ("Gas", "#c08552"),
    "nuclear_electricity": ("Nuclear", "#9b5de5"),
    "hydro_electricity": ("Hydro", "#277da1"),
    "wind_electricity": ("Wind", "#43aa8b"),
    "solar_electricity": ("Solar", "#f9c74f"),
    "other_renewable_electricity": ("Other renewables", "#90be6d"),
}


CONTINENTS = {
    "Africa": "#e09f3e",
    "Asia": "#4c78a8",
    "Europe": "#9e2a2b",
    "North America": "#54a24b",
    "Oceania": "#72b7b2",
    "South America": "#b279a2",
    "Other": "#8a8f98",
}


def metric(key: str) -> Metric:
    return METRICS.get(key) or Metric(key.replace("_", " ").capitalize(), "", ",.2f")


@functools.cache
def _countries() -> pd.DataFrame:
    df = pd.read_csv(DATA_DIR / "countries.csv.gz")
    df["population"] = df["population"].astype("Int64")
    return df


def load_countries() -> pd.DataFrame:
    """One row per country and year from 1990 to 2024; a copy each caller may change."""
    return _countries().copy()


@functools.cache
def world_features() -> tuple:
    with gzip.open(DATA_DIR / "world.geojson.gz", "rt", encoding="utf-8") as f:
        data = json.load(f)
    return tuple(data["features"])


def is_empty(df) -> bool:
    return df is None or len(df) == 0


def has_rows(df) -> bool:
    return not is_empty(df)


# Axis and legend colours readable on light and dark backgrounds alike.
_MUTED = "#8a8f98"
_GRID = "rgba(138, 143, 152, 0.25)"

VEGA_CONFIG = {
    "background": None,
    "view": {"stroke": None},
    "font": "Inter, Roboto, Helvetica, Arial, sans-serif",
    "axis": {
        "labelColor": _MUTED,
        "titleColor": _MUTED,
        "gridColor": _GRID,
        "domainColor": _GRID,
        "tickColor": _GRID,
        "titleFontWeight": "normal",
    },
    "legend": {"labelColor": _MUTED, "titleColor": _MUTED},
}


def full_spec(spec, width="container", height="container"):
    if spec is None:
        return None
    return {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "width": width,
        "height": height,
        "autosize": {"type": "fit", "contains": "padding"},
        "config": VEGA_CONFIG,
        **spec,
    }


class Vega(pn.pane.Vega):
    """``pn.pane.Vega`` that clears point selections to ``[]`` when the spec changes.

    When a new spec declares the same selections as the old one, Panel 1.11
    (``panel/pane/vega.py``, ``Vega._update_selections``) keeps the Selection
    object and resets every selection to None. Point selections are
    ``param.List`` parameters that refuse None, so a chart with a point
    selection raises ``ValueError: List parameter 'Selection.pick' must be a
    list`` whenever its data changes. Interval selections are ``param.Dict``
    and take None. This override resets point selections to ``[]`` and leaves
    the rest to Panel. It relies on Panel's private ``_update_selections`` and
    ``_selections``; drop it, and use ``pn.pane.Vega``, once the Panel floor
    resets point selections to ``[]`` instead of None.
    """

    def _update_selections(self, *args):
        kinds = self._selections
        if self.selection and (set(self.selection.param) - {"name"}) == set(kinds):
            self.selection.param.update(
                {name: None if kind == "interval" else [] for name, kind in kinds.items()}
            )
            return
        super()._update_selections(*args)


def vega(spec, **params):
    """A Vega-Lite pane filling its tile; *spec* may be a reference returning a spec or None."""
    spec = full_spec(spec) if isinstance(spec, dict) else pn.bind(full_spec, spec)
    return Vega(spec, sizing_mode="stretch_both", min_height=160, margin=(0, 10, 6, 10), **params)


def _static(view: dict) -> dict:
    view = {key: value for key, value in view.items() if key != "params"}
    if "encoding" in view:
        view["encoding"] = {
            channel: value
            for channel, value in view["encoding"].items()
            if not (isinstance(value, dict) and "param" in value.get("condition", {}))
        }
    if "layer" in view:
        view["layer"] = [_static(layer) for layer in view["layer"]]
    return view


def export_spec(spec, width=600, height=320):
    """A spec for a report export: fixed size, without selections and what they drive."""
    if spec is None:
        return None
    return full_spec(_static(spec), width=width, height=height)


# The tile floats its filter and provenance notes beside a heading so marked, in the corner it keeps free.
_HEADING_CSS = ":host { box-sizing: border-box; padding-right: var(--fd-tile-corner-width, 0px); }"


def heading(text, caption=None):
    """A compact heading drawn by the component itself; arguments may be references."""
    parts = [pmui.Typography(text, variant="subtitle2", margin=(4, 10, 0, 10))]
    if caption is not None:
        parts.append(
            pmui.Typography(
                caption, variant="caption", sx={"color": "text.secondary"}, margin=(0, 10)
            )
        )
    return pn.Column(
        *parts,
        margin=0,
        sizing_mode="stretch_width",
        css_classes=["flowdash-view-heading"],
        stylesheets=[_HEADING_CSS],
    )


def message(text, **params):
    """A muted line shown when there is nothing to draw."""
    return pmui.Typography(
        text, variant="body2", sx={"color": "text.secondary"}, margin=10, **params
    )
