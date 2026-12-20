"""Seed the ship traffic dashboards once, preserving edits on later starts, and offer starter questions."""

import os
from pathlib import Path

import panel as pn

from panel_flowdash import AssetModel, AssetStore, resolve_identity
from panel_flowdash.agent import dashboard_from_yaml

pn.extension("vega", "tabulator", "deckgl")

PROJECT = Path(__file__).parent
store = AssetStore(os.environ.get("SHIP_TRAFFIC_DB") or PROJECT / "assets.db")
for seed in sorted((PROJECT / "_dashboards").glob("*.yaml")):
    if store.find_by_id_or_title(seed.stem) is None:
        data = dashboard_from_yaml(seed.read_text(encoding="utf-8"))
        store.save_asset(
            AssetModel.from_dict(
                {**data, "asset_id": seed.stem, "user_id": resolve_identity().user}
            )
        )

QUESTIONS = [
    "Show me every ship in US waters, coloured by vessel type.",
    "What happened to Baltimore after the bridge collapsed, and where did the ships go?",
    "Which port keeps cargo ships longest? Add the daily trend.",
    "Do tankers and cargo ships travel at different speeds?",
]


def agent_starters(context):
    return QUESTIONS[:3]


def suggest_questions(chips):
    return QUESTIONS
