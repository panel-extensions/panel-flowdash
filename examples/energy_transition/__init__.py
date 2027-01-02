"""Energy Transition Tracker: project configuration and dashboard seeding."""

import logging
import os
from pathlib import Path

import panel as pn

from panel_flowdash import AssetModel, AssetStore, register_port_type, resolve_identity
from panel_flowdash.agent import dashboard_from_yaml

pn.extension("tabulator", "vega")

log = logging.getLogger(__name__)

# The namespace of the project's components: next to another project they are
# named energy:<Section>/<name> where that project has the same id.
namespace = "energy"

PROJECT_DIR = Path(__file__).parent
SEED_DIR = PROJECT_DIR / "_dashboards"

# One row per country and year. It feeds any DataFrame input; the snapshot and
# filter transforms keep the type, so the Country picker and the source can be
# told apart from derived tables such as rankings and totals.
register_port_type("CountryYears", subtype_of=["DataFrame"])


def seed_dashboards(store, owner, seed_dir=SEED_DIR):
    """Import the dashboards in *seed_dir* that *store* does not have yet.

    Each file is a dashboard in the YAML format; its file name is the dashboard
    id, so a dashboard already imported, and possibly edited since, is left alone.
    """
    imported = []
    for path in sorted(seed_dir.glob("*.yaml")):
        asset_id = path.stem
        if store.find_by_id_or_title(asset_id) is not None:
            continue
        data = dashboard_from_yaml(path.read_text(encoding="utf-8"))
        model = AssetModel.from_dict({**data, "asset_id": asset_id, "user_id": owner})
        store.save_asset(model)
        imported.append(asset_id)
    return imported


def seed(store, owner):
    """Import the example dashboards into a workspace's store, on its first start."""
    return seed_dashboards(store, owner)


def __getattr__(name):
    # `flowdash serve` keeps the dashboards in the project's own database, made
    # when first asked for, so importing the project (as a workspace does) writes nothing.
    if name != "store":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    global store
    store = AssetStore(os.environ.get("ENERGY_DB") or PROJECT_DIR / "assets.db")
    # Outside a session the identity is the account running the server, which then
    # owns the example dashboards.
    for asset_id in seed_dashboards(store, resolve_identity().user):
        log.info("Imported the example dashboard %r", asset_id)
    return store


# The account running the server is an analyst unless ENERGY_ANALYSTS lists
# other users (empty for nobody); only analysts may place the Country Table.
_analysts = os.environ.get("ENERGY_ANALYSTS")
_analysts = [resolve_identity().user] if _analysts is None else _analysts.split(",")
user_groups = {name.strip(): ["analysts"] for name in _analysts if name.strip()}

editor_options = {"inspect_outputs": True}
page_options = {"contextbar_variant": "temporary"}
