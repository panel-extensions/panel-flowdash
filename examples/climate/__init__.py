"""Seed the City Climate dashboard once, preserving edits on later starts, and offer starter questions."""

import os
from pathlib import Path

import panel as pn

from panel_flowdash import AssetModel, AssetStore, resolve_identity
from panel_flowdash.agent import dashboard_from_yaml

pn.extension("vega", "deckgl")

PROJECT = Path(__file__).parent
store = AssetStore(os.environ.get("CLIMATE_DB") or PROJECT / "assets.db")
seed = PROJECT / "_dashboards" / "city-climate.yaml"
if store.find_by_id_or_title(seed.stem) is None:
    data = dashboard_from_yaml(seed.read_text(encoding="utf-8"))
    store.save_asset(
        AssetModel.from_dict({**data, "asset_id": seed.stem, "user_id": resolve_identity().user})
    )

QUESTIONS = [
    "How much warmer were Berlin's summers in 2011-2025 than in 1961-1990?",
    "Do warmer years in Phoenix also bring more nights above 20 °C?",
    "Which cities have warmed fastest per decade? Show them on a map.",
    "Which months have warmed most in Madrid?",
]


def agent_starters(context):
    return QUESTIONS[:3]


def suggest_questions(chips):
    return QUESTIONS
